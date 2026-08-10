"""Per-series-cohort acceptance evidence retention.

Production showed the requirement cohort changes every few minutes under real
trading (positions opening/closing, category/delist/status changes), and the
v4 tracker reset ALL quantitative evidence on every change — 18 resets in
three hours made the evidence window structurally uncompletable. These tests
cover the current schema semantics: requirement changes prune/keep per-series state
without resetting the window; warming transitions pause evidence accrual
instead of resetting; the repair-SLA latch is scoped to cohort membership.
Genuine discontinuities (continuity gaps, Coinbase throttling, restarts)
still reset the window exactly as before.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.market_stream.acceptance import ACCEPTANCE_SCHEMA_VERSION, MIN_EVIDENCE_WINDOW_SECONDS, StreamAcceptanceTracker
from app.market_stream.acceptance_gate import assess_acceptance
from app.market_stream.models import ClosedCandle, TradeEvent


BASE = datetime(2026, 7, 28, 12, 0, 0, tzinfo=timezone.utc)


def _tracker(**kwargs) -> StreamAcceptanceTracker:
    kwargs.setdefault("continuity_gap_seconds", 86_400)
    tracker = StreamAcceptanceTracker(**kwargs)
    tracker.configure_series(
        {("BTC-USD", "ONE_MINUTE"): 3, ("ETH-USD", "ONE_MINUTE"): 3, ("ETH-USD", "FIVE_MINUTE"): 2},
        started_at=BASE,
    )
    return tracker


def _trade(product_id: str, at: datetime) -> TradeEvent:
    return TradeEvent(
        product_id=product_id,
        trade_id="t-%s-%d" % (product_id, at.timestamp()),
        price=Decimal("100"),
        size=Decimal("1"),
        side="BUY",
        event_time=at,
        sequence_num=1,
    )


def _candle(product_id: str, start: int) -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    )


def _observe_ready(tracker, at):
    return tracker.observe(degraded_series=set(), warming_series=set(), now=at)


class TestRetainSeries:
    def test_retain_preserves_window_and_counters(self):
        tracker = _tracker()
        _observe_ready(tracker, BASE + timedelta(seconds=5))
        trade_at = BASE + timedelta(minutes=1, seconds=5)
        tracker.record_trades([_trade("BTC-USD", trade_at)])
        start = int(trade_at.timestamp() // 60) * 60
        tracker.record_candles([_candle("BTC-USD", start)], published_at=trade_at + timedelta(seconds=56))
        audit_at = BASE + timedelta(minutes=3)
        _observe_ready(tracker, audit_at)
        before = tracker.snapshot(now=audit_at)
        assert before["expected_closes"] == 1

        tracker.retain_series(
            {
                ("BTC-USD", "ONE_MINUTE"): 3,
                ("ETH-USD", "ONE_MINUTE"): 3,
                ("SOL-USD", "ONE_MINUTE"): 3,  # added
                # ETH-USD FIVE_MINUTE removed
            },
            observed_at=audit_at,
        )

        after = tracker.snapshot(now=audit_at)
        assert after["window_started_at"] == before["window_started_at"]
        assert after["window_reset_count"] == before["window_reset_count"]
        assert after["expected_closes"] == 1
        assert after["emitted_closes"] == 1
        assert after["series_retention_count"] == 1
        assert "SOL-USD|ONE_MINUTE" in after["series"]
        assert "ETH-USD|FIVE_MINUTE" not in after["series"]

    def test_retain_prunes_removed_series_state_and_seeds_added_products(self):
        tracker = _tracker()
        observe_at = BASE + timedelta(seconds=5)
        tracker.observe(
            degraded_series={("ETH-USD", "FIVE_MINUTE")},
            warming_series={("ETH-USD", "FIVE_MINUTE")},
            now=observe_at,
        )
        retain_at = BASE + timedelta(minutes=2, seconds=30)
        tracker.retain_series(
            {("BTC-USD", "ONE_MINUTE"): 3, ("SOL-USD", "ONE_MINUTE"): 3},
            observed_at=retain_at,
        )

        snapshot = tracker.snapshot(now=retain_at)
        assert snapshot["warming_series_count"] == 0
        assert snapshot["degraded_series_count"] == 0
        # The added product's first expected bucket starts strictly after retention,
        # so it cannot contribute false missing closes.
        assert snapshot["next_bucket"]["SOL-USD"] >= int(retain_at.timestamp() // 60 + 1) * 60
        assert "ETH-USD" not in snapshot["next_bucket"]

    def test_retain_requires_a_one_minute_product(self):
        tracker = _tracker()
        with pytest.raises(ValueError):
            tracker.retain_series(
                {("ETH-USD", "FIVE_MINUTE"): 2},
                observed_at=BASE + timedelta(minutes=1),
            )

    def test_retain_before_configuration_behaves_like_configure(self):
        tracker = StreamAcceptanceTracker()
        tracker.retain_series({("BTC-USD", "ONE_MINUTE"): 3}, observed_at=BASE)
        snapshot = tracker.snapshot(now=BASE)
        assert snapshot["window_started_at"] is not None


class TestAccrualPause:
    def test_warming_transition_pauses_instead_of_resetting(self):
        tracker = _tracker()
        _observe_ready(tracker, BASE + timedelta(seconds=5))
        resets_before = tracker.snapshot(now=BASE + timedelta(seconds=6))["window_reset_count"]

        # ready -> warming -> ready again
        tracker.observe(
            degraded_series=set(),
            warming_series={("ETH-USD", "FIVE_MINUTE")},
            now=BASE + timedelta(minutes=10),
        )
        _observe_ready(tracker, BASE + timedelta(minutes=20))

        snapshot = tracker.snapshot(now=BASE + timedelta(minutes=21))
        assert snapshot["window_reset_count"] == resets_before
        # ~5s..10min ready, 10min..20min paused, 20min..21min ready:
        # accrued must be well under wall age and roughly 11 minutes.
        assert snapshot["evidence_accrued_seconds"] < 12 * 60
        assert snapshot["evidence_accrued_seconds"] > 10 * 60
        assert snapshot["window_age_seconds"] > 20 * 60

    def test_paused_period_does_not_count_closes_but_keeps_trade_freshness(self):
        tracker = _tracker()
        tracker.observe(
            degraded_series=set(),
            warming_series={("ETH-USD", "FIVE_MINUTE")},
            now=BASE + timedelta(seconds=5),
        )
        trade_at = BASE + timedelta(minutes=1, seconds=5)
        tracker.record_trades([_trade("BTC-USD", trade_at)])
        # audit far in the future while still paused
        tracker.observe(
            degraded_series=set(),
            warming_series={("ETH-USD", "FIVE_MINUTE")},
            now=BASE + timedelta(minutes=30),
        )
        snapshot = tracker.snapshot(now=BASE + timedelta(minutes=30))
        assert snapshot["expected_closes"] == 0
        assert snapshot["last_trade_at"] is not None

    def test_evidence_window_gate_uses_accrued_seconds(self):
        tracker = _tracker()
        _observe_ready(tracker, BASE + timedelta(seconds=1))
        long_after = BASE + timedelta(seconds=MIN_EVIDENCE_WINDOW_SECONDS + 120)
        _observe_ready(tracker, long_after)
        snapshot = tracker.snapshot(now=long_after)
        assert snapshot["gates"]["evidence_window"] is True

        # A tracker that spent the whole span warming accrues nothing.
        paused = _tracker()
        paused.observe(
            degraded_series=set(),
            warming_series={("ETH-USD", "FIVE_MINUTE")},
            now=BASE + timedelta(seconds=1),
        )
        paused.observe(
            degraded_series=set(),
            warming_series={("ETH-USD", "FIVE_MINUTE")},
            now=long_after,
        )
        snapshot = paused.snapshot(now=long_after)
        assert snapshot["gates"]["evidence_window"] is False


class TestBreachLatchCohortScope:
    def _breach(self, tracker):
        gap_start = BASE + timedelta(minutes=1)
        tracker.observe(degraded_series={("ETH-USD", "FIVE_MINUTE")}, now=gap_start)
        tracker.observe(
            degraded_series={("ETH-USD", "FIVE_MINUTE")},
            now=gap_start + timedelta(seconds=tracker.repair_sla_seconds + 30),
        )

    def test_breach_latches_even_after_heal(self):
        tracker = _tracker()
        self._breach(tracker)
        heal_at = BASE + timedelta(minutes=20)
        tracker.observe(degraded_series=set(), now=heal_at)
        snapshot = tracker.snapshot(now=heal_at)
        assert snapshot["gates"]["no_gap_over_repair_sla"] is False
        assert snapshot["breached_series_count"] == 1

    def test_breach_unlatches_when_series_leaves_cohort(self):
        tracker = _tracker()
        self._breach(tracker)
        tracker.retain_series(
            {("BTC-USD", "ONE_MINUTE"): 3, ("ETH-USD", "ONE_MINUTE"): 3},
            observed_at=BASE + timedelta(minutes=25),
        )
        snapshot = tracker.snapshot(now=BASE + timedelta(minutes=25))
        assert snapshot["gates"]["no_gap_over_repair_sla"] is True
        assert snapshot["breached_series_count"] == 0

    def test_genuine_window_reset_clears_latch(self):
        tracker = _tracker(continuity_gap_seconds=30)
        self._breach(tracker)
        # a continuity gap is a genuine discontinuity: full reset
        tracker.observe(degraded_series=set(), now=BASE + timedelta(hours=2))
        snapshot = tracker.snapshot(now=BASE + timedelta(hours=2))
        assert snapshot["gates"]["no_gap_over_repair_sla"] is True
        assert snapshot["window_reset_reason"] == "continuity_gap"


class TestCurrentSchema:
    def test_snapshot_uses_current_version_and_assessment_accepts_it(self):
        tracker = _tracker()
        _observe_ready(tracker, BASE + timedelta(seconds=5))
        snapshot = tracker.snapshot(now=BASE + timedelta(seconds=6))
        assert snapshot["version"] == ACCEPTANCE_SCHEMA_VERSION

        result = assess_acceptance(
            {"checked_at": snapshot["checked_at"]},
            snapshot,
            {"evidence_version": 1, "evidence_started_at": snapshot["window_started_at"]},
            now=BASE + timedelta(seconds=6),
        )
        assert result["checks"][f"acceptance_schema_v{ACCEPTANCE_SCHEMA_VERSION}"] is True
        assert f"acceptance_schema_v{ACCEPTANCE_SCHEMA_VERSION - 1}" not in result["checks"]

    def test_generation_equality_survives_retention(self):
        tracker = _tracker()
        _observe_ready(tracker, BASE + timedelta(seconds=5))
        generation = tracker.snapshot(now=BASE + timedelta(seconds=6))["window_started_at"]
        tracker.retain_series(
            {("BTC-USD", "ONE_MINUTE"): 3},
            observed_at=BASE + timedelta(minutes=5),
        )
        snapshot = tracker.snapshot(now=BASE + timedelta(minutes=5))
        assert snapshot["window_started_at"] == generation
