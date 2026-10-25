import asyncio
from unittest.mock import AsyncMock

import pytest

from app.market_stream.route_ownership import (
    OwnershipActivationOutcome,
    OwnershipEngine,
    OwnershipHandbackOutcome,
    OwnershipInitializeOutcome,
    OwnershipLeaseAcquireOutcome,
    OwnershipLeaseReleaseOutcome,
    OwnershipLeaseRenewOutcome,
    OwnershipTransitionOutcome,
    RouteOwnershipRecord,
    RouteOwnershipStore,
    StreamOwnershipLease,
)
from app.market_stream.route_ownership_controller import StreamRouteOwnershipController
from app.market_stream.route_ownership_controller import ROUTE_LEASE_RENEW_BATCH_SIZE, StreamRouteFence
from app.market_stream.route_ownership import RouteOwnershipScope
from app.market_stream.subscriptions import (
    BotStreamSubscription,
    StreamSubscriptionIndex,
    subscription_fingerprint,
)


def _subscription(**overrides):
    values = {
        "bot_id": 41,
        "category_user_id": 7,
        "account_id": 10,
        "strategy_type": "indicator_based",
        "new_entry_supported": True,
        "requirements": (
            ("BTC-USD", "ONE_MINUTE", 20),
            ("BTC-USD", "FIVE_MINUTE", 20),
            ("ETH-USD", "FIVE_MINUTE", 20),
        ),
        "open_position_product_ids": (),
    }
    values.update(overrides)
    return BotStreamSubscription(**values)


def _record(scope, *, epoch=2, fingerprint="a" * 64):
    return RouteOwnershipRecord(
        scope=scope,
        engine=OwnershipEngine.STREAM,
        target_engine=OwnershipEngine.STREAM,
        epoch=epoch,
        subscription_fingerprint=fingerprint,
        leader_generation="leader-1",
        transition_token="transition-1",
        updated_at_ms=1,
    )


def _controller(store=None, lease=None, **overrides):
    store = store or AsyncMock()
    lease = lease or AsyncMock()
    store.initialize_rest.return_value = OwnershipInitializeOutcome.CREATED
    store.begin_stream_transition.return_value = OwnershipTransitionOutcome.STARTED
    store.activate_stream.return_value = OwnershipActivationOutcome.ACTIVATED
    store.hand_back_to_rest.return_value = OwnershipHandbackOutcome.HANDED_BACK
    lease.activate_and_acquire.return_value = OwnershipLeaseAcquireOutcome.ACQUIRED
    lease.renew.return_value = OwnershipLeaseRenewOutcome.RENEWED
    lease.release.return_value = OwnershipLeaseReleaseOutcome.RELEASED
    lease.ttl_seconds = 30
    values = {
        "store": store,
        "lease": lease,
        "leader_generation": "leader-1",
        "allowed_routes": ((10, 41, 7), (11, 42, 7), (12, 43, 8)),
        "renew_interval_seconds": 0.01,
        "token_factory": lambda: "transition-1",
        "ownership_records_loader": AsyncMock(return_value=()),
    }
    values.update(overrides)
    return StreamRouteOwnershipController(**values), store, lease


@pytest.mark.asyncio
async def test_cancelled_abort_still_hands_back_every_fence():
    """SIGTERM during abort must not strand live leases.

    Regression: _hand_back_fence catches Exception only, so a CancelledError
    (uvicorn shutdown while an attempt is mid-activation) broke out of
    _hand_back_all after the first fence — every remaining fence kept a
    fresh 180s lease, and the next attempt died on it. Watchdog restarts
    then replant faster than expiry: a self-perpetuating outage.
    """
    from app.market_stream.route_ownership import OwnershipHandbackOutcome

    controller, store, lease = _controller()
    subscriptions = StreamSubscriptionIndex((_subscription(),))

    async def load(scope):
        return _record(scope, fingerprint=subscription_fingerprint(subscriptions.subscription_for_bot(scope.bot_id)))

    store.load.side_effect = load
    assert await controller.activate_index(subscriptions) == 2
    assert len(controller.active_scopes) == 2

    first_done = asyncio.Event()
    completed = []

    async def counted_handback(*args, **kwargs):
        await asyncio.sleep(0)  # real yield point for cancel delivery
        completed.append(args[0] if args else None)
        if len(completed) == 1:
            first_done.set()
        return OwnershipHandbackOutcome.HANDED_BACK

    store.hand_back_to_rest = AsyncMock(side_effect=counted_handback)

    task = asyncio.create_task(controller.abort_startup())
    await first_done.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Both fences must actually finish handing back — not just be attempted.
    assert len(completed) == 2
    assert controller.active_scopes == ()


