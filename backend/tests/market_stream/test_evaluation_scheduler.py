import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.evaluation_scheduler import (
    SchedulerCapacityError,
    ShadowEvaluationScheduler,
    ShadowEvaluationWork,
)
from app.market_stream.models import ClosedCandle, ProductStreamState
from app.market_stream.pipeline import SnapshotCapacityError, StreamCandlePipeline
from app.market_stream.shadow_state import (
    ShadowClaim,
    ShadowEvaluationResult,
    ShadowRoute,
    ShadowStatePendingError,
)
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


NOW = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)


class FakeStateStore:
    def __init__(self):
        self.pending_lease_ms = 30_000
        self.active = {}
        self.completed = set()
        self.results = {}
        self.claimed_routes = []
        self.claim_tokens = []
        self.previous_indicators = {}

    async def claim_route(self, route, candle_start, *, token=None):
        key = (route, candle_start)
        self.claimed_routes.append(route)
        self.claim_tokens.append(token)
        if key in self.completed:
            return None
        if key in self.active:
            if self.active[key].token == token:
                return self.active[key]
            raise ShadowStatePendingError(0.01)
        claim = ShadowClaim(
            route=route,
            candle_start=candle_start,
            token=token or f"token-{len(self.claimed_routes)}",
        )
        self.active[key] = claim
        return claim

    async def commit_result(self, claim, _result):
        key = (claim.route, claim.candle_start)
        if self.active.pop(key, None) != claim:
            return False
        self.completed.add(key)
        self.results[key] = _result
        self.previous_indicators[claim.route] = _result.indicators
        return True

    async def load_previous_indicators(self, route):
        indicators = self.previous_indicators.get(route)
        return dict(indicators) if indicators else None

    async def load_committed_result(self, route, candle_start):
        return self.results.get((route, candle_start))

    async def release_claim(self, claim):
        return self.active.pop((claim.route, claim.candle_start), None) == claim


def _candle(start: int, *, timeframe: str = "ONE_MINUTE", product_id: str = "BTC-USD") -> ClosedCandle:
    price = Decimal(start + 100)
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("1"),
        trade_count=1,
    )


def _subscription(
    *,
    bot_id: int = 1,
    account_id: int = 10,
    category_user_id: int = 100,
    product_id: str = "BTC-USD",
    requirements: tuple[tuple[str, int], ...] = (("ONE_MINUTE", 2),),
) -> BotStreamSubscription:
    return BotStreamSubscription(
        bot_id=bot_id,
        account_id=account_id,
        category_user_id=category_user_id,
        strategy_type="indicator_based",
        requirements=tuple((product_id, timeframe, lookback) for timeframe, lookback in requirements),
        open_position_product_ids=(),
    )


async def _snapshot(
    pipeline: StreamCandlePipeline,
    *,
    product_id: str = "BTC-USD",
    as_of_end: int = 180,
    requirements: dict[str, int] | None = None,
):
    return await pipeline.snapshot_as_of(
        product_id,
        requirements or {"ONE_MINUTE": 2},
        as_of_end=as_of_end,
    )


def _result(work: ShadowEvaluationWork) -> ShadowEvaluationResult:
    return ShadowEvaluationResult(
        route=ShadowRoute(
            account_id=work.subscription.account_id,
            bot_id=work.subscription.bot_id,
            category_user_id=work.subscription.category_user_id,
            product_id=work.snapshot.product_id,
            timeframe=work.trigger_timeframe,
        ),
        candle_start=work.trigger_start,
        status="evaluated" if work.snapshot.ready else "suppressed",
        action="hold" if work.snapshot.ready else "skip",
        reason="conditions_not_met" if work.snapshot.ready else "stream_input_unhealthy",
        evaluated_at=NOW,
    )


def _scheduler(index, handler, *, state_store=None, **kwargs):
    async def checked_handler(work):
        result = await handler(work)
        return result if isinstance(result, ShadowEvaluationResult) else _result(work)

    return ShadowEvaluationScheduler(index, state_store or FakeStateStore(), checked_handler, **kwargs)


def test_scheduler_rejects_time_budget_that_can_outlive_actual_state_lease():
    index = StreamSubscriptionIndex((_subscription(),))
    state_store = FakeStateStore()
    state_store.pending_lease_ms = 1_000

    with pytest.raises(ValueError, match="lease"):
        _scheduler(
            index,
            AsyncMock(),
            state_store=state_store,
            work_timeout_seconds=0.8,
            redis_timeout_seconds=0.1,
        )

    state_store.pending_lease_ms = 10_000
    with pytest.raises(ValueError, match="lease"):
        _scheduler(
            index,
            AsyncMock(),
            state_store=state_store,
            work_timeout_seconds=6,
            redis_timeout_seconds=2,
            max_attempts=10,
            retry_delay_seconds=0.1,
        )

    scheduler = _scheduler(
        index,
        AsyncMock(),
        state_store=state_store,
        work_timeout_seconds=3,
        redis_timeout_seconds=2,
        max_attempts=10,
        retry_delay_seconds=5,
    )
    assert scheduler.max_attempts == 10


@pytest.mark.asyncio
async def test_commit_observer_runs_only_after_fenced_result_commit():
    index = StreamSubscriptionIndex((_subscription(),))
    state = FakeStateStore()
    observer = AsyncMock()

    async def observe(work, result):
        assert (result.route, result.candle_start) in state.completed
        assert work.previous_indicators is None

    observer.side_effect = observe
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), state_store=state, committed_handler=observer)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    work = ShadowEvaluationWork(index.subscriptions[0], "ONE_MINUTE", 120, await _snapshot(pipeline))

    await scheduler.start()
    scheduler.enqueue_work(work)
    await scheduler.join()
    await scheduler.stop()

    observer.assert_awaited_once()
    assert scheduler.commit_observer_failures == 0


