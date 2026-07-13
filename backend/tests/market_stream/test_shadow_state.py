import asyncio
import json
import math
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from app.market_stream.shadow_state import (
    ShadowClaim,
    ShadowEvaluationResult,
    ShadowRoute,
    ShadowStatePendingError,
    ShadowStateCapacityError,
    ShadowStateStore,
)


START = 1_783_857_600
NOW = datetime(2026, 7, 13, 12, 1, tzinfo=timezone.utc)


def _route(*, account_id: int = 10, bot_id: int = 7, product_id: str = "BTC-USD") -> ShadowRoute:
    return ShadowRoute(
        account_id=account_id,
        bot_id=bot_id,
        product_id=product_id,
        timeframe="ONE_MINUTE",
    )


def _result(route: ShadowRoute, *, candle_start: int = START) -> ShadowEvaluationResult:
    return ShadowEvaluationResult(
        route=route,
        candle_start=candle_start,
        status="evaluated",
        action="hold",
        reason="conditions_not_met",
        evaluated_at=NOW,
    )


@pytest.mark.asyncio
async def test_claim_uses_two_bounded_account_scoped_keys_and_route_field():
    redis = AsyncMock()
    redis.eval.return_value = 1
    store = ShadowStateStore(redis, pending_lease_seconds=30, result_ttl_seconds=3600, max_routes=100)

    first = await store.claim_route(_route(account_id=10), START)
    second = await store.claim_route(_route(account_id=20), START)

    assert first.route.account_id == 10
    assert second.route.account_id == 20
    assert first.token != second.token
    assert redis.eval.await_args_list[0].args[1:4] == (
        2,
        "zenith:market-stream:shadow:{account:10}:state",
        "zenith:market-stream:shadow:{account:10}:expiry",
    )
    assert redis.eval.await_args_list[1].args[2:4] == (
        "zenith:market-stream:shadow:{account:20}:state",
        "zenith:market-stream:shadow:{account:20}:expiry",
    )
    first_field = redis.eval.await_args_list[0].args[4]
    second_field = redis.eval.await_args_list[1].args[4]
    assert first_field == second_field
    assert first_field.startswith("bot:7:")
    assert second_field.startswith("bot:7:")


@pytest.mark.asyncio
async def test_duplicate_claim_returns_none_and_capacity_fails_closed():
    redis = AsyncMock()
    redis.eval.side_effect = [0, -1]
    store = ShadowStateStore(redis, max_routes=1)

    assert await store.claim_route(_route(), START) is None
    with pytest.raises(ShadowStateCapacityError):
        await store.claim_route(_route(account_id=20), START)


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [True, "1", [3], [3, "soon"], {"claimed": 1}])
async def test_claim_rejects_malformed_redis_responses(response):
    redis = AsyncMock()
    redis.eval.return_value = response
    store = ShadowStateStore(redis)

    with pytest.raises(ValueError, match="response is malformed"):
        await store.claim_route(_route(), START)


@pytest.mark.asyncio
async def test_claim_rejects_explicit_empty_token_instead_of_replacing_it():
    store = ShadowStateStore(AsyncMock())

    with pytest.raises(ValueError, match="token is invalid"):
        await store.claim_route(_route(), START, token="")


@pytest.mark.parametrize("retry_after", [math.inf, -math.inf, math.nan])
def test_pending_error_rejects_nonfinite_retry_delay(retry_after):
    with pytest.raises(ValueError, match="finite"):
        ShadowStatePendingError(retry_after)


@pytest.mark.asyncio
async def test_commit_is_token_bound_and_payload_repeats_account_scope():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 1]
    store = ShadowStateStore(redis, result_ttl_seconds=3600)
    claim = await store.claim_route(_route(account_id=10), START)

    committed = await store.commit_result(claim, _result(claim.route))

    assert committed is True
    commit_args = redis.eval.await_args_list[1].args
    assert commit_args[4] == claim.route.route_field
    assert commit_args[5] == claim.token
    assert json.loads(commit_args[7]) == {
        "account_id": 10,
        "bot_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "candle_start": START,
        "status": "evaluated",
        "action": "hold",
        "reason": "conditions_not_met",
        "evaluated_at": NOW.isoformat(),
    }


@pytest.mark.asyncio
async def test_release_only_targets_matching_route_and_token():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 1]
    store = ShadowStateStore(redis)
    claim = await store.claim_route(_route(), START)

    assert await store.release_claim(claim) is True
    release_args = redis.eval.await_args_list[1].args
    assert release_args[4:6] == (claim.route.route_field, claim.token)


@pytest.mark.parametrize(
    "values",
    [
        {"account_id": True},
        {"account_id": 10.0},
        {"bot_id": False},
        {"bot_id": 7.0},
    ],
)
def test_route_rejects_noncanonical_identity_types(values):
    with pytest.raises(ValueError, match="integers"):
        _route(**values)


def test_route_accepts_multi_segment_product_and_result_rejects_mismatched_claim_inputs():
    route = _route(product_id="BTC-PERP-INTX")
    assert "product:BTC-PERP-INTX:" in route.route_field

    with pytest.raises(ValueError, match="aligned"):
        _result(route, candle_start=1)


@pytest.mark.parametrize("candle_start,token", [(True, "token"), (START, ""), (START, 7)])
def test_claim_rejects_malformed_capability_values(candle_start, token):
    with pytest.raises(ValueError):
        ShadowClaim(route=_route(), candle_start=candle_start, token=token)


