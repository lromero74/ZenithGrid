from datetime import datetime, timezone
from decimal import Decimal
import asyncio
import json

import pytest

from app.market_stream.bot_telemetry import (
    StreamBotTelemetryStore,
    StreamBotTelemetryTracker,
)
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.models import AsOfCandleSeries, AsOfCandleSnapshot, ClosedCandle, ProductStreamState
from app.market_stream.shadow_state import ShadowEvaluationResult
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


class FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.expiry = ex


class DelayedFirstWriteRedis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.first_started = asyncio.Event()
        self.release_first = asyncio.Event()
        self.calls = 0

    async def set(self, key, value, ex=None):
        self.calls += 1
        if self.calls == 1:
            self.first_started.set()
            await self.release_first.wait()
        await super().set(key, value, ex=ex)


class FailingWriteRedis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def set(self, key, value, ex=None):
        self.calls += 1
        raise TimeoutError("Redis write timed out")


class RejectedWriteRedis(FailingWriteRedis):
    async def set(self, key, value, ex=None):
        self.calls += 1
        raise RuntimeError("Redis rejected write")


class CountingWriteRedis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.calls = 0
        self.write_event = asyncio.Event()

    async def set(self, key, value, ex=None):
        self.calls += 1
        await super().set(key, value, ex=ex)
        self.write_event.set()


class HangOnceWriteRedis(CountingWriteRedis):
    def __init__(self):
        super().__init__()
        self.first_started = asyncio.Event()

    async def set(self, key, value, ex=None):
        self.calls += 1
        if self.calls == 1:
            self.first_started.set()
            await asyncio.Event().wait()
        await FakeRedis.set(self, key, value, ex=ex)
        self.write_event.set()


class HangTwiceWriteRedis(CountingWriteRedis):
    def __init__(self):
        super().__init__()
        self.call_events = tuple(asyncio.Event() for _ in range(3))

    async def set(self, key, value, ex=None):
        self.calls += 1
        self.call_events[self.calls - 1].set()
        if self.calls <= 2:
            await asyncio.Event().wait()
        await FakeRedis.set(self, key, value, ex=ex)
        self.write_event.set()


class SelectiveHangTwiceWriteRedis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.calls = {}
        self.published = {}

    async def set(self, key, value, ex=None):
        self.calls[key] = self.calls.get(key, 0) + 1
        if ":account:10:" in key and self.calls[key] <= 2:
            await asyncio.Event().wait()
        await super().set(key, value, ex=ex)
        self.published.setdefault(key, asyncio.Event()).set()


class HangingWriteRedis(FakeRedis):
    def __init__(self):
        super().__init__()
        self.calls = 0
        self.call_events = tuple(asyncio.Event() for _ in range(4))

    async def set(self, key, value, ex=None):
        self.calls += 1
        if self.calls <= len(self.call_events):
            self.call_events[self.calls - 1].set()
        await asyncio.Event().wait()


def _subscription(account_id=10, bot_id=20, user_id=30):
    return BotStreamSubscription(
        account_id=account_id,
        bot_id=bot_id,
        category_user_id=user_id,
        strategy_type="indicator_based",
        requirements=(
            ("BTC-USD", "ONE_MINUTE", 1),
            ("ETH-USD", "ONE_MINUTE", 1),
        ),
        open_position_product_ids=(),
    )


