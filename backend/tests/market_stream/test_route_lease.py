import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

from app.market_stream.route_ownership import (
    OwnershipEngine,
    OwnershipLeaseAcquireOutcome,
    OwnershipLeaseReleaseOutcome,
    OwnershipLeaseRenewOutcome,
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


def _fences(**overrides):
    values = {
        "epoch": 2,
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
        "lease_token": "lease-1",
    }
    values.update(overrides)
    return values


async def _activate_route(redis, scope):
    store = RouteOwnershipStore(redis)
    transition = {
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
    }
    await store.initialize_rest(scope)
    await store.begin_stream_transition(scope, **transition)
    await store.activate_stream(scope, epoch=2, **transition)
    return store


async def _wait_until_missing(redis, key, *, timeout_seconds=3.0):
    """Poll until a Redis key expires; exits as soon as expiry is observed."""
    deadline = time.monotonic() + timeout_seconds
    while await redis.exists(key) != 0:
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {key} to expire")
        await asyncio.sleep(0.05)


def test_stream_ownership_lease_uses_same_account_cluster_slot():
    lease = StreamOwnershipLease(AsyncMock())
    scope = _scope()

    assert lease.lease_key(scope) == f"{scope.redis_key}:lease"
    assert "{account:10}" in lease.lease_key(scope)


@pytest.mark.parametrize("ttl", [0, -1, True, 1.5, 301, 10 ** 1_000])
def test_stream_ownership_lease_rejects_invalid_ttl(ttl):
    with pytest.raises(ValueError, match="TTL"):
        StreamOwnershipLease(AsyncMock(), ttl_seconds=ttl)


def test_stream_ownership_lease_accepts_maximum_ttl():
    assert StreamOwnershipLease(AsyncMock(), ttl_seconds=300).ttl_seconds == 300


@pytest.mark.parametrize(
    "overrides",
    [
        {"epoch": 0},
        {"epoch": True},
        {"subscription_fingerprint": "bad"},
        {"leader_generation": ""},
        {"transition_token": "🙂"},
        {"lease_token": ""},
        {"lease_token": "🙂"},
    ],
)
@pytest.mark.asyncio
async def test_stream_ownership_lease_rejects_invalid_fences(overrides):
    lease = StreamOwnershipLease(AsyncMock())

    with pytest.raises(ValueError):
        await lease.acquire(_scope(), **_fences(**overrides))


@pytest.mark.asyncio
async def test_stream_ownership_lease_maps_explicit_script_outcomes():
    redis = AsyncMock()
    redis.eval.side_effect = [1, 2, 0, -2, 1, 2, 0, -2, 1, 0, -2, -3, 1, 0, -3]
    lease = StreamOwnershipLease(redis)
    scope = _scope()

    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.ACQUIRED
    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.RESUMED
    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.BUSY
    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.ACQUIRED
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.RESUMED
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.BUSY
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.RENEWED
    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.BUSY
    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.NOT_OWNER
    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.MISSING
    assert await lease.release(scope, **_fences()) is OwnershipLeaseReleaseOutcome.RELEASED
    assert await lease.release(scope, **_fences()) is OwnershipLeaseReleaseOutcome.BUSY
    assert await lease.release(scope, **_fences()) is OwnershipLeaseReleaseOutcome.MISSING


@pytest.mark.asyncio
async def test_stream_ownership_lease_batch_maps_partial_command_error_independently():
    class Pipeline:
        def __init__(self):
            self.commands = []
            self.transaction = None
            self.execute_count = 0

        def eval(self, *args):
            self.commands.append(args)

        async def execute(self, *, raise_on_error):
            self.execute_count += 1
            assert raise_on_error is False
            return [1, RuntimeError("one Redis EVAL failed"), -3]

    class Redis:
        def __init__(self):
            self.pipe = Pipeline()

        def eval(self, *_args):
            raise AssertionError("batch renew must use one pipeline")

        def pipeline(self, *, transaction):
            self.pipe.transaction = transaction
            return self.pipe

    redis = Redis()
    lease = StreamOwnershipLease(redis)
    results = await lease.renew_batch(tuple(
        (_scope(bot_id=41 + index), _fences(lease_token=f"lease-{index}"))
        for index in range(3)
    ))

    assert redis.pipe.transaction is False
    assert len(redis.pipe.commands) == 3
    assert redis.pipe.execute_count == 1
    assert results[0] is OwnershipLeaseRenewOutcome.RENEWED
    assert isinstance(results[1], RuntimeError)
    assert results[2] is OwnershipLeaseRenewOutcome.MISSING


@pytest.mark.asyncio
async def test_real_redis_activation_and_lease_acquisition_are_atomic(real_market_stream_redis):
    scope = _scope()
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis)
    await store.initialize_rest(scope)
    await store.begin_stream_transition(
        scope,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
    )

    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.ACQUIRED
    assert (await store.load(scope)).engine is OwnershipEngine.STREAM
    assert await real_market_stream_redis.exists(lease.lease_key(scope)) == 1
    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.RESUMED


