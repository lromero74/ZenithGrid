import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.gap_repair import BackfillError, BoundedCandleBackfill
from app.market_stream.candle_store import CandleStore
from app.market_stream.models import ProductStreamState


def _rest_candle(start: int):
    return {
        "start": str(start),
        "open": "100",
        "high": "101",
        "low": "99",
        "close": "100.5",
        "volume": "2.5",
    }


@pytest.mark.asyncio
async def test_backfill_converts_rest_candles_to_oldest_first_decimal_records():
    fetch = AsyncMock(return_value=[_rest_candle(120), _rest_candle(60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=5)

    candles = await service.backfill("BTC-USD", lookback=2, end=180)

    assert [candle.start for candle in candles] == [60, 120]
    assert all(candle.timeframe == "ONE_MINUTE" for candle in candles)
    assert all(candle.trade_count == 0 for candle in candles)
    assert candles[0].close == Decimal("100.5")
    fetch.assert_awaited_once_with("BTC-USD", 60, 180, "ONE_MINUTE")


@pytest.mark.asyncio
async def test_backfill_many_enforces_request_budget_and_concurrency():
    active = 0
    peak = 0

    async def fetch(product_id, start, end, granularity):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return [_rest_candle(end - 60)]

    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=2, max_requests_per_run=3)

    result = await service.backfill_many(
        ["ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"],
        lookback=1,
        end=180,
    )

    assert tuple(result.completed) == ("ADA-USD", "BTC-USD", "ETH-USD")
    assert result.deferred == ("SOL-USD", "XRP-USD")
    assert result.request_count == 3
    assert peak == 2


@pytest.mark.asyncio
async def test_backfill_many_rotates_past_deferred_products_on_later_runs():
    fetch = AsyncMock(side_effect=lambda _product, _start, end, _granularity: [_rest_candle(end - 60)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_concurrency=1, max_requests_per_run=2)
    products = ["ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"]

    first = await service.backfill_many(products, lookback=1, end=180)
    second = await service.backfill_many(products, lookback=1, end=240)
    third = await service.backfill_many(products, lookback=1, end=300)

    assert tuple(first.completed) == ("ADA-USD", "BTC-USD")
    assert tuple(second.completed) == ("ETH-USD", "SOL-USD")
    assert tuple(third.completed) == ("XRP-USD", "ADA-USD")


@pytest.mark.asyncio
async def test_backfill_rejects_more_than_coinbase_single_request_limit():
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(), max_requests_per_run=1)

    with pytest.raises(ValueError, match="300"):
        await service.backfill("BTC-USD", lookback=301, end=18000)


@pytest.mark.asyncio
async def test_repair_gap_atomically_replaces_store_history():
    fetch = AsyncMock(return_value=[_rest_candle(60), _rest_candle(120)])
    service = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    store = CandleStore()
    store.set_requirement("BTC-USD", "ONE_MINUTE", 2)

    candles = await service.repair_gap(store, "BTC-USD", lookback=2, end=180)

    assert store.get_history("BTC-USD", "ONE_MINUTE") == candles
    assert store.get_health(
        "BTC-USD",
        "ONE_MINUTE",
        now=datetime.fromtimestamp(180, tz=timezone.utc),
        stale_after_seconds=10,
    ) is ProductStreamState.HEALTHY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "candles",
    [
        [_rest_candle(60), _rest_candle(60)],
        [_rest_candle(61)],
    ],
)
async def test_backfill_rejects_duplicate_or_misaligned_rest_history(candles):
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=candles), max_requests_per_run=1)

    with pytest.raises(BackfillError):
        await service.backfill("BTC-USD", lookback=2, end=180)


@pytest.mark.asyncio
async def test_empty_backfill_is_reported_as_error_not_completed():
    service = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=[]), max_requests_per_run=1)

    result = await service.backfill_many(["BTC-USD"], lookback=2, end=180)

    assert result.completed == {}
    assert "BTC-USD" in result.errors