async def test_activate_index_fences_each_exact_base_order_route():
    controller, store, lease = _controller()
    subscriptions = StreamSubscriptionIndex((_subscription(),))

    async def load(scope):
        return _record(scope, fingerprint=subscription_fingerprint(subscriptions.subscription_for_bot(scope.bot_id)))

    store.load.side_effect = load

    assert await controller.activate_index(subscriptions) == 2

    scopes = controller.active_scopes
    assert {(scope.product_id, scope.timeframe) for scope in scopes} == {
        ("BTC-USD", "ONE_MINUTE"),
        ("ETH-USD", "FIVE_MINUTE"),
    }
    assert all(scope.phase == "base_order" for scope in scopes)
    assert all(controller.fence_for(scope).epoch == 2 for scope in scopes)
    assert store.initialize_rest.await_count == 2
    assert lease.activate_and_acquire.await_count == 2


@pytest.mark.asyncio
async def test_subscription_only_stopped_canary_cannot_activate_execution_fence():
    controller, store, lease = _controller(allowed_routes=((10, 41, 7),))
    subscription = _subscription(evaluation_requirements=(), evaluation_enabled=False)

    assert await controller.activate_index(StreamSubscriptionIndex((subscription,))) == 0

    assert controller.active_scopes == ()
    assert controller.execution_telemetry()["target_routes"] == 0
    store.initialize_rest.assert_not_awaited()
    lease.activate_and_acquire.assert_not_awaited()


@pytest.mark.asyncio
async def test_unsupported_exact_canary_cannot_activate_execution_fence():
    controller, store, lease = _controller(allowed_routes=((10, 41, 7),))
    subscription = _subscription(new_entry_supported=False)

    assert await controller.activate_index(StreamSubscriptionIndex((subscription,))) == 0

    assert controller.active_scopes == ()
    assert controller.execution_telemetry()["target_routes"] == 0
    store.initialize_rest.assert_not_awaited()
    lease.activate_and_acquire.assert_not_awaited()


@pytest.mark.asyncio
async def test_transition_to_subscription_only_hands_back_every_active_execution_fence():
    controller, store, _lease = _controller(allowed_routes=((10, 41, 7),))
    active = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(active))
    await controller.activate_index(StreamSubscriptionIndex((active,)))
    store.hand_back_to_rest.reset_mock()
    subscription_only = _subscription(evaluation_requirements=(), evaluation_enabled=False)

    assert await controller.replace_subscription_index(StreamSubscriptionIndex((subscription_only,))) == 0

    assert controller.active_scopes == ()
    assert controller.execution_telemetry()["target_routes"] == 0
    assert store.hand_back_to_rest.await_count == 2


@pytest.mark.asyncio
async def test_strategy_becoming_unsupported_hands_back_every_active_execution_fence():
    controller, store, _lease = _controller(allowed_routes=((10, 41, 7),))
    active = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(active))
    await controller.activate_index(StreamSubscriptionIndex((active,)))
    store.hand_back_to_rest.reset_mock()
    unsupported = _subscription(new_entry_supported=False)

    assert await controller.replace_subscription_index(StreamSubscriptionIndex((unsupported,))) == 0

    assert controller.active_scopes == ()
    assert controller.execution_telemetry()["target_routes"] == 0
    assert store.hand_back_to_rest.await_count == 2


@pytest.mark.asyncio
async def test_activation_does_not_publish_fence_when_live_lease_is_unavailable():
    controller, store, lease = _controller()
    subscription = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    lease.activate_and_acquire.return_value = OwnershipLeaseAcquireOutcome.BUSY

    with pytest.raises(RuntimeError, match="live lease"):
        await controller.activate_index(StreamSubscriptionIndex((subscription,)))

    assert controller.active_scopes == ()


