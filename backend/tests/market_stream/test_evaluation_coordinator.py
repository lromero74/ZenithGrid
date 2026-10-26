import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.close_capture import ShadowCloseCaptureWriter
from app.market_stream.evaluation_coordinator import ShadowCaptureReport, ShadowEvaluationCoordinator
from app.market_stream.bot_telemetry import StreamBotTelemetryStore
from app.market_stream.evaluation_scheduler import SchedulerCapacityError, ShadowEvaluationWork
from app.market_stream.models import ClosedCandle
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.shadow_state import ShadowClaim, ShadowEvaluationResult, ShadowRoute
from app.market_stream.shadow_work_journal import ShadowPendingWork, ShadowReserveResult
from app.market_stream.subscriptions import (
    BotStreamSubscription,
    StreamSubscriptionIndex,
    subscription_fingerprint,
)


NOW = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)


def _subscription(bot_id=1, account_id=10, category_user_id=100, product_id="BTC-USD"):
    return BotStreamSubscription(
        bot_id=bot_id,
        account_id=account_id,
        category_user_id=category_user_id,
        strategy_type="indicator_based",
        requirements=((product_id, "ONE_MINUTE", 1),),
        open_position_product_ids=(),
    )


def _candle(start=60, product_id="BTC-USD"):
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    )


def _five_minute_candle(start=0, product_id="BTC-USD"):
    return ClosedCandle(
        product_id=product_id,
        timeframe="FIVE_MINUTE",
        start=start,
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("5"),
        trade_count=5,
    )


class FakeStateStore:
    pending_lease_ms = 30_000

    def __init__(self):
        self.completed = set()
        self.results = {}

    async def claim_route(self, route, candle_start, *, token=None):
        key = (route, candle_start)
        if key in self.completed:
            return None
        return ShadowClaim(route, candle_start, token)

    async def commit_result(self, claim, result):
        self.completed.add((claim.route, claim.candle_start))
        self.results[(claim.route, claim.candle_start)] = result
        return True

    async def load_previous_indicators(self, _route):
        return None

    async def load_committed_result(self, route, candle_start):
        return self.results.get((route, candle_start))

    async def release_claim(self, _claim):
        return True


class FakeTelemetryRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.expiry = ex


class HangingTelemetryRedis(FakeTelemetryRedis):
    async def set(self, key, value, ex=None):
        await asyncio.Event().wait()


class FakeJournal:
    def __init__(self, pending=()):
        self.pending = {}
        self.reserve_many_calls = []
        self.usage_calls = 0
        self.acknowledge_conflicts = 0
        for work in pending:
            self.pending.setdefault(work.route.account_id, {})[work.work_field] = work

    async def reserve(self, work):
        records = self.pending.setdefault(work.route.account_id, {})
        created = work.work_field not in records
        records.setdefault(work.work_field, work)
        return created

    async def reserve_many(self, works):
        self.reserve_many_calls.append(works)
        reserved = sum([await self.reserve(work) for work in works])
        return ShadowReserveResult(reserved, ())

    async def acknowledge(self, work):
        records = self.pending.get(work.route.account_id, {})
        removed = records.pop(work.work_field, None) is not None
        if not records:
            self.pending.pop(work.route.account_id, None)
        return removed

    async def load_account(self, account_id):
        return tuple(self.pending.get(account_id, {}).values())

    async def pending_account_ids(self):
        return tuple(sorted(self.pending))

    async def usage(self, *, max_accounts):
        from app.market_stream.shadow_work_journal import ShadowJournalUsage
        assert max_accounts == 5_000
        self.usage_calls += 1
        return ShadowJournalUsage(
            account_count=len(self.pending),
            pending_work=sum(len(records) for records in self.pending.values()),
            memory_bytes=512,
        )


class FingerprintCheckingJournal(FakeJournal):
    async def acknowledge(self, work):
        stored = self.pending.get(work.route.account_id, {}).get(work.work_field)
        if stored is not None and stored != work:
            raise ValueError("stored shadow work conflicts with the acknowledgement scope")
        return await super().acknowledge(work)


class FailOnceAcknowledgeJournal(FakeJournal):
    def __init__(self, pending=()):
        super().__init__(pending)
        self.acknowledge_failures = 1

    async def acknowledge(self, work):
        if self.acknowledge_failures:
            self.acknowledge_failures -= 1
            raise RuntimeError("redis unavailable")
        return await super().acknowledge(work)


class HangOnceAcknowledgeJournal(FakeJournal):
    def __init__(self, pending=()):
        super().__init__(pending)
        self.hang_once = True

    async def acknowledge(self, work):
        if self.hang_once:
            self.hang_once = False
            await asyncio.Event().wait()
        return await super().acknowledge(work)


class HangManyAcknowledgeJournal(FakeJournal):
    def __init__(self, hang_count, pending=()):
        super().__init__(pending)
        self.hang_count = hang_count

    async def acknowledge(self, work):
        if self.hang_count:
            self.hang_count -= 1
            await asyncio.Event().wait()
        return await super().acknowledge(work)


class FailSecondAccountReservationOnceJournal(FakeJournal):
    def __init__(self):
        super().__init__()
        self.reserve_attempts = 0
        self.failed = False

    async def reserve_many(self, works):
        self.reserve_attempts += 1
        if self.reserve_attempts == 2 and not self.failed:
            self.failed = True
            raise TimeoutError("redis response delayed")
        return await super().reserve_many(works)


class ConflictFirstReservationJournal(FakeJournal):
    """Reports the first item of any multi-item reserve_many batch as a
    stored-payload conflict (leaving it unreserved and untouched) while still
    reserving the remaining items -- models a real Redis conflict response
    without poisoning the rest of the batch."""

    async def reserve_many(self, works):
        self.reserve_many_calls.append(works)
        conflicting, *rest = works
        reserved = sum([await self.reserve(work) for work in rest])
        return ShadowReserveResult(reserved, (conflicting,))


