"""Pass-cost telemetry on the canonical_finalizer health block (additive, cumulative like other counters)."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.market_stream.close_finalizer import CanonicalCloseFinalizer
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.health import StreamHealthTracker
from app.market_stream.models import ClosedCandle

T0 = datetime(2026, 10, 3, 16, 0, tzinfo=timezone.utc)
LEGACY = {
    "pending", "ready", "attempted", "finalized", "deferred", "capacity_deferred", "rest_errors",
    "exact_candle_missing", "requests",
}
NEW_INT = {"passes", "plan_calls_total", "requirements_max"}
NEW_FLOAT = {"pass_seconds_total", "pass_seconds_max", "plan_seconds_total"}


def _candle(product, start):
    v = Decimal(1)
    return ClosedCandle(product_id=product, timeframe="ONE_MINUTE", start=start, open=v, high=v, low=v,
                        close=v, volume=v, trade_count=1)


def _finalizer(n):
    async def fetch(*_a):
        raise RuntimeError("stub")

    f = CanonicalCloseFinalizer(BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=20),
                                max_requests_per_minute=300)
    start = int(T0.timestamp() // 60) * 60 - 60
    f.queue_canonical_closes(tuple(_candle(f"P{i}-USD", start) for i in range(n)), queued_at=T0)
    return f


def test_fields_present_with_zero_values_before_any_pass():
    t = _finalizer(3).finalization_telemetry(now=T0)
    assert set(t) == LEGACY | NEW_INT | NEW_FLOAT
    assert all(t[k] == 0 for k in NEW_INT) and all(t[k] == 0.0 for k in NEW_FLOAT)


def test_fields_accumulate_across_passes_and_legacy_counters_unchanged():
    f = _finalizer(30)

    async def go():
        now = T0 + timedelta(seconds=10)
        await f.finalize_ready_candles(now=now, request_limit=2)
        mid = f.finalization_telemetry(now=now)
        now += timedelta(seconds=6)
        await f.finalize_ready_candles(now=now, request_limit=2)
        return mid, f.finalization_telemetry(now=now)

    mid, end = asyncio.run(go())
    assert (mid["passes"], mid["plan_calls_total"], mid["requirements_max"]) == (1, 30, 30)
    assert (end["passes"], end["plan_calls_total"], end["requirements_max"]) == (2, 60, 30)
    assert 0 < mid["plan_seconds_total"] <= mid["pass_seconds_total"] <= end["pass_seconds_total"]
    assert mid["pass_seconds_max"] <= end["pass_seconds_max"] <= end["pass_seconds_total"]
    assert end["plan_seconds_total"] >= mid["plan_seconds_total"]
    # legacy counters: same values as before this telemetry existed (see test_finalize_pass_capacity_deferral_pinned)
    assert (end["attempted"], end["finalized"], end["deferred"], end["capacity_deferred"], end["requests"]) == (
        60, 0, 60, 56, 4)


def test_zero_capacity_pass_does_not_count():
    f = _finalizer(5)
    asyncio.run(f.finalize_ready_candles(now=T0 + timedelta(seconds=10), request_limit=0))
    t = f.finalization_telemetry(now=T0)
    assert t["passes"] == 0 and t["plan_calls_total"] == 0


def test_health_accepts_new_fields_and_still_accepts_legacy_only_block():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    t = _finalizer(2).finalization_telemetry(now=T0)
    tracker.record_canonical_finalizer(t)
    assert tracker.snapshot(now=T0)["canonical_finalizer"] == t


@pytest.mark.parametrize("bad", [("passes", -1), ("pass_seconds_total", -0.5), ("plan_calls_total", 1.5),
                                 ("pass_seconds_max", "x"), ("requirements_max", True)])
def test_health_rejects_invalid_new_fields(bad):
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    t = _finalizer(2).finalization_telemetry(now=T0)
    t[bad[0]] = bad[1]
    with pytest.raises(ValueError, match="canonical finalizer"):
        tracker.record_canonical_finalizer(t)