@pytest.mark.asyncio
async def test_commit_observer_failure_keeps_work_durable_without_retrying_strategy():
    index = StreamSubscriptionIndex((_subscription(),))
    handler = AsyncMock(side_effect=_result)
    observer = AsyncMock(side_effect=RuntimeError("comparison redis unavailable"))
    scheduler = _scheduler(index, handler, committed_handler=observer, max_attempts=3)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    work = ShadowEvaluationWork(index.subscriptions[0], "ONE_MINUTE", 120, await _snapshot(pipeline))

    await scheduler.start()
    scheduler.enqueue_work(work)
    await scheduler.join()
    await scheduler.stop()

    assert handler.await_count == 1
    assert observer.await_count == 3
    assert scheduler.completed_work == 0
    assert scheduler.failed_work == 1
    assert scheduler.commit_observer_failures == 3


@pytest.mark.asyncio
async def test_committed_observation_replays_without_rerunning_strategy():
    index = StreamSubscriptionIndex((_subscription(),))
    handler = AsyncMock(side_effect=_result)
    observer = AsyncMock(side_effect=[RuntimeError("comparison unavailable"), None])
    scheduler = _scheduler(index, handler, committed_handler=observer, max_attempts=2)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    work = ShadowEvaluationWork(index.subscriptions[0], "ONE_MINUTE", 120, await _snapshot(pipeline))

    await scheduler.start()
    scheduler.enqueue_work(work)
    await scheduler.join()
    await scheduler.stop()

    assert handler.await_count == 1
    assert observer.await_count == 2
    assert scheduler.deduplicated_work == 1
    assert scheduler.failed_work == 0


@pytest.mark.asyncio
async def test_subscription_change_during_analysis_cannot_commit_stale_result():
    original = _subscription(category_user_id=100)
    replacement = _subscription(category_user_id=200)
    index = StreamSubscriptionIndex((original,))
    state = FakeStateStore()
    analysis_started = asyncio.Event()
    release_analysis = asyncio.Event()

    async def handler(work):
        analysis_started.set()
        await release_analysis.wait()
        return _result(work)

    observer = AsyncMock()
    scheduler = _scheduler(index, handler, state_store=state, committed_handler=observer)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    work = ShadowEvaluationWork(original, "ONE_MINUTE", 120, await _snapshot(pipeline))

    await scheduler.start()
    scheduler.enqueue_work(work)
    await analysis_started.wait()
    scheduler.replace_subscription_index(StreamSubscriptionIndex((replacement,)))
    release_analysis.set()
    await scheduler.join()
    await scheduler.stop()

    assert state.completed == set()
    observer.assert_not_awaited()
    assert scheduler.stale_work == 1


@pytest.mark.asyncio
async def test_category_owner_reassignment_does_not_deduplicate_the_same_close():
    original = _subscription(category_user_id=100, requirements=(("ONE_MINUTE", 1),))
    replacement = _subscription(category_user_id=200, requirements=(("ONE_MINUTE", 1),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    scheduler = _scheduler(StreamSubscriptionIndex((original,)), AsyncMock(), max_pending=2)

    first = scheduler.enqueue_work(ShadowEvaluationWork(original, "ONE_MINUTE", 60, snapshot))
    scheduler.replace_subscription_index(StreamSubscriptionIndex((replacement,)))
    second = scheduler.enqueue_work(ShadowEvaluationWork(replacement, "ONE_MINUTE", 60, snapshot))

    assert first.accepted == 1
    assert second.accepted == 1
    assert scheduler.pending_work == 2


@pytest.mark.asyncio
async def test_snapshot_is_immutable_uses_exact_as_of_boundary_and_excludes_future_candles():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 3, ("BTC-USD", "FIVE_MINUTE"): 1})
    for start in (0, 60, 120, 180, 240, 300, 360):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    pipeline.store.append(_candle(0, timeframe="FIVE_MINUTE"), recorded_at=NOW)

    snapshot = await _snapshot(
        pipeline,
        as_of_end=360,
        requirements={"ONE_MINUTE": 2, "FIVE_MINUTE": 1},
    )

    assert snapshot.ready is True
    assert [candle.start for candle in snapshot.candles_for("ONE_MINUTE", 2)] == [240, 300]
    assert [candle.start for candle in snapshot.candles_for("FIVE_MINUTE", 1)] == [0]
    pipeline.store.replace_history([_candle(360), _candle(420)], recorded_at=NOW)
    assert [candle.start for candle in snapshot.candles_for("ONE_MINUTE", 2)] == [240, 300]


@pytest.mark.asyncio
async def test_snapshot_fails_closed_for_gap_or_missing_latest_fully_closed_bucket():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2, ("BTC-USD", "FIVE_MINUTE"): 1})
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(120), recorded_at=NOW)
    pipeline.store.append(_candle(300, timeframe="FIVE_MINUTE"), recorded_at=NOW)
    pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=120)

    snapshot = await _snapshot(
        pipeline,
        as_of_end=600,
        requirements={"ONE_MINUTE": 2, "FIVE_MINUTE": 1},
    )

    assert snapshot.ready is False
    assert "ONE_MINUTE:gap" in snapshot.blocked_reasons
    assert "ONE_MINUTE:latest_closed_bucket_missing" in snapshot.blocked_reasons


@pytest.mark.asyncio
async def test_snapshot_uses_requested_lookback_instead_of_larger_global_store_requirement():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 5})
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(120), recorded_at=NOW)

    snapshot = await _snapshot(pipeline, as_of_end=180, requirements={"ONE_MINUTE": 2})

    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING
    assert snapshot.ready is True
    assert [candle.start for candle in snapshot.candles_for("ONE_MINUTE", 2)] == [60, 120]


@pytest.mark.asyncio
async def test_snapshot_requires_authoritative_empty_fill_for_sparse_no_trade_history():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2})
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(180), recorded_at=NOW)

    snapshot = await _snapshot(pipeline, as_of_end=240, requirements={"ONE_MINUTE": 2})

    assert snapshot.ready is False
    assert [candle.start for candle in snapshot.series[0].candles] == [180]
    assert "ONE_MINUTE:insufficient_history" in snapshot.blocked_reasons
    assert ("BTC-USD", "ONE_MINUTE") in pipeline.get_repair_requirements()


@pytest.mark.asyncio
async def test_snapshot_rejects_candle_reference_cardinality_above_memory_bound():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2_001})

    with pytest.raises(SnapshotCapacityError, match="capacity"):
        await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 2_001})