@pytest.mark.asyncio
async def test_wrong_token_commit_and_release_fail_closed():
    redis = AsyncMock()
    redis.eval.return_value = 0
    store = ShadowStateStore(redis)

    stale = ShadowClaim(route=_route(), candle_start=START, token="stale-token")

    assert await store.commit_result(stale, _result(stale.route)) is False
    assert await store.release_claim(stale) is False


@pytest_asyncio.fixture
async def real_redis():
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for shadow state Lua integration tests")
    socket_path = Path("/tmp") / f"zg-shadow-{uuid4().hex}.sock"
    process = subprocess.Popen(
        [
            executable,
            "--port", "0",
            "--save", "",
            "--appendonly", "no",
            "--unixsocket", str(socket_path),
            "--unixsocketperm", "700",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    client = Redis(unix_socket_path=str(socket_path), decode_responses=True)
    try:
        for _ in range(100):
            if process.poll() is not None:
                error = process.stdout.read().decode() if process.stdout else ""
                if "Operation not permitted" in error:
                    pytest.skip("sandbox does not permit a local Redis listener")
                raise RuntimeError(f"test Redis server exited during startup: {error}")
            if socket_path.exists():
                try:
                    await client.ping()
                    break
                except ConnectionError:
                    pass
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("test Redis server did not start")
        yield client
    finally:
        await client.aclose()
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        socket_path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_real_redis_keeps_accounts_independent_and_rejects_parallel_pending(real_redis):
    store = ShadowStateStore(real_redis, max_routes=1)
    first = await store.claim_route(_route(account_id=10), START)

    assert first is not None
    stale = ShadowClaim(route=first.route, candle_start=first.candle_start, token="stale-token")
    assert await store.commit_result(stale, _result(stale.route)) is False
    assert await store.release_claim(stale) is False
    with pytest.raises(ShadowStatePendingError):
        await store.claim_route(_route(account_id=10), START + 60)
    assert await store.claim_route(_route(account_id=20), START) is not None
    with pytest.raises(ShadowStateCapacityError):
        await store.claim_route(_route(account_id=10, bot_id=8), START)


@pytest.mark.asyncio
async def test_real_redis_resumes_same_token_and_distinguishes_other_pending_claim(real_redis):
    store = ShadowStateStore(real_redis, pending_lease_seconds=2)
    route = _route()

    first = await store.claim_route(route, START, token="stable-token")
    resumed = await store.claim_route(route, START, token="stable-token")

    assert resumed == first
    with pytest.raises(ShadowStatePendingError) as pending:
        await store.claim_route(route, START, token="different-token")
    assert 0 < pending.value.retry_after_seconds <= 2


@pytest.mark.asyncio
async def test_real_redis_same_token_resume_renews_pending_lease(real_redis):
    store = ShadowStateStore(real_redis, pending_lease_seconds=1)
    route = _route()
    claim = await store.claim_route(route, START, token="stable-token")
    await asyncio.sleep(0.7)

    resumed = await store.claim_route(route, START, token="stable-token")
    await asyncio.sleep(0.5)

    assert resumed == claim
    assert await store.commit_result(resumed, _result(route)) is True


@pytest.mark.asyncio
async def test_real_redis_preserves_watermark_after_payload_expiry(real_redis):
    store = ShadowStateStore(real_redis, result_ttl_seconds=1, route_retention_seconds=5)
    route = _route()
    claim = await store.claim_route(route, START)
    assert await store.commit_result(claim, _result(route)) is True

    await asyncio.sleep(1.1)

    assert await store.claim_route(route, START - 60) is None
    assert await store.claim_route(route, START) is None
    assert await store.claim_route(route, START + 60) is not None


@pytest.mark.asyncio
async def test_real_redis_commit_and_release_retries_are_idempotent(real_redis):
    store = ShadowStateStore(real_redis)
    route = _route()
    claim = await store.claim_route(route, START)

    assert await store.commit_result(claim, _result(route)) is True
    assert await store.commit_result(claim, _result(route)) is False
    assert await store.release_claim(claim) is False

    next_claim = await store.claim_route(route, START + 60)
    assert await store.release_claim(next_claim) is True
    assert await store.release_claim(next_claim) is False


@pytest.mark.asyncio
async def test_real_redis_expires_inactive_account_keys(real_redis):
    store = ShadowStateStore(real_redis, result_ttl_seconds=1, route_retention_seconds=1)
    route = _route()
    claim = await store.claim_route(route, START)
    assert await store.commit_result(claim, _result(route)) is True
    keys = (
        "zenith:market-stream:shadow:{account:10}:state",
        "zenith:market-stream:shadow:{account:10}:expiry",
    )
    assert await real_redis.exists(*keys) == 2

    await asyncio.sleep(1.1)

    assert await real_redis.exists(*keys) == 0


@pytest.mark.asyncio
async def test_real_redis_rejects_structurally_valid_malformed_state(real_redis):
    store = ShadowStateStore(real_redis)
    route = _route()
    state_key = "zenith:market-stream:shadow:{account:10}:state"
    expiry_key = "zenith:market-stream:shadow:{account:10}:expiry"
    await real_redis.hset(state_key, route.route_field, '{"watermark_start":"not-a-number"}')
    await real_redis.zadd(expiry_key, {route.route_field: 4_102_444_800_000})

    with pytest.raises(ValueError, match="malformed"):
        await store.claim_route(route, START)