@pytest.mark.asyncio
async def test_real_redis_atomic_activation_refuses_in_flight_entry(real_market_stream_redis):
    scope = _scope()
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis)
    await store.initialize_rest(scope)
    await store.begin_stream_transition(
        scope,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
    )
    await real_market_stream_redis.set(scope.entry_attempt_key, "occupied")

    assert await lease.activate_and_acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.BUSY
    assert (await store.load(scope)).engine is OwnershipEngine.DRAINING
    assert await real_market_stream_redis.exists(lease.lease_key(scope)) == 0


@pytest.mark.asyncio
async def test_real_redis_lease_requires_exact_active_ownership(real_market_stream_redis):
    scope = _scope()
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=2)
    await store.initialize_rest(scope)

    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    await store.begin_stream_transition(
        scope,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
    )
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    await store.activate_stream(
        scope,
        epoch=2,
        subscription_fingerprint="a" * 64,
        leader_generation="leader-1",
        transition_token="transition-1",
    )

    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.ACQUIRED
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.RESUMED
    assert await lease.acquire(
        scope, **_fences(lease_token="lease-2"),
    ) is OwnershipLeaseAcquireOutcome.BUSY
    assert await lease.acquire(
        scope, **_fences(subscription_fingerprint="b" * 64),
    ) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    assert await lease.acquire(
        scope, **_fences(leader_generation="leader-2"),
    ) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    assert await lease.acquire(scope, **_fences(epoch=3)) is OwnershipLeaseAcquireOutcome.NOT_OWNER


@pytest.mark.asyncio
async def test_real_redis_lease_renew_and_release_are_token_checked(real_market_stream_redis):
    scope = _scope()
    await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=2)
    await lease.acquire(scope, **_fences())

    assert await lease.renew(
        scope, **_fences(lease_token="lease-2"),
    ) is OwnershipLeaseRenewOutcome.BUSY
    assert await lease.renew(
        scope, **_fences(leader_generation="leader-2"),
    ) is OwnershipLeaseRenewOutcome.NOT_OWNER
    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.RENEWED
    assert await lease.release(
        scope, **_fences(lease_token="lease-2"),
    ) is OwnershipLeaseReleaseOutcome.BUSY
    assert await lease.release(scope, **_fences()) is OwnershipLeaseReleaseOutcome.RELEASED
    assert await lease.release(scope, **_fences()) is OwnershipLeaseReleaseOutcome.MISSING


@pytest.mark.asyncio
async def test_real_redis_renew_extends_lease_beyond_original_deadline(real_market_stream_redis):
    scope = _scope()
    await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=2)
    await lease.acquire(scope, **_fences())
    lease_key = lease.lease_key(scope)

    initial_ttl = await real_market_stream_redis.pttl(lease_key)
    assert 0 < initial_ttl <= 2000  # acquire arms the real server-side TTL

    # Shorten the server-side deadline instead of waiting out the full TTL;
    # expiry itself is still real (the key must actually expire to prove this).
    assert await real_market_stream_redis.pexpire(lease_key, 500) == 1
    await asyncio.sleep(0.2)
    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.RENEWED
    assert await real_market_stream_redis.pttl(lease_key) > 1000
    await asyncio.sleep(0.4)  # past the shortened 500ms original deadline

    assert await real_market_stream_redis.exists(lease_key) == 1


@pytest.mark.asyncio
async def test_real_redis_contenders_do_not_extend_lease_ttl(real_market_stream_redis):
    scope = _scope()
    await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=3)
    await lease.acquire(scope, **_fences())
    lease_key = lease.lease_key(scope)
    initial_ttl = await real_market_stream_redis.pttl(lease_key)

    assert await lease.acquire(
        scope, **_fences(lease_token="lease-2"),
    ) is OwnershipLeaseAcquireOutcome.BUSY
    after_busy_ttl = await real_market_stream_redis.pttl(lease_key)
    assert after_busy_ttl <= initial_ttl
    assert await lease.acquire(
        scope, **_fences(leader_generation="leader-2"),
    ) is OwnershipLeaseAcquireOutcome.NOT_OWNER
    assert await real_market_stream_redis.pttl(lease_key) <= after_busy_ttl