def test_subscription_index_counts_global_bot_product_routes():
    first = _subscription(bot_id=1, account_id=10, product_id="BTC-USD")
    second = _subscription(bot_id=2, account_id=20, product_id="BTC-USD")
    third = _subscription(bot_id=3, account_id=30, product_id="ETH-USD")

    assert StreamSubscriptionIndex((first, second, third)).route_count == 3


def test_subscription_index_max_merges_only_requirements_routed_by_fastest_close():
    first = _subscription(
        bot_id=1,
        account_id=10,
        requirements=(("ONE_MINUTE", 2), ("FIVE_MINUTE", 5)),
    )
    second = _subscription(
        bot_id=2,
        account_id=20,
        requirements=(("ONE_MINUTE", 3), ("FIVE_MINUTE", 2)),
    )
    slower = _subscription(
        bot_id=3,
        account_id=30,
        requirements=(("FIVE_MINUTE", 9),),
    )
    index = StreamSubscriptionIndex((first, second, slower))

    assert index.requirements_for_close("BTC-USD", "ONE_MINUTE") == {
        "ONE_MINUTE": 3,
        "FIVE_MINUTE": 5,
    }
    assert index.requirements_for_close("BTC-USD", "FIVE_MINUTE") == {"FIVE_MINUTE": 9}


@pytest.mark.asyncio
async def test_scheduler_preserves_fifo_per_route_with_multiple_workers():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    snapshots = [
        await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1}),
        await _snapshot(pipeline, as_of_end=180, requirements={"ONE_MINUTE": 1}),
    ]
    observed = []

    async def evaluate(work):
        if work.trigger_start == 60:
            await asyncio.sleep(0.01)
        observed.append(work.trigger_start)

    scheduler = _scheduler(index, evaluate, worker_count=2)
    await scheduler.start()
    reports = [
        scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", start, snapshot))
        for start, snapshot in zip((60, 120), snapshots)
    ]
    await scheduler.join()
    await scheduler.stop()

    assert [report.accepted for report in reports] == [1, 1]
    assert observed == [60, 120]


@pytest.mark.asyncio
async def test_scheduler_restores_committed_route_indicators_before_next_evaluation():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    snapshots = [
        await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1}),
        await _snapshot(pipeline, as_of_end=180, requirements={"ONE_MINUTE": 1}),
    ]
    observed = []

    async def evaluate(work):
        observed.append(work.previous_indicators)
        return ShadowEvaluationResult(
            route=work.shadow_route,
            candle_start=work.trigger_start,
            status="evaluated",
            action="hold",
            reason="conditions_not_met",
            evaluated_at=NOW,
            indicators={"ONE_MINUTE_RSI": 20 + len(observed)},
        )

    scheduler = _scheduler(index, evaluate, worker_count=1)
    await scheduler.start()
    scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshots[0]))
    await scheduler.join()
    scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 120, snapshots[1]))
    await scheduler.join()
    await scheduler.stop()

    assert observed == [None, {"ONE_MINUTE_RSI": 21}]


@pytest.mark.asyncio
async def test_scheduler_routes_same_pair_bots_by_exact_account_and_deduplicates_replay():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, category_user_id=100, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=2, account_id=20, category_user_id=100, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=3, account_id=30, category_user_id=200, requirements=(("ONE_MINUTE", 1),)),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    evaluated = []

    async def evaluate(work):
        evaluated.append((work.subscription.bot_id, work.subscription.account_id))

    state_store = FakeStateStore()
    scheduler = _scheduler(index, evaluate, state_store=state_store, worker_count=3)
    await scheduler.start()
    first = scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    replay = scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await scheduler.join()
    await scheduler.stop()

    assert first.accepted == 3
    assert replay.duplicates == 3
    assert sorted(evaluated) == [(1, 10), (2, 20), (3, 30)]
    assert sorted((route.bot_id, route.account_id) for route in state_store.claimed_routes) == [
        (1, 10),
        (2, 20),
        (3, 30),
    ]


@pytest.mark.asyncio
async def test_scheduler_routes_every_product_once_at_each_bots_fastest_close():
    multi_product = BotStreamSubscription(
        bot_id=1,
        account_id=10,
        category_user_id=100,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 1), ("ETH-USD", "FIVE_MINUTE", 1)),
        open_position_product_ids=(),
    )
    shared_btc = _subscription(bot_id=2, account_id=20, category_user_id=100, requirements=(("ONE_MINUTE", 1),))
    eth_fast = _subscription(
        bot_id=3,
        account_id=30,
        category_user_id=200,
        product_id="ETH-USD",
        requirements=(("ONE_MINUTE", 1),),
    )
    index = StreamSubscriptionIndex((multi_product, shared_btc, eth_fast))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(60, product_id="ETH-USD"), recorded_at=NOW)
    pipeline.store.append(_candle(0, timeframe="FIVE_MINUTE", product_id="ETH-USD"), recorded_at=NOW)
    btc_snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    eth_fast_snapshot = await _snapshot(
        pipeline,
        product_id="ETH-USD",
        as_of_end=120,
        requirements={"ONE_MINUTE": 1},
    )
    eth_slow_snapshot = await _snapshot(
        pipeline,
        product_id="ETH-USD",
        as_of_end=300,
        requirements={"FIVE_MINUTE": 1},
    )
    evaluated = []

    async def evaluate(work):
        evaluated.append((work.subscription.account_id, work.subscription.bot_id, work.snapshot.product_id))

    scheduler = _scheduler(index, evaluate)
    await scheduler.start()
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, btc_snapshot)
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, eth_fast_snapshot)
    scheduler.enqueue_snapshot("FIVE_MINUTE", 0, eth_slow_snapshot)
    await scheduler.join()
    await scheduler.stop()

    assert sorted(evaluated) == [
        (10, 1, "BTC-USD"),
        (10, 1, "ETH-USD"),
        (20, 2, "BTC-USD"),
        (30, 3, "ETH-USD"),
    ]


