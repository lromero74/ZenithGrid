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
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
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
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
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
