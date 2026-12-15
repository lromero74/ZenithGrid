import asyncio
import json
import math
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis

from app.market_stream.shadow_state import (
    DEFAULT_MAX_ROUTES,
    MAX_INDICATOR_STATE_BYTES,
    ShadowClaim,
    ShadowEvaluationResult,
    ShadowRoute,
    ShadowStatePendingError,
    ShadowStateCapacityError,
    ShadowStateStore,
)
from app.utils.candle_utils import TIMEFRAME_MAP


START = 1_783_857_600
NOW = datetime(2026, 7, 13, 12, 1, tzinfo=timezone.utc)


def _route(
    *,
    account_id: int = 10,
    bot_id: int = 7,
    category_user_id: int = 100,
    product_id: str = "BTC-USD",
) -> ShadowRoute:
    return ShadowRoute(
        account_id=account_id,
        bot_id=bot_id,
        category_user_id=category_user_id,
        product_id=product_id,
        timeframe="ONE_MINUTE",
    )


def _result(
    route: ShadowRoute,
    *,
    candle_start: int = START,
    indicators: dict | None = None,
) -> ShadowEvaluationResult:
    return ShadowEvaluationResult(
        route=route,
        candle_start=candle_start,
        status="evaluated",
        action="hold",
        reason="conditions_not_met",
        evaluated_at=NOW,
        indicators=indicators,
    )


async def _wait_until_payload_expired(store, route, candle_start, *, timeout_seconds=5.0):
    """Poll until the committed result payload expires server-side.

    Shadow-state expiry is computed from the Redis server TIME inside Lua, so
    the ~1s minimum TTL cannot be shortened client-side; polling exits as soon
    as expiry is observed instead of sleeping a fixed overshoot.
    """
    deadline = time.monotonic() + timeout_seconds
    while await store.load_committed_result(route, candle_start) is not None:
        if time.monotonic() >= deadline:
            raise AssertionError("timed out waiting for result payload expiry")
        await asyncio.sleep(0.05)


async def _wait_until_keys_missing(redis, keys, *, timeout_seconds=5.0):
    """Poll until Redis keys expire; exits as soon as expiry is observed."""
    deadline = time.monotonic() + timeout_seconds
    while await redis.exists(*keys) != 0:
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {keys} to expire")
        await asyncio.sleep(0.05)


def test_result_accepts_only_complete_bounded_comparison_fingerprints():
    fingerprints = {
        "input": "a" * 64,
        "config": "b" * 64,
        "prior": "c" * 64,
        "position": "d" * 64,
        "decision": "e" * 64,
    }
    result = ShadowEvaluationResult(
        route=_route(),
        candle_start=START,
        status="evaluated",
        action="hold",
        reason="raw strategy signals: base_order",
        evaluated_at=NOW,
        comparison_fingerprints=fingerprints,
    )

    assert json.loads(result.payload())["comparison_fingerprints"] == fingerprints
    with pytest.raises(ValueError, match="comparison fingerprint"):
        ShadowEvaluationResult(
            route=_route(), candle_start=START, status="evaluated", action="hold",
            reason="invalid", evaluated_at=NOW, comparison_fingerprints={"input": "a" * 64},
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
        "category_user_id": 100,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "candle_start": START,
        "status": "evaluated",
        "action": "hold",
        "reason": "conditions_not_met",
        "evaluated_at": NOW.isoformat(),
    }


@pytest.mark.asyncio
async def test_previous_indicators_load_from_only_the_exact_account_route():
    redis = AsyncMock()
    stored = json.loads(_result(
        _route(account_id=10),
        indicators={"ONE_MINUTE_RSI": 29.5},
    ).payload())
    redis.hget.return_value = json.dumps({"indicator_payload": json.dumps({
        "account_id": 10,
        "bot_id": 7,
        "category_user_id": 100,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "indicators": stored["indicators"],
    })})
    store = ShadowStateStore(redis)

    indicators = await store.load_previous_indicators(_route(account_id=10))

    assert indicators == {"ONE_MINUTE_RSI": 29.5}
    assert redis.hget.await_args.args == (
        "zenith:market-stream:shadow:{account:10}:state",
        _route(account_id=10).route_field,
    )


@pytest.mark.asyncio
async def test_committed_result_load_rejects_wrong_close_and_reconstructs_exact_scope():
    route = _route(account_id=10)
    result = ShadowEvaluationResult(
        route=route,
        candle_start=START,
        status="evaluated",
        action="hold",
        reason="raw strategy signals: base_order",
        evaluated_at=NOW,
        strategy_signals=("base_order",),
        comparison_fingerprints={
            "input": "a" * 64, "config": "b" * 64, "prior": "c" * 64,
            "position": "d" * 64, "decision": "e" * 64,
        },
    )
    redis = AsyncMock()
    redis.eval.side_effect = [result.payload(), None]
    store = ShadowStateStore(redis)

    assert await store.load_committed_result(route, START) == result
    assert await store.load_committed_result(route, START - 60) is None


