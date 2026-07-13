import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.models import ClosedCandle, ProductStreamState, TradeEvent
from app.market_stream.pipeline import StreamCandlePipeline


BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)


def _trade(trade_id: str, seconds: int, product_id: str = "BTC-USD") -> TradeEvent:
    return TradeEvent(
        product_id=product_id,
        trade_id=trade_id,
        price=Decimal("100"),
        size=Decimal("1"),
        side="BUY",
        event_time=BASE_TIME + timedelta(seconds=seconds),
        sequence_num=None,
    )


def _checkpoint(product_id: str = "BTC-USD") -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=int(BASE_TIME.timestamp()),
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
        volume=Decimal("2"),
        trade_count=2,
    )


@pytest.mark.asyncio
async def test_restore_seeds_store_and_builder_without_failing_other_products():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.side_effect = [_checkpoint(), ValueError("corrupt")]
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    restored = await pipeline.restore(("BTC-USD", "ETH-USD"), started_at=BASE_TIME)
    result = await pipeline.process_trades(
        (_trade("late", 30),),
        received_at=BASE_TIME + timedelta(seconds=90),
        product_ids=("BTC-USD",),
    )

    assert restored == 1
    assert pipeline.restore_failures == 1
    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (_checkpoint(),)
    assert result == ()
    assert pipeline.quarantined_trade_count == 1


@pytest.mark.asyncio
async def test_process_trades_closes_stores_and_checkpoints_ready_candle():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    await pipeline.process_trades(
        (_trade("one", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert len(closed) == 1
    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == closed
    checkpoints.save_checkpoint.assert_awaited_once_with(closed[0])


@pytest.mark.asyncio
async def test_checkpoint_write_failure_keeps_closed_candle_available():
    checkpoints = AsyncMock()
    checkpoints.save_checkpoint.side_effect = ConnectionError("redis unavailable")
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    await pipeline.process_trades(
        (_trade("one", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == closed
    assert pipeline.checkpoint_failures == 1


@pytest.mark.asyncio
async def test_midminute_restart_quarantines_partial_first_bucket():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=30))

    await pipeline.process_trades(
        (_trade("partial", 40),), received_at=BASE_TIME + timedelta(seconds=40), product_ids=("BTC-USD",),
    )
    partial = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (_trade("complete", 65),), received_at=BASE_TIME + timedelta(seconds=65), product_ids=("BTC-USD",),
    )
    complete = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=122), product_ids=("BTC-USD",),
    )

    assert partial == ()
    assert [candle.start for candle in complete] == [int(BASE_TIME.timestamp()) + 60]
    assert pipeline.quarantined_trade_count == 1
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_hung_checkpoint_write_times_out_without_losing_candle():
    never = AsyncMock()
    never.save_checkpoint.side_effect = _wait_forever
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=never, checkpoint_timeout_seconds=0.01,
    )
    await pipeline.process_trades(
        (_trade("one", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )

    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == closed
    assert pipeline.checkpoint_failures == 1


@pytest.mark.asyncio
async def test_hung_restore_does_not_block_other_product_checkpoint():
    checkpoints = AsyncMock()

    async def load(product_id, _timeframe):
        if product_id == "BTC-USD":
            await asyncio.Event().wait()
        return _checkpoint(product_id)

    checkpoints.load_checkpoint.side_effect = load
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.01,
        restore_concurrency=2,
    )

    restored = await pipeline.restore(("BTC-USD", "ETH-USD"), started_at=BASE_TIME)

    assert restored == 1
    assert pipeline.restore_failures == 1
    assert pipeline.store.get_history("ETH-USD", "ONE_MINUTE") == (_checkpoint("ETH-USD"),)


@pytest.mark.asyncio
async def test_disconnect_quarantine_prevents_incomplete_bucket_publication():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.process_trades(
        (_trade("before-disconnect", 1),),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD",),
    )

    dropped = await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=10),
    )
    await pipeline.process_trades(
        (_trade("after-reconnect", 20),),
        received_at=BASE_TIME + timedelta(seconds=20),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert dropped == 1
    assert closed == ()
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    checkpoints.save_checkpoint.assert_not_awaited()


@pytest.mark.asyncio
async def test_disconnect_after_boundary_quarantines_dropped_prior_minute_bucket():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.process_trades(
        (_trade("before-boundary", 50),),
        received_at=BASE_TIME + timedelta(seconds=50),
        product_ids=("BTC-USD",),
    )

    dropped = await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=60, milliseconds=500),
    )
    await pipeline.process_trades(
        (_trade("replayed-prior-minute", 55),),
        received_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )

    assert dropped == 1
    assert closed == ()
    checkpoints.save_checkpoint.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_boundary_startup_quarantines_until_first_full_minute():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME)

    await pipeline.process_trades(
        (_trade("startup", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert closed == ()
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_checkpoint_writes_respect_global_pipeline_concurrency_limit():
    active = 0
    peak = 0

    async def save(_candle):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1

    checkpoints = AsyncMock()
    checkpoints.save_checkpoint.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=checkpoints, checkpoint_write_concurrency=1,
    )
    await pipeline.process_trades(
        (_trade("btc", 1), _trade("eth", 1, "ETH-USD")),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD", "ETH-USD"),
    )

    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD", "ETH-USD"),
    )

    assert peak == 1


async def _wait_forever(_candle):
    await asyncio.Event().wait()