@pytest.mark.asyncio
async def test_scheduler_does_not_route_a_slower_publication_when_bot_fastest_close_is_one_minute():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1), ("FIVE_MINUTE", 1)))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (240, 300):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    pipeline.store.append(_candle(0, timeframe="FIVE_MINUTE"), recorded_at=NOW)
    snapshot = await _snapshot(
        pipeline,
        as_of_end=360,
        requirements={"ONE_MINUTE": 1, "FIVE_MINUTE": 1},
    )
    scheduler = _scheduler(index, AsyncMock())

    report = scheduler.enqueue_snapshot("FIVE_MINUTE", 0, snapshot)

    assert report.accepted == 0
    assert scheduler.pending_work == 0


def test_scheduler_global_route_and_pending_caps_fail_closed():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=2, account_id=20, requirements=(("ONE_MINUTE", 1),)),
    )
    index = StreamSubscriptionIndex(subscriptions)
    with pytest.raises(SchedulerCapacityError, match="route"):
        _scheduler(index, AsyncMock(), max_routes=1)


@pytest.mark.asyncio
async def test_scheduler_pending_overflow_is_counted_without_unbounded_storage():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=2, account_id=20, requirements=(("ONE_MINUTE", 1),)),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    scheduler = _scheduler(index, AsyncMock(), max_pending=1)

    report = scheduler.enqueue_work(*(
        ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
        for subscription in subscriptions
    ))

    assert report.accepted == 1
    assert report.overflowed == 1
    assert report.deferred == (
        ShadowEvaluationWork(subscriptions[1], "ONE_MINUTE", 60, snapshot),
    )
    assert scheduler.pending_work == 1
    assert scheduler.overflowed_work == 1


@pytest.mark.asyncio
async def test_scheduler_per_account_capacity_preserves_other_accounts_and_deferred_work_retries():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=2, account_id=10, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=3, account_id=20, requirements=(("ONE_MINUTE", 1),)),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    evaluated = []

    async def evaluate(work):
        evaluated.append((work.subscription.account_id, work.subscription.bot_id))

    scheduler = _scheduler(index, evaluate, max_pending=3, max_pending_per_account=1)
    await scheduler.start()
    first = scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await scheduler.join()
    retry = scheduler.enqueue_work(*first.deferred)
    await scheduler.join()
    await scheduler.stop()

    assert first.accepted == 2
    assert first.overflowed == 1
    assert [(work.subscription.account_id, work.subscription.bot_id) for work in first.deferred] == [(10, 2)]
    assert retry.accepted == 1
    assert sorted(evaluated) == [(10, 1), (10, 2), (20, 3)]


@pytest.mark.asyncio
async def test_scheduler_deferred_route_prevents_newer_close_from_overtaking_oldest_work():
    blocker = _subscription(bot_id=1, account_id=10, product_id="ETH-USD", requirements=(("ONE_MINUTE", 1),))
    ordered = _subscription(bot_id=2, account_id=20, requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((blocker, ordered))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60, product_id="ETH-USD"), recorded_at=NOW)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(120), recorded_at=NOW)
    blocker_snapshot = await _snapshot(
        pipeline,
        product_id="ETH-USD",
        as_of_end=120,
        requirements={"ONE_MINUTE": 1},
    )
    old_snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    new_snapshot = await _snapshot(pipeline, as_of_end=180, requirements={"ONE_MINUTE": 1})
    evaluated = []

    async def evaluate(work):
        evaluated.append((work.snapshot.product_id, work.trigger_start))

    scheduler = _scheduler(index, evaluate, max_pending=1)
    scheduler.enqueue_work(ShadowEvaluationWork(blocker, "ONE_MINUTE", 60, blocker_snapshot))
    old = ShadowEvaluationWork(ordered, "ONE_MINUTE", 60, old_snapshot)
    newer = ShadowEvaluationWork(ordered, "ONE_MINUTE", 120, new_snapshot)
    first_deferred = scheduler.enqueue_work(old)
    newer_deferred = scheduler.enqueue_work(newer)
    await scheduler.start()
    await scheduler.join()

    old_retry = scheduler.enqueue_work(*first_deferred.deferred)
    still_deferred = scheduler.enqueue_work(*newer_deferred.deferred)
    await scheduler.join()
    new_retry = scheduler.enqueue_work(*still_deferred.deferred)
    await scheduler.join()
    await scheduler.stop()

    assert first_deferred.deferred == (old,)
    assert newer_deferred.deferred == (newer,)
    assert old_retry.accepted == 1
    assert still_deferred.accepted == 0
    assert new_retry.accepted == 1
    assert evaluated == [("ETH-USD", 60), ("BTC-USD", 60), ("BTC-USD", 120)]


@pytest.mark.asyncio
async def test_scheduler_stop_returns_exact_queued_and_inflight_work_for_replay():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=2, account_id=20, requirements=(("ONE_MINUTE", 1),)),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    handler_started = asyncio.Event()

    async def blocked_handler(_work):
        handler_started.set()
        await asyncio.Event().wait()

    scheduler = _scheduler(index, blocked_handler, worker_count=1)
    works = tuple(
        ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
        for subscription in subscriptions
    )
    await scheduler.start()
    scheduler.enqueue_work(*works)
    await handler_started.wait()

    drained = await scheduler.stop()
    await asyncio.wait_for(scheduler.join(), timeout=0.1)

    assert set(drained) == set(works)
    assert scheduler.pending_work == 0
    assert scheduler.account_in_flight(10) == 0
    assert scheduler.account_in_flight(20) == 0
    assert scheduler.cancelled_work == 1
    assert scheduler.worker_restarts == 0
    assert scheduler.worker_telemetry()["workers_alive"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ("cancelled", "exception"))