@pytest.mark.asyncio
async def test_previous_indicators_fail_closed_for_malformed_or_cross_scope_payload():
    redis = AsyncMock()
    store = ShadowStateStore(redis)
    redis.hget.side_effect = [
        "not-json",
        json.dumps({"indicator_payload": json.dumps({
            "account_id": 20,
            "bot_id": 7,
            "category_user_id": 100,
            "product_id": "BTC-USD",
            "timeframe": "ONE_MINUTE",
            "indicators": {"ONE_MINUTE_RSI": 20},
        })}),
    ]

    with pytest.raises(ValueError, match="malformed"):
        await store.load_previous_indicators(_route(account_id=10))
    with pytest.raises(ValueError, match="scope"):
        await store.load_previous_indicators(_route(account_id=10))


@pytest.mark.asyncio
async def test_category_user_change_uses_a_distinct_prior_indicator_route():
    redis = AsyncMock()
    redis.hget.return_value = None
    store = ShadowStateStore(redis)

    assert await store.load_previous_indicators(_route(category_user_id=200)) is None
    assert redis.hget.await_args.args[1] != _route(category_user_id=100).route_field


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
        {"category_user_id": False},
        {"category_user_id": 100.0},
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


@pytest.mark.parametrize(
    "indicators,match",
    [
        ({"RSI": math.nan}, "finite JSON"),
        ({"": 20}, "string-keyed"),
        ({"RSI": "x" * 40_000}, "memory bound"),
    ],
)
def test_result_rejects_invalid_or_unbounded_indicator_state(indicators, match):
    with pytest.raises(ValueError, match=match):
        _result(_route(), indicators=indicators)


def test_result_defensively_snapshots_indicator_state_after_validation():
    indicators = {"ONE_MINUTE_RSI": 20, "metadata": {"synthetic": False}}
    result = _result(_route(), indicators=indicators)

    indicators["ONE_MINUTE_RSI"] = math.nan
    indicators["metadata"]["synthetic"] = True

    assert result.indicators == {"ONE_MINUTE_RSI": 20, "metadata": {"synthetic": False}}


def test_global_route_capacity_reserves_twelve_mib_beyond_indicator_payloads():
    indicator_budget = DEFAULT_MAX_ROUTES * MAX_INDICATOR_STATE_BYTES

    assert indicator_budget <= 20 * 1024 * 1024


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
        if process.stdout is not None:
            process.stdout.close()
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
async def test_real_redis_bulk_expiry_cleanup_is_bounded_and_account_scoped(real_redis):
    state_key = "zenith:market-stream:shadow:{account:10}:state"
    expiry_key = "zenith:market-stream:shadow:{account:10}:expiry"
    other_state_key = "zenith:market-stream:shadow:{account:20}:state"
    other_expiry_key = "zenith:market-stream:shadow:{account:20}:expiry"
    different_user_state_key = "zenith:market-stream:shadow:{account:30}:state"
    different_user_expiry_key = "zenith:market-stream:shadow:{account:30}:expiry"
    expired = {f"expired:{index}": "{}" for index in range(1_001)}
    same_account_live_route = _route(account_id=10, bot_id=8)
    same_user_other_account_route = _route(account_id=20)
    await real_redis.hset(state_key, mapping=expired)
    await real_redis.zadd(expiry_key, {field: 1 for field in expired})
    await real_redis.hset(state_key, same_account_live_route.route_field, "{}")
    await real_redis.zadd(expiry_key, {same_account_live_route.route_field: 4_102_444_800_000})
    await real_redis.hset(other_state_key, same_user_other_account_route.route_field, "{}")
    await real_redis.zadd(
        other_expiry_key,
        {same_user_other_account_route.route_field: 4_102_444_800_000},
    )
    different_user_route = _route(account_id=30, category_user_id=200)
    await real_redis.hset(different_user_state_key, different_user_route.route_field, "{}")
    await real_redis.zadd(
        different_user_expiry_key,
        {different_user_route.route_field: 4_102_444_800_000},
    )
    await real_redis.config_resetstat()

    claimed_route = _route(account_id=10)
    claim = await ShadowStateStore(real_redis, max_routes=3).claim_route(claimed_route, START)

    assert claim is not None
    remaining_fields = set(await real_redis.hkeys(state_key))
    assert claimed_route.route_field in remaining_fields
    assert same_account_live_route.route_field in remaining_fields
    assert len(remaining_fields & set(expired)) == 1
    assert await real_redis.hlen(state_key) == 3
    assert await real_redis.zcard(expiry_key) == 3
    assert await real_redis.zscore(
        expiry_key,
        same_account_live_route.route_field,
    ) == 4_102_444_800_000
    assert await real_redis.hlen(other_state_key) == 1
    assert await real_redis.zcard(other_expiry_key) == 1
    assert await real_redis.hget(
        other_state_key,
        same_user_other_account_route.route_field,
    ) == "{}"
    assert await real_redis.zscore(
        other_expiry_key,
        same_user_other_account_route.route_field,
    ) == 4_102_444_800_000
    assert await real_redis.hget(different_user_state_key, different_user_route.route_field) == "{}"
    assert await real_redis.zscore(
        different_user_expiry_key,
        different_user_route.route_field,
    ) == 4_102_444_800_000
    command_stats = await real_redis.info("commandstats")
    assert command_stats["cmdstat_hdel"]["calls"] == 1
    assert command_stats["cmdstat_zrem"]["calls"] == 1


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

    await _wait_until_payload_expired(store, route, START)

    assert await store.claim_route(route, START - 60) is None
    assert await store.claim_route(route, START) is None
    assert await store.claim_route(route, START + 60) is not None