def _result(work):
    return ShadowEvaluationResult(
        route=work.shadow_route,
        candle_start=work.trigger_start,
        status="evaluated",
        action="hold",
        reason="conditions_not_met",
        evaluated_at=NOW,
    )


@pytest.mark.asyncio
async def test_coordinator_telemetry_exposes_worker_supervision_state():
    index = StreamSubscriptionIndex((_subscription(),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        AsyncMock(side_effect=_result),
        worker_count=2,
    )
    await coordinator.start()
    await asyncio.sleep(0)

    telemetry = await coordinator.telemetry()
    await coordinator.stop()

    assert telemetry["workers_alive"] == 2
    assert telemetry["workers_cancelling"] == 0
    assert telemetry["workers_restarting"] == 0
    assert telemetry["workers_unhealthy"] == 0
    assert telemetry["worker_restart_limit_reached"] is False
    assert telemetry["worker_restarts"] == 0
    assert telemetry["oldest_active_age"] == 0.0
    assert telemetry["cancelled"] == 0


@pytest.mark.asyncio
async def test_blocked_snapshot_logs_bounded_history_diagnostics_and_remains_uncaptured(caplog, monkeypatch):
    diagnostic_clock = MagicMock(return_value=1.0)
    monkeypatch.setattr("app.market_stream.evaluation_coordinator.monotonic", diagnostic_clock)
    index = StreamSubscriptionIndex((_subscription(),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)
    await coordinator.start()
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            report = await coordinator.capture_closes((_candle(),))
            assert report.reserved == 0
        messages = [record.message for record in caplog.records if "snapshot blocked" in record.message]
        assert len(messages) == 1
        assert "BTC-USD" in messages[0]
        assert "ONE_MINUTE:insufficient_history" in messages[0]
        assert "available=0 required=1" in messages[0]
        diagnostic_clock.return_value = 61.0
        assert (await coordinator.capture_closes((_candle(),))).reserved == 0
        assert len([record for record in caplog.records if "snapshot blocked" in record.message]) == 2
        assert journal.pending == {}
        handler.assert_not_awaited()
        pipeline.store.append(_candle(), recorded_at=NOW)
        assert (await coordinator.capture_closes((_candle(),))).reserved == 1
        await coordinator.scheduler.join()
    await coordinator.stop()
    handler.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("other_user", [100, 200])
@pytest.mark.parametrize("extra_timeframe", [False, True])
async def test_capture_isolates_snapshot_requirements_across_accounts(other_user, extra_timeframe):
    ready = _subscription()
    requirements = (("BTC-USD", "ONE_MINUTE", 1 if extra_timeframe else 2),)
    if extra_timeframe:
        requirements += (("BTC-USD", "FIVE_MINUTE", 1),)
    waiting = BotStreamSubscription(
        bot_id=2, account_id=20, category_user_id=other_user,
        strategy_type="indicator_based", requirements=requirements,
        open_position_product_ids=(),
    )
    index = StreamSubscriptionIndex((ready, waiting))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    candle = _candle(300)
    pipeline.store.append(candle, recorded_at=NOW)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)
    await coordinator.start()
    try:
        report = await coordinator.capture_closes((candle,))
        await coordinator.scheduler.join()
        assert report.reserved == 1
        handler.assert_awaited_once()
        work = handler.await_args.args[0]
        assert work.subscription == ready
        assert [(series.timeframe, series.required_lookback) for series in work.snapshot.series] == [
            ("ONE_MINUTE", 1),
        ]
        assert journal.pending == {}
        if extra_timeframe:
            pipeline.store.append(_five_minute_candle(), recorded_at=NOW)
        next_candle = _candle(360)
        pipeline.store.append(next_candle, recorded_at=NOW)
        assert (await coordinator.capture_closes((next_candle,))).reserved == 2
        await coordinator.scheduler.join()
        captured = {call.args[0].subscription.account_id: call.args[0] for call in handler.await_args_list[1:]}
        assert set(captured) == {10, 20}
        assert len(captured[10].snapshot.series[0].candles) == 1
        assert [(series.timeframe, series.required_lookback) for series in captured[20].snapshot.series] == [
            (timeframe, lookback) for _, timeframe, lookback in requirements
        ]
        assert journal.pending == {}
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_retry_after_partial_multi_account_capture_evaluates_each_exact_account_once():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, category_user_id=100),
        _subscription(bot_id=2, account_id=11, category_user_id=100),
        _subscription(bot_id=3, account_id=20, category_user_id=200),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FailSecondAccountReservationOnceJournal()
    state = FakeStateStore()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, state, handler)
    await coordinator.start()

    with pytest.raises(TimeoutError, match="redis response delayed"):
        await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    await coordinator.stop()

    evaluated_scopes = [
        (item.args[0].subscription.account_id, item.args[0].subscription.category_user_id)
        for item in handler.await_args_list
    ]
    assert sorted(evaluated_scopes) == [(10, 100), (11, 100), (20, 200)]
    assert coordinator.scheduler.deduplicated_work == 1
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_capture_writer_retries_partial_exact_account_reservation_end_to_end():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, category_user_id=100),
        _subscription(bot_id=2, account_id=11, category_user_id=100),
        _subscription(bot_id=3, account_id=20, category_user_id=200),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FailSecondAccountReservationOnceJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
    )
    await coordinator.start()
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()

    writer.queue_closes((_candle(),))
    await writer.flush()
    await coordinator.scheduler.join()
    await writer.stop()
    await coordinator.stop()

    evaluated_scopes = sorted(
        (item.args[0].subscription.account_id, item.args[0].subscription.category_user_id)
        for item in handler.await_args_list
    )
    assert evaluated_scopes == [(10, 100), (11, 100), (20, 200)]
    assert writer.capture_retries == 1
    assert writer.capture_failures == 0
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_inflight_work_retains_original_subscription_fingerprint_across_index_replacement():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed_handler(work):
        started.set()
        await release.wait()
        return _result(work)

    journal = FingerprintCheckingJournal()
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        delayed_handler,
    )
    await coordinator.start()
    await coordinator.capture_closes((_candle(),))
    await started.wait()

    replacement = BotStreamSubscription(
        bot_id=1,
        account_id=10,
        category_user_id=100,
        strategy_type="indicator_based",
        requirements=(
            ("BTC-USD", "ONE_MINUTE", 1),
            ("BTC-USD", "FIVE_MINUTE", 1),
        ),
        open_position_product_ids=(),
    )
    await coordinator.replace_subscription_index(StreamSubscriptionIndex((replacement,)))
    release.set()
    await coordinator.scheduler.join()

    assert coordinator.scheduler.terminal_acknowledgement_failures == 0
    assert coordinator.scheduler.failed_work == 0
    assert journal.pending == {}
    await coordinator.stop()


