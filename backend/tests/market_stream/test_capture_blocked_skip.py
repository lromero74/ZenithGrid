"""Blocked snapshots must skip O(candles) validation; ready ones must not.

Incident: every candle close built FULL O(candles) ``AsOfCandleSeries``
validation inside ``capture_closes`` -> ``snapshot_as_of`` ->
``build_as_of_series`` even when the snapshot was blocked (warming histories)
and discarded — evaluations were 0% yet 66% of trader CPU (py-spy, 1484
samples) sat in ``capture_closes`` building validated series nobody consumed.

Pinned semantics:
* blocked (reasons already proven from cheap metadata: health, counts,
  last-start) -> series/snapshot built via the ``from_trusted`` path, no
  per-candle validation, candles tuple still preserved for ``narrow_snapshot``
  slicing, ``blocked_reasons`` identical;
* ready -> full validation still rejects bad candles.
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

import app.market_stream.models as models
import app.market_stream.pipeline as pipeline_module
from app.market_stream.models import (
    AsOfCandleSeries,
    AsOfCandleSnapshot,
    ClosedCandle,
    ProductStreamState,
    build_as_of_series,
)
from app.market_stream.pipeline import StreamCandlePipeline
from app.utils.candle_utils import TIMEFRAME_MAP


NOW = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)
TIMEFRAME = "ONE_MINUTE"
INTERVAL = TIMEFRAME_MAP[TIMEFRAME]
AS_OF_END = 10_000_000 * TIMEFRAME_MAP[TIMEFRAME] + TIMEFRAME_MAP[TIMEFRAME]
EXPECTED_START = ((AS_OF_END // INTERVAL) * INTERVAL) - INTERVAL


def _candle(start: int) -> ClosedCandle:
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe=TIMEFRAME,
        start=start,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("1"),
        trade_count=1,
    )


def _overfull_candles() -> tuple[ClosedCandle, ...]:
    """Three aligned candles for a lookback of 2: full validation rejects."""
    return (
        _candle(EXPECTED_START - 2 * INTERVAL),
        _candle(EXPECTED_START - INTERVAL),
        _candle(EXPECTED_START),
    )


def test_blocked_series_skips_validation_but_keeps_reasons_and_candles():
    """Red on pre-fix code: full ``AsOfCandleSeries(...)`` raises here."""
    candles = _overfull_candles()
    series, reasons = build_as_of_series(TIMEFRAME, 2, AS_OF_END, candles, ProductStreamState.GAP)
    assert reasons == (f"{TIMEFRAME}:gap",)
    assert series.candles == candles  # narrow_snapshot still slices these
    assert series.health is ProductStreamState.GAP
    assert not series.candles or series.candles[-1].start == EXPECTED_START
    # Same reasons the validating path reports for a well-formed blocked window.
    well_formed, well_formed_reasons = build_as_of_series(
        TIMEFRAME, 2, AS_OF_END, candles[-2:], ProductStreamState.GAP,
    )
    assert reasons == well_formed_reasons


def test_blocked_series_with_unordered_candles_is_accepted_but_flagged():
    """Red on pre-fix code: ordering validation raises here."""
    candles = (_candle(EXPECTED_START), _candle(EXPECTED_START - INTERVAL))
    series, reasons = build_as_of_series(
        TIMEFRAME, 2, AS_OF_END, candles, ProductStreamState.GAP,
    )
    trusted_series, trusted_reasons = build_as_of_series(
        TIMEFRAME, 2, AS_OF_END, candles, ProductStreamState.GAP, trusted=True,
    )
    assert reasons == trusted_reasons != ()
    assert series.candles == candles == trusted_series.candles


def test_ready_series_still_rejects_invalid_candles():
    """Ready path must keep full validation: overfull window raises."""
    with pytest.raises(ValueError, match="requested lookback"):
        build_as_of_series(TIMEFRAME, 2, AS_OF_END, _overfull_candles(), ProductStreamState.HEALTHY)


def test_ready_series_still_rejects_unordered_candles():
    """Ready path must keep full validation: unordered window raises."""
    candles = (
        _candle(EXPECTED_START - INTERVAL),
        _candle(EXPECTED_START - 2 * INTERVAL),
        _candle(EXPECTED_START),
    )
    with pytest.raises(ValueError, match="unique and ordered"):
        build_as_of_series(TIMEFRAME, 3, AS_OF_END, candles, ProductStreamState.HEALTHY)


@pytest.mark.asyncio
async def test_blocked_snapshot_skips_full_construction(monkeypatch):
    """Red on pre-fix code: blocked ``snapshot_as_of`` pays full O(candles)
    ``AsOfCandleSeries`` + ``AsOfCandleSnapshot`` validation."""
    series_inits = []
    snapshot_inits = []

    class CountingSeries(AsOfCandleSeries):
        def __init__(self, *args, **kwargs):
            series_inits.append(args)
            super().__init__(*args, **kwargs)

    class CountingSnapshot(AsOfCandleSnapshot):
        def __init__(self, *args, **kwargs):
            snapshot_inits.append(args)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(models, "AsOfCandleSeries", CountingSeries)
    monkeypatch.setattr(pipeline_module, "AsOfCandleSnapshot", CountingSnapshot)

    pipeline = StreamCandlePipeline(redis=AsyncMock())
    product_id = "BTC-USD"
    pipeline.configure_requirements({(product_id, TIMEFRAME): 200})
    # Short on purpose: insufficient history -> blocked, valid candles.
    for i in range(30):
        pipeline.store.append(_candle_for(product_id, EXPECTED_START - (30 - 1 - i) * INTERVAL), recorded_at=NOW)

    snapshot = await pipeline.snapshot_as_of(product_id, {TIMEFRAME: 200}, as_of_end=AS_OF_END)

    assert not snapshot.ready
    assert snapshot.blocked_reasons == (f"{TIMEFRAME}:warming", f"{TIMEFRAME}:insufficient_history")
    assert series_inits == []
    assert snapshot_inits == []


@pytest.mark.asyncio
async def test_narrow_of_skipped_blocked_snapshot_matches_direct():
    """A skipped (unvalidated) blocked snapshot must still narrow exactly."""
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    product_id = "BTC-USD"
    pipeline.configure_requirements({(product_id, TIMEFRAME): 200})
    for i in range(30):
        pipeline.store.append(_candle_for(product_id, EXPECTED_START - (30 - 1 - i) * INTERVAL), recorded_at=NOW)

    shared = await pipeline.snapshot_as_of(product_id, {TIMEFRAME: 200}, as_of_end=AS_OF_END)
    narrowed = pipeline.narrow_snapshot(shared, {TIMEFRAME: 50})
    direct = await pipeline.snapshot_as_of(product_id, {TIMEFRAME: 50}, as_of_end=AS_OF_END)

    assert narrowed.blocked_reasons == direct.blocked_reasons
    assert narrowed.ready == direct.ready
    assert [(item.timeframe, item.required_lookback, item.health, item.candles) for item in narrowed.series] == [
        (item.timeframe, item.required_lookback, item.health, item.candles) for item in direct.series
    ]


def _candle_for(product_id: str, start: int) -> ClosedCandle:
    candle = _candle(start)
    return ClosedCandle(
        product_id=product_id,
        timeframe=candle.timeframe,
        start=candle.start,
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        volume=candle.volume,
        trade_count=candle.trade_count,
    )