async def test_scheduler_restarts_unexpectedly_exited_worker_and_keeps_draining(exit_kind, caplog):
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), worker_count=1, max_attempts=1)
    original_worker = scheduler.run_worker
    starts = 0

    async def fail_once(worker_id):
        nonlocal starts
        starts += 1
        if starts == 1:
            if exit_kind == "cancelled":
                raise asyncio.CancelledError
            raise RuntimeError("worker crashed")
        await original_worker(worker_id)

    scheduler.run_worker = fail_once
    await scheduler.start()
    try:
        scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot))
        await asyncio.wait_for(scheduler.join(), timeout=0.5)

        assert starts == 2
        assert scheduler.worker_restarts == 1
        assert scheduler.completed_work == 1
        assert scheduler.pending_work == 0
        assert "exited unexpectedly" in caplog.text
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_stop_does_not_respawn_workers():
    index = StreamSubscriptionIndex((_subscription(requirements=(("ONE_MINUTE", 1),)),))
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), worker_count=2)

    await scheduler.start()
    try:
        assert scheduler.worker_telemetry()["workers_alive"] == 2
        await scheduler.stop()
        await asyncio.sleep(0)

        assert scheduler.worker_restarts == 0
        assert scheduler.worker_telemetry()["workers_alive"] == 0
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_bounds_repeated_worker_restarts_and_marks_worker_unhealthy(monkeypatch, caplog):
    monkeypatch.setattr("app.market_stream.evaluation_scheduler.WORKER_RESTART_BASE_DELAY_SECONDS", 0.02, raising=False)
    monkeypatch.setattr("app.market_stream.evaluation_scheduler.MAX_WORKER_RESTARTS_PER_WINDOW", 3, raising=False)
    index = StreamSubscriptionIndex((_subscription(requirements=(("ONE_MINUTE", 1),)),))
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), worker_count=1)
    starts = 0
    start_times = []

    async def failing_worker(_worker_id):
        nonlocal starts
        starts += 1
        start_times.append(asyncio.get_running_loop().time())
        raise RuntimeError("persistent worker failure")

    scheduler.run_worker = failing_worker
    heartbeat = asyncio.Event()
    caplog.set_level(40, "app.market_stream.evaluation_scheduler")

    async def pulse_event_loop():
        await asyncio.sleep(0)
        heartbeat.set()

    await scheduler.start()
    try:
        pulse = asyncio.create_task(pulse_event_loop())
        await asyncio.wait_for(heartbeat.wait(), timeout=0.1)
        deadline = asyncio.get_running_loop().time() + 1.0
        while not scheduler.worker_telemetry().get("worker_restart_limit_reached", False):
            if asyncio.get_running_loop().time() >= deadline:
                pytest.fail("worker restart limit was not surfaced")
            await asyncio.sleep(0.005)

        assert starts == 4
        telemetry = scheduler.worker_telemetry()
        assert telemetry["worker_restarts"] == 3
        assert telemetry["workers_unhealthy"] == 1
        assert telemetry["workers_restarting"] == 1
        assert telemetry["workers_alive"] == 0
        assert "respawning disabled" in caplog.text.lower()
        restart_intervals = [later - earlier for earlier, later in zip(start_times, start_times[1:])]
        assert restart_intervals[1] >= restart_intervals[0] * 1.5
        assert restart_intervals[2] >= restart_intervals[1] * 1.5
        assert await scheduler.start() is False

        await scheduler.stop()
        stopped_starts = starts
        await asyncio.sleep(0.05)

        assert starts == stopped_starts
        assert scheduler.worker_telemetry()["workers_alive"] == 0
        await pulse
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_revives_worker_after_restart_limit_probation(monkeypatch):
    monkeypatch.setattr("app.market_stream.evaluation_scheduler.WORKER_RESTART_BASE_DELAY_SECONDS", 0.02, raising=False)
    monkeypatch.setattr("app.market_stream.evaluation_scheduler.MAX_WORKER_RESTARTS_PER_WINDOW", 3, raising=False)
    monkeypatch.setattr("app.market_stream.evaluation_scheduler.WORKER_REVIVAL_DELAY_SECONDS", 0.05, raising=False)
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), worker_count=1)
    original_worker = scheduler.run_worker
    failing = True
    starts = 0

    async def flaky_worker(worker_id):
        nonlocal starts
        starts += 1
        if failing:
            raise RuntimeError("persistent worker failure")
        await original_worker(worker_id)

    scheduler.run_worker = flaky_worker
    await scheduler.start()
    try:
        deadline = asyncio.get_running_loop().time() + 1.0
        while not scheduler.worker_telemetry().get("worker_restart_limit_reached", False):
            if asyncio.get_running_loop().time() >= deadline:
                pytest.fail("worker restart limit was not surfaced")
            await asyncio.sleep(0.005)
        assert scheduler.worker_telemetry()["workers_alive"] == 0

        failing = False
        deadline = asyncio.get_running_loop().time() + 1.0
        while scheduler.worker_telemetry()["workers_alive"] != 1:
            if asyncio.get_running_loop().time() >= deadline:
                pytest.fail("worker was not revived after its restart-limit probation")
            await asyncio.sleep(0.005)

        assert scheduler.worker_telemetry()["workers_unhealthy"] == 0
        scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot))
        await asyncio.wait_for(scheduler.join(), timeout=0.5)
        assert scheduler.completed_work == 1
        assert scheduler.pending_work == 0
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_stop_cancels_pending_worker_restart(monkeypatch):
    monkeypatch.setattr("app.market_stream.evaluation_scheduler.WORKER_RESTART_BASE_DELAY_SECONDS", 0.2, raising=False)
    index = StreamSubscriptionIndex((_subscription(requirements=(("ONE_MINUTE", 1),)),))
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), worker_count=1)
    failure_reported = asyncio.Event()
    starts = 0

    async def failing_worker(_worker_id):
        nonlocal starts
        starts += 1
        failure_reported.set()
        raise RuntimeError("worker failed once")

    scheduler.run_worker = failing_worker
    await scheduler.start()
    try:
        await asyncio.wait_for(failure_reported.wait(), timeout=0.1)
        for _ in range(10):
            if scheduler.worker_telemetry().get("workers_restarting") == 1:
                break
            await asyncio.sleep(0)

        assert scheduler.worker_telemetry().get("workers_restarting") == 1
        await scheduler.stop()
        await asyncio.sleep(0.25)

        assert starts == 1
        assert scheduler.worker_restarts == 0
        assert scheduler.worker_telemetry()["workers_alive"] == 0
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_serializes_restart_until_stopping_workers_finish():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    handler_started = asyncio.Event()
    release_started = asyncio.Event()
    allow_release = asyncio.Event()

    class BlockingReleaseStateStore(FakeStateStore):
        async def release_claim(self, claim):
            release_started.set()
            await allow_release.wait()
            return await super().release_claim(claim)

    async def blocked_handler(_work):
        handler_started.set()
        await asyncio.Event().wait()

    scheduler = _scheduler(index, blocked_handler, state_store=BlockingReleaseStateStore())
    await scheduler.start()
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await handler_started.wait()

    stopping = asyncio.create_task(scheduler.stop())
    await release_started.wait()
    restarting = asyncio.create_task(scheduler.start())
    await asyncio.sleep(0)

    assert restarting.done() is False
    allow_release.set()
    assert await stopping
    assert await restarting is True
    await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_waits_for_cancel_cleanup_before_restarting_work():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    handler_started = asyncio.Event()
    cleanup_started = asyncio.Event()
    allow_cleanup = asyncio.Event()
    child_finished = asyncio.Event()
    calls = 0
    active = 0
    peak_active = 0

    async def handler(work):
        nonlocal calls, active, peak_active
        calls += 1
        active += 1
        peak_active = max(peak_active, active)
        try:
            if calls == 1:
                handler_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cleanup_started.set()
                    await allow_cleanup.wait()
                    child_finished.set()
                    raise
            assert child_finished.is_set()
            return _result(work)
        finally:
            active -= 1

    scheduler = _scheduler(index, handler, worker_count=1, max_attempts=1)
    await scheduler.start()
    work = ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
    scheduler.enqueue_work(work)
    try:
        await handler_started.wait()
        scheduler._tasks[0].cancel()
        await cleanup_started.wait()

        during_cleanup = scheduler.worker_telemetry()
        assert during_cleanup["workers_alive"] == 1
        assert during_cleanup["workers_cancelling"] == 1
        assert during_cleanup["worker_restarts"] == 0
        assert during_cleanup["oldest_active_age"] > 0
        assert await scheduler.start() is False
        assert calls == 1

        allow_cleanup.set()
        await asyncio.wait_for(scheduler.join(), timeout=1.0)

        assert child_finished.is_set()
        assert calls == 2
        assert peak_active == 1
        assert scheduler.worker_restarts == 1
        assert scheduler.cancelled_work == 1
        assert scheduler.completed_work == 1
        assert scheduler.pending_work == 0
        assert scheduler.account_in_flight(10) == 0
    finally:
        allow_cleanup.set()
        await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_has_fixed_concurrency_and_finite_timeout_retries():
    subscriptions = tuple(
        _subscription(bot_id=bot_id, account_id=bot_id + 100, requirements=(("ONE_MINUTE", 1),))
        for bot_id in range(1, 6)
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    active = 0
    peak = 0
    calls = {}

    async def evaluate(work):
        nonlocal active, peak
        calls[work.subscription.bot_id] = calls.get(work.subscription.bot_id, 0) + 1
        active += 1
        peak = max(peak, active)
        try:
            if work.subscription.bot_id == 1:
                await asyncio.Event().wait()
            await asyncio.sleep(0.005)
        finally:
            active -= 1

    scheduler = _scheduler(
        index,
        evaluate,
        worker_count=2,
        work_timeout_seconds=0.02,
        max_attempts=2,
        retry_delay_seconds=0,
    )
    await scheduler.start()
    scheduler.enqueue_work(*(
        ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
        for subscription in subscriptions
    ))
    await scheduler.join()
    await scheduler.stop()

    assert peak <= 2
    assert calls[1] == 2
    assert scheduler.timed_out_work == 1
    assert scheduler.failed_work == 1
    assert scheduler.completed_work == 4
    assert scheduler.pending_work == 0


@pytest.mark.asyncio
async def test_scheduler_redis_timeout_fails_without_invoking_analysis():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    state_store = AsyncMock()
    state_store.pending_lease_ms = 30_000

    async def blocked_claim(*_args, **_kwargs):
        await asyncio.Event().wait()

    state_store.claim_route.side_effect = blocked_claim
    handler = AsyncMock()
    scheduler = _scheduler(
        index,
        handler,
        state_store=state_store,
        redis_timeout_seconds=0.01,
        max_attempts=2,
        retry_delay_seconds=0,
    )
    await scheduler.start()
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await scheduler.join()
    await scheduler.stop()

    handler.assert_not_awaited()
    assert state_store.claim_route.await_count == 2
    assert scheduler.timed_out_work == 1
    assert scheduler.failed_work == 1


@pytest.mark.asyncio
async def test_scheduler_resumes_claim_when_redis_executes_but_first_reply_times_out():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})

    class LostReplyStateStore(FakeStateStore):
        def __init__(self):
            super().__init__()
            self.first_reply = True

        async def claim_route(self, route, candle_start, *, token=None):
            claim = await super().claim_route(route, candle_start, token=token)
            if self.first_reply:
                self.first_reply = False
                await asyncio.Event().wait()
            return claim

    state_store = LostReplyStateStore()
    handler = AsyncMock(return_value=None)
    scheduler = _scheduler(
        index,
        handler,
        state_store=state_store,
        redis_timeout_seconds=0.01,
        max_attempts=2,
        retry_delay_seconds=0,
    )
    await scheduler.start()
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await scheduler.join()
    await scheduler.stop()

    handler.assert_awaited_once()
    assert len(set(state_store.claim_tokens)) == 1
    assert scheduler.completed_work == 1
    assert scheduler.failed_work == 0