def _work(subscription, product_id, start=60):
    candle = ClosedCandle(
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
    return ShadowEvaluationWork(
        subscription=subscription,
        trigger_timeframe="ONE_MINUTE",
        trigger_start=start,
        snapshot=AsOfCandleSnapshot(
            product_id=product_id,
            as_of_end=start + 60,
            blocked_reasons=(),
            series=(AsOfCandleSeries(
                timeframe="ONE_MINUTE",
                required_lookback=1,
                candles=(candle,),
                health=ProductStreamState.HEALTHY,
            ),),
        ),
    )


def _result(work, *, status="evaluated", reason="conditions not met", second=1):
    return ShadowEvaluationResult(
        route=work.shadow_route,
        candle_start=work.trigger_start,
        status=status,
        action="hold",
        reason=reason,
        evaluated_at=datetime(1970, 1, 1, 0, 2, second, tzinfo=timezone.utc),
    )


@pytest.mark.asyncio
async def test_tracker_publishes_latest_and_rolling_coverage_without_product_ids():
    redis = FakeRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    btc = _work(subscription, "BTC-USD")
    eth = _work(subscription, "ETH-USD")

    await tracker.record_capture(btc)
    await tracker.record_capture(eth)
    await tracker.record_result(btc, _result(btc))
    await tracker.record_result(
        eth,
        _result(eth, status="suppressed", reason="product excluded by current category policy", second=2),
    )
    await tracker.flush()

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"] == {
        "candle_close": "1970-01-01T00:02:00+00:00",
        "eligible_pairs": 2,
        "captured_pairs": 2,
        "evaluated_pairs": 1,
        "suppressed_pairs": 1,
        "failed_pairs": 0,
        "pending_pairs": 0,
        "coverage_pct": 100.0,
        "evaluation_latency_ms_p95": 2000.0,
        "evaluation_latency_ms_max": 2000.0,
        "degraded_reasons": {"category_excluded": 1},
    }
    assert snapshot["rolling"]["passes"] == 1
    assert snapshot["rolling"]["coverage_pct"] == 100.0
    assert "BTC-USD" not in str(snapshot)
    assert "ETH-USD" not in str(snapshot)
    await tracker.stop()


@pytest.mark.asyncio
async def test_store_fails_closed_for_same_user_second_account_and_different_user_scope():
    redis = FakeRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription(account_id=10, bot_id=20, user_id=30)
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
    work = _work(subscription, "BTC-USD")
    await tracker.record_capture(work)
    await tracker.record_result(work, _result(work))
    await tracker.flush()

    assert await store.read_bot_stream_telemetry(11, 20, 30) is None
    assert await store.read_bot_stream_telemetry(10, 20, 31) is None
    assert await store.read_bot_stream_telemetry(10, 20, 30) is not None
    assert all("account:10" in key for key in redis.values)
    await tracker.stop()


@pytest.mark.asyncio
async def test_store_fails_closed_for_exact_scope_malformed_or_oversized_payload():
    redis = FakeRedis()
    store = StreamBotTelemetryStore(redis)
    key = "zenith:market-stream:bot-telemetry:account:10:bot:20"
    redis.values[key] = json.dumps({
        "account_id": 10,
        "bot_id": 20,
        "category_user_id": 30,
        "latest": {"eligible_pairs": -1},
        "rolling": {},
        "updated_at": "not-a-timestamp",
    })
    assert await store.read_bot_stream_telemetry(10, 20, 30) is None

    redis.values[key] = json.dumps({
        "account_id": 10,
        "bot_id": 20,
        "category_user_id": 30,
        "latest": {},
        "rolling": {},
        "updated_at": "2026-07-15T12:00:00+00:00",
        "padding": "x" * 40_000,
    })
    assert await store.read_bot_stream_telemetry(10, 20, 30) is None


@pytest.mark.asyncio
async def test_terminal_failure_is_actionable_and_later_boundary_rolls_forward():
    redis = FakeRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
    failed = _work(subscription, "BTC-USD")
    next_work = _work(subscription, "BTC-USD", start=120)

    await tracker.record_capture(failed)
    await tracker.record_terminal(failed, "failed")
    await tracker.record_capture(next_work)
    await tracker.record_result(next_work, _result(next_work, second=2))
    await tracker.flush()

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"]["candle_close"] == "1970-01-01T00:03:00+00:00"
    assert snapshot["latest"]["pending_pairs"] == 1
    assert snapshot["rolling"]["passes"] == 2
    assert snapshot["rolling"]["degraded_reasons"] == {"evaluation_failed": 1}
    await tracker.stop()


