"""Quote warmup counts 200-verified empty buckets as covered (market_stream/warmup.py).

Thin pairs (e.g. KAVA) trade a few minutes a day but ONE_MINUTE requires 1440
real candles, so the held count sat at 1/1440 forever: gap_repair had already
200-verified the quiet buckets (authoritative_empty_starts) yet the warmup row
never consulted them. A hole whose EVERY missing bucket is verified-empty now
counts as covered. Anything unverified still blocks: emptiness is never assumed.
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.market_stream.models import ClosedCandle
from app.market_stream.supervisor import CoinbaseStreamSupervisor
from app.market_stream.warmup import confirmable_contiguous_count

PRODUCT = "KAVA-USD"
TIMEFRAME = "ONE_MINUTE"
INTERVAL = 60
LOOKBACK = 10


def _candle(start):
    return ClosedCandle(product_id=PRODUCT, timeframe=TIMEFRAME, start=start, open=Decimal(1), high=Decimal(1),
                        low=Decimal(1), close=Decimal(1), volume=Decimal(1), trade_count=1)


def _thin_history(now_minute):
    """One real candle at the newest bucket; the older nine buckets traded nothing."""
    newest = now_minute - INTERVAL
    return newest, [newest], frozenset(newest - age * INTERVAL for age in range(1, LOOKBACK))


def test_verified_empty_covering_the_rest_counts_full_lookback():
    newest, starts, verified = _thin_history(1_000_000 * INTERVAL)
    now_ts = newest + 10 * INTERVAL
    assert confirmable_contiguous_count(starts, INTERVAL, now_ts=now_ts, window_seconds=600) == 1
    assert confirmable_contiguous_count(
        starts, INTERVAL, now_ts=now_ts, window_seconds=600, authoritative_empty_starts=verified,
    ) == LOOKBACK


def test_partial_verified_coverage_counts_only_verified_buckets():
    newest, starts, _ = _thin_history(1_000_000 * INTERVAL)
    now_ts = newest + 10 * INTERVAL
    verified = frozenset(newest - age * INTERVAL for age in (1, 2, 3))
    assert confirmable_contiguous_count(
        starts, INTERVAL, now_ts=now_ts, window_seconds=600, authoritative_empty_starts=verified,
    ) == 4


def test_unverified_hole_still_blocks():
    newest, starts, _ = _thin_history(1_000_000 * INTERVAL)
    now_ts = newest + 10 * INTERVAL
    assert confirmable_contiguous_count(
        starts, INTERVAL, now_ts=now_ts, window_seconds=600, authoritative_empty_starts=frozenset(),
    ) == 1


def test_verified_bucket_newer_than_newest_stored_is_ignored():
    newest, starts, verified = _thin_history(1_000_000 * INTERVAL)
    now_ts = newest + 10 * INTERVAL
    assert confirmable_contiguous_count(
        starts, INTERVAL, now_ts=now_ts, window_seconds=600,
        authoritative_empty_starts=verified | {newest + INTERVAL},
    ) == LOOKBACK


def test_interior_hole_fully_verified_counts_as_covered():
    base = 1_000_000 * INTERVAL
    starts = [base, base + 5 * INTERVAL]
    verified = frozenset(base + age * INTERVAL for age in range(1, 5))
    assert confirmable_contiguous_count(
        starts, INTERVAL, now_ts=base + 10 * INTERVAL, window_seconds=600,
        authoritative_empty_starts=verified,
    ) == 6


def test_bounded_warmup_scan_does_not_extend_verified_empties_before_its_window():
    starts = [minute * INTERVAL for minute in range(10)]
    bounded_starts = starts[-5:]

    assert confirmable_contiguous_count(
        bounded_starts, INTERVAL, now_ts=20 * INTERVAL, window_seconds=600,
        authoritative_empty_starts={-INTERVAL}, oldest_stored_start=starts[0], count_limit=5,
    ) == 5
    assert confirmable_contiguous_count(
        bounded_starts, INTERVAL, now_ts=20 * INTERVAL, window_seconds=600, count_limit=0,
    ) == 0
    with pytest.raises(ValueError, match="warmup count limit"):
        confirmable_contiguous_count(
            bounded_starts, INTERVAL, now_ts=20 * INTERVAL, window_seconds=600, count_limit=-1,
        )


def test_bounded_scan_preserves_verified_prefix_after_an_old_hole():
    starts = [4 * INTERVAL, 5 * INTERVAL, 7 * INTERVAL]
    verified = {3 * INTERVAL}
    full = confirmable_contiguous_count(
        starts, INTERVAL, now_ts=12 * INTERVAL, window_seconds=0,
        authoritative_empty_starts=verified,
    )
    bounded = confirmable_contiguous_count(
        starts[-2:], INTERVAL, now_ts=12 * INTERVAL, window_seconds=0,
        authoritative_empty_starts=verified, oldest_stored_start=starts[0], count_limit=2,
    )

    assert min(2, bounded) == min(2, full) == 2


def test_warmup_row_marks_thin_verified_series_ready_without_touching_the_store():
    from unittest.mock import AsyncMock

    from app.market_stream.config import StreamMarketDataConfig
    from app.market_stream.pipeline import StreamCandlePipeline

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = (PRODUCT, TIMEFRAME)
    pipeline.configure_requirements({key: LOOKBACK})
    now_minute = int(datetime.now(timezone.utc).timestamp()) // INTERVAL * INTERVAL
    newest, _, verified = _thin_history(now_minute)
    pipeline.store.append(_candle(newest))
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
                                          candle_pipeline=pipeline)
    supervisor._requirements = {key: LOOKBACK}
    supervisor._warmup_verified_empty = {key: verified}

    now = datetime.now(timezone.utc)
    history_before = pipeline.store.get_history(*key)
    health_before = pipeline.store.get_health(*key)
    row = CoinbaseStreamSupervisor._warmup_row(
        pipeline.store, PRODUCT, TIMEFRAME, LOOKBACK, now, authoritative_empty_starts=verified,
    )
    assert row == (PRODUCT, TIMEFRAME, LOOKBACK, LOOKBACK, "healthy")
    assert pipeline.store.get_history(*key) == history_before
    assert pipeline.store.get_health(*key) == health_before

    supervisor._record_candle_health()
    warmup = supervisor.health.snapshot()["warmup"]
    assert pipeline.store.get_history(*key) == history_before
    assert pipeline.store.get_health(*key) == health_before
    assert supervisor._repair_quiet_keys == set()
    assert warmup["series_parked_exempt"] == 0
    assert warmup["series_ready"] == 1
    assert warmup["series_total"] == 1
    assert warmup["complete"] is True


@pytest.mark.parametrize("hole_minutes_ago,held,state", [(2, 10, "healthy"), (8, 7, "warming")])
def test_warmup_row_without_verified_empty_keeps_old_behavior(hole_minutes_ago, held, state):
    from unittest.mock import AsyncMock

    from app.market_stream.pipeline import StreamCandlePipeline

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = (PRODUCT, TIMEFRAME)
    pipeline.configure_requirements({key: LOOKBACK})
    now_minute = int(datetime.now(timezone.utc).timestamp()) // INTERVAL * INTERVAL
    for age in range(30, 0, -1):
        if age != hole_minutes_ago:
            pipeline.store.append(_candle(now_minute - age * INTERVAL))
    now = datetime.now(timezone.utc)
    row = CoinbaseStreamSupervisor._warmup_row(pipeline.store, PRODUCT, TIMEFRAME, LOOKBACK, now)
    assert row == (PRODUCT, TIMEFRAME, LOOKBACK, held, state)


def test_warmup_row_does_not_copy_the_full_history(monkeypatch):
    from app.market_stream.candle_store import CandleStore

    store = CandleStore()
    store.set_requirement(PRODUCT, TIMEFRAME, LOOKBACK)
    now_minute = int(datetime.now(timezone.utc).timestamp()) // INTERVAL * INTERVAL
    old_start = now_minute - 40 * INTERVAL
    for minute in range(20):
        store.append(_candle(old_start + minute * INTERVAL))
    for minute in range(5):
        store.append(_candle(now_minute - 5 * INTERVAL + minute * INTERVAL))

    def fail_full_history_read(*_args, **_kwargs):
        raise AssertionError("warmup must use the bounded start-time accessor")

    monkeypatch.setattr(store, "get_history", fail_full_history_read)
    row = CoinbaseStreamSupervisor._warmup_row(store, PRODUCT, TIMEFRAME, LOOKBACK, datetime.now(timezone.utc))

    assert row == (PRODUCT, TIMEFRAME, LOOKBACK, 5, "warming")