@pytest.mark.asyncio
async def test_scheduler_uses_durable_state_to_deduplicate_replay_after_completion():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    handler = AsyncMock(return_value=None)
    scheduler = _scheduler(index, handler)
    await scheduler.start()

    scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await scheduler.join()
    replay = scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await scheduler.join()
    await scheduler.stop()

    assert replay.accepted == 1
    assert handler.await_count == 1
    assert scheduler.deduplicated_work == 1


@pytest.mark.asyncio
async def test_scheduler_notifies_terminal_work_after_commit_and_deduplicated_replay():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    terminal = AsyncMock()
    scheduler = _scheduler(index, AsyncMock(), terminal_handler=terminal)
    work = ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
    await scheduler.start()

    scheduler.enqueue_work(work)
    await scheduler.join()
    terminal.assert_awaited_once_with(work, "completed")
    terminal.reset_mock()
    scheduler.enqueue_work(work)
    await scheduler.join()
    await scheduler.stop()

    terminal.assert_awaited_once_with(work, "deduplicated")


@pytest.mark.asyncio
async def test_failed_terminal_handoff_retains_only_its_exact_account_capacity():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, product_id="BTC-USD", requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=2, account_id=10, product_id="ETH-USD", requirements=(("ONE_MINUTE", 1),)),
        _subscription(bot_id=3, account_id=20, product_id="SOL-USD", requirements=(("ONE_MINUTE", 1),)),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    works = []
    for subscription in subscriptions:
        candle = _candle(60, product_id=subscription.requirements[0][0])
        pipeline.store.append(candle, recorded_at=NOW)
        snapshot = await _snapshot(
            pipeline,
            product_id=candle.product_id,
            as_of_end=120,
            requirements={"ONE_MINUTE": 1},
        )
        works.append(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot))
    scheduler = _scheduler(
        index,
        AsyncMock(),
        terminal_handler=AsyncMock(side_effect=RuntimeError("redis unavailable")),
        max_pending=3,
        max_pending_per_account=1,
    )
    await scheduler.start()

    assert scheduler.enqueue_work(works[0]).accepted == 1
    await scheduler.join()
    same_account = scheduler.enqueue_work(works[1])
    other_account = scheduler.enqueue_work(works[2])

    assert same_account.overflowed == 1
    assert other_account.accepted == 1
    scheduler.release_terminal_recovery(10)
    assert scheduler.enqueue_work(works[1]).accepted == 1
    await scheduler.join()
    await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_leaves_failed_work_unacknowledged_for_durable_replay():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    terminal = AsyncMock()
    scheduler = _scheduler(
        index,
        AsyncMock(side_effect=RuntimeError("evaluation failed")),
        terminal_handler=terminal,
        max_attempts=1,
    )
    await scheduler.start()

    scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot))
    await scheduler.join()
    await scheduler.stop()

    terminal.assert_awaited_once()
    assert terminal.await_args.args[1] == "failed"
    assert scheduler.failed_work == 1