@pytest.mark.asyncio
async def test_activate_index_ignores_subscriptions_outside_exact_canary_allowlist():
    controller, store, lease = _controller(allowed_routes=((10, 41, 7),))
    allowed = _subscription(bot_id=41, account_id=10, category_user_id=7)
    same_user_other_account = _subscription(bot_id=42, account_id=11, category_user_id=7)
    different_user = _subscription(bot_id=43, account_id=12, category_user_id=8)
    store.load.side_effect = lambda scope: _record(
        scope, fingerprint=subscription_fingerprint(allowed),
    )

    assert await controller.activate_index(StreamSubscriptionIndex((
        allowed, same_user_other_account, different_user,
    ))) == 2

    assert all(scope.account_id == 10 for scope in controller.active_scopes)
    assert store.initialize_rest.await_count == 2
    assert lease.activate_and_acquire.await_count == 2


@pytest.mark.asyncio
async def test_renewal_loss_revokes_only_failed_exact_route_without_handing_back_to_rest():
    controller, store, lease = _controller()
    subscription = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    await controller.activate_index(StreamSubscriptionIndex((subscription,)))
    failed_scope, retained_scope = controller.active_scopes
    store.reset_mock()

    async def renew(scope, **_kwargs):
        if scope == failed_scope:
            return OwnershipLeaseRenewOutcome.MISSING
        return OwnershipLeaseRenewOutcome.RENEWED

    lease.renew.side_effect = renew

    await controller.renew_once()

    assert controller.fence_for(failed_scope) is None
    assert controller.fence_for(retained_scope) is not None
    store.initialize_rest.assert_not_awaited()
    telemetry = controller.execution_telemetry()
    assert telemetry["target_routes"] == 2
    assert telemetry["active_routes"] == 1
    assert telemetry["renewal_losses"] == 1


@pytest.mark.asyncio
async def test_renewals_are_bounded_concurrent_and_isolate_command_errors():
    controller, store, lease = _controller()
    subscription = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    await controller.activate_index(StreamSubscriptionIndex((subscription,)))

    in_flight = 0
    max_in_flight = 0
    both_started = asyncio.Event()
    scopes = controller.active_scopes

    async def delayed_renew(scope, **_kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        if in_flight == len(scopes):
            both_started.set()
        try:
            await asyncio.wait_for(both_started.wait(), timeout=0.2)
            if scope == scopes[0]:
                raise RuntimeError("isolated Redis command error")
            return OwnershipLeaseRenewOutcome.RENEWED
        finally:
            in_flight -= 1

    lease.renew.side_effect = delayed_renew
    await controller.renew_once()

    assert max_in_flight == len(scopes)
    assert controller.fence_for(scopes[0]) is None
    assert controller.fence_for(scopes[1]) is not None
    assert controller.execution_telemetry()["renewal_failures"] == 1


@pytest.mark.asyncio
async def test_renewal_work_is_capped_per_batch_as_route_count_grows():
    controller, _store, lease = _controller()
    for index in range(ROUTE_LEASE_RENEW_BATCH_SIZE * 2 + 1):
        scope = RouteOwnershipScope(
            account_id=10, bot_id=41, category_user_id=7,
            product_id=f"TEST-{index}-USD", timeframe="ONE_MINUTE", phase="base_order",
        )
        controller._fences[scope] = StreamRouteFence(
            scope=scope, epoch=1, subscription_fingerprint="a" * 64,
            leader_generation="leader-1", transition_token="transition-1", lease_token=f"lease-{index}",
        )

    in_flight = 0
    max_in_flight = 0

    async def counted_renew(_scope, **_kwargs):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0)
            return OwnershipLeaseRenewOutcome.RENEWED
        finally:
            in_flight -= 1

    lease.renew.side_effect = counted_renew
    await controller.renew_once()

    assert lease.renew.await_count == ROUTE_LEASE_RENEW_BATCH_SIZE * 2 + 1
    assert max_in_flight == ROUTE_LEASE_RENEW_BATCH_SIZE


