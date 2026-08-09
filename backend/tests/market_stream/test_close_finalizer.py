from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.market_stream.close_finalizer import CanonicalCloseFinalizer
from app.market_stream.gap_repair import RequirementBackfillResult
from app.market_stream.models import ClosedCandle


BASE_TIME = datetime(2026, 8, 9, 13, 20, tzinfo=timezone.utc)


def _candle(*, timeframe="ONE_MINUTE", start=1786281600, close="100"):
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe=timeframe,
        start=start,
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal(close),
        volume=Decimal("2"),
        trade_count=0,
    )


def test_finalizer_waits_for_the_settle_delay_before_requesting_rest():
    backfill = AsyncMock()
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=5)
    raw = _candle()

    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    assert finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    assert finalizer.ready_at == BASE_TIME + timedelta(seconds=5)


@pytest.mark.asyncio
async def test_finalizer_dispatches_only_exact_rest_candle_and_retries_deferred_series():
    raw = _candle()
    canonical = _candle(close="100.5")
    later = _candle(start=raw.start + 60, close="101")
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical, later)},
        deferred=(),
        errors={},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == (canonical,)
    assert result.deferred == ()
    assert finalizer.pending_series == set()
    backfill.backfill_requirements.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): 2},
        end=raw.start + 60,
    )


@pytest.mark.asyncio
async def test_finalizer_keeps_missing_reference_pending_for_retry():
    raw = _candle()
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (_candle(start=raw.start - 60),)},
        deferred=(),
        errors={},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((raw,), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == ()
    assert result.deferred == (("BTC-USD", "ONE_MINUTE", raw.start),)
    assert finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    assert finalizer.ready_at == BASE_TIME + timedelta(seconds=5)


@pytest.mark.asyncio
async def test_finalizer_returns_verified_earliest_bucket_without_waiting_for_later_buckets():
    earliest = _candle(start=1786281600)
    later = _candle(start=1786281660)
    canonical = _candle(start=earliest.start, close="100.5")
    backfill = SimpleNamespace(backfill_requirements=AsyncMock(return_value=RequirementBackfillResult(
        completed={("BTC-USD", "ONE_MINUTE"): (canonical,)},
        deferred=(),
        errors={},
        request_count=1,
    )))
    finalizer = CanonicalCloseFinalizer(backfill, settle_delay_seconds=0)
    finalizer.queue_canonical_closes((later, earliest), queued_at=BASE_TIME)

    result = await finalizer.finalize_ready_candles(now=BASE_TIME)

    assert result.finalized == (canonical,)
    assert finalizer.pending_series == {("BTC-USD", "ONE_MINUTE")}
    backfill.backfill_requirements.assert_awaited_once_with(
        {("BTC-USD", "ONE_MINUTE"): 2},
        end=earliest.start + 60,
    )
