"""Quote warmup progress for admins (market_stream/warmup.py)."""

from datetime import datetime, timedelta, timezone

import pytest

from app.market_stream.warmup import WarmupProgressTracker, confirmable_contiguous_count

T0 = datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)


def series(have_eth, have_btc, *, btc_state=None):
    """(product, timeframe, required, have, state) rows."""
    return [
        ("ETH-USD", "ONE_MINUTE", 100, have_eth, "healthy" if have_eth >= 100 else "warming"),
        ("BTC-USD", "ONE_HOUR", 50, have_btc, btc_state or ("healthy" if have_btc >= 50 else "warming")),
    ]


class TestWarmupSnapshot:
    def test_counts_series_and_candles_toward_their_lookback(self):
        snap = WarmupProgressTracker().observe(series(100, 10), now=T0)

        assert snap["series_total"] == 2
        assert snap["series_ready"] == 1
        assert snap["series_warming"] == 1
        assert snap["series_gap"] == 0
        assert snap["candles_needed"] == 150
        assert snap["candles_have"] == 110
        assert snap["progress_pct"] == 73.3
        assert snap["complete"] is False
        assert snap["started_at"] == T0.isoformat()

    def test_extra_history_beyond_the_lookback_does_not_inflate_progress(self):
        snap = WarmupProgressTracker().observe(series(500, 10), now=T0)

        assert snap["candles_have"] == 110

    def test_a_gapped_series_is_not_ready_even_with_full_history(self):
        snap = WarmupProgressTracker().observe(series(100, 50, btc_state="gap"), now=T0)

        assert snap["series_ready"] == 1
        assert snap["series_gap"] == 1
        assert snap["complete"] is False

    def test_complete_when_every_series_is_ready(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(10, 10), now=T0)
        snap = tracker.observe(series(100, 50), now=T0 + timedelta(minutes=30))

        assert snap["complete"] is True
        assert snap["progress_pct"] == 100.0
        assert snap["completed_at"] == (T0 + timedelta(minutes=30)).isoformat()
        assert snap["eta_seconds"] is None

    def test_no_requirements_means_nothing_to_warm(self):
        snap = WarmupProgressTracker().observe([], now=T0)

        assert snap["complete"] is True
        assert snap["progress_pct"] == 100.0
        assert snap["candles_needed"] == 0


class TestWarmupEstimate:
    def test_estimates_completion_from_the_recent_fill_rate(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(10, 0), now=T0)
        # +30 candles in 5 minutes = 6/min; 150 - 40 = 110 left -> ~18.3 min.
        snap = tracker.observe(series(40, 0), now=T0 + timedelta(minutes=5))

        assert snap["rate_candles_per_minute"] == pytest.approx(6.0)
        assert snap["eta_seconds"] == pytest.approx(110 / 6 * 60, abs=1)
        expected = T0 + timedelta(minutes=5) + timedelta(seconds=snap["eta_seconds"])
        assert snap["estimated_complete_at"] == expected.isoformat()

    def test_no_estimate_until_a_minute_of_samples_exists(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(10, 0), now=T0)
        snap = tracker.observe(series(20, 0), now=T0 + timedelta(seconds=30))

        assert snap["rate_candles_per_minute"] is None
        assert snap["eta_seconds"] is None
        assert snap["estimated_complete_at"] is None

    def test_no_estimate_while_progress_is_flat(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(10, 0), now=T0)
        snap = tracker.observe(series(10, 0), now=T0 + timedelta(minutes=5))

        assert snap["rate_candles_per_minute"] == 0.0
        assert snap["eta_seconds"] is None

    def test_rate_uses_only_the_recent_window(self):
        tracker = WarmupProgressTracker(window_seconds=600)
        tracker.observe(series(0, 0), now=T0)
        tracker.observe(series(100, 0), now=T0 + timedelta(minutes=1))  # a fast early burst
        tracker.observe(series(100, 0), now=T0 + timedelta(minutes=11))
        snap = tracker.observe(series(100, 10), now=T0 + timedelta(minutes=16))

        # Window keeps samples from minute 6 on: 100 -> 110 over 5 minutes.
        assert snap["rate_candles_per_minute"] == pytest.approx(2.0)

    def test_routine_dips_do_not_restart_the_estimate(self):
        # Prod: held candles dip as repairs replace history and contiguity
        # briefly breaks; the trend is still up and must yield an estimate.
        tracker = WarmupProgressTracker()
        tracker.observe(series(10, 0), now=T0)
        tracker.observe(series(40, 0), now=T0 + timedelta(minutes=5))
        tracker.observe(series(35, 0), now=T0 + timedelta(minutes=6))
        snap = tracker.observe(series(70, 0), now=T0 + timedelta(minutes=10))

        assert snap["rate_candles_per_minute"] > 0
        assert snap["eta_seconds"] is not None

    def test_rate_is_the_trend_across_the_window_not_the_endpoints(self):
        tracker = WarmupProgressTracker()
        # Steady 6/min with one dip in the middle: least squares stays near 6.
        for minute, have in [(0, 10), (1, 16), (2, 22), (3, 12), (4, 34), (5, 40)]:
            snap = tracker.observe(series(have, 0), now=T0 + timedelta(minutes=minute))

        assert 4 < snap["rate_candles_per_minute"] < 8

    def test_a_falling_trend_gives_no_estimate(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(80, 0), now=T0)
        snap = tracker.observe(series(20, 0), now=T0 + timedelta(minutes=5))

        assert snap["rate_candles_per_minute"] < 0
        assert snap["eta_seconds"] is None

    def test_new_requirements_restart_the_estimate(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(10, 0), now=T0)
        more = series(40, 0) + [("SOL-USD", "ONE_DAY", 30, 0, "warming")]
        snap = tracker.observe(more, now=T0 + timedelta(minutes=5))

        assert snap["rate_candles_per_minute"] is None
        assert snap["eta_seconds"] is None

    def test_completion_is_cleared_if_warmup_regresses(self):
        tracker = WarmupProgressTracker()
        tracker.observe(series(100, 50), now=T0)
        snap = tracker.observe(series(100, 49), now=T0 + timedelta(minutes=1))

        assert snap["complete"] is False
        assert snap["completed_at"] is None

    def test_rejects_naive_timestamps(self):
        with pytest.raises(ValueError, match="timezone-aware"):
            WarmupProgressTracker().observe([], now=datetime(2026, 9, 26))