@pytest.mark.asyncio
async def test_cancelled_renewal_sweep_keeps_fences_and_records_duration():
    controller, store, lease = _controller()
    subscription = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    await controller.activate_index(StreamSubscriptionIndex((subscription,)))
    scopes = controller.active_scopes
    started = asyncio.Event()

    async def blocked_renew(_scope, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    lease.renew.side_effect = blocked_renew
    task = asyncio.create_task(controller.renew_once())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert controller.active_scopes == scopes
    telemetry = controller.execution_telemetry()
    assert telemetry["renewal_sweep_seconds"] > 0
    assert telemetry["renewal_sweep_max_seconds"] >= telemetry["renewal_sweep_seconds"]


@pytest.mark.asyncio
async def test_stop_releases_live_leases_but_keeps_execution_revoked():
    controller, store, lease = _controller()
    subscription = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    await controller.activate_index(StreamSubscriptionIndex((subscription,)))

    await controller.stop()

    assert controller.active_scopes == ()
    assert lease.release.await_count == 2


@pytest.mark.asyncio
async def test_controller_isolates_same_user_second_account_and_different_user_routes():
    controller, store, _lease = _controller()
    subscriptions = StreamSubscriptionIndex((
        _subscription(bot_id=41, account_id=10, category_user_id=7),
        _subscription(bot_id=42, account_id=11, category_user_id=7),
        _subscription(bot_id=43, account_id=12, category_user_id=8),
    ))
    by_bot = {subscription.bot_id: subscription for subscription in subscriptions.subscriptions}
    store.load.side_effect = lambda scope: _record(
        scope, fingerprint=subscription_fingerprint(by_bot[scope.bot_id]),
    )

    assert await controller.activate_index(subscriptions) == 6

    scopes = controller.active_scopes
    assert {scope.account_id for scope in scopes} == {10, 11, 12}
    for account_id, bot_id, user_id in ((10, 41, 7), (11, 42, 7), (12, 43, 8)):
        exact = [
            scope for scope in scopes
            if (scope.account_id, scope.bot_id, scope.category_user_id) == (account_id, bot_id, user_id)
        ]
        assert len(exact) == 2


@pytest.mark.asyncio
async def test_background_renewal_failure_revokes_route_and_stops_cleanly():
    controller, store, lease = _controller(renew_interval_seconds=0.001)
    subscription = _subscription()
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    lease.renew.return_value = OwnershipLeaseRenewOutcome.NOT_OWNER
    await controller.activate_index(StreamSubscriptionIndex((subscription,)))

    assert await controller.start() is True
    await asyncio.sleep(0.01)
    assert controller.active_scopes == ()
    assert await controller.start() is False

    await controller.stop()


def test_fence_lookup_rejects_non_scope_identity():
    controller, _store, _lease = _controller()

    with pytest.raises(ValueError, match="scope"):
        controller.fence_for("BTC-USD")


def test_controller_rejects_invalid_leader_generation():
    with pytest.raises(ValueError, match="leader generation"):
        _controller(leader_generation="")


@pytest.mark.parametrize("allowed_routes", [((10, [41], 7),), ((10, 41, 7), (10, 41, 7))])
def test_controller_rejects_invalid_exact_allowlist_with_value_error(allowed_routes):
    with pytest.raises(ValueError, match="allowlist"):
        _controller(allowed_routes=allowed_routes)


@pytest.mark.parametrize("renew_interval", [10.01, 30, 31, float("nan"), float("inf")])
def test_controller_rejects_renewal_interval_above_one_third_lease_ttl(renew_interval):
    with pytest.raises(ValueError, match="renewal interval"):
        _controller(renew_interval_seconds=renew_interval)


@pytest.mark.asyncio
async def test_real_redis_controller_revokes_deleted_lease_without_rest_handback(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store,
        lease=lease,
        leader_generation="leader-real",
        allowed_routes=((10, 41, 7),),
        token_factory=lambda: "route-token",
    )
    subscription = _subscription()

    assert await controller.activate_index(StreamSubscriptionIndex((subscription,))) == 2
    failed_scope, retained_scope = controller.active_scopes
    await real_market_stream_redis.delete(lease.lease_key(failed_scope))

    await controller.renew_once()

    assert controller.fence_for(failed_scope) is None
    assert controller.fence_for(retained_scope) is not None
    assert (await store.load(failed_scope)).engine is OwnershipEngine.STREAM
    await controller.stop()


@pytest.mark.asyncio
async def test_real_redis_partial_activation_failure_reconciles_every_touched_route(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    original_activate = lease.activate_and_acquire
    calls = 0

    async def fail_second(scope, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            return OwnershipLeaseAcquireOutcome.BUSY
        return await original_activate(scope, **kwargs)

    lease.activate_and_acquire = AsyncMock(side_effect=fail_second)
    controller = StreamRouteOwnershipController(
        store=store,
        lease=lease,
        leader_generation="leader-partial",
        allowed_routes=((10, 41, 7),),
        token_factory=lambda: "partial-token",
    )
    scopes = controller._scopes_for_subscription(_subscription())

    with pytest.raises(RuntimeError, match="live lease"):
        await controller.activate_index(StreamSubscriptionIndex((_subscription(),)))

    assert controller.active_scopes == ()
    for scope in scopes:
        assert (await store.load(scope)).engine is OwnershipEngine.REST
        assert await real_market_stream_redis.exists(lease.lease_key(scope)) == 0


@pytest.mark.asyncio
async def test_real_redis_cancelled_ambiguous_activation_is_explicitly_handed_back(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    original_activate = lease.activate_and_acquire

    async def activate_then_cancel(scope, **kwargs):
        await original_activate(scope, **kwargs)
        raise asyncio.CancelledError

    lease.activate_and_acquire = AsyncMock(side_effect=activate_then_cancel)
    controller = StreamRouteOwnershipController(
        store=store,
        lease=lease,
        leader_generation="leader-cancel",
        allowed_routes=((10, 41, 7),),
        token_factory=lambda: "cancel-token",
    )

    with pytest.raises(asyncio.CancelledError):
        await controller.activate_index(StreamSubscriptionIndex((_subscription(),)))

    first_scope = controller._scopes_for_subscription(_subscription())[0]
    assert (await store.load(first_scope)).engine is OwnershipEngine.REST
    assert await real_market_stream_redis.exists(lease.lease_key(first_scope)) == 0


@pytest.mark.asyncio
async def test_real_redis_new_leader_explicitly_reconciles_stopped_controller_routes(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    subscription_index = StreamSubscriptionIndex((_subscription(),))
    first = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-old",
        allowed_routes=((10, 41, 7),), token_factory=lambda: "old-token",
    )
    await first.activate_index(subscription_index)
    await first.stop()
    second = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-new",
        allowed_routes=((10, 41, 7),), token_factory=lambda: "new-token",
    )

    assert await second.activate_index(subscription_index) == 2

    for scope in second.active_scopes:
        record = await store.load(scope)
        assert record.engine is OwnershipEngine.STREAM
        assert record.epoch == 4
        assert record.leader_generation == "leader-new"
    await second.stop()


@pytest.mark.asyncio
async def test_real_redis_reconciliation_refuses_live_old_leader_and_active_attempt(real_market_stream_redis):
    subscription = _subscription(requirements=(("BTC-USD", "ONE_MINUTE", 20),))
    subscription_index = StreamSubscriptionIndex((subscription,))
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    first = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-old",
        allowed_routes=((10, 41, 7),), token_factory=lambda: "old-token",
    )
    await first.activate_index(subscription_index)
    scope = first.active_scopes[0]
    second = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-new",
        allowed_routes=((10, 41, 7),), token_factory=lambda: "new-token",
    )

    with pytest.raises(RuntimeError, match="reconciliation"):
        await second.activate_index(subscription_index)
    assert (await store.load(scope)).leader_generation == "leader-old"

    await first.stop()
    await real_market_stream_redis.set(scope.entry_attempt_key, "occupied")
    with pytest.raises(RuntimeError, match="reconciliation"):
        await second.activate_index(subscription_index)
    assert (await store.load(scope)).engine is OwnershipEngine.STREAM


@pytest.mark.asyncio
async def test_real_redis_subscription_replacement_hands_removed_route_back_and_activates_added_route(
    real_market_stream_redis,
):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-1",
        allowed_routes=((10, 41, 7),), token_factory=lambda: "replace-token",
    )
    initial = _subscription(requirements=(("BTC-USD", "ONE_MINUTE", 20),))
    updated = _subscription(requirements=(("ETH-USD", "FIVE_MINUTE", 20),))
    await controller.activate_index(StreamSubscriptionIndex((initial,)))
    removed_scope = controller.active_scopes[0]

    assert await controller.replace_subscription_index(StreamSubscriptionIndex((updated,))) == 1

    added_scope = controller.active_scopes[0]
    assert removed_scope.product_id == "BTC-USD"
    assert (await store.load(removed_scope)).engine is OwnershipEngine.REST
    assert added_scope.product_id == "ETH-USD"
    assert (await store.load(added_scope)).engine is OwnershipEngine.STREAM
    await controller.stop()


