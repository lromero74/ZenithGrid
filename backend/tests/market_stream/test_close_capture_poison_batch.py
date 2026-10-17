import asyncio
from unittest.mock import Mock

import pytest

from app.market_stream.close_capture import ShadowCloseCaptureWriter
from app.market_stream.shadow_work_journal import ShadowWorkJournalCapacityError
from tests.market_stream.test_close_capture import _candle, _coordinator


@pytest.mark.asyncio
async def test_capture_writer_splits_batch_that_exceeds_per_account_journal_capacity():
    """A batch bigger than the journal's per-account cap can never fit, so
    retrying it unchanged livelocks (prod: count frozen at 3655 for 3h)."""
    per_account_cap = 2
    captured = []

    async def capture(candles, **_kwargs):
        if len(candles) > per_account_cap:
            raise ShadowWorkJournalCapacityError("per-account capacity")
        captured.extend(candles)

    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0.001)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(6)))

    try:
        await asyncio.wait_for(writer.flush(), timeout=1.0)
    finally:
        await writer.stop()

    assert len(captured) == 6
    assert writer.pending_count == 0


@pytest.mark.asyncio
async def test_capture_writer_batch_that_fits_is_captured_in_one_call():
    coordinator = _coordinator()
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(6)))
    await writer.flush()
    await writer.stop()

    assert coordinator.capture_closes.await_count == 1
    assert writer.pending_count == 0


@pytest.mark.asyncio
async def test_capture_writer_single_close_that_never_fits_retries_with_delay_and_logs(caplog):
    coordinator = _coordinator()
    coordinator.capture_closes.side_effect = ShadowWorkJournalCapacityError("full")
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0.05, shutdown_timeout_seconds=0.1)
    await writer.start()
    writer.queue_closes((_candle(),))
    await asyncio.sleep(0.3)
    calls = coordinator.capture_closes.await_count
    await writer.stop()

    assert 2 <= calls <= 8  # honors retry_delay_seconds: no hot spin
    assert "a single close cannot be captured" in caplog.text


def _headroom_coordinator(global_headroom=5000, account_headroom=2000):
    coordinator = _coordinator()
    coordinator.headroom = {"global": global_headroom, "account": account_headroom}
    coordinator.capture_headroom = Mock(side_effect=lambda: coordinator.headroom["global"])
    coordinator.account_capture_headroom = Mock(side_effect=lambda _account_id: coordinator.headroom["account"])
    coordinator.drain_event = asyncio.Event()
    return coordinator


@pytest.mark.asyncio
async def test_zero_headroom_builds_nothing_and_never_calls_capture_closes():
    coordinator = _headroom_coordinator(global_headroom=0)
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=30)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(3)))
    await asyncio.sleep(0.1)

    assert coordinator.capture_closes.await_count == 0
    assert writer.pending_count == 3
    await writer.stop()


@pytest.mark.asyncio
async def test_drain_signal_wakes_writer_without_waiting_for_retry_delay():
    coordinator = _headroom_coordinator(global_headroom=0)
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=30)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(3)))
    await asyncio.sleep(0.05)
    assert coordinator.capture_closes.await_count == 0

    coordinator.headroom["global"] = 5000
    coordinator.drain_event.set()
    await asyncio.wait_for(writer.flush(), timeout=1.0)
    await writer.stop()

    assert coordinator.capture_closes.await_count == 1
    assert writer.pending_count == 0


@pytest.mark.asyncio
async def test_headroom_below_minimum_ignores_drain_wakes_without_building_batches():
    coordinator = _headroom_coordinator(global_headroom=1)
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=30, min_capture_headroom=3)
    real_next_batch = writer._next_batch
    writer._next_batch = Mock(side_effect=real_next_batch)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(6)))
    await asyncio.sleep(0.02)
    for _ in range(5):
        coordinator.drain_event.set()
        await asyncio.sleep(0.01)

    assert writer._next_batch.call_count == 0
    assert coordinator.capture_closes.await_count == 0

    coordinator.headroom["global"] = 3
    coordinator.drain_event.set()
    await asyncio.sleep(0.05)
    assert coordinator.capture_closes.await_count >= 1
    await writer.stop()


@pytest.mark.asyncio
async def test_backlog_smaller_than_minimum_headroom_is_still_captured():
    coordinator = _headroom_coordinator(global_headroom=2)
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=30, min_capture_headroom=5)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(2)))
    await asyncio.wait_for(writer.flush(), timeout=1.0)
    await writer.stop()

    assert coordinator.capture_closes.await_count == 1
    assert writer.pending_count == 0


@pytest.mark.asyncio
async def test_headroom_caps_the_batch_size():
    coordinator = _headroom_coordinator(global_headroom=2)
    sizes = []

    async def capture(candles, **_kwargs):
        sizes.append(len(candles))

    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0, min_capture_headroom=1)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(5)))
    await asyncio.wait_for(writer.flush(), timeout=1.0)
    await writer.stop()

    assert sizes == [2, 2, 1]


@pytest.mark.asyncio
async def test_race_capacity_error_after_precheck_still_halves_the_batch():
    coordinator = _headroom_coordinator()
    captured = []

    async def capture(candles, **_kwargs):
        if len(candles) > 2:
            raise ShadowWorkJournalCapacityError("race")
        captured.extend(candles)

    coordinator.capture_closes.side_effect = capture
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0.001)
    await writer.start()
    writer.queue_closes(tuple(_candle(start=60 * (i + 1)) for i in range(6)))
    await asyncio.wait_for(writer.flush(), timeout=1.0)
    await writer.stop()

    assert len(captured) == 6


@pytest.mark.asyncio
async def test_delayed_warning_is_rate_limited(caplog):
    coordinator = _headroom_coordinator()
    coordinator.capture_closes.side_effect = ShadowWorkJournalCapacityError("full")
    writer = ShadowCloseCaptureWriter(coordinator, retry_delay_seconds=0.005, shutdown_timeout_seconds=0.1)
    await writer.start()
    writer.queue_closes((_candle(),))
    await asyncio.sleep(0.3)
    retries = writer.capture_retries
    await writer.stop()

    assert retries > 5
    delayed = [r for r in caplog.records if "close capture delayed" in r.getMessage()]
    assert len(delayed) == 1