@pytest.mark.asyncio
async def test_older_retained_pass_accepts_late_result_after_next_close_capture():
    redis = FakeRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
    first = _work(subscription, "BTC-USD")
    second = _work(subscription, "BTC-USD", start=120)

    await tracker.record_capture(first)
    await tracker.record_capture(second)
    await tracker.record_result(first, _result(first))

    snapshot = tracker.snapshot_for_bot(10, 20, 30)
    assert snapshot["latest"]["pending_pairs"] == 2
    assert snapshot["rolling"]["completed_pair_events"] == 1


@pytest.mark.asyncio
async def test_error_result_is_failed_not_intentional_suppression():
    redis = FakeRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
    work = _work(subscription, "BTC-USD")

    await tracker.record_capture(work)
    await tracker.record_result(work, _result(work, status="error", reason="strategy failed"))

    snapshot = tracker.snapshot_for_bot(10, 20, 30)
    assert snapshot["latest"]["failed_pairs"] == 1
    assert snapshot["latest"]["suppressed_pairs"] == 0
    assert snapshot["latest"]["degraded_reasons"] == {"evaluation_failed": 1}


@pytest.mark.asyncio
async def test_single_publisher_cannot_finish_an_older_snapshot_after_newer_boundary():
    redis = DelayedFirstWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    first = _work(subscription, "BTC-USD")
    second = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    await redis.first_started.wait()
    await tracker.record_result(first, _result(first))
    await tracker.record_capture(second)
    await tracker.record_result(second, _result(second, second=2))
    redis.release_first.set()
    await tracker.flush()

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"]["candle_close"] == "1970-01-01T00:03:00+00:00"
    assert snapshot["rolling"]["completed_pair_events"] == 2
    assert redis.calls == 2
    await tracker.stop()


@pytest.mark.asyncio
async def test_slow_write_coalesces_repeated_updates_until_flush():
    redis = DelayedFirstWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0.5,
    )
    first = _work(subscription, "BTC-USD")
    second = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    first_flush = asyncio.create_task(tracker.flush())
    await redis.first_started.wait()
    for _ in range(20):
        await tracker.record_capture(second)
        await tracker.record_result(second, _result(second, second=2))
    redis.release_first.set()
    await asyncio.sleep(0.05)

    assert redis.calls == 1

    await tracker.flush()
    await first_flush
    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"]["candle_close"] == "1970-01-01T00:03:00+00:00"
    assert redis.calls == 2
    await tracker.stop()


@pytest.mark.asyncio
async def test_publish_failure_is_counted_for_aggregate_health():
    redis = FailingWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    work = _work(subscription, "BTC-USD")

    await tracker.record_capture(work)
    await tracker.flush()

    assert tracker.publish_retries == 1
    assert tracker.publish_failures == 1
    assert redis.calls == 2
    await tracker.stop()


@pytest.mark.parametrize("debounce", [-1, float("nan"), True, "5"])
def test_tracker_rejects_invalid_publish_debounce(debounce):
    with pytest.raises(ValueError, match="publish debounce"):
        StreamBotTelemetryTracker(
            StreamBotTelemetryStore(FakeRedis()),
            StreamSubscriptionIndex((_subscription(),)),
            publish_debounce_seconds=debounce,
        )


@pytest.mark.asyncio
async def test_normal_debounce_coalesces_burst_into_newest_snapshot():
    redis = CountingWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0.05,
    )
    first = _work(subscription, "BTC-USD")
    second = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    await asyncio.sleep(0)
    for _ in range(20):
        await tracker.record_capture(second)
        await tracker.record_result(second, _result(second, second=2))
    await asyncio.wait_for(redis.write_event.wait(), timeout=0.2)
    await asyncio.sleep(0.01)

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"]["candle_close"] == "1970-01-01T00:03:00+00:00"
    assert redis.calls == 1
    await tracker.stop()