@pytest.mark.asyncio
async def test_capture_writer_splits_multiple_close_waves_by_expanded_route_capacity():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, category_user_id=100),
        _subscription(bot_id=2, account_id=11, category_user_id=100),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    pipeline.store.append(_candle(120), recorded_at=NOW)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        max_pending=3,
    )
    await coordinator.start()
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()

    writer.queue_closes((_candle(), _candle(120)))
    await asyncio.wait_for(writer.flush(), timeout=0.1)
    await coordinator.scheduler.join()
    await writer.stop()
    await coordinator.stop()

    evaluated = sorted(
        (item.args[0].subscription.account_id, item.args[0].trigger_start)
        for item in handler.await_args_list
    )
    assert evaluated == [(10, 60), (10, 120), (11, 60), (11, 120)]
    assert writer.pending_count == 0
    assert writer.capture_failures == 0
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_queued_close_does_not_apply_to_accounts_added_after_publication():
    original = _subscription(bot_id=1, account_id=10, category_user_id=100)
    initial_index = StreamSubscriptionIndex((original,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(initial_index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        initial_index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        handler,
    )
    await coordinator.start()
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    writer.queue_closes((_candle(),))
    added_same_user = _subscription(bot_id=2, account_id=11, category_user_id=100)
    added_other_user = _subscription(bot_id=3, account_id=20, category_user_id=200)
    await coordinator.replace_subscription_index(StreamSubscriptionIndex((
        original,
        added_same_user,
        added_other_user,
    )))

    await writer.start()
    await writer.flush()
    await coordinator.scheduler.join()
    await writer.stop()
    await coordinator.stop()

    assert [(item.args[0].subscription.account_id, item.args[0].subscription.category_user_id)
            for item in handler.await_args_list] == [(10, 100)]


@pytest.mark.asyncio
async def test_close_is_durably_reserved_then_fans_out_to_exact_accounts():
    subscriptions = (
        _subscription(1, 10, 100),
        _subscription(2, 20, 100),
        _subscription(3, 30, 200),
        _subscription(4, 10, 100),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)
    await coordinator.start()

    report = await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    await coordinator.stop()

    assert report.reserved == 4
    assert report.admitted == 4
    assert sorted(call.args[0].subscription.account_id for call in handler.await_args_list) == [10, 10, 20, 30]
    assert sorted(len(batch) for batch in journal.reserve_many_calls) == [1, 1, 2]
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_reserve_conflict_skips_only_that_route_and_admits_the_rest_of_the_batch():
    subscriptions = (
        _subscription(bot_id=1, account_id=10, category_user_id=100),
        _subscription(bot_id=2, account_id=10, category_user_id=100),
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = ConflictFirstReservationJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)
    await coordinator.start()

    report = await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    telemetry = await coordinator.telemetry()
    await coordinator.stop()

    # Only the non-conflicting route (bot 2) was reserved and admitted; the
    # conflicting route (bot 1) was skipped, not scheduled, and not journaled.
    assert report.reserved == 1
    assert report.admitted == 1
    assert handler.await_count == 1
    assert [call.args[0].subscription.bot_id for call in handler.await_args_list] == [2]
    assert telemetry["conflict_skipped"] == 1
    assert telemetry["failures"] == 0


@pytest.mark.asyncio
async def test_committed_close_publishes_exact_account_bot_coverage_and_keeps_observer():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    redis = FakeTelemetryRedis()
    store = StreamBotTelemetryStore(redis)
    observer = AsyncMock()
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        AsyncMock(side_effect=_result),
        committed_handler=observer,
        bot_telemetry_store=store,
    )
    await coordinator.start()

    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    await coordinator.stop()

    snapshot = await store.read_bot_stream_telemetry(10, 1, 100)
    assert snapshot["latest"]["eligible_pairs"] == 1
    assert snapshot["latest"]["evaluated_pairs"] == 1
    assert snapshot["latest"]["coverage_pct"] == 100.0
    observer.assert_awaited_once()


@pytest.mark.asyncio
async def test_hanging_telemetry_does_not_delay_capture_commit_or_existing_observer(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    observer = AsyncMock()
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        AsyncMock(side_effect=_result),
        committed_handler=observer,
        bot_telemetry_store=StreamBotTelemetryStore(HangingTelemetryRedis()),
    )
    await coordinator.start()

    await asyncio.wait_for(coordinator.capture_closes((_candle(),)), timeout=0.1)
    await asyncio.wait_for(coordinator.scheduler.join(), timeout=0.1)
    assert coordinator.scheduler.completed_work == 1
    observer.assert_awaited_once()
    await asyncio.wait_for(coordinator.stop(), timeout=0.1)
    assert coordinator.bot_telemetry.publish_failures == 1


@pytest.mark.asyncio
async def test_retained_exit_history_does_not_change_entry_evaluation_route():
    subscription = BotStreamSubscription(
        bot_id=1,
        account_id=10,
        category_user_id=100,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 1), ("BTC-USD", "FIVE_MINUTE", 1)),
        evaluation_requirements=(("BTC-USD", "FIVE_MINUTE", 1),),
        open_position_product_ids=(),
    )
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    candle = _five_minute_candle()
    pipeline.store.append(candle, recorded_at=NOW)
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        handler,
    )
    await coordinator.start()

    one_minute_report = await coordinator.capture_closes((_candle(start=240),))
    five_minute_report = await coordinator.capture_closes((candle,))
    await coordinator.scheduler.join()
    await coordinator.stop()

    assert one_minute_report.reserved == 0
    assert five_minute_report.reserved == 1
    work = handler.await_args.args[0]
    assert work.trigger_timeframe == "FIVE_MINUTE"
    assert tuple(series.timeframe for series in work.snapshot.series) == ("FIVE_MINUTE",)