@pytest.mark.asyncio
async def test_real_redis_subscription_replacement_refuses_active_entry_attempt(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-1",
        allowed_routes=((10, 41, 7),), token_factory=lambda: "replace-token",
    )
    initial = _subscription(requirements=(("BTC-USD", "ONE_MINUTE", 20),))
    await controller.activate_index(StreamSubscriptionIndex((initial,)))
    scope = controller.active_scopes[0]
    await real_market_stream_redis.set(scope.entry_attempt_key, "occupied")

    with pytest.raises(RuntimeError, match="active entry attempt"):
        await controller.replace_subscription_index(StreamSubscriptionIndex(()))

    assert controller.fence_for(scope) is not None
    assert (await store.load(scope)).engine is OwnershipEngine.STREAM
    assert controller.execution_telemetry()["target_routes"] == 1
    assert controller.execution_telemetry()["active_routes"] == 1
    assert controller.execution_telemetry()["handback_failures"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", [None, "live_lease", "entry_attempt"])
async def test_real_redis_same_leader_recovers_lost_route_without_cross_account_changes(
    real_market_stream_redis, blocker,
):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-recovery",
        allowed_routes=((10, 41, 7), (11, 42, 7), (12, 43, 8)),
    )
    index = StreamSubscriptionIndex((
        _subscription(bot_id=41, account_id=10, category_user_id=7),
        _subscription(bot_id=42, account_id=11, category_user_id=7),
        _subscription(bot_id=43, account_id=12, category_user_id=8),
    ))
    await controller.activate_index(index)
    lost_scope = controller.active_scopes[0]
    old_fences = {scope: controller.fence_for(scope) for scope in controller.active_scopes}
    old_records = {scope: await store.load(scope) for scope in controller.active_scopes}
    original_renew_batch = lease.renew_batch
    if blocker == "live_lease":
        lease.renew_batch = AsyncMock(return_value=[
            ConnectionError("temporary Redis outage"),
            *([OwnershipLeaseRenewOutcome.RENEWED] * (len(old_fences) - 1)),
        ])
    else:
        await real_market_stream_redis.delete(lease.lease_key(lost_scope))
    await controller.renew_once()
    lease.renew_batch = original_renew_batch
    assert controller.fence_for(lost_scope) is None
    if blocker == "entry_attempt":
        await real_market_stream_redis.set(lost_scope.entry_attempt_key, "occupied")
    try:
        if blocker is not None:
            with pytest.raises(RuntimeError, match="reconciliation is unavailable"):
                await controller.replace_subscription_index(index)
            assert controller.fence_for(lost_scope) is None
            assert await store.load(lost_scope) == old_records[lost_scope]
            # Simulate normal lease/attempt expiry in isolated test Redis.
            await real_market_stream_redis.delete(lease.lease_key(lost_scope), lost_scope.entry_attempt_key)

        assert await controller.replace_subscription_index(index) == 6
        recovered = controller.fence_for(lost_scope)
        assert recovered.epoch > old_fences[lost_scope].epoch
        assert recovered.transition_token != old_fences[lost_scope].transition_token
        assert await lease.renew(lost_scope, **recovered.lease_arguments) is OwnershipLeaseRenewOutcome.RENEWED
        assert await lease.renew(lost_scope, **old_fences[lost_scope].lease_arguments) is not (
            OwnershipLeaseRenewOutcome.RENEWED
        )
        for scope, fence in old_fences.items():
            if scope != lost_scope:
                assert controller.fence_for(scope) is fence
                assert await store.load(scope) == old_records[scope]
    finally:
        await controller.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("renewal_error", [False, True])
