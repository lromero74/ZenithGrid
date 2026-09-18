import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.market_stream.route_ownership import (
    OwnershipActivationOutcome,
    OwnershipEngine,
    OwnershipInitializeOutcome,
    OwnershipHandbackOutcome,
    OwnershipTransitionOutcome,
    RouteOwnershipScope,
    RouteOwnershipStore,
    StreamOwnershipLease,
)


def _scope(**overrides):
    values = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
    }
    values.update(overrides)
    return RouteOwnershipScope(**values)


def test_route_ownership_scope_uses_exact_account_cluster_key():
    scope = _scope()

    assert scope.redis_key == (
        "zenith:market-stream:ownership:{account:10}:user:7:bot:41:"
        "product:BTC-USD:timeframe:ONE_MINUTE:phase:base_order"
    )


@pytest.mark.parametrize(
    "phase",
    [
        "base_order",
        "safety_order",
        "take_profit",
    ],
)
def test_route_ownership_scope_accepts_valid_phases(phase):
    scope = RouteOwnershipScope(
        account_id=10,
        bot_id=41,
        category_user_id=7,
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        phase=phase,
    )
    assert scope.phase == phase


@pytest.mark.parametrize(
    "overrides",
    [
        {"account_id": 0},
        {"account_id": 2_147_483_648},
        {"bot_id": True},
        {"category_user_id": "7"},
        {"product_id": "bad product"},
        {"timeframe": "BAD"},
        {"phase": "hold"},
    ],
)
def test_route_ownership_scope_rejects_invalid_identity(overrides):
    with pytest.raises(ValueError):
        _scope(**overrides)


@pytest.mark.asyncio
async def test_initialize_rest_maps_created_and_existing_without_overwrite():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 0]
    store = RouteOwnershipStore(redis)
    scope = _scope()

    assert await store.initialize_rest(scope) is OwnershipInitializeOutcome.CREATED
    assert await store.initialize_rest(scope) is OwnershipInitializeOutcome.EXISTS
    assert redis.eval.await_args_list[0].args[1:3] == (1, scope.redis_key)


@pytest.mark.asyncio
async def test_begin_stream_transition_maps_retry_contention_and_terminal_state():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 0, 3, -4]
    store = RouteOwnershipStore(redis)
    scope = _scope()

    kwargs = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }
    assert await store.begin_stream_transition(scope, **kwargs) is OwnershipTransitionOutcome.STARTED
    assert await store.begin_stream_transition(scope, **kwargs) is OwnershipTransitionOutcome.RESUMED
    assert await store.begin_stream_transition(scope, **kwargs) is OwnershipTransitionOutcome.BUSY
    assert await store.begin_stream_transition(scope, **kwargs) is OwnershipTransitionOutcome.ALREADY_STREAM
    assert await store.begin_stream_transition(scope, **kwargs) is OwnershipTransitionOutcome.IN_FLIGHT


@pytest.mark.asyncio
async def test_activate_stream_requires_exact_epoch_and_transition_identity():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 0]
    store = RouteOwnershipStore(redis)
    scope = _scope()

    kwargs = {
        "epoch": 2,
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }
    assert await store.activate_stream(scope, **kwargs) is OwnershipActivationOutcome.ACTIVATED
    assert await store.activate_stream(scope, **kwargs) is OwnershipActivationOutcome.ALREADY_ACTIVE
    assert await store.activate_stream(scope, **kwargs) is OwnershipActivationOutcome.STALE


@pytest.mark.asyncio
async def test_handback_maps_explicit_reconciliation_outcomes():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 0, -2, -4]
    store = RouteOwnershipStore(redis)
    kwargs = {
        "epoch": 2,
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
        "lease_token": "lease-1",
    }

    assert await store.hand_back_to_rest(_scope(), **kwargs) is OwnershipHandbackOutcome.HANDED_BACK
    assert await store.hand_back_to_rest(_scope(), **kwargs) is OwnershipHandbackOutcome.ALREADY_REST
    assert await store.hand_back_to_rest(_scope(), **kwargs) is OwnershipHandbackOutcome.BUSY
    assert await store.hand_back_to_rest(_scope(), **kwargs) is OwnershipHandbackOutcome.STALE
    assert await store.hand_back_to_rest(_scope(), **kwargs) is OwnershipHandbackOutcome.IN_FLIGHT