@pytest.mark.asyncio
async def test_subscription_only_stopped_bot_never_enters_evaluation_scheduler():
    subscription = BotStreamSubscription(
        bot_id=1,
        account_id=10,
        category_user_id=100,
        strategy_type="indicator_based",
        requirements=(("BTC-USD", "ONE_MINUTE", 1),),
        open_position_product_ids=(),
        evaluation_requirements=(),
        evaluation_enabled=False,
    )
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    handler = AsyncMock()
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        handler,
    )
    await coordinator.start()

    report = await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    await coordinator.stop()

    assert report == ShadowCaptureReport(reserved=0, admitted=0, replayed=0, deferred=0)
    assert coordinator.scheduler.pending_work == 0
    handler.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_evaluation_stays_journaled_for_restart_replay():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=RuntimeError("failed"))
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        max_attempts=1,
    )
    await coordinator.start()

    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    assert len(await journal.load_account(10)) == 1

    pipeline.store.append(_candle(120), recorded_at=NOW)
    handler.side_effect = _result
    second = await coordinator.capture_closes((_candle(120),))
    await coordinator.scheduler.join()
    await coordinator.stop()

    assert second.replayed == 1
    assert second.admitted == 0
    assert [call.args[0].trigger_start for call in handler.await_args_list] == [60, 60, 120]
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_restart_replays_committed_observation_before_newer_close():
    index = StreamSubscriptionIndex((_subscription(),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    journal = FakeJournal()
    state = FakeStateStore()
    handler = AsyncMock(side_effect=_result)
    failed_observer = AsyncMock(side_effect=RuntimeError("comparison unavailable"))
    first = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        state,
        handler,
        committed_handler=failed_observer,
        max_attempts=1,
    )
    await first.start()
    await first.capture_closes((_candle(60),))
    await first.scheduler.join()
    await first.stop()
    assert len(await journal.load_account(10)) == 1

    pipeline.store.append(_candle(120), recorded_at=NOW)
    recovered_observer = AsyncMock()
    second = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        state,
        handler,
        committed_handler=recovered_observer,
        max_attempts=1,
    )
    await second.start()
    report = await second.capture_closes((_candle(120),))
    await second.scheduler.join()
    await second.stop()

    assert report.deferred == 1
    assert [call.args[0].trigger_start for call in handler.await_args_list] == [60, 120]
    assert [call.args[0].trigger_start for call in recovered_observer.await_args_list] == [60, 120]
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_acknowledgement_failure_keeps_route_replayable():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FailOnceAcknowledgeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)
    await coordinator.start()

    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    assert len(await journal.load_account(10)) == 1

    report = await coordinator.capture_closes(())
    await coordinator.scheduler.join()
    telemetry = await coordinator.telemetry()
    await coordinator.stop()

    assert report.replayed == 1
    assert handler.await_count == 1
    assert journal.pending == {}
    assert telemetry["terminal_acknowledgement_failures"] == 1
    assert telemetry["failures"] == 1


@pytest.mark.asyncio
async def test_redis_acknowledgement_timeout_retries_without_replaying_committed_route():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = HangOnceAcknowledgeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        redis_timeout_seconds=0.01,
    )
    await coordinator.start()

    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    recovered = await coordinator.telemetry()
    await coordinator.stop()

    assert handler.await_count == 1
    assert journal.pending == {}
    assert recovered["terminal_recovery_pending"] == 0
    assert recovered["terminal_acknowledgement_retries"] == 1
    assert recovered["terminal_acknowledgement_failures"] == 0
    assert recovered["failures"] == 0


@pytest.mark.asyncio
async def test_terminal_acknowledgement_has_separate_boundary_stall_retry_budget():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = HangManyAcknowledgeJournal(3)
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        redis_timeout_seconds=0.01,
        max_attempts=1,
        retry_delay_seconds=0,
        terminal_acknowledgement_retry_delay_seconds=0,
    )
    await coordinator.start()

    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    recovered = await coordinator.telemetry()
    await coordinator.stop()

    assert handler.await_count == 1
    assert journal.pending == {}
    assert recovered["terminal_recovery_pending"] == 0
    assert recovered["terminal_acknowledgement_retries"] == 3
    assert recovered["terminal_acknowledgement_failures"] == 0
    assert recovered["failures"] == 0


@pytest.mark.asyncio
async def test_exhausted_redis_acknowledgement_timeouts_keep_committed_route_replayable():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = HangOnceAcknowledgeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        redis_timeout_seconds=0.01,
        max_attempts=1,
        terminal_acknowledgement_attempts=1,
    )
    await coordinator.start()

    await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()
    recovering = await coordinator.telemetry()
    report = await coordinator.capture_closes(())
    await coordinator.scheduler.join()
    recovered = await coordinator.telemetry()
    await coordinator.stop()

    assert recovering["terminal_recovery_pending"] == 1
    assert report.replayed == 1
    assert handler.await_count == 1
    assert journal.pending == {}
    assert recovered["terminal_recovery_pending"] == 0
    assert recovered["terminal_acknowledgement_retries"] == 0
    assert recovered["terminal_acknowledgement_failures"] == 1