class TestParkedExempt:
    """Parked-exempt (delisted) series leave the completion math entirely."""

    def test_exempt_series_is_excluded_from_completion(self):
        tracker = WarmupProgressTracker()
        snap = tracker.observe(series(100, 10), now=T0, parked_exempt={("BTC-USD", "ONE_HOUR")})

        assert snap["series_total"] == 1
        assert snap["series_ready"] == 1
        assert snap["series_parked_exempt"] == 1
        assert snap["candles_needed"] == 100
        assert snap["candles_have"] == 100
        assert snap["progress_pct"] == 100.0
        assert snap["complete"] is True

    def test_no_exempt_series_by_default(self):
        snap = WarmupProgressTracker().observe(series(100, 10), now=T0)

        assert snap["series_parked_exempt"] == 0
        assert snap["complete"] is False


class TestConfirmableContiguousCount:
    """Quiet minutes are confirmed only after Coinbase publishes REST candles,
    so a hole still inside that window is not missing history yet."""

    NOW = 10_000 * 60

    def starts(self, *minutes_ago):
        return [self.NOW - m * 60 for m in sorted(minutes_ago, reverse=True)]

    def test_counts_through_a_hole_still_awaiting_confirmation(self):
        # minute 2-ago is missing; its close was 1 minute ago (inside the window).
        history = self.starts(6, 5, 4, 3, 1)
        assert confirmable_contiguous_count(history, 60, now_ts=self.NOW, window_seconds=240) == 5

    def test_stops_at_a_hole_older_than_the_window(self):
        history = self.starts(12, 11, 10, 3, 2, 1)  # minutes 9..4 missing, oldest closed 8 minutes ago
        assert confirmable_contiguous_count(history, 60, now_ts=self.NOW, window_seconds=240) == 3

    def test_a_wide_hole_is_forgiven_only_if_its_oldest_bucket_is_recent(self):
        history = self.starts(8, 7, 3)  # minutes 6..4 missing; minute 6 closed 5 minutes ago
        assert confirmable_contiguous_count(history, 60, now_ts=self.NOW, window_seconds=240) == 1
        assert confirmable_contiguous_count(history, 60, now_ts=self.NOW, window_seconds=300) == 3

    def test_empty_and_contiguous_histories(self):
        assert confirmable_contiguous_count([], 60, now_ts=self.NOW, window_seconds=240) == 0
        history = self.starts(3, 2, 1)
        assert confirmable_contiguous_count(history, 60, now_ts=self.NOW, window_seconds=0) == 3

    def test_rejects_a_negative_window(self):
        with pytest.raises(ValueError):
            confirmable_contiguous_count([], 60, now_ts=self.NOW, window_seconds=-1)


def _minute(start):
    from decimal import Decimal

    from app.market_stream.models import ClosedCandle
    return ClosedCandle(product_id="AERO-USD", timeframe="ONE_MINUTE", start=start, open=Decimal(1), high=Decimal(1),
                        low=Decimal(1), close=Decimal(1), volume=Decimal(1), trade_count=1)