@pytest.mark.asyncio
async def test_load_returns_exact_durable_record_and_rejects_malformed_state():
    redis = AsyncMock()
    scope = _scope()
    payload = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "engine": "draining",
        "target_engine": "stream",
        "epoch": 2,
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
        "updated_at_ms": 1_784_067_001_000,
    }
    redis.get.side_effect = [json.dumps(payload), "{}", None]
    store = RouteOwnershipStore(redis)

    record = await store.load(scope)
    assert record.scope == scope
    assert record.engine is OwnershipEngine.DRAINING
    assert record.target_engine is OwnershipEngine.STREAM
    assert record.epoch == 2

    with pytest.raises(RuntimeError, match="malformed"):
        await store.load(scope)
    assert await store.load(scope) is None


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        (
            "begin_stream_transition",
            {"subscription_fingerprint": "bad", "leader_generation": "x", "transition_token": "x"},
        ),
        (
            "begin_stream_transition",
            {"subscription_fingerprint": "a" * 64, "leader_generation": "", "transition_token": "x"},
        ),
        (
            "begin_stream_transition",
            {"subscription_fingerprint": "a" * 64, "leader_generation": "x", "transition_token": ""},
        ),
        (
            "activate_stream",
            {
                "epoch": 0,
                "subscription_fingerprint": "a" * 64,
                "leader_generation": "x",
                "transition_token": "x",
            },
        ),
    ],
)
@pytest.mark.asyncio
async def test_route_ownership_transitions_reject_invalid_fencing_inputs(method, kwargs):
    store = RouteOwnershipStore(AsyncMock())

    with pytest.raises(ValueError):
        await getattr(store, method)(_scope(), **kwargs)


@pytest.mark.asyncio
async def test_real_redis_persists_forward_transition_and_fences_activation(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }

    assert await store.initialize_rest(scope) is OwnershipInitializeOutcome.CREATED
    initial = await store.load(scope)
    assert initial.engine is OwnershipEngine.REST
    assert initial.epoch == 1
    assert await real_market_stream_redis.ttl(scope.redis_key) == -1

    assert await store.begin_stream_transition(scope, **transition) is OwnershipTransitionOutcome.STARTED
    draining = await store.load(scope)
    assert draining.engine is OwnershipEngine.DRAINING
    assert draining.epoch == 2
    assert await store.begin_stream_transition(scope, **transition) is OwnershipTransitionOutcome.RESUMED
    assert await store.begin_stream_transition(
        scope, **{**transition, "subscription_fingerprint": "b" * 64},
    ) is OwnershipTransitionOutcome.BUSY
    assert await store.begin_stream_transition(
        scope, **{**transition, "transition_token": "foreign-token"},
    ) is OwnershipTransitionOutcome.BUSY
    assert await store.activate_stream(scope, epoch=1, **transition) is OwnershipActivationOutcome.STALE
    assert await store.activate_stream(
        scope, epoch=2, **{**transition, "leader_generation": "leader-2"},
    ) is OwnershipActivationOutcome.STALE
    assert await store.activate_stream(scope, epoch=2, **transition) is OwnershipActivationOutcome.ACTIVATED
    assert await store.activate_stream(scope, epoch=2, **transition) is OwnershipActivationOutcome.ALREADY_ACTIVE
    assert await store.begin_stream_transition(scope, **transition) is OwnershipTransitionOutcome.ALREADY_STREAM
    assert await store.begin_stream_transition(
        scope, **{**transition, "subscription_fingerprint": "b" * 64},
    ) is OwnershipTransitionOutcome.BUSY
    assert await store.begin_stream_transition(
        scope, **{**transition, "leader_generation": "leader-2"},
    ) is OwnershipTransitionOutcome.BUSY
    assert await store.begin_stream_transition(
        scope, **{**transition, "transition_token": "transition-2"},
    ) is OwnershipTransitionOutcome.BUSY

    active = await store.load(scope)
    assert active.engine is OwnershipEngine.STREAM
    assert active.epoch == 2


@pytest.mark.asyncio
async def test_real_redis_explicit_handback_removes_exact_lease_and_increments_epoch(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis)
    scope = _scope()
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }
    fences = {"epoch": 2, **transition, "lease_token": "lease-1"}
    await store.initialize_rest(scope)
    await store.begin_stream_transition(scope, **transition)
    await lease.activate_and_acquire(scope, **fences)

    assert await store.hand_back_to_rest(scope, **fences) is OwnershipHandbackOutcome.HANDED_BACK
    record = await store.load(scope)
    assert record.engine is OwnershipEngine.REST
    assert record.epoch == 3
    assert await real_market_stream_redis.exists(lease.lease_key(scope)) == 0


