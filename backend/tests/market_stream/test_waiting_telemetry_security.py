"""Waiting-for-history diagnostics retain exact account and category isolation."""
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from app.market_stream.bot_telemetry import StreamBotTelemetryStore, StreamBotTelemetryTracker
from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.models import AsOfCandleSeries, AsOfCandleSnapshot, ProductStreamState
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


@pytest.mark.asyncio
async def test_waiting_diagnostics_reject_forged_scope_and_never_report_evaluations():
    redis = AsyncMock()
    store = StreamBotTelemetryStore(redis)
    subscription = BotStreamSubscription(
        account_id=10, bot_id=20, category_user_id=30, strategy_type="indicator_based",
        requirements=(("ETH-BTC", "ONE_MINUTE", 100),), open_position_product_ids=(),
    )
    tracker = StreamBotTelemetryTracker(store, StreamSubscriptionIndex((subscription,)))
    work = ShadowEvaluationWork(
        subscription=subscription, trigger_timeframe="ONE_MINUTE", trigger_start=60,
        snapshot=AsOfCandleSnapshot(
            product_id="ETH-BTC", as_of_end=120, blocked_reasons=("warming",),
            series=(AsOfCandleSeries(
                timeframe="ONE_MINUTE", required_lookback=100, candles=(),
                health=ProductStreamState.WARMING,
            ),),
        ),
    )
    try:
        # A second account under the same user and another user's category cannot
        # write diagnostics into this bot's registered scope.
        for forged in (replace(subscription, account_id=11), replace(subscription, category_user_id=31)):
            await tracker.record_waiting(replace(work, subscription=forged))
            assert tracker.snapshot_for_bot(forged.account_id, forged.bot_id, forged.category_user_id) is None
        assert tracker.snapshot_for_bot(10, 20, 30) is None
        await tracker.record_waiting(work)
        await tracker.flush()
        redis.set.assert_awaited_once()
        key, encoded = redis.set.await_args.args
        assert key == "zenith:market-stream:bot-telemetry:account:10:bot:20"
        # Even a malformed/misrouted Redis response cannot bypass embedded scope.
        redis.get.return_value = encoded
        assert await store.read_bot_stream_telemetry(11, 20, 30) is None
        assert await store.read_bot_stream_telemetry(10, 20, 31) is None
        payload = await store.read_bot_stream_telemetry(10, 20, 30)
        assert payload["latest"]["pending_pairs"] == 1
        assert payload["latest"]["evaluated_pairs"] == 0
        assert payload["latest"]["captured_pairs"] == 0
        assert payload["latest"]["coverage_pct"] == 0
        assert payload["rolling"]["completed_pair_events"] == 0
        assert "ETH-BTC" not in encoded
    finally:
        await tracker.stop()