def test_supervisor_excludes_a_delisted_stuck_series_from_warmup_completion():
    """A stuck live gap for a product missing from the cached listing is
    parked-exempt: it leaves the denominator so the bar can complete."""
    from decimal import Decimal
    from unittest.mock import AsyncMock

    from app.market_stream.config import StreamMarketDataConfig
    from app.market_stream.models import ClosedCandle
    from app.market_stream.pipeline import StreamCandlePipeline
    from app.market_stream.repair_coordination import LIVE_GAP_STUCK_ATTEMPTS
    from app.market_stream.supervisor import CoinbaseStreamSupervisor

    def candle(product_id, start):
        return ClosedCandle(product_id=product_id, timeframe="ONE_MINUTE", start=start, open=Decimal(1),
                            high=Decimal(1), low=Decimal(1), close=Decimal(1), volume=Decimal(1), trade_count=1)

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    dead, live = ("DEAD-USD", "ONE_MINUTE"), ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({dead: 10, live: 10})
    now_minute = int(datetime.now(timezone.utc).timestamp()) // 60 * 60
    for age in range(30, 0, -1):
        pipeline.store.append(candle("BTC-USD", now_minute - age * 60))
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
                                          candle_pipeline=pipeline)
    supervisor._requirements = {dead: 10, live: 10}
    supervisor._eligible_products = ("BTC-USD",)
    supervisor._desired_eligible_products = ("BTC-USD",)
    supervisor._live_gap_unhealed = {dead: LIVE_GAP_STUCK_ATTEMPTS}

    supervisor._record_candle_health()

    warmup = supervisor.health.snapshot()["warmup"]
    assert warmup["series_parked_exempt"] == 1
    assert warmup["series_total"] == 1
    assert warmup["complete"] is True


@pytest.mark.parametrize("hole_minutes_ago,ready", [(2, True), (8, False)])
def test_supervisor_reports_a_series_awaiting_quiet_minute_confirmation_as_ready(hole_minutes_ago, ready):
    from unittest.mock import AsyncMock

    from app.market_stream.config import StreamMarketDataConfig
    from app.market_stream.pipeline import StreamCandlePipeline
    from app.market_stream.supervisor import CoinbaseStreamSupervisor

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = ("AERO-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 10})
    now_minute = int(datetime.now(timezone.utc).timestamp()) // 60 * 60
    for age in range(30, 0, -1):
        if age != hole_minutes_ago:
            pipeline.store.append(_minute(now_minute - age * 60))
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
                                          candle_pipeline=pipeline)
    supervisor._requirements = {key: 10}

    supervisor._record_candle_health()

    warmup = supervisor.health.snapshot()["warmup"]
    assert warmup["complete"] is ready
    assert warmup["series_ready"] == (1 if ready else 0)


class TestBlockingSample:
    """Which series hold warmup open: without this list a stuck warmup cannot be
    diagnosed (2026-10-03: ~100 series warmed forever with no way to see which)."""

    def test_lists_unready_series_worst_first(self):
        rows = [
            ("ETH-USD", "ONE_MINUTE", 100, 100, "healthy"),
            ("BTC-USD", "ONE_HOUR", 50, 10, "warming"),
            ("SOL-USD", "ONE_DAY", 30, 25, "gap"),
            ("ADA-USD", "ONE_HOUR", 50, 50, "warming"),  # full history but not healthy yet
        ]
        snap = WarmupProgressTracker().observe(rows, now=T0)
        assert snap["blocking"] == [
            "BTC-USD/ONE_HOUR warming 10/50",
            "SOL-USD/ONE_DAY gap 25/30",
            "ADA-USD/ONE_HOUR warming 50/50",
        ]

    def test_bounded_and_skips_parked_exempt(self):
        rows = [(f"P{i:03}-USD", "ONE_MINUTE", 100, i % 100, "warming") for i in range(200)]
        snap = WarmupProgressTracker().observe(rows, now=T0, parked_exempt={("P000-USD", "ONE_MINUTE")})
        assert len(snap["blocking"]) == 40
        assert "P000-USD/ONE_MINUTE warming 0/100" not in snap["blocking"]
        assert snap["blocking"][0] == "P100-USD/ONE_MINUTE warming 0/100"

    def test_empty_when_complete(self):
        snap = WarmupProgressTracker().observe([("ETH-USD", "ONE_MINUTE", 10, 10, "healthy")], now=T0)
        assert snap["blocking"] == []


def test_supervisor_excludes_a_young_listing_with_no_older_history_from_warmup_completion():
    """REST proved nothing exists before the series' first candle (prior-close
    unfillable): a listed-but-young series holds all history the exchange has,
    so it leaves the warmup denominator instead of holding the bar open."""
    from unittest.mock import AsyncMock

    from app.market_stream.config import StreamMarketDataConfig
    from app.market_stream.pipeline import StreamCandlePipeline
    from app.market_stream.supervisor import CoinbaseStreamSupervisor

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    young = ("BASECAT-USD", "ONE_DAY")
    pipeline.configure_requirements({young: 100})
    supervisor = CoinbaseStreamSupervisor(StreamMarketDataConfig(enabled=True), redis=AsyncMock(),
                                          candle_pipeline=pipeline)
    supervisor._requirements = {young: 100}
    supervisor._eligible_products = ("BASECAT-USD",)
    supervisor._desired_eligible_products = ("BASECAT-USD",)

    supervisor._record_candle_health()
    assert supervisor.health.snapshot()["warmup"]["complete"] is False

    supervisor._repair_young_keys = {young}
    supervisor._record_candle_health()
    warmup = supervisor.health.snapshot()["warmup"]
    assert warmup["series_parked_exempt"] == 1
    assert warmup["complete"] is True
