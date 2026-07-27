import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.close_capture import ShadowCloseCaptureCapacityError, ShadowCloseCaptureWriter
from app.market_stream.models import ClosedCandle
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex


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


def _coordinator():
    coordinator = AsyncMock()
    coordinator.subscription_index = StreamSubscriptionIndex((
        BotStreamSubscription(
            bot_id=1,
            category_user_id=100,
            account_id=10,
            strategy_type="indicator_based",
            requirements=(("BTC-USD", "ONE_MINUTE", 100),),
            open_position_product_ids=(),
        ),
    ))
    coordinator.max_pending = 5_000
    return coordinator


@pytest.mark.asyncio
async def test_capture_writer_retries_same_close_after_transient_failure_without_permanent_loss():
    captured = []

    async def capture(candles, **_kwargs):
        captured.append(candles)
        if len(captured) == 1:
            raise TimeoutError("redis response delayed")

    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()

    assert writer.queue_closes((_candle(),)) == 1
    await writer.flush()
    await writer.stop()

    assert captured == [(_candle(),), (_candle(),)]
    assert writer.pending_count == 0
    assert writer.capture_retries == 1
    assert writer.capture_failures == 0


@pytest.mark.asyncio
async def test_capture_writer_does_not_block_ingestion_while_journal_capture_is_delayed():
    capture_started = asyncio.Event()
    release_capture = asyncio.Event()

    async def capture(_candles, **_kwargs):
        capture_started.set()
        await release_capture.wait()

    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()

    writer.queue_closes((_candle(),))
    await capture_started.wait()
    assert writer.pending_count == 1

    release_capture.set()
    await writer.flush()
    await writer.stop()
    assert writer.pending_count == 0


@pytest.mark.asyncio
async def test_capture_writer_coalesces_duplicate_sources_but_preserves_distinct_closes():
    coordinator = _coordinator()
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)

    assert writer.queue_closes((_candle(), _candle(), _candle(120))) == 2
    assert writer.pending_count == 2
    await writer.start()
    await writer.flush()
    await writer.stop()

    coordinator.capture_closes.assert_awaited_once_with(
        (_candle(), _candle(120)),
        subscription_index=coordinator.subscription_index,
    )
    assert writer.peak_pending_count == 2


@pytest.mark.asyncio
async def test_capture_writer_fails_closed_when_pending_capacity_is_exhausted():
    coordinator = _coordinator()
    writer = ShadowCloseCaptureWriter(coordinator, max_pending=1, retry_delay_seconds=0)

    writer.queue_closes((_candle(),))
    with pytest.raises(ShadowCloseCaptureCapacityError, match="capacity"):
        writer.queue_closes((_candle(120),))

    assert writer.pending_count == 1
    assert writer.capture_failures == 1
    assert writer.telemetry() == {
        "capture_pending": 1,
        "capture_pending_closes": 1,
        "capture_pending_capacity": 1,
        "capture_peak_pending": 1,
        "capture_retries": 0,
        "capture_failures": 1,
    }


@pytest.mark.asyncio
async def test_capture_writer_shutdown_is_bounded_and_counts_unflushed_close():
    capture_started = asyncio.Event()

    async def capture(_candles, **_kwargs):
        capture_started.set()
        await asyncio.Event().wait()

    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(
        coordinator,
        retry_delay_seconds=0,
        shutdown_timeout_seconds=0.01,
    )
    await writer.start()
    writer.queue_closes((_candle(),))
    await capture_started.wait()

    await writer.stop()

    assert writer.pending_count == 0
    assert writer.capture_failures == 1


@pytest.mark.asyncio
async def test_close_queued_during_failed_capture_is_retained_for_following_batch():
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    captured = []

    async def capture(candles, **_kwargs):
        captured.append(candles)
        if len(captured) == 1:
            first_started.set()
            await release_first.wait()
            raise TimeoutError("redis response delayed")

    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()
    writer.queue_closes((_candle(),))
    await first_started.wait()

    writer.queue_closes((_candle(120),))
    release_first.set()
    await writer.flush()
    await writer.stop()

    assert captured == [(_candle(),), (_candle(), _candle(120))]
    assert writer.pending_count == 0
    assert writer.capture_retries == 1
    assert writer.capture_failures == 0


@pytest.mark.asyncio
async def test_deterministic_capture_failure_is_counted_without_poisoning_later_closes():
    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = RuntimeError("invalid capture contract")
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()

    writer.queue_closes((_candle(),))
    await writer.flush()
    await writer.stop()

    assert coordinator.capture_closes.await_count == 1
    assert writer.pending_count == 0
    assert writer.capture_retries == 0
    assert writer.capture_failures == 1


@pytest.mark.asyncio
async def test_stop_cancels_replacement_worker_started_to_flush_pending_work():
    coordinator = _coordinator()
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()
    original_task = writer._task
    original_task.cancel()
    await asyncio.gather(original_task, return_exceptions=True)
    writer.queue_closes((_candle(),))

    await writer.stop()

    assert writer.pending_count == 0
    assert not any(
        task.get_name() == "stream-shadow-close-capture" and not task.done()
        for task in asyncio.all_tasks()
    )
