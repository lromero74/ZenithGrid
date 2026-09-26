"""Quote warmup progress for admins (market_stream/warmup.py)."""

from datetime import datetime, timedelta, timezone

import pytest

from app.market_stream.warmup import WarmupProgressTracker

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