@pytest.mark.asyncio
async def test_coordinator_lock_contention_does_not_timeout_terminal_acknowledgement():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    handler_started = asyncio.Event()
    release_handler = asyncio.Event()

    async def delayed_result(work):
        handler_started.set()
        await release_handler.wait()
        return _result(work)

    handler = AsyncMock(side_effect=delayed_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        redis_timeout_seconds=0.01,
    )
    await coordinator.start()
    await coordinator.capture_closes((_candle(),))
    await handler_started.wait()

    await coordinator._coordination_lock.acquire()
    release_handler.set()
    await asyncio.sleep(0.02)
    coordinator._coordination_lock.release()
    await coordinator.scheduler.join()
    telemetry = await coordinator.telemetry()
    await coordinator.stop()

    assert handler.await_count == 1
    assert journal.pending == {}
    assert telemetry["terminal_recovery_pending"] == 0
    assert telemetry["terminal_acknowledgement_failures"] == 0
    assert telemetry["failures"] == 0


@pytest.mark.asyncio
async def test_capture_snapshot_io_does_not_block_terminal_acknowledgement():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(60), recorded_at=NOW)
    pipeline.store.append(_candle(120), recorded_at=NOW)
    journal = FakeJournal()
    handler_started = asyncio.Event()
    release_handler = asyncio.Event()
    snapshot_started = asyncio.Event()
    release_snapshot = asyncio.Event()

    async def delayed_result(work):
        handler_started.set()
        await release_handler.wait()
        return _result(work)

    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        AsyncMock(side_effect=delayed_result),
        redis_timeout_seconds=0.05,
    )
    await coordinator.start()
    await coordinator.capture_closes((_candle(60),))
    await handler_started.wait()

    original_snapshot = pipeline.snapshot_as_of

    async def blocked_snapshot(*args, **kwargs):
        snapshot_started.set()
        await release_snapshot.wait()
        return await original_snapshot(*args, **kwargs)

    pipeline.snapshot_as_of = blocked_snapshot
    second = asyncio.create_task(coordinator.capture_closes((_candle(120),)))
    await snapshot_started.wait()
    release_handler.set()
    await asyncio.wait_for(coordinator.scheduler.join(), timeout=0.3)
    first_acked = not any(
        work.candle_start == 60
        for records in journal.pending.values()
        for work in records.values()
    )
    release_snapshot.set()
    await second
    await coordinator.stop()

    assert first_acked


@pytest.mark.asyncio
async def test_shutdown_while_terminal_waits_for_lock_replays_after_restart():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    state = FakeStateStore()
    handler_started = asyncio.Event()
    release_handler = asyncio.Event()

    async def delayed_result(work):
        handler_started.set()
        await release_handler.wait()
        return _result(work)

    handler = AsyncMock(side_effect=delayed_result)
    first = ShadowEvaluationCoordinator(index, pipeline, journal, state, handler)
    await first.start()
    await first.capture_closes((_candle(),))
    await handler_started.wait()

    await first._coordination_lock.acquire()
    release_handler.set()
    for _attempt in range(100):
        if first.scheduler.terminal_pending_work == 1:
            break
        await asyncio.sleep(0)
    assert first.scheduler.terminal_pending_work == 1
    await asyncio.wait_for(first.stop(), timeout=0.1)
    first._coordination_lock.release()

    assert len(await journal.load_account(10)) == 1
    assert first._terminal_recovery.qsize() == 1

    second = ShadowEvaluationCoordinator(index, pipeline, journal, state, handler)
    await second.start()
    await second.scheduler.join()
    await second.stop()

    assert handler.await_count == 1
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_terminal_ack_during_capture_snapshot_does_not_trip_global_capacity():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    handler_started = asyncio.Event()
    release_handler = asyncio.Event()

    async def delayed_result(work):
        handler_started.set()
        await release_handler.wait()
        return _result(work)

    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        AsyncMock(side_effect=delayed_result),
        max_pending=1,
        redis_timeout_seconds=0.01,
    )
    await coordinator.start()
    await coordinator.capture_closes((_candle(),))
    await handler_started.wait()

    pipeline.store.append(_candle(120), recorded_at=NOW)
    original_snapshot = pipeline.snapshot_as_of
    capture_snapshot_started = asyncio.Event()
    release_snapshot = asyncio.Event()

    async def blocked_snapshot(product_id, requirements, *, as_of_end):
        if as_of_end == 180:
            capture_snapshot_started.set()
            await release_snapshot.wait()
        return await original_snapshot(product_id, requirements, as_of_end=as_of_end)

    pipeline.snapshot_as_of = blocked_snapshot
    newer_capture = asyncio.create_task(coordinator.capture_closes((_candle(120),)))
    await capture_snapshot_started.wait()
    release_handler.set()
    await asyncio.sleep(0.02)
    release_snapshot.set()

    await newer_capture
    await coordinator.scheduler.join()
    report = await coordinator.capture_closes(())
    await coordinator.scheduler.join()
    await coordinator.stop()

    assert report.replayed == 0
    assert journal.pending == {}
    assert coordinator.scheduler.pending_work == 0
    assert coordinator.scheduler.terminal_pending_work == 0
    assert coordinator._terminal_recovery.qsize() == 0


@pytest.mark.asyncio
async def test_live_capture_fails_before_reservation_when_global_cap_is_exceeded():
    subscriptions = (_subscription(1), _subscription(2))
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        AsyncMock(side_effect=_result),
        max_pending=1,
    )
    await coordinator.start()

    with pytest.raises(RuntimeError, match="global durable work capacity"):
        await coordinator.capture_closes((_candle(),))
    await coordinator.stop()

    assert journal.reserve_many_calls == []
    assert journal.pending == {}