@pytest.mark.asyncio
async def test_real_redis_replays_committed_comparison_result_after_store_restart(real_redis):
    route = _route()
    fingerprints = {
        "input": "a" * 64, "config": "b" * 64, "prior": "c" * 64,
        "position": "d" * 64, "decision": "e" * 64,
    }
    result = ShadowEvaluationResult(
        route=route, candle_start=START, status="evaluated", action="hold",
        reason="no raw strategy signals", evaluated_at=NOW,
        comparison_fingerprints=fingerprints,
    )
    first = ShadowStateStore(real_redis)
    claim = await first.claim_route(route, START)
    assert await first.commit_result(claim, result) is True

    replayed = await ShadowStateStore(real_redis).load_committed_result(route, START)

    assert replayed == result


@pytest.mark.asyncio
async def test_real_redis_restores_prior_indicators_across_store_restart(real_redis):
    route = _route()
    first_store = ShadowStateStore(real_redis)
    claim = await first_store.claim_route(route, START)
    assert await first_store.commit_result(
        claim,
        _result(route, indicators={"ONE_MINUTE_RSI": 29.5, "ONE_HOUR_MACD": None}),
    ) is True

    restarted_store = ShadowStateStore(real_redis)

    assert await restarted_store.load_previous_indicators(route) == {
        "ONE_MINUTE_RSI": 29.5,
        "ONE_HOUR_MACD": None,
    }


@pytest.mark.asyncio
async def test_real_redis_suppression_does_not_erase_prior_indicators(real_redis):
    route = _route()
    store = ShadowStateStore(real_redis)
    first_claim = await store.claim_route(route, START)
    assert await store.commit_result(
        first_claim,
        _result(route, indicators={"ONE_MINUTE_RSI": 29.5}),
    ) is True
    suppressed_claim = await store.claim_route(route, START + 60)
    suppressed = ShadowEvaluationResult(
        route=route,
        candle_start=START + 60,
        status="suppressed",
        action="skip",
        reason="temporary stream gap",
        evaluated_at=NOW,
    )
    assert await store.commit_result(suppressed_claim, suppressed) is True

    assert await ShadowStateStore(real_redis).load_previous_indicators(route) == {
        "ONE_MINUTE_RSI": 29.5,
    }


@pytest.mark.asyncio
async def test_real_redis_monthly_prior_outlives_short_result_payload_ttl(real_redis):
    interval = TIMEFRAME_MAP["ONE_MONTH"]
    start = (START // interval) * interval
    route = ShadowRoute(
        account_id=10,
        bot_id=7,
        category_user_id=100,
        product_id="BTC-USD",
        timeframe="ONE_MONTH",
    )
    store = ShadowStateStore(real_redis, result_ttl_seconds=1)
    claim = await store.claim_route(route, start)
    assert await store.commit_result(
        claim,
        _result(route, candle_start=start, indicators={"ONE_MONTH_RSI": 29.5}),
    ) is True
    await _wait_until_payload_expired(store, route, start)
    assert await store.claim_route(route, start + interval) is not None

    assert await store.load_previous_indicators(route) == {"ONE_MONTH_RSI": 29.5}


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

    await _wait_until_keys_missing(real_redis, keys)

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