async def test_renewal_failure_cannot_revoke_a_replacement_fence(real_market_stream_redis, renewal_error):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation="leader-replacement",
        allowed_routes=((10, 41, 7),),
    )
    initial = _subscription(requirements=(("BTC-USD", "ONE_MINUTE", 20),))
    updated = _subscription(requirements=(("BTC-USD", "ONE_MINUTE", 30),))
    await controller.activate_index(StreamSubscriptionIndex((initial,)))
    scope = controller.active_scopes[0]
    original = controller.fence_for(scope)
    pending_renewal = asyncio.get_running_loop().create_future()
    controller.start = AsyncMock(return_value=True)
    renewal_started = asyncio.Event()

    async def delayed_renew_batch(_renewals):
        renewal_started.set()
        return [await pending_renewal]

    lease.renew_batch = AsyncMock(side_effect=delayed_renew_batch)
    renewal = asyncio.create_task(controller.renew_once())
    try:
        await renewal_started.wait()
        await controller.replace_subscription_index(StreamSubscriptionIndex((updated,)))
        replacement = controller.fence_for(scope)
        assert replacement is not original
        if renewal_error:
            pending_renewal.set_exception(ConnectionError("late renewal failure"))
        else:
            pending_renewal.set_result(OwnershipLeaseRenewOutcome.NOT_OWNER)
        await renewal
        assert controller.fence_for(scope) is replacement
        assert (await store.load(scope)).subscription_fingerprint == subscription_fingerprint(updated)
    finally:
        if not renewal.done():
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)
        await controller.stop()