@pytest.mark.asyncio
async def test_real_redis_lease_expiry_never_changes_durable_owner(real_market_stream_redis):
    scope = _scope()
    store = await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=1)
    await lease.acquire(scope, **_fences())

    lease_key = lease.lease_key(scope)
    initial_ttl = await real_market_stream_redis.pttl(lease_key)
    assert 0 < initial_ttl <= 1000  # acquire arms the real server-side TTL
    assert await real_market_stream_redis.pexpire(lease_key, 200) == 1
    await _wait_until_missing(real_market_stream_redis, lease_key)

    assert await lease.renew(scope, **_fences()) is OwnershipLeaseRenewOutcome.MISSING
    assert (await store.load(scope)).engine is OwnershipEngine.STREAM
    assert await lease.acquire(scope, **_fences()) is OwnershipLeaseAcquireOutcome.ACQUIRED


@pytest.mark.asyncio
async def test_real_redis_lease_keys_isolate_same_user_and_different_user_accounts(real_market_stream_redis):
    lease = StreamOwnershipLease(real_market_stream_redis)
    scopes = (
        _scope(account_id=10),
        _scope(account_id=11),
        _scope(account_id=12, category_user_id=8),
    )
    for scope in scopes:
        await _activate_route(real_market_stream_redis, scope)

    outcomes = [await lease.acquire(scope, **_fences()) for scope in scopes]

    assert outcomes == [OwnershipLeaseAcquireOutcome.ACQUIRED] * len(scopes)
    assert len({lease.lease_key(scope) for scope in scopes}) == len(scopes)


@pytest.mark.asyncio
async def test_real_redis_concurrent_lease_acquisition_has_one_winner(real_market_stream_redis):
    scope = _scope()
    await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis)

    first, second = await asyncio.gather(
        lease.acquire(scope, **_fences(lease_token="lease-1")),
        lease.acquire(scope, **_fences(lease_token="lease-2")),
    )

    assert {first, second} == {OwnershipLeaseAcquireOutcome.ACQUIRED, OwnershipLeaseAcquireOutcome.BUSY}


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
async def test_real_redis_cross_scope_lease_fails_every_operation_closed(
    real_market_stream_redis,
    field,
    cross_scope_value,
):
    scope = _scope()
    await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis)
    payload = {
        "account_id": 10,
        "bot_id": 41,
        "category_user_id": 7,
        "product_id": "BTC-USD",
        "timeframe": "ONE_MINUTE",
        "phase": "base_order",
        "epoch": 2,
        "subscription_fingerprint": "a" * 64,
        "leader_generation": "leader-1",
        "transition_token": "transition-1",
        "lease_token": "lease-1",
    }
    payload[field] = cross_scope_value
    raw = json.dumps(payload, separators=(",", ":"))
    await real_market_stream_redis.set(lease.lease_key(scope), raw, ex=30)

    with pytest.raises(RuntimeError, match="malformed"):
        await lease.activate_and_acquire(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.acquire(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.renew(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.release(scope, **_fences())
    assert await real_market_stream_redis.get(lease.lease_key(scope)) == raw


@pytest.mark.asyncio
async def test_real_redis_malformed_lease_fails_every_operation_closed(real_market_stream_redis):
    scope = _scope()
    await _activate_route(real_market_stream_redis, scope)
    lease = StreamOwnershipLease(real_market_stream_redis)
    raw = '{"lease_token":"lease-1"}'
    await real_market_stream_redis.set(lease.lease_key(scope), raw, ex=30)

    with pytest.raises(RuntimeError, match="malformed"):
        await lease.activate_and_acquire(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.acquire(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.renew(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.release(scope, **_fences())
    assert await real_market_stream_redis.get(lease.lease_key(scope)) == raw


@pytest.mark.asyncio
async def test_real_redis_malformed_owner_blocks_lease_acquire_and_renew(real_market_stream_redis):
    scope = _scope()
    lease = StreamOwnershipLease(real_market_stream_redis)
    raw = '{"engine":"stream"}'
    await real_market_stream_redis.set(scope.redis_key, raw)

    with pytest.raises(RuntimeError, match="malformed"):
        await lease.acquire(scope, **_fences())
    with pytest.raises(RuntimeError, match="malformed"):
        await lease.renew(scope, **_fences())
    assert await real_market_stream_redis.get(scope.redis_key) == raw