@pytest.mark.asyncio
async def test_terminal_handler_error_does_not_stop_later_work():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(120), recorded_at=NOW)
    first = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    second = await _snapshot(pipeline, as_of_end=180, requirements={"ONE_MINUTE": 1})
    terminal = AsyncMock(side_effect=[RuntimeError("ack failed"), None])
    scheduler = _scheduler(
        index,
        AsyncMock(side_effect=_result),
        terminal_handler=terminal,
        worker_count=1,
    )
    await scheduler.start()

    scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, first))
    await scheduler.join()
    scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 120, second))
    await scheduler.join()
    await scheduler.stop()

    assert scheduler.completed_work == 2
    assert terminal.await_count == 2


@pytest.mark.asyncio
async def test_newer_close_for_same_route_stales_older_queued_work():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    older = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    newer = await _snapshot(pipeline, as_of_end=240, requirements={"ONE_MINUTE": 1})
    handler = AsyncMock(side_effect=_result)
    scheduler = _scheduler(index, handler, worker_count=1)

    assert scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, older)).accepted == 1
    assert scheduler.enqueue_work(ShadowEvaluationWork(subscription, "ONE_MINUTE", 180, newer)).accepted == 1
    await scheduler.start()
    await scheduler.join()
    await scheduler.stop()

    assert handler.await_count == 1
    assert handler.await_args.args[0].trigger_start == 180
    assert scheduler.stale_work == 1
    assert scheduler.completed_work == 1