@pytest.mark.asyncio
async def test_explicit_stream_preference_activates_then_hands_back_without_legacy_allowlist():
    controller, store, lease = _controller(allowed_routes=())
    subscription = _subscription(streaming_enabled=True)
    store.load.side_effect = lambda scope: _record(scope, fingerprint=subscription_fingerprint(subscription))
    assert await controller.activate_index(StreamSubscriptionIndex((subscription,))) == 2
    store.hand_back_to_rest.reset_mock()
    assert await controller.replace_subscription_index(
        StreamSubscriptionIndex((_subscription(streaming_enabled=False),))
    ) == 0
    assert store.hand_back_to_rest.await_count == 2
    assert not controller.active_scopes


@pytest.mark.asyncio
async def test_explicit_opt_out_overrides_legacy_controller_scope():
    controller, store, lease = _controller()
    assert await controller.activate_index(StreamSubscriptionIndex((_subscription(streaming_enabled=False),))) == 0
    store.initialize_rest.assert_not_awaited()


@pytest.mark.parametrize('preference', ['true', 1, 0, [], {}])
def test_subscription_rejects_nonboolean_stream_preferences(preference):
    with pytest.raises(ValueError, match='streaming'):
        _subscription(streaming_enabled=preference)


@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True])
@pytest.mark.parametrize('blocked', [False, True])
async def test_opt_out_hands_back_durable_route_after_lost_local_fence(real_market_stream_redis, restart, blocked):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation='opt-out-leader', allowed_routes=(),
    )
    opted_in = _subscription(streaming_enabled=True)
    await controller.activate_index(StreamSubscriptionIndex((opted_in,)))
    scopes = controller.active_scopes
    for scope in scopes:
        await real_market_stream_redis.delete(lease.lease_key(scope))
    await controller.renew_once()
    assert not controller.active_scopes
    if blocked:
        await real_market_stream_redis.set(scopes[0].entry_attempt_key, 'pending')
    if restart:
        controller = StreamRouteOwnershipController(
            store=store, lease=lease, leader_generation='new-opt-out-leader', allowed_routes=(),
        )
    operation = controller.activate_index if restart else controller.replace_subscription_index
    empty = StreamSubscriptionIndex(())
    try:
        if blocked:
            with pytest.raises(RuntimeError, match='reconciliation is unavailable'):
                await operation(empty)
            assert (await store.load(scopes[0])).engine is OwnershipEngine.STREAM
            await real_market_stream_redis.delete(scopes[0].entry_attempt_key)
        assert await operation(empty) == 0
        for scope in scopes:
            assert (await store.load(scope)).engine is OwnershipEngine.REST
    finally:
        await controller.stop()


@pytest.mark.asyncio
async def test_opt_out_preserves_other_accounts_desired_routes(real_market_stream_redis):
    store = RouteOwnershipStore(real_market_stream_redis)
    lease = StreamOwnershipLease(real_market_stream_redis, ttl_seconds=30)
    controller = StreamRouteOwnershipController(
        store=store, lease=lease, leader_generation='account-retirement', allowed_routes=(),
    )
    retiring = _subscription(streaming_enabled=True)
    retained = (
        _subscription(streaming_enabled=True, account_id=11, bot_id=42),
        _subscription(streaming_enabled=True, account_id=12, bot_id=43, category_user_id=8),
    )
    await controller.activate_index(StreamSubscriptionIndex((retiring, *retained)))
    snapshots = {scope: await store.load(scope) for scope in controller.active_scopes}
    for scope in controller.active_scopes:
        if scope.account_id == 10:
            await real_market_stream_redis.delete(lease.lease_key(scope))
    await controller.renew_once()
    try:
        assert await controller.replace_subscription_index(StreamSubscriptionIndex(retained)) == 4
        for scope, before in snapshots.items():
            after = await store.load(scope)
            if scope.account_id == 10:
                assert after.engine is OwnershipEngine.REST
            else:
                assert after == before
                assert controller.fence_for(scope) is not None
    finally:
        await controller.stop()
