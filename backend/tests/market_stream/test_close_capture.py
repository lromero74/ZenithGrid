import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest

import app.market_stream.close_capture as close_capture_module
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


def _two_account_coordinator():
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
        BotStreamSubscription(
            bot_id=2,
            category_user_id=200,
            account_id=20,
            strategy_type="indicator_based",
            requirements=(("ETH-USD", "ONE_MINUTE", 100),),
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
    assert writer._pending_closes_by_account == {}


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


def _time_single_queues(pending_backlog: int, calls: int = 300) -> float:
    import time

    writer = ShadowCloseCaptureWriter(_coordinator(), max_pending=10**9, retry_delay_seconds=0)
    # Writer task never started: the backlog stays pending, like a stalled
    # downstream in prod.
    writer.queue_closes(tuple(_candle(60 * (i + 1)) for i in range(pending_backlog)))
    base = 60 * (pending_backlog + 10)
    started = time.perf_counter()
    for i in range(calls):
        writer.queue_closes((_candle(base + 60 * i),))
    return time.perf_counter() - started


@pytest.mark.asyncio
async def test_queue_cost_does_not_grow_with_pending_backlog():
    """Prod (2026-09-25): ~25k pending closes made every queue_closes copy the
    whole backlog and re-sum it, pinning the trader's event loop at 100% CPU
    (keepalive reconnect storms, stale feeds, warmup never finishing). Queuing
    one close must cost the same whatever the backlog."""
    small = min(_time_single_queues(200) for _ in range(3))
    large = min(_time_single_queues(20_000) for _ in range(3))
    assert large < small * 5, f"queue cost scales with backlog: 200->{small:.4f}s 20000->{large:.4f}s"


@pytest.mark.asyncio
async def test_pending_count_tracks_every_mutation():
    coordinator = _coordinator()
    writer = ShadowCloseCaptureWriter(coordinator, max_pending=3, retry_delay_seconds=0)

    def true_total():
        return sum(item.work_count for item in writer._pending.values())

    writer.queue_closes((_candle(60), _candle(120)))
    assert writer.pending_count == true_total() == 2
    assert writer._pending_closes_by_account == {10: 2}
    writer.queue_closes((_candle(60),))  # duplicate: no change
    assert writer.pending_count == true_total() == 2
    assert writer._pending_closes_by_account == {10: 2}
    with pytest.raises(ShadowCloseCaptureCapacityError):
        writer.queue_closes((_candle(180), _candle(240)))  # 2 + 2 > 3: rejected whole
    assert writer.pending_count == true_total() == 2
    assert writer._pending_closes_by_account == {10: 2}
    assert writer.capture_failures == 2

    await writer.flush()  # coordinator accepts: backlog drains
    assert writer.pending_count == true_total() == 0
    assert writer._pending_closes_by_account == {}

    coordinator.capture_closes.side_effect = ValueError("stored shadow work conflicts")
    writer.queue_closes((_candle(300),))
    await writer.flush()  # rejected batch is dropped and counted
    assert writer.pending_count == true_total() == 0
    assert writer._pending_closes_by_account == {}
    await writer.stop()


def test_capture_batch_skips_sort_when_every_pending_account_is_blocked(monkeypatch):
    coordinator = _two_account_coordinator()
    coordinator.account_capture_headroom = Mock(return_value=0)
    writer = ShadowCloseCaptureWriter(coordinator, max_pending=20_000)
    closes = tuple(
        _candle(60 * index, "BTC-USD" if index % 2 else "ETH-USD")
        for index in range(1, 10_001)
    )
    writer.queue_closes(closes)

    def fail_if_sorted(*_args, **_kwargs):
        pytest.fail("blocked backlog was sorted instead of returning before the scan")

    monkeypatch.setattr(close_capture_module, "sorted", fail_if_sorted, raising=False)

    assert writer._next_batch(work_limit=1_000, headroom=1_000) == ((), ())
    assert coordinator.account_capture_headroom.call_count == 2


def test_capture_batch_after_drain_keeps_earliest_admissible_order():
    coordinator = _two_account_coordinator()
    headroom = {10: 0, 20: 0}
    coordinator.account_capture_headroom = Mock(side_effect=lambda account_id: headroom[account_id])
    writer = ShadowCloseCaptureWriter(coordinator)
    closes = (
        _candle(60, "BTC-USD"),
        _candle(60, "ETH-USD"),
        _candle(120, "BTC-USD"),
        _candle(120, "ETH-USD"),
    )
    writer.queue_closes(closes)

    assert writer._next_batch(work_limit=3, headroom=3) == ((), ())

    headroom.update({10: 1, 20: 2})
    keys, queued = writer._next_batch(work_limit=3, headroom=3)
    assert tuple(item.candle for item in queued) == (
        _candle(60, "BTC-USD"),
        _candle(60, "ETH-USD"),
        _candle(120, "ETH-USD"),
    )
    assert keys == (
        ("BTC-USD", "ONE_MINUTE", 60),
        ("ETH-USD", "ONE_MINUTE", 60),
        ("ETH-USD", "ONE_MINUTE", 120),
    )


def test_blocked_account_does_not_starve_an_admissible_account():
    coordinator = _two_account_coordinator()
    coordinator.account_capture_headroom = Mock(side_effect=lambda account_id: 0 if account_id == 10 else 1)
    writer = ShadowCloseCaptureWriter(coordinator)
    writer.queue_closes((_candle(60, "BTC-USD"), _candle(60, "ETH-USD")))

    keys, queued = writer._next_batch(work_limit=1, headroom=1)

    assert keys == (("ETH-USD", "ONE_MINUTE", 60),)
    assert tuple(item.candle for item in queued) == (_candle(60, "ETH-USD"),)