@pytest.mark.asyncio
async def test_capture_skips_blocked_snapshots_without_consuming_durable_capacity():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        handler,
        max_pending=1,
        bot_telemetry_store=StreamBotTelemetryStore(AsyncMock()),
    )
    await coordinator.start()

    report = await coordinator.capture_closes((_candle(),))
    await coordinator.stop()

    assert report == ShadowCaptureReport(0, 0, 0, 0)
    assert journal.reserve_many_calls == []
    assert journal.pending == {}
    handler.assert_not_awaited()

    snapshot = coordinator.bot_telemetry.snapshot_for_bot(10, 1, 100)
    assert snapshot is not None
    assert snapshot['latest']['evaluated_pairs'] == 0
    assert snapshot['latest']['captured_pairs'] == 0
    assert snapshot['latest']['pending_pairs'] == 1
    assert snapshot['latest']['coverage_pct'] == 0
    assert snapshot['latest']['degraded_reasons'] == {'warming': 1}


@pytest.mark.asyncio
async def test_exact_global_route_ceiling_completes_one_close_without_backlog():
    subscriptions = tuple(
        _subscription(
            bot_id=bot_id,
            account_id=10 + min((bot_id - 1) // 2_000, 2),
        )
        for bot_id in range(1, 5_001)
    )
    index = StreamSubscriptionIndex(subscriptions)
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal()
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        AsyncMock(side_effect=_result),
    )
    await coordinator.start()

    report = await coordinator.capture_closes((_candle(),))
    await coordinator.scheduler.join()

    assert report.reserved == 5_000
    assert report.admitted == 5_000
    assert report.deferred == 0
    assert coordinator.scheduler.worker_count == 4
    assert coordinator.scheduler.completed_work == 5_000
    assert coordinator.scheduler.peak_pending_work == 5_000
    assert coordinator.scheduler.pending_work == 0
    assert coordinator.scheduler.overflowed_work == 0
    assert coordinator.scheduler.failed_work == 0
    assert coordinator.scheduler.timed_out_work == 0
    assert journal.pending == {}
    await coordinator.stop()

    oversized = StreamSubscriptionIndex((*subscriptions, _subscription(5_001, 12)))
    with pytest.raises(SchedulerCapacityError, match="route capacity"):
        ShadowEvaluationCoordinator(
            oversized,
            pipeline,
            FakeJournal(),
            FakeStateStore(),
            AsyncMock(side_effect=_result),
        )


@pytest.mark.asyncio
async def test_restart_discards_stale_config_fingerprint_without_evaluating():
    subscription = _subscription()
    stale = ShadowPendingWork(
        route=ShadowRoute(10, 1, 100, "BTC-USD", "ONE_MINUTE"),
        candle_start=60,
        subscription_fingerprint="b" * 64,
    )
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(), recorded_at=NOW)
    journal = FakeJournal((stale,))
    handler = AsyncMock()
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)

    await coordinator.start()
    await coordinator.scheduler.join()
    await coordinator.stop()

    handler.assert_not_awaited()
    assert journal.pending == {}
    assert coordinator.stale_journal_work == 1


@pytest.mark.asyncio
async def test_restore_pending_acks_unready_snapshots_without_evaluating():
    subscription = _subscription()
    pending = ShadowPendingWork(
        route=ShadowRoute(10, 1, 100, "BTC-USD", "ONE_MINUTE"),
        candle_start=60,
        subscription_fingerprint=subscription_fingerprint(subscription),
    )
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    journal = FakeJournal((pending,))
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler)

    await coordinator.start()
    await coordinator.scheduler.join()
    await coordinator.stop()

    handler.assert_not_awaited()
    assert journal.pending == {}
    assert coordinator.stale_journal_work == 1
    assert coordinator.scheduler.completed_work == 0


@pytest.mark.asyncio
async def test_restart_fails_closed_when_global_durable_work_cap_is_exceeded():
    subscription = _subscription()
    route = ShadowRoute(10, 1, 100, "BTC-USD", "ONE_MINUTE")
    pending = (
        ShadowPendingWork(route, 60, "a" * 64),
        ShadowPendingWork(route, 120, "a" * 64),
    )
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(pending),
        FakeStateStore(),
        AsyncMock(),
        max_pending=1,
    )

    with pytest.raises(RuntimeError, match="global durable work capacity"):
        await coordinator.start()


@pytest.mark.asyncio
async def test_concurrent_shard_captures_cannot_race_past_global_durable_cap():
    index = StreamSubscriptionIndex((
        _subscription(1, 10, 100, "BTC-USD"),
        _subscription(2, 20, 200, "ETH-USD"),
    ))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    pipeline.store.append(_candle(product_id="BTC-USD"), recorded_at=NOW)
    pipeline.store.append(_candle(product_id="ETH-USD"), recorded_at=NOW)
    journal = FakeJournal()
    first_reserve_started = asyncio.Event()
    release_first_reserve = asyncio.Event()
    release_evaluation = asyncio.Event()
    original_reserve_many = journal.reserve_many
    first_call = True

    async def blocking_first_reserve(works):
        nonlocal first_call
        if first_call:
            first_call = False
            first_reserve_started.set()
            await release_first_reserve.wait()
        return await original_reserve_many(works)

    journal.reserve_many = blocking_first_reserve

    async def blocking_handler(work):
        await release_evaluation.wait()
        return _result(work)

    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        journal,
        FakeStateStore(),
        AsyncMock(side_effect=blocking_handler),
        max_pending=1,
    )
    await coordinator.start()
    first = asyncio.create_task(coordinator.capture_closes((_candle(product_id="BTC-USD"),)))
    await first_reserve_started.wait()
    second = asyncio.create_task(coordinator.capture_closes((_candle(product_id="ETH-USD"),)))
    await asyncio.sleep(0)
    release_first_reserve.set()

    results = await asyncio.gather(first, second, return_exceptions=True)
    release_evaluation.set()
    await coordinator.scheduler.join()
    await coordinator.stop()

    assert sum(isinstance(result, RuntimeError) for result in results) == 1
    assert sum(len(records) for records in journal.pending.values()) <= 1