@pytest.mark.asyncio
async def test_real_redis_handback_blocks_active_attempt_and_foreign_lease(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis)
    scope = _scope()
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }
    fences = {"epoch": 2, **transition, "lease_token": "lease-1"}
    await store.initialize_rest(scope)
    await store.begin_stream_transition(scope, **transition)
    await lease.activate_and_acquire(scope, **fences)
    await real_market_stream_redis.set(scope.entry_attempt_key, "occupied")

    assert await store.hand_back_to_rest(scope, **fences) is OwnershipHandbackOutcome.IN_FLIGHT
    await real_market_stream_redis.delete(scope.entry_attempt_key)
    assert await store.hand_back_to_rest(
        scope, **{**fences, "lease_token": "foreign"},
    ) is OwnershipHandbackOutcome.BUSY
    assert (await store.load(scope)).engine is OwnershipEngine.STREAM


@pytest.mark.asyncio
async def test_real_redis_refuses_to_increment_exhausted_epoch(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    payload = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "engine": "rest",
        "target_engine": "rest",
        "epoch": 2_147_483_647,
        "subscription_fingerprint": "",
        "leader_generation": "",
        "transition_token": None,
        "updated_at_ms": 1_784_067_001_000,
    }
    await real_market_stream_redis.set(scope.redis_key, json.dumps(payload))

    with pytest.raises(RuntimeError, match="exhausted"):
        await store.begin_stream_transition(
            scope,
            subscription_fingerprint="a" * 64,
            leader_generation="leader-1",
            transition_token="transition-1",
        )
    assert (await store.load(scope)).epoch == 2_147_483_647


