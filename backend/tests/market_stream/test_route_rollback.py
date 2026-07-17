import json

import pytest

from app.market_stream.route_ownership import (
    OwnershipEngine,
    OwnershipLeaseReleaseOutcome,
    OwnershipTransitionOutcome,
    RouteOwnershipScope,
    RouteOwnershipStore,
    StreamOwnershipLease,
)
from app.market_stream.route_rollback import load_stream_ownership_records, rollback_all_stream_routes


class _DuplicateScanRedis:
    def __init__(self, scope: RouteOwnershipScope):
        self.scope = scope
        self.raw = json.dumps({
            "account_id": scope.account_id,
            "bot_id": scope.bot_id,
            "category_user_id": scope.category_user_id,
            "product_id": scope.product_id,
            "timeframe": scope.timeframe,
            "phase": scope.phase,
            "engine": "rest",
            "target_engine": "rest",
            "epoch": 1,
            "subscription_fingerprint": "",
            "leader_generation": "",
            "transition_token": None,
            "updated_at_ms": 0,
        })

    async def scan_iter(self, *, match):
        assert match == "zenith:market-stream:ownership:*"
        yield self.scope.redis_key
        yield self.scope.redis_key

    async def get(self, key):
        assert key == self.scope.redis_key
        return self.raw

    async def eval(self, *args):
        raise AssertionError("REST-owned discovery must not mutate")

    async def exists(self, *keys):
        return 0


async def _activate_route(
    redis,
    scope: RouteOwnershipScope,
    *,
    token_suffix: str,
) -> tuple[RouteOwnershipStore, StreamOwnershipLease]:
    store = RouteOwnershipStore(redis)
    lease = StreamOwnershipLease(redis)
    await store.initialize_rest(scope)
    transition = await store.begin_stream_transition(
        scope,
        subscription_fingerprint="a" * 64,
        leader_generation=f"leader-{token_suffix}",
        transition_token=f"transition-{token_suffix}",
    )
    assert transition is OwnershipTransitionOutcome.STARTED
    record = await store.load(scope)
    assert record is not None
    await lease.activate_and_acquire(
        scope,
        epoch=record.epoch,
        subscription_fingerprint=record.subscription_fingerprint,
        leader_generation=record.leader_generation,
        transition_token=record.transition_token,
        lease_token=f"lease-{token_suffix}",
    )
    return store, lease


@pytest.mark.asyncio
async def test_ownership_discovery_deduplicates_redis_scan_results():
    scope = RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", "base_order")

    records = await load_stream_ownership_records(_DuplicateScanRedis(scope))

    assert tuple(record.scope for record in records) == (scope,)


@pytest.mark.asyncio
async def test_global_rollback_hands_back_every_exact_account_and_is_idempotent(real_market_stream_redis):
    scopes = (
        RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", "base_order"),
        RouteOwnershipScope(11, 42, 7, "ETH-USD", "FIVE_MINUTE", "base_order"),
        RouteOwnershipScope(12, 43, 8, "SOL-USD", "FIFTEEN_MINUTE", "base_order"),
    )
    await real_market_stream_redis.set("unrelated:account:10", "preserve-me")
    stores = []
    for index, scope in enumerate(scopes):
        store, lease = await _activate_route(real_market_stream_redis, scope, token_suffix=str(index))
        record = await store.load(scope)
        outcome = await lease.release(
            scope,
            epoch=record.epoch,
            subscription_fingerprint=record.subscription_fingerprint,
            leader_generation=record.leader_generation,
            transition_token=record.transition_token,
            lease_token=f"lease-{index}",
        )
        assert outcome is OwnershipLeaseReleaseOutcome.RELEASED
        stores.append(store)

    result = await rollback_all_stream_routes(real_market_stream_redis)

    assert result.scanned == 3
    assert result.stream_owned == 3
    assert result.handed_back == 3
    assert result.already_rest == 0
    assert [
        (await store.load(scope)).engine
        for store, scope in zip(stores, scopes, strict=True)
    ] == [OwnershipEngine.REST] * 3
    assert await real_market_stream_redis.get("unrelated:account:10") == "preserve-me"

    repeated = await rollback_all_stream_routes(real_market_stream_redis)

    assert repeated.scanned == 3
    assert repeated.stream_owned == 0
    assert repeated.handed_back == 0


@pytest.mark.asyncio
async def test_global_rollback_refuses_a_live_stream_lease(real_market_stream_redis):
    scope = RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", "base_order")
    store, _lease = await _activate_route(real_market_stream_redis, scope, token_suffix="live")

    with pytest.raises(RuntimeError, match="live lease or entry attempt"):
        await rollback_all_stream_routes(real_market_stream_redis)

    assert (await store.load(scope)).engine is OwnershipEngine.STREAM


@pytest.mark.asyncio
async def test_global_rollback_refuses_an_active_entry_attempt(real_market_stream_redis):
    scope = RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", "base_order")
    store, lease = await _activate_route(real_market_stream_redis, scope, token_suffix="attempt")
    record = await store.load(scope)
    await lease.release(
        scope,
        epoch=record.epoch,
        subscription_fingerprint=record.subscription_fingerprint,
        leader_generation=record.leader_generation,
        transition_token=record.transition_token,
        lease_token="lease-attempt",
    )
    await real_market_stream_redis.set(scope.entry_attempt_key, "occupied")

    with pytest.raises(RuntimeError, match="live lease or entry attempt"):
        await rollback_all_stream_routes(real_market_stream_redis)

    assert (await store.load(scope)).engine is OwnershipEngine.STREAM


@pytest.mark.asyncio
async def test_global_rollback_preflights_all_accounts_before_any_handback(real_market_stream_redis):
    scopes = (
        RouteOwnershipScope(10, 41, 7, "BTC-USD", "ONE_MINUTE", "base_order"),
        RouteOwnershipScope(11, 42, 7, "ETH-USD", "FIVE_MINUTE", "base_order"),
        RouteOwnershipScope(12, 43, 8, "SOL-USD", "FIFTEEN_MINUTE", "base_order"),
    )
    stores = []
    for index, scope in enumerate(scopes):
        store, lease = await _activate_route(
            real_market_stream_redis,
            scope,
            token_suffix=f"preflight-{index}",
        )
        record = await store.load(scope)
        await lease.release(
            scope,
            epoch=record.epoch,
            subscription_fingerprint=record.subscription_fingerprint,
            leader_generation=record.leader_generation,
            transition_token=record.transition_token,
            lease_token=f"lease-preflight-{index}",
        )
        stores.append(store)
    await real_market_stream_redis.set(scopes[1].entry_attempt_key, "occupied")

    with pytest.raises(RuntimeError, match="live lease or entry attempt"):
        await rollback_all_stream_routes(real_market_stream_redis)

    assert [
        (await store.load(scope)).engine
        for store, scope in zip(stores, scopes, strict=True)
    ] == [OwnershipEngine.STREAM] * 3


@pytest.mark.asyncio
async def test_global_rollback_fails_closed_on_malformed_ownership_state(real_market_stream_redis):
    key = (
        "zenith:market-stream:ownership:{account:10}:user:7:bot:41:"
        "product:BTC-USD:timeframe:ONE_MINUTE:phase:base_order"
    )
    await real_market_stream_redis.set(key, json.dumps({"engine": "stream"}))

    with pytest.raises(RuntimeError, match="malformed"):
        await rollback_all_stream_routes(real_market_stream_redis)