@pytest.mark.asyncio
async def test_telemetry_reports_bounded_global_usage_without_account_scope_details():
    index = StreamSubscriptionIndex((_subscription(),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    comparison_store = MagicMock()
    comparison_store.comparison_telemetry = AsyncMock()
    comparison_store.comparison_telemetry.return_value = {
        "decision_comparisons": 3,
        "decision_matches": 2,
        "decision_divergences": 1,
        "input_mismatches": 0,
        "config_mismatches": 0,
        "prior_mismatches": 0,
        "position_mismatches": 0,
    }
    recorder = SimpleNamespace(accepted=5, completed=4, failed=1, overflowed=2, not_comparable=4, rejected=3)
    observer = SimpleNamespace(recorded=3, not_comparable=2)
    bot_telemetry_store = StreamBotTelemetryStore(AsyncMock())
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal((_pending := ShadowPendingWork(
            route=ShadowRoute(10, 1, 100, "BTC-USD", "ONE_MINUTE"),
            candle_start=60,
            subscription_fingerprint="a" * 64,
        ),)),
        FakeStateStore(),
        AsyncMock(),
        comparison_store=comparison_store,
        rest_recorder=recorder,
        comparison_observer=observer,
        bot_telemetry_store=bot_telemetry_store,
    )
    coordinator.bot_telemetry.publish_retries = 3
    coordinator.bot_telemetry.publish_failures = 2

    telemetry = await coordinator.telemetry()
    cached = await coordinator.telemetry()

    assert telemetry["routes"] == 1
    assert telemetry["route_capacity"] == 5_000
    assert telemetry["peak_scheduler_pending"] == 0
    assert telemetry["durable_pending"] == 1
    assert telemetry["durable_accounts"] == 1
    assert telemetry["durable_memory_bytes"] == 512
    assert cached["durable_memory_bytes"] == 512
    assert coordinator.journal.usage_calls == 1
    comparison_store.comparison_telemetry.assert_awaited_with((10,))
    assert comparison_store.comparison_telemetry.await_count == 1
    assert telemetry["decision_comparisons"] == 3
    assert telemetry["decision_matches"] == 2
    assert telemetry["rest_comparison_accepted"] == 5
    assert telemetry["rest_comparison_completed"] == 4
    assert telemetry["rest_comparison_failed"] == 1
    assert telemetry["rest_comparison_overflowed"] == 2
    assert telemetry["rest_comparison_not_comparable"] == 4
    assert telemetry["rest_comparison_rejected"] == 3
    assert telemetry["commit_observer_failures"] == 0
    assert telemetry["stream_comparison_recorded"] == 3
    assert telemetry["stream_comparison_not_comparable"] == 2
    assert telemetry["bot_telemetry_publish_retries"] == 3
    assert telemetry["bot_telemetry_publish_failures"] == 2
    assert telemetry["failures"] == 2
    assert "account_ids" not in telemetry
    assert _pending.route.account_id == 10


@pytest.mark.asyncio
async def test_decision_evidence_is_scoped_to_exact_acceptance_generation():
    index = StreamSubscriptionIndex((_subscription(),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    comparison_store = MagicMock()
    comparison_store.comparison_telemetry = AsyncMock(side_effect=[
        {
            "decision_comparisons": 100,
            "decision_matches": 98,
            "decision_divergences": 1,
            "input_mismatches": 1,
            "config_mismatches": 0,
            "prior_mismatches": 0,
            "position_mismatches": 0,
        },
        {
            "decision_comparisons": 10_102,
            "decision_matches": 10_098,
            "decision_divergences": 2,
            "input_mismatches": 2,
            "config_mismatches": 0,
            "prior_mismatches": 0,
            "position_mismatches": 0,
        },
        {
            "decision_comparisons": 10_102,
            "decision_matches": 10_098,
            "decision_divergences": 2,
            "input_mismatches": 2,
            "config_mismatches": 0,
            "prior_mismatches": 0,
            "position_mismatches": 0,
        },
    ])
    coordinator = ShadowEvaluationCoordinator(
        index,
        pipeline,
        FakeJournal(),
        FakeStateStore(),
        AsyncMock(),
        comparison_store=comparison_store,
    )

    baseline = await coordinator.telemetry(decision_evidence_started_at=NOW)
    coordinator._comparison_usage = None
    evidence = await coordinator.telemetry(decision_evidence_started_at=NOW)
    next_generation = await coordinator.telemetry(
        decision_evidence_started_at=NOW.replace(minute=1),
    )

    assert baseline["decision_evidence_comparisons"] == 0
    assert evidence["decision_evidence_comparisons"] == 10_002
    assert evidence["decision_evidence_matches"] == 10_000
    assert evidence["decision_evidence_divergences"] == 1
    assert evidence["decision_evidence_input_mismatches"] == 1
    assert evidence["decision_evidence_started_at"] == NOW.isoformat()
    assert next_generation["decision_evidence_comparisons"] == 0
    assert next_generation["decision_evidence_started_at"] == NOW.replace(minute=1).isoformat()
    assert comparison_store.comparison_telemetry.await_count == 3
    assert "account_ids" not in evidence


@pytest.mark.asyncio
async def test_new_live_close_supersedes_queued_replay():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    pending = ShadowPendingWork(
        ShadowRoute(10, 1, 100, "BTC-USD", "ONE_MINUTE"), 60, subscription_fingerprint(subscription),
    )
    journal = FakeJournal((pending,))
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(index, pipeline, journal, FakeStateStore(), handler, worker_count=1)
    await coordinator.restore_pending()
    await coordinator.capture_closes((_candle(180),))
    await coordinator.scheduler.start()
    try:
        await asyncio.wait_for(coordinator.scheduler.join(), timeout=2)
        assert [call.args[0].trigger_start for call in handler.await_args_list] == [180]
        assert journal.pending == {}
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_unready_deferred_close_releases_route_barrier():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, journal, FakeStateStore(), handler, worker_count=1, max_pending_per_account=1,
    )
    await coordinator.capture_closes((_candle(60),))
    report = await coordinator.capture_closes((_candle(120),))
    assert report.deferred == 1
    pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=120)
    await coordinator.capture_closes(())
    await coordinator.scheduler.start()
    try:
        await asyncio.wait_for(coordinator.scheduler.join(), timeout=2)
        pipeline.store.replace_history([_candle(start) for start in (60, 120, 180)], recorded_at=NOW)
        report = await coordinator.capture_closes((_candle(180),))
        assert report.admitted == 1
        await asyncio.wait_for(coordinator.scheduler.join(), timeout=2)
        assert journal.pending == {}
    finally:
        await coordinator.stop()


@pytest.mark.parametrize("failure", ["capacity", "reservation"])
@pytest.mark.asyncio
async def test_failed_new_capture_preserves_older_durable_work(failure):
    from app.market_stream.evaluation_coordinator import ShadowCaptureCapacityError

    index = StreamSubscriptionIndex((_subscription(),))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    journal = FakeJournal()
    handler = AsyncMock(side_effect=_result)
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, journal, FakeStateStore(), handler,
        worker_count=1, max_pending=1 if failure == "capacity" else 2,
    )
    await coordinator.capture_closes((_candle(60),))
    if failure == "reservation":
        journal.reserve_many = AsyncMock(side_effect=TimeoutError("reservation unavailable"))
    expected_error = ShadowCaptureCapacityError if failure == "capacity" else TimeoutError
    with pytest.raises(expected_error):
        await coordinator.capture_closes((_candle(180),))
    assert [pending.candle_start for pending in await journal.load_account(10)] == [60]
    await coordinator.scheduler.start()
    try:
        await asyncio.wait_for(coordinator.scheduler.join(), timeout=2)
        assert [call.args[0].trigger_start for call in handler.await_args_list] == [60]
        assert coordinator.scheduler.stale_work == 0
        assert journal.pending == {}
    finally:
        await coordinator.stop()