@pytest.mark.asyncio
async def test_real_redis_maximum_scope_ids_round_trip_exactly(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope(
        account_id=2_147_483_647,
        bot_id=2_147_483_647,
        category_user_id=2_147_483_647,
    )

    assert await store.initialize_rest(scope) is OwnershipInitializeOutcome.CREATED
    assert (await store.load(scope)).scope == scope
    assert await store.initialize_rest(scope) is OwnershipInitializeOutcome.EXISTS


@pytest.mark.asyncio
async def test_real_redis_missing_state_never_implies_rest_ownership(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }

    assert await store.load(_scope()) is None
    with pytest.raises(RuntimeError, match="missing"):
        await store.begin_stream_transition(_scope(), **transition)
    with pytest.raises(RuntimeError, match="missing"):
        await store.activate_stream(_scope(), epoch=2, **transition)


@pytest.mark.asyncio
async def test_real_redis_concurrent_transition_has_one_winner(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    await store.initialize_rest(scope)

    first, second = await asyncio.gather(
        store.begin_stream_transition(
            scope,
            subscription_fingerprint="a" * 64,
            leader_generation="leader-1",
            transition_token="transition-1",
        ),
        store.begin_stream_transition(
            scope,
            subscription_fingerprint="a" * 64,
            leader_generation="leader-1",
            transition_token="transition-2",
        ),
    )

    assert {first, second} == {OwnershipTransitionOutcome.STARTED, OwnershipTransitionOutcome.BUSY}
    assert (await store.load(scope)).epoch == 2


@pytest.mark.asyncio
async def test_real_redis_same_user_and_different_user_accounts_keep_ownership_independent(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    first = _scope(account_id=10)
    second = _scope(account_id=11)
    third = _scope(account_id=12, category_user_id=8)
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }

    await store.initialize_rest(first)
    await store.initialize_rest(second)
    await store.initialize_rest(third)
    await store.begin_stream_transition(first, **transition)

    assert (await store.load(first)).engine is OwnershipEngine.DRAINING
    assert (await store.load(second)).engine is OwnershipEngine.REST
    assert (await store.load(third)).engine is OwnershipEngine.REST


@pytest.mark.asyncio
async def test_real_redis_handback_isolates_same_user_and_different_user_accounts(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis)
    scopes = (
        _scope(account_id=10),
        _scope(account_id=11),
        _scope(account_id=12, category_user_id=8),
    )
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }
    fences = {"epoch": 2, **transition, "lease_token": "lease-1"}
    for scope in scopes:
        await store.initialize_rest(scope)
        await store.begin_stream_transition(scope, **transition)
        await lease.activate_and_acquire(scope, **fences)

    assert await store.hand_back_to_rest(scopes[0], **fences) is OwnershipHandbackOutcome.HANDED_BACK

    assert (await store.load(scopes[0])).engine is OwnershipEngine.REST
    assert (await store.load(scopes[1])).engine is OwnershipEngine.STREAM
    assert (await store.load(scopes[2])).engine is OwnershipEngine.STREAM
    assert await real_market_stream_redis.exists(lease.lease_key(scopes[1])) == 1
    assert await real_market_stream_redis.exists(lease.lease_key(scopes[2])) == 1


@pytest.mark.asyncio
async def test_real_redis_integral_numeric_state_has_lua_python_parity(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    payload = {
        "account_id": 10.0,
        "bot_id": 41.0,
        "category_user_id": 7.0,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "engine": "rest",
        "target_engine": "rest",
        "epoch": 1.0,
        "subscription_fingerprint": "",
        "leader_generation": "",
        "transition_token": None,
        "updated_at_ms": 1_784_067_001_000.0,
    }
    await real_market_stream_redis.set(scope.redis_key, json.dumps(payload))

    assert await store.initialize_rest(scope) is OwnershipInitializeOutcome.EXISTS
    initial = await store.load(scope)
    assert initial.epoch == 1
    assert isinstance(initial.updated_at_ms, int)
    assert await store.begin_stream_transition(
        scope,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
    ) is OwnershipTransitionOutcome.STARTED
    record = await store.load(scope)
    assert record.engine is OwnershipEngine.DRAINING
    assert record.epoch == 2
    assert isinstance(record.epoch, int)
    assert isinstance(record.updated_at_ms, int)


@pytest.mark.asyncio
async def test_real_redis_oversized_timestamp_fails_lua_and_python_closed(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    payload = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "engine": "rest",
        "target_engine": "rest",
        "epoch": 1,
        "subscription_fingerprint": "",
        "leader_generation": "",
        "transition_token": None,
        "updated_at_ms": 9_007_199_254_740_992,
    }
    raw = json.dumps(payload)
    await real_market_stream_redis.set(scope.redis_key, raw)

    with pytest.raises(RuntimeError, match="malformed"):
        await store.initialize_rest(scope)
    with pytest.raises(RuntimeError, match="malformed"):
        await store.load(scope)
    assert await real_market_stream_redis.get(scope.redis_key) == raw


@pytest.mark.asyncio
async def test_load_huge_json_integer_reports_malformed_instead_of_overflow():
    redis = AsyncMock()
    redis.get.return_value = json.dumps({
        "account_id": 10 ** 1_000,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "engine": "rest",
        "target_engine": "rest",
        "epoch": 1,
        "subscription_fingerprint": "",
        "leader_generation": "",
        "transition_token": None,
        "updated_at_ms": 1,
    })

    with pytest.raises(RuntimeError, match="malformed"):
        await RouteOwnershipStore(redis).load(_scope())


@pytest.mark.asyncio
async def test_real_redis_rejects_non_ascii_fencing_identity_before_mutation(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    await store.initialize_rest(scope)

    with pytest.raises(ValueError, match="transition token"):
        await store.begin_stream_transition(
            scope,
            subscription_fingerprint="a" * 64,
            leader_generation="leader-1",
            transition_token="🙂" * 128,
        )
    with pytest.raises(ValueError, match="leader generation"):
        await store.begin_stream_transition(
            scope,
            subscription_fingerprint="a" * 64,
            leader_generation="🙂",
            transition_token="transition-1",
        )
    assert (await store.load(scope)).engine is OwnershipEngine.REST


@pytest.mark.parametrize(
    ("field", "cross_scope_value"),
    [
        ("account_id", 11),
        ("bot_id", 42),
        ("category_user_id", 8),
        ("product_id", "ETH-USD"),
        ("timeframe", "ONE_HOUR"),
    ],
)
@pytest.mark.asyncio
async def test_real_redis_cross_scope_state_fails_every_mutation_closed(
    real_market_stream_redis,
    field,
    cross_scope_value,
):
    store = RouteOwnershipStore(real_market_stream_redis)
    scope = _scope()
    payload = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "engine": "rest",
        "target_engine": "rest",
        "epoch": 1,
        "subscription_fingerprint": "",
        "leader_generation": "",
        "transition_token": None,
        "updated_at_ms": 1_784_067_001_000,
    }
    payload[field] = cross_scope_value
    raw = json.dumps(payload, separators=(",", ":"))
    await real_market_stream_redis.set(scope.redis_key, raw)
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }

    with pytest.raises(RuntimeError, match="malformed"):
        await store.initialize_rest(scope)
    with pytest.raises(RuntimeError, match="malformed"):
        await store.begin_stream_transition(scope, **transition)
    with pytest.raises(RuntimeError, match="malformed"):
        await store.activate_stream(scope, epoch=2, **transition)
    assert await real_market_stream_redis.get(scope.redis_key) == raw