@pytest.mark.asyncio
async def test_timed_out_write_retries_newest_exact_account_snapshot(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    redis = HangOnceWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    first = _work(subscription, "BTC-USD")
    second = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    await redis.first_started.wait()
    await tracker.record_capture(second)
    await tracker.record_result(second, _result(second, second=2))
    await asyncio.wait_for(redis.write_event.wait(), timeout=0.1)
    assert tracker.publish_failures == 0
    assert tracker._publisher_task.done() is False

    await tracker.flush()

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"]["candle_close"] == "1970-01-01T00:03:00+00:00"
    assert tracker.publish_retries == 1
    assert tracker.publish_failures == 0
    assert redis.calls == 2
    await tracker.stop()


@pytest.mark.asyncio
async def test_runtime_publisher_retains_scope_after_bounded_transient_timeouts(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    redis = HangTwiceWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0.01,
    )
    work = _work(subscription, "BTC-USD")
    await tracker.start()

    await tracker.record_capture(work)
    await asyncio.wait_for(redis.write_event.wait(), timeout=0.1)

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot is not None
    assert snapshot["latest"]["captured_pairs"] == 1
    assert tracker.publish_retries == 2
    assert tracker.publish_failures == 0
    assert redis.calls == 3
    await tracker.stop()


@pytest.mark.asyncio
async def test_eventual_retry_remains_isolated_across_same_and_different_users(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    redis = SelectiveHangTwiceWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscriptions = (
        _subscription(account_id=10, bot_id=20, user_id=30),
        _subscription(account_id=11, bot_id=21, user_id=30),
        _subscription(account_id=12, bot_id=22, user_id=31),
    )
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex(subscriptions),
        publish_debounce_seconds=0.01,
    )
    await tracker.start()

    for subscription in subscriptions:
        await tracker.record_capture(_work(subscription, "BTC-USD"))
    expected_keys = {
        StreamBotTelemetryStore._key(subscription.account_id, subscription.bot_id)
        for subscription in subscriptions
    }
    await asyncio.wait_for(
        asyncio.gather(*(redis.published.setdefault(key, asyncio.Event()).wait() for key in expected_keys)),
        timeout=0.2,
    )

    assert set(redis.values) == expected_keys
    assert redis.calls[StreamBotTelemetryStore._key(10, 20)] == 3
    assert redis.calls[StreamBotTelemetryStore._key(11, 21)] == 1
    assert redis.calls[StreamBotTelemetryStore._key(12, 22)] == 1
    assert await store.read_bot_stream_telemetry(10, 20, 30) is not None
    assert await store.read_bot_stream_telemetry(11, 21, 30) is not None
    assert await store.read_bot_stream_telemetry(12, 22, 31) is not None
    assert await store.read_bot_stream_telemetry(10, 20, 31) is None
    assert tracker.publish_failures == 0
    await tracker.stop()


@pytest.mark.asyncio
async def test_flush_during_active_timeout_skips_debounce_and_publishes_newest_snapshot(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    redis = HangTwiceWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0.25,
    )
    first = _work(subscription, "BTC-USD")
    final = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    await redis.call_events[0].wait()
    flushing = asyncio.create_task(tracker.flush())
    await redis.call_events[1].wait()
    await tracker.record_capture(final)
    await tracker.record_result(final, _result(final, second=2))
    await flushing

    snapshot = await store.read_bot_stream_telemetry(10, 20, 30)
    assert snapshot["latest"]["candle_close"] == "1970-01-01T00:03:00+00:00"
    assert redis.calls == 3
    assert tracker.publish_failures == 0
    assert tracker._flush_event.is_set() is False
    await tracker.stop()


@pytest.mark.asyncio
async def test_removed_exact_account_scope_does_not_report_unattempted_retry(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    redis = HangOnceWriteRedis()
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        StreamBotTelemetryStore(redis),
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    await tracker.start()

    await tracker.record_capture(_work(subscription, "BTC-USD"))
    await redis.first_started.wait()
    tracker.replace_subscription_index(StreamSubscriptionIndex(()))
    await asyncio.sleep(0.03)

    assert redis.calls == 1
    assert tracker.publish_retries == 0
    assert tracker.publish_failures == 0
    await tracker.stop()


@pytest.mark.asyncio
async def test_removed_scope_during_final_attempt_is_not_counted_as_publish_loss(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.01)
    redis = HangingWriteRedis()
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        StreamBotTelemetryStore(redis),
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    await tracker.start()

    await tracker.record_capture(_work(subscription, "BTC-USD"))
    await redis.call_events[1].wait()
    tracker.replace_subscription_index(StreamSubscriptionIndex(()))
    await asyncio.sleep(0.03)

    assert redis.calls == 2
    assert tracker.publish_retries == 1
    assert tracker.publish_failures == 0
    assert tracker._dirty == set()
    await tracker.stop()


@pytest.mark.asyncio
async def test_non_timeout_runtime_failure_is_terminal_and_does_not_redirty():
    redis = RejectedWriteRedis()
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        StreamBotTelemetryStore(redis),
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    await tracker.start()

    await tracker.record_capture(_work(subscription, "BTC-USD"))
    await asyncio.wait_for(tracker._idle_event.wait(), timeout=0.1)

    assert redis.calls == 2
    assert tracker.publish_retries == 1
    assert tracker.publish_failures == 1
    assert tracker._dirty == set()
    await tracker.stop()


@pytest.mark.asyncio
async def test_flush_allows_two_bounded_attempts_for_every_exact_account_scope(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.1)
    redis = HangingWriteRedis()
    subscriptions = (
        _subscription(account_id=10, bot_id=20, user_id=30),
        _subscription(account_id=11, bot_id=21, user_id=30),
    )
    tracker = StreamBotTelemetryTracker(
        StreamBotTelemetryStore(redis),
        StreamSubscriptionIndex(subscriptions),
        publish_debounce_seconds=0,
    )

    for subscription in subscriptions:
        await tracker.record_capture(_work(subscription, "BTC-USD"))
    await tracker.flush()

    assert tracker.publish_retries == 2
    assert tracker.publish_failures == 2
    assert redis.calls == 4
    assert tracker._dirty == set()
    assert tracker._idle_event.is_set()
    await tracker.stop()


@pytest.mark.asyncio
async def test_stop_flushes_one_final_dirty_wave_recorded_during_active_retry(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.2)
    redis = HangingWriteRedis()
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        StreamBotTelemetryStore(redis),
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    first = _work(subscription, "BTC-USD")
    final = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    await redis.call_events[1].wait()
    await tracker.record_capture(final)
    await tracker.stop()

    assert redis.calls == 4
    assert tracker.publish_retries == 3
    assert tracker.publish_failures == 1
    assert tracker._dirty == set()
    assert tracker._idle_event.is_set()


@pytest.mark.asyncio
async def test_stop_caps_flush_and_counts_the_remaining_exact_scope(monkeypatch):
    monkeypatch.setattr("app.market_stream.bot_telemetry.PUBLISH_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(
        "app.market_stream.bot_telemetry.PUBLISH_FLUSH_TIMEOUT_CAP_SECONDS",
        0.15,
        raising=False,
    )
    redis = HangingWriteRedis()
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(
        StreamBotTelemetryStore(redis),
        StreamSubscriptionIndex((subscription,)),
        publish_debounce_seconds=0,
    )
    first = _work(subscription, "BTC-USD")
    final = _work(subscription, "BTC-USD", start=120)
    await tracker.start()

    await tracker.record_capture(first)
    await redis.call_events[1].wait()
    await tracker.record_capture(final)
    started = asyncio.get_running_loop().time()
    await tracker.stop()

    assert asyncio.get_running_loop().time() - started < 0.25
    assert redis.calls == 3
    assert tracker.publish_retries == 2
    assert tracker.publish_failures == 1
    assert tracker._dirty == set()
    assert tracker._idle_event.is_set()


@pytest.mark.asyncio
async def test_debounce_publishes_each_exact_account_scope_once():
    redis = CountingWriteRedis()
    store = StreamBotTelemetryStore(redis)
    subscriptions = (
        _subscription(account_id=10, bot_id=20, user_id=30),
        _subscription(account_id=11, bot_id=21, user_id=30),
        _subscription(account_id=12, bot_id=22, user_id=31),
    )
    tracker = StreamBotTelemetryTracker(
        store,
        StreamSubscriptionIndex(subscriptions),
        publish_debounce_seconds=0.01,
    )
    await tracker.start()

    for subscription in subscriptions:
        work = _work(subscription, "BTC-USD")
        await tracker.record_capture(work)
        await tracker.record_result(work, _result(work))
    await asyncio.sleep(0.05)

    assert redis.calls == 3
    assert await store.read_bot_stream_telemetry(10, 20, 30) is not None
    assert await store.read_bot_stream_telemetry(11, 21, 30) is not None
    assert await store.read_bot_stream_telemetry(12, 22, 31) is not None
    assert await store.read_bot_stream_telemetry(11, 21, 31) is None
    assert len(redis.values) == 3
    await tracker.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked_reason,expected', [
    ('ONE_MINUTE:insufficient_history', 'warming'),
    ('ONE_MINUTE:gap', 'gap_repair'),
    ('ONE_MINUTE:latest_closed_bucket_missing', 'stale_timeframe'),
])
async def test_waiting_snapshot_is_pending_not_evaluated_or_completed(blocked_reason, expected):
    from dataclasses import replace
    subscription = _subscription()
    store = StreamBotTelemetryStore(FakeRedis())
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
    ready = _work(subscription, 'BTC-USD')
    waiting = replace(ready, snapshot=replace(ready.snapshot, blocked_reasons=(blocked_reason,)))
    for _ in range(3):
        await tracker.record_waiting(waiting)
    await tracker.flush()
    payload = await store.read_bot_stream_telemetry(10, 20, 30)
    latest = payload['latest']
    assert latest['evaluated_pairs'] == latest['suppressed_pairs'] == latest['failed_pairs'] == 0
    assert latest['captured_pairs'] == 0
    assert latest['pending_pairs'] == latest['eligible_pairs'] == 2
    assert latest['coverage_pct'] == 0
    assert latest['degraded_reasons'] == {expected: 1}
    assert latest['evaluation_latency_ms_max'] is None
    assert payload['rolling']['completed_pair_events'] == 0
    assert payload['rolling']['passes'] == 1
    await tracker.record_result(ready, _result(ready))
    await tracker.record_waiting(waiting)
    settled = tracker.snapshot_for_bot(10, 20, 30)
    assert settled['latest']['evaluated_pairs'] == 1
    assert settled['latest']['pending_pairs'] == 1
    assert settled['latest']['degraded_reasons'] == {}
    await tracker.stop()


@pytest.mark.asyncio
async def test_old_waiting_close_cannot_replace_latest_status_and_ready_input_is_rejected():
    from dataclasses import replace
    subscription = _subscription()
    tracker = StreamBotTelemetryTracker(StreamBotTelemetryStore(FakeRedis()), StreamSubscriptionIndex((subscription,)))
    current = _work(subscription, 'BTC-USD', start=120)
    await tracker.record_result(current, _result(current))
    old = _work(subscription, 'BTC-USD', start=60)
    old = replace(old, snapshot=replace(old.snapshot, blocked_reasons=('ONE_MINUTE:gap',)))
    await tracker.record_waiting(old)
    with pytest.raises(ValueError, match='blocked snapshot'):
        await tracker.record_waiting(current)
    snapshot = tracker.snapshot_for_bot(10, 20, 30)
    assert snapshot['latest']['candle_close'] == '1970-01-01T00:03:00+00:00'
    assert snapshot['latest']['evaluated_pairs'] == 1
    assert snapshot['latest']['degraded_reasons'] == {}
    assert snapshot['rolling']['passes'] == 1