@pytest.mark.parametrize("observer_failures", [0, 1])
@pytest.mark.asyncio
async def test_superseded_committed_replay_recovers_observation(observer_failures):
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    snapshot = await pipeline.snapshot_as_of("BTC-USD", {"ONE_MINUTE": 1}, as_of_end=120)
    old = ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
    pending = ShadowPendingWork(old.shadow_route, 60, subscription_fingerprint(subscription))
    journal = FakeJournal((pending,))
    state = FakeStateStore()
    state.completed.add((old.shadow_route, 60))
    state.results[(old.shadow_route, 60)] = _result(old)
    handler = AsyncMock(side_effect=_result)
    observer = AsyncMock(side_effect=[*[RuntimeError("observer unavailable")] * observer_failures, None, None])
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, journal, state, handler, worker_count=1, committed_handler=observer,
        retry_delay_seconds=0,
    )
    await coordinator.restore_pending()
    await coordinator.capture_closes((_candle(180),))
    await coordinator.scheduler.start()
    try:
        await asyncio.wait_for(coordinator.scheduler.join(), timeout=2)
        assert [call.args[0].trigger_start for call in handler.await_args_list] == [180]
        assert [call.args[0].trigger_start for call in observer.await_args_list] == [
            *[60] * (observer_failures + 1), 180,
        ]
        assert journal.pending == {}
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_superseded_deferred_observation_failure_retains_journal():
    subscription = _subscription()
    index = StreamSubscriptionIndex((subscription,))
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements(index.requirements)
    for start in (60, 120, 180):
        pipeline.store.append(_candle(start), recorded_at=NOW)
    snapshot = await pipeline.snapshot_as_of("BTC-USD", {"ONE_MINUTE": 1}, as_of_end=120)
    old = ShadowEvaluationWork(subscription, "ONE_MINUTE", 60, snapshot)
    pending = ShadowPendingWork(old.shadow_route, 60, subscription_fingerprint(subscription))
    journal = FakeJournal((pending,))
    state = FakeStateStore()
    state.completed.add((old.shadow_route, 60))
    state.results[(old.shadow_route, 60)] = _result(old)
    handler = AsyncMock(side_effect=_result)
    observer = AsyncMock(side_effect=RuntimeError("observer unavailable"))
    coordinator = ShadowEvaluationCoordinator(
        index, pipeline, journal, state, handler, worker_count=1, committed_handler=observer,
    )
    with pytest.raises(RuntimeError, match="observation remains pending"):
        await coordinator.capture_closes((_candle(60), _candle(180)))
    assert sorted(item.candle_start for item in await journal.load_account(10)) == [60, 180]
    with pytest.raises(RuntimeError, match="observation remains pending"):
        await coordinator.capture_closes(())
    assert sorted(item.candle_start for item in await journal.load_account(10)) == [60, 180]
    handler.assert_not_awaited()
    observer.side_effect = None
    await coordinator.capture_closes(())
    await coordinator.scheduler.start()
    try:
        await asyncio.wait_for(coordinator.scheduler.join(), timeout=2)
        assert [call.args[0].trigger_start for call in handler.await_args_list] == [180]
        assert [call.args[0].trigger_start for call in observer.await_args_list] == [60, 60, 60, 180]
        assert journal.pending == {}
    finally:
        await coordinator.stop()