@pytest.mark.asyncio
async def test_scheduler_superseded_deferred_head_releases_current_work():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (0, 60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    work = {
        start: ShadowEvaluationWork(
            subscription, "ONE_MINUTE", start,
            await _snapshot(pipeline, as_of_end=start + 60, requirements={"ONE_MINUTE": 1}),
        )
        for start in (0, 60, 120, 180)
    }
    handler = AsyncMock(side_effect=_result)
    scheduler = _scheduler(index, handler, worker_count=1, max_pending=1)
    assert scheduler.enqueue_work(work[0]).accepted == 1
    assert scheduler.enqueue_work(work[60]).deferred == (work[60],)
    assert scheduler.enqueue_work(work[120]).deferred == (work[120],)
    assert scheduler.enqueue_work(work[180]).deferred == (work[180],)

    await scheduler.start()
    try:
        await scheduler.join()
        assert scheduler.enqueue_work(work[60]).superseded == (work[60],)
        assert scheduler.enqueue_work(work[120]).accepted == 1
        await scheduler.join()
        assert scheduler.enqueue_work(work[180]).accepted == 1
        await scheduler.join()
    finally:
        await scheduler.stop()

    assert [invocation.args[0].trigger_start for invocation in handler.await_args_list] == [120, 180]
    assert scheduler.stale_work == 2


@pytest.mark.asyncio
async def test_scheduler_forget_deferred_start_preserves_other_scopes():
    subscriptions = tuple(
        _subscription(bot_id=bot_id, account_id=account_id, category_user_id=user_id,
                      requirements=(("ONE_MINUTE", 1),))
        for bot_id, account_id, user_id in ((1, 10, 100), (2, 20, 100), (3, 30, 200))
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (0, 60, 120):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    snapshots = {
        start: await _snapshot(pipeline, as_of_end=start + 60, requirements={"ONE_MINUTE": 1})
        for start in (0, 60, 120)
    }
    scheduler = _scheduler(index, AsyncMock(side_effect=_result), worker_count=1, max_pending=1)
    assert scheduler.enqueue_work(ShadowEvaluationWork(subscriptions[0], "ONE_MINUTE", 0, snapshots[0])).accepted == 1
    deferred = tuple(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshots[60])
                     for subscription in subscriptions)
    assert scheduler.enqueue_work(*deferred).deferred == deferred
    await scheduler.start()
    try:
        await scheduler.join()
        assert scheduler.forget_deferred_start(deferred[0].route_key, 120) is False
        assert scheduler.forget_deferred_start(deferred[0].route_key, 60) is True
        assert scheduler.forget_deferred_start(deferred[0].route_key, 60) is False
        current = tuple(ShadowEvaluationWork(subscription, "ONE_MINUTE", 120, snapshots[120])
                        for subscription in subscriptions)
        assert scheduler.enqueue_work(current[0]).accepted == 1
        await scheduler.join()
        assert scheduler.enqueue_work(*current[1:]).deferred == current[1:]
    finally:
        await scheduler.stop()


@pytest.mark.asyncio
async def test_observe_latest_work_scopes_watermarks_without_admission():
    subscriptions = tuple(
        _subscription(bot_id=bot_id, account_id=account_id, category_user_id=user_id,
                      requirements=(("ONE_MINUTE", 1),))
        for bot_id, account_id, user_id in ((1, 10, 100), (2, 20, 100), (3, 30, 200))
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    snapshots = {
        start: await _snapshot(pipeline, as_of_end=start + 60, requirements={"ONE_MINUTE": 1})
        for start in (60, 120, 180)
    }
    scheduler = _scheduler(index, AsyncMock(side_effect=_result))
    oldest = tuple(ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshots[60])
                   for subscription in subscriptions)
    scheduler.observe_latest_work(ShadowEvaluationWork(subscriptions[0], "ONE_MINUTE", 180, snapshots[180]))
    scheduler.observe_latest_work(oldest[0])
    assert scheduler.pending_work == 0
    assert scheduler.enqueue_work(oldest[0]).superseded == (oldest[0],)
    assert scheduler.enqueue_work(*oldest[1:]).accepted == 2
    previous = ShadowEvaluationWork(subscriptions[0], "ONE_MINUTE", 120, snapshots[120])
    assert scheduler.enqueue_work(previous).accepted == 1
    unknown = _subscription(bot_id=4, account_id=40, requirements=(("ONE_MINUTE", 1),))
    with pytest.raises(ValueError, match="stale or unknown"):
        scheduler.observe_latest_work(ShadowEvaluationWork(unknown, "ONE_MINUTE", 180, snapshots[180]))
    await scheduler.stop()


@pytest.mark.asyncio
async def test_scheduler_rejects_queued_work_after_subscription_identity_changes():
    original = _subscription(bot_id=1, account_id=10, category_user_id=100, requirements=(("ONE_MINUTE", 1),))
    moved = _subscription(bot_id=1, account_id=20, category_user_id=100, requirements=(("ONE_MINUTE", 1),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(StreamSubscriptionIndex((original,)).requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    state_store = FakeStateStore()
    handler = AsyncMock(return_value=None)
    scheduler = _scheduler(StreamSubscriptionIndex((original,)), handler, state_store=state_store)
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)

    scheduler.replace_subscription_index(StreamSubscriptionIndex((moved,)))
    await scheduler.start()
    await scheduler.join()
    await scheduler.stop()

    handler.assert_not_awaited()
    assert state_store.claimed_routes == []
    assert scheduler.stale_work == 1


@pytest.mark.parametrize("replacement_scope", [(20, 100), (10, 200), (None, None)])
@pytest.mark.asyncio
async def test_scheduler_rechecks_subscription_after_awaited_claim_before_handler(replacement_scope):
    original = _subscription(bot_id=1, account_id=10, category_user_id=100, requirements=(("ONE_MINUTE", 1),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(StreamSubscriptionIndex((original,)).requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    snapshot = await _snapshot(pipeline, as_of_end=120, requirements={"ONE_MINUTE": 1})
    claim_started = asyncio.Event()
    allow_claim = asyncio.Event()

    class BlockingStateStore(FakeStateStore):
        async def claim_route(self, route, candle_start, *, token=None):
            claim_started.set()
            await allow_claim.wait()
            return await super().claim_route(route, candle_start, token=token)

    state_store = BlockingStateStore()
    handler = AsyncMock(return_value=None)
    scheduler = _scheduler(StreamSubscriptionIndex((original,)), handler, state_store=state_store)
    await scheduler.start()
    scheduler.enqueue_snapshot("ONE_MINUTE", 60, snapshot)
    await claim_started.wait()
    account_id, category_user_id = replacement_scope
    replacement = () if account_id is None else (
        _subscription(
            bot_id=1,
            account_id=account_id,
            category_user_id=category_user_id,
            requirements=(("ONE_MINUTE", 1),),
        ),
    )

    scheduler.replace_subscription_index(StreamSubscriptionIndex(replacement))
    allow_claim.set()
    await scheduler.join()
    await scheduler.stop()

    handler.assert_not_awaited()
    assert state_store.active == {}
    assert state_store.completed == set()
    assert scheduler.stale_work == 1
    assert scheduler.pending_work == 0


def test_work_rejects_subscription_snapshot_or_trigger_scope_mismatch():
    subscription = _subscription(requirements=(("ONE_MINUTE", 1),))
    other_product = _subscription(product_id="ETH-USD", requirements=(("ONE_MINUTE", 1),))
    from app.market_stream.models import AsOfCandleSnapshot, AsOfCandleSeries

    snapshot = AsOfCandleSnapshot(
        product_id="BTC-USD",
        as_of_end=120,
        series=(AsOfCandleSeries("ONE_MINUTE", 1, ProductStreamState.HEALTHY, (_candle(60),)),),
        blocked_reasons=(),
    )

    with pytest.raises(ValueError, match="product"):
        ShadowEvaluationWork(other_product, "ONE_MINUTE", 60, snapshot)
    with pytest.raises(ValueError, match="fastest"):
        ShadowEvaluationWork(subscription, "FIVE_MINUTE", 0, snapshot)


def test_ready_snapshot_cannot_hide_degraded_or_incomplete_series():
    from app.market_stream.models import AsOfCandleSnapshot, AsOfCandleSeries

    with pytest.raises(ValueError, match="ready snapshot"):
        AsOfCandleSnapshot(
            product_id="BTC-USD",
            as_of_end=120,
            series=(AsOfCandleSeries("ONE_MINUTE", 1, ProductStreamState.GAP, (_candle(60),)),),
            blocked_reasons=(),
        )
    incomplete = AsOfCandleSnapshot(
        product_id="BTC-USD",
        as_of_end=120,
        series=(AsOfCandleSeries("ONE_MINUTE", 2, ProductStreamState.WARMING, (_candle(60),)),),
        blocked_reasons=("ONE_MINUTE:warming", "ONE_MINUTE:insufficient_history"),
    )
    with pytest.raises(ValueError, match="does not contain"):
        incomplete.candles_for("ONE_MINUTE", 2)
