import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.acceptance import (
    ACCEPTANCE_REDIS_KEY,
    ACCEPTANCE_SCHEMA_VERSION,
    StreamAcceptanceTracker,
)
from app.market_stream.acceptance_targets import (
    required_decision_comparisons,
    required_evidence_closes,
    required_parity_comparisons,
)
from app.market_stream.acceptance_gate import assess_acceptance
from app.market_stream.models import ClosedCandle, TradeEvent


BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
BASE_START = int(BASE_TIME.timestamp())
REQUIREMENTS = {
    ("BTC-USD", "ONE_MINUTE"): 20,
    ("ETH-USD", "ONE_MINUTE"): 20,
    ("BTC-USD", "FIVE_MINUTE"): 10,
}
PARITY_REQUIREMENTS = tuple(
    (f"COIN-{product_number}", timeframe)
    for product_number in range(24)
    for timeframe in ("ONE_MINUTE", "THREE_MINUTE", "FIVE_MINUTE", "ONE_DAY")
)


def test_acceptance_tracker_defaults_to_the_stream_close_grace():
    assert StreamAcceptanceTracker().allowed_lateness_seconds == 1.5


def test_cohort_evidence_thresholds_scale_with_six_hour_canary_capacity():
    """A 20+ product canary is judged against its own feasible six-hour volume."""
    assert required_evidence_closes(20) == 3_000
    assert required_evidence_closes(24) == 3_024
    assert required_decision_comparisons(20) == 3_000
    assert required_decision_comparisons(24) == 3_024
    assert required_parity_comparisons((f"COIN-{index}", "ONE_MINUTE") for index in range(20)) == 3_000
    assert required_parity_comparisons(PARITY_REQUIREMENTS) == 4_637


def test_cohort_evidence_targets_respect_canonical_rest_capacity():
    """Six-hour evidence cannot demand more finalizations than the cap permits."""
    assert required_evidence_closes(150, canonical_requests_per_minute=43) == 15_480
    assert required_decision_comparisons(150, canonical_requests_per_minute=43) == 15_480
    one_minute_series = ((f"COIN-{index}", "ONE_MINUTE") for index in range(150))
    assert required_parity_comparisons(one_minute_series, canonical_requests_per_minute=43) == 15_480


def test_acceptance_assessment_uses_tracker_published_canonical_targets():
    """The gate must not convert shared repair capacity into canonical evidence demand."""
    checked_at = BASE_TIME + timedelta(hours=6)

    result = assess_acceptance(
        {
            "rest_budget": {
                "max_requests_per_minute": 48,
                "owner_limits": {"canonical": 43},
            },
        },
        {
            "eligible_one_minute_series": 150,
            "required_sample_volume": 15_480,
            "required_decision_comparisons": 15_480,
        },
        {},
        now=checked_at,
    )

    assert result["required_sample_volume"] == 15_480
    assert result["required_decision_comparisons"] == 15_480


@pytest.mark.parametrize("count", (0, -1, True))
def test_cohort_evidence_thresholds_reject_invalid_cardinality(count):
    with pytest.raises(ValueError, match="positive integer"):
        required_evidence_closes(count)


def _candle(product_id: str, start: int) -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100.5"),
        volume=Decimal("2.5"),
        trade_count=3,
    )


def _trade(product_id: str, start: int) -> TradeEvent:
    return TradeEvent(
        product_id=product_id,
        trade_id=f"{product_id}-{start}",
        price=Decimal("100"),
        size=Decimal("1"),
        side="BUY",
        event_time=datetime.fromtimestamp(start + 1, tz=timezone.utc),
        sequence_num=1,
    )


def test_acceptance_counts_exact_boundary_series_availability_and_close_latency():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series(REQUIREMENTS, started_at=BASE_TIME)
    tracker.record_trades((_trade("BTC-USD", BASE_START), _trade("ETH-USD", BASE_START)))
    tracker.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61.5),
    )

    tracker.observe(
        degraded_series={("ETH-USD", "ONE_MINUTE")},
        now=BASE_TIME + timedelta(seconds=62),
    )
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=62))

    assert snapshot["eligible_one_minute_series"] == 2
    assert snapshot["expected_closes"] == 2
    assert snapshot["emitted_closes"] == 1
    assert snapshot["missing_closes"] == 1
    assert snapshot["on_time_closes"] == 1
    assert snapshot["availability_pct"] == 50.0
    assert snapshot["on_time_pct"] == 100.0
    assert snapshot["degraded_series_count"] == 1
    assert snapshot["oldest_degraded_age_seconds"] == 0.0


def test_acceptance_records_canonical_close_delivery_and_blocks_skips():
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)

    tracker.record_canonical_closes(
        (_candle("BTC-USD", BASE_START),),
        skipped=(("BTC-USD", "ONE_MINUTE", BASE_START + 60),),
    )
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=61))

    assert snapshot["canonical_finalized_closes"] == 1
    assert snapshot["canonical_skipped_closes"] == 1
    assert snapshot["gates"]["canonical_no_skips"] is False


def test_clear_series_disables_acceptance_until_requirements_return():
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(REQUIREMENTS, started_at=BASE_TIME)

    tracker.clear_series()
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(days=8))

    assert snapshot["series"] == []
    assert snapshot["eligible_one_minute_series"] == 0
    assert snapshot["window_age_seconds"] == 0.0
    assert snapshot["gates"]["evidence_window"] is False
    assert snapshot["gates"]["history_ready_100"] is False
    assert snapshot["gates"]["availability_99_9"] is False
    with pytest.raises(RuntimeError, match="configured"):
        tracker.record_trades((_trade("BTC-USD", BASE_START),))


@pytest.mark.asyncio
async def test_coinbase_rate_limit_starts_durable_clean_evidence_generation():
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(REQUIREMENTS, started_at=BASE_TIME)
    throttled_at = BASE_TIME + timedelta(seconds=30)

    tracker.record_coinbase_rate_limit(observed_at=throttled_at)
    tracker.observe(degraded_series=set(), now=throttled_at + timedelta(seconds=1))
    snapshot = tracker.snapshot(now=throttled_at + timedelta(seconds=1))

    assert snapshot["window_started_at"] == throttled_at.isoformat()
    assert snapshot["window_reset_reason"] == "coinbase_rate_limit"
    assert snapshot["coinbase_rate_limit_count"] == 1
    assert snapshot["last_coinbase_rate_limit_at"] == throttled_at.isoformat()
    assert snapshot["gates"]["no_coinbase_throttling"] is True

    redis = AsyncMock()
    redis.get.return_value = json.dumps(snapshot)
    restored = StreamAcceptanceTracker()

    assert await restored.restore_snapshot(
        redis,
        REQUIREMENTS,
        now=throttled_at + timedelta(seconds=5),
    ) is True
    restored_snapshot = restored.snapshot(now=throttled_at + timedelta(seconds=5))
    assert restored_snapshot["coinbase_rate_limit_count"] == 1
    assert restored_snapshot["last_coinbase_rate_limit_at"] == throttled_at.isoformat()


def test_quiet_product_interval_is_not_counted_as_a_missing_candle():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series(REQUIREMENTS, started_at=BASE_TIME)
    tracker.record_trades((_trade("BTC-USD", BASE_START),))
    tracker.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61.5),
    )

    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=182))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=182))

    assert snapshot["expected_closes"] == 1
    assert snapshot["emitted_closes"] == 1
    assert snapshot["missing_closes"] == 0
    assert snapshot["availability_pct"] == 100.0


def test_snapshot_trade_is_not_counted_as_acceptance_evidence():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    snapshot_trade = TradeEvent(
        product_id="BTC-USD",
        trade_id="snapshot-trade",
        price=Decimal("100"),
        size=Decimal("1"),
        side="BUY",
        event_time=BASE_TIME + timedelta(seconds=1),
        sequence_num=1,
        snapshot=True,
    )

    assert tracker.record_trades((snapshot_trade,)) == 0
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=182))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=182))

    assert snapshot["expected_closes"] == 0
    assert snapshot["missing_closes"] == 0


def test_zero_close_grace_waits_for_the_close_sla_before_counting_a_missing_candle():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=0, close_sla_seconds=2)
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.record_trades((_trade("BTC-USD", BASE_START),))

    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=61))
    early_snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=61))
    assert early_snapshot["expected_closes"] == 0
    assert early_snapshot["missing_closes"] == 0

    tracker.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61.5),
    )
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=62))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=62))

    assert snapshot["expected_closes"] == 1
    assert snapshot["emitted_closes"] == 1
    assert snapshot["missing_closes"] == 0
    assert snapshot["on_time_closes"] == 1


def test_product_sample_coverage_requires_breadth_not_only_aggregate_volume():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series(REQUIREMENTS, started_at=BASE_TIME)
    for offset in range(0, 30 * 60, 60):
        tracker.record_trades((_trade("BTC-USD", BASE_START + offset),))
        tracker.record_candles(
            (_candle("BTC-USD", BASE_START + offset),),
            published_at=BASE_TIME + timedelta(seconds=offset + 61),
        )

    observed_at = BASE_TIME + timedelta(seconds=(30 * 60) + 2)
    tracker.observe(degraded_series=set(), now=observed_at)
    snapshot = tracker.snapshot(now=observed_at)

    assert snapshot["product_expected_closes"]["BTC-USD"] == 30
    assert snapshot["product_expected_closes"]["ETH-USD"] == 0
    assert snapshot["product_sample_coverage_pct"] == 0.0
    assert snapshot["gates"]["product_sample_coverage_95"] is False


@pytest.mark.asyncio
async def test_product_sample_coverage_requires_canonical_finalization_and_survives_restore():
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("ETH-USD", "ONE_MINUTE"): 1,
    }
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(requirements, started_at=BASE_TIME)

    for offset in range(0, 30 * 60, 60):
        tracker.record_canonical_closes((_candle("BTC-USD", BASE_START + offset),))

    tracker.record_canonical_closes(
        (_candle("ETH-USD", BASE_START),),
        accrue_evidence=False,
    )
    partial = tracker.snapshot(now=BASE_TIME + timedelta(minutes=30))

    assert partial["product_canonical_finalized_closes"] == {"BTC-USD": 30, "ETH-USD": 0}
    assert partial["sampled_product_count"] == 1
    assert partial["product_sample_coverage_pct"] == 50.0

    for offset in range(0, 30 * 60, 60):
        tracker.record_canonical_closes((_candle("ETH-USD", BASE_START + offset),))

    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(minutes=30))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(minutes=30))
    assert snapshot["product_canonical_finalized_closes"] == {"BTC-USD": 30, "ETH-USD": 30}
    assert snapshot["sampled_product_count"] == 2
    assert snapshot["product_sample_coverage_pct"] == 100.0

    redis = AsyncMock()
    redis.get.return_value = json.dumps(snapshot)
    restored = StreamAcceptanceTracker()

    assert await restored.restore_snapshot(
        redis,
        requirements,
        now=BASE_TIME + timedelta(minutes=31),
    ) is True
    restored_snapshot = restored.snapshot(now=BASE_TIME + timedelta(minutes=31))
    assert restored_snapshot["product_canonical_finalized_closes"] == {"BTC-USD": 30, "ETH-USD": 30}
    assert restored_snapshot["product_sample_coverage_pct"] == 100.0


def test_cold_history_is_diagnostic_and_does_not_pause_acceptance_clock():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    tracker.configure_series({key: 20}, started_at=BASE_TIME)

    tracker.observe(warming_series={key}, degraded_series=set(), now=BASE_TIME + timedelta(minutes=10))
    cold = tracker.snapshot(now=BASE_TIME + timedelta(minutes=10))
    tracker.observe(warming_series=set(), degraded_series=set(), now=BASE_TIME + timedelta(minutes=11))
    ready = tracker.snapshot(now=BASE_TIME + timedelta(minutes=12))

    assert cold["window_age_seconds"] == 600.0
    assert cold["window_reset_reason"] == "series_configured"
    assert cold["warming_series_count"] == 1
    assert cold["repair_sla_breach_count"] == 0
    assert cold["gates"]["history_ready_100"] is False
    # Strategy-history warmup is guarded independently before evaluation. It
    # must not delay the canonical transport-evidence cohort.
    assert cold["evidence_accrued_seconds"] == 600.0
    assert cold["evidence_accruing"] is True
    assert ready["window_age_seconds"] == 720.0
    assert ready["evidence_accrued_seconds"] == 720.0
    assert ready["evidence_accruing"] is True
    assert ready["warming_series_count"] == 0
    assert ready["gates"]["history_ready_100"] is True


def test_initial_warmup_gap_does_not_latch_repair_sla_before_evidence_starts():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    tracker.configure_series({key: 20}, started_at=BASE_TIME)

    tracker.observe(
        warming_series={key},
        degraded_series={key},
        now=BASE_TIME + timedelta(seconds=1),
    )
    tracker.observe(
        warming_series={key},
        degraded_series={key},
        now=BASE_TIME + timedelta(seconds=302),
    )
    warming = tracker.snapshot(now=BASE_TIME + timedelta(seconds=302))
    tracker.observe(
        warming_series=set(),
        degraded_series=set(),
        now=BASE_TIME + timedelta(seconds=303),
    )
    ready = tracker.snapshot(now=BASE_TIME + timedelta(seconds=303))

    assert warming["evidence_started_at"] == (BASE_TIME + timedelta(seconds=1)).isoformat()
    assert warming["repair_sla_breach_count"] == 0
    assert warming["breached_series_count"] == 0
    assert ready["evidence_started_at"] == (BASE_TIME + timedelta(seconds=1)).isoformat()
    assert ready["repair_sla_breach_count"] == 0
    assert ready["gates"]["no_gap_over_repair_sla"] is True


def test_post_ready_gap_still_latches_repair_sla_after_initial_warmup():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    tracker.configure_series({key: 20}, started_at=BASE_TIME)

    tracker.observe(warming_series={key}, degraded_series=set(), now=BASE_TIME)
    ready_at = BASE_TIME + timedelta(seconds=1)
    tracker.observe(warming_series=set(), degraded_series=set(), now=ready_at)
    tracker.observe(
        warming_series=set(),
        degraded_series={key},
        now=ready_at + timedelta(seconds=1),
    )
    breached = tracker.snapshot(now=ready_at + timedelta(seconds=302))

    assert breached["evidence_started_at"] == BASE_TIME.isoformat()
    assert breached["repair_sla_breach_count"] == 1
    assert breached["breached_series"] == ["BTC-USD|ONE_MINUTE"]
    assert breached["gates"]["no_gap_over_repair_sla"] is False


def test_first_warming_observation_preserves_requirement_change_reset_attribution():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker(continuity_gap_seconds=600)
    tracker.configure_series(
        {key: 20},
        started_at=BASE_TIME,
        reset_reason="requirements_changed",
    )

    tracker.observe(
        warming_series={key},
        degraded_series=set(),
        now=BASE_TIME + timedelta(seconds=5),
    )
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=5))

    assert snapshot["window_started_at"] == BASE_TIME.isoformat()
    assert snapshot["window_reset_reason"] == "requirements_changed"
    assert snapshot["window_reset_count"] == 1
    assert snapshot["warming_series_count"] == 1
    assert snapshot["gates"]["history_ready_100"] is False


def test_configured_settle_close_within_deadline_counts_on_time():
    """Happy path: a close published at the raw-settle deadline is on time."""
    tracker = StreamAcceptanceTracker(
        allowed_lateness_seconds=1.5,
        close_sla_seconds=2,
        close_settle_delay_seconds=3.5,
    )
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.record_trades((_trade("BTC-USD", BASE_START),))
    tracker.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=65),
    )
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=66))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=66))

    assert snapshot["emitted_closes"] == 1
    assert snapshot["on_time_closes"] == 1
    assert snapshot["gates"]["on_time_99_9"] is True


def test_configured_settle_close_well_after_deadline_is_late():
    """Failure: a close published a second after the settle deadline is late."""
    tracker = StreamAcceptanceTracker(
        allowed_lateness_seconds=1.5,
        close_sla_seconds=2,
        close_settle_delay_seconds=3.5,
    )
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.record_trades((_trade("BTC-USD", BASE_START),))
    tracker.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=66),
    )
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=67))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=67))

    assert snapshot["emitted_closes"] == 1
    assert snapshot["on_time_closes"] == 0
    assert snapshot["on_time_pct"] == 0.0


def test_reconnect_quarantine_does_not_consume_repair_sla():
    """Edge: gaps while a source is reconnecting are not repair-SLA breaches."""
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    key = ("BTC-USD", "ONE_MINUTE")
    tracker.configure_series({key: 1}, started_at=BASE_TIME)
    tracker.begin_reconnect_recovery(("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=30))
    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=62))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=400))

    assert snapshot["repair_sla_breach_count"] == 0
    assert snapshot["gates"]["no_gap_over_repair_sla"] is True


def test_reconnect_completion_restarts_live_repair_sla_clock():
    """Happy path: remaining gaps after reconnect get a fresh SLA clock."""
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    key = ("BTC-USD", "ONE_MINUTE")
    tracker.configure_series({key: 1}, started_at=BASE_TIME)
    tracker.begin_reconnect_recovery(("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=30))
    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=62))
    tracker.record_reconnect_recovery(("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=400))
    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=401))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=650))

    assert snapshot["repair_sla_breach_count"] == 0
    assert snapshot["oldest_degraded_age_seconds"] == 250.0
    assert snapshot["gates"]["no_gap_over_repair_sla"] is True


def test_partial_startup_bucket_is_excluded_and_late_close_fails_latency_gate():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series(
        {("BTC-USD", "ONE_MINUTE"): 1},
        started_at=BASE_TIME + timedelta(milliseconds=1),
    )
    next_start = BASE_START + 60
    tracker.record_trades((_trade("BTC-USD", next_start),))
    tracker.record_candles(
        (_candle("BTC-USD", next_start),),
        published_at=BASE_TIME + timedelta(seconds=122.001),
    )

    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=123))
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=123))

    assert snapshot["expected_closes"] == 1
    assert snapshot["emitted_closes"] == 1
    assert snapshot["on_time_closes"] == 0
    assert snapshot["on_time_pct"] == 0.0


def test_unresolved_gap_crossing_repair_sla_is_visible_and_fails_gate():
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.observe(
        degraded_series={("BTC-USD", "ONE_MINUTE")},
        now=BASE_TIME + timedelta(seconds=62),
    )

    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=363))

    assert snapshot["oldest_degraded_age_seconds"] == 301.0
    assert snapshot["repair_sla_breach_count"] == 1
    assert snapshot["gates"]["no_gap_over_repair_sla"] is False


def test_gap_repaired_within_sla_records_required_edge_evidence():
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    key = ("BTC-USD", "ONE_MINUTE")
    tracker.configure_series({key: 1}, started_at=BASE_TIME)
    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=62))
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=120))

    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=121))

    assert snapshot["repaired_gap_count"] == 1
    assert snapshot["repair_sla_breach_count"] == 0


def test_reconnect_recovery_evidence_is_counted():
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)

    tracker.record_reconnect_recovery()

    assert tracker.snapshot(now=BASE_TIME)["reconnect_recovery_count"] == 1


def test_evidence_start_is_recorded_once_despite_initial_history_warming():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({key: 1}, started_at=BASE_TIME)

    tracker.observe(degraded_series=set(), warming_series={key}, now=BASE_TIME)

    assert tracker.evidence_started_at == BASE_TIME

    ready_at = BASE_TIME + timedelta(seconds=30)
    tracker.observe(degraded_series=set(), warming_series=set(), now=ready_at)
    tracker.observe(degraded_series=set(), warming_series={key}, now=ready_at + timedelta(seconds=10))
    tracker.observe(degraded_series=set(), warming_series=set(), now=ready_at + timedelta(seconds=20))

    assert tracker.evidence_started_at == BASE_TIME


def test_reconnect_quarantine_excludes_incomplete_and_replayed_trade_buckets_from_evidence():
    tracker = StreamAcceptanceTracker(
        allowed_lateness_seconds=0,
        close_sla_seconds=2,
        continuity_gap_seconds=600,
    )
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.record_trades((_trade("BTC-USD", BASE_START),))

    tracker.begin_reconnect_recovery(("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=30))
    tracker.record_trades((_trade("BTC-USD", BASE_START + 60),))
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=122))
    quarantined = tracker.snapshot(now=BASE_TIME + timedelta(seconds=122))

    assert quarantined["expected_closes"] == 0
    assert quarantined["missing_closes"] == 0

    tracker.record_reconnect_recovery(("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=123))
    live_start = BASE_START + 180
    tracker.record_trades((_trade("BTC-USD", live_start),))
    tracker.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=241),
    )
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=242))
    recovered = tracker.snapshot(now=BASE_TIME + timedelta(seconds=242))

    assert recovered["expected_closes"] == 1
    assert recovered["emitted_closes"] == 1
    assert recovered["missing_closes"] == 0
    assert recovered["reconnect_recovery_count"] == 1


def test_repair_sla_breach_remains_failed_after_the_gap_heals():
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    key = ("BTC-USD", "ONE_MINUTE")
    tracker.configure_series({key: 1}, started_at=BASE_TIME)
    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=62))
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=363))

    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=364))

    assert snapshot["degraded_series_count"] == 0
    assert snapshot["active_repair_sla_breach_count"] == 0
    assert snapshot["repair_sla_breach_count"] == 1
    assert snapshot["breached_series_count"] == 1
    assert snapshot["gates"]["no_gap_over_repair_sla"] is True


@pytest.mark.asyncio
async def test_snapshot_restore_retains_prior_repair_sla_breach():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=62))
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=363))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=363)))
    restored = StreamAcceptanceTracker()

    continued = await restored.restore_snapshot(
        redis,
        {key: 1},
        now=BASE_TIME + timedelta(seconds=370),
    )

    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=370))
    assert continued is True
    assert snapshot["repair_sla_breach_count"] == 1
    assert snapshot["active_repair_sla_breach_count"] == 0
    assert snapshot["gates"]["no_gap_over_repair_sla"] is True


@pytest.mark.asyncio
async def test_snapshot_restore_preserves_short_continuity_and_counters():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.record_trades((_trade("BTC-USD", BASE_START),))
    original.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61),
    )
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=62))
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=122))
    redis = AsyncMock()
    original_snapshot = original.snapshot(now=BASE_TIME + timedelta(seconds=122))
    redis.get.return_value = json.dumps(original_snapshot)
    restored = StreamAcceptanceTracker()

    continued = await restored.restore_snapshot(
        redis,
        {("BTC-USD", "ONE_MINUTE"): 1},
        now=BASE_TIME + timedelta(seconds=130),
    )

    assert continued is True
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=130))
    assert snapshot["expected_closes"] == original_snapshot["expected_closes"]
    assert snapshot["emitted_closes"] == original_snapshot["emitted_closes"]
    assert snapshot["evidence_accrued_seconds"] == original_snapshot["evidence_accrued_seconds"]
    assert snapshot["evidence_accruing"] is False
    assert snapshot["window_started_at"] == original_snapshot["window_started_at"]
    assert restored.evidence_started_at == original.evidence_started_at
    assert snapshot["restart_recovery_count"] == 0
    assert snapshot["restart_recovery_pending"] is True

    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=131))
    before_proof = restored.snapshot(now=BASE_TIME + timedelta(seconds=131))
    assert before_proof["evidence_accruing"] is False

    live_start = BASE_START + 180
    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=241),
    )
    recovered = restored.snapshot(now=BASE_TIME + timedelta(seconds=241))
    assert recovered["restart_recovery_pending"] is False
    assert recovered["evidence_accruing"] is True
    assert recovered["evidence_accrued_seconds"] == original_snapshot["evidence_accrued_seconds"]


@pytest.mark.asyncio
async def test_snapshot_restore_preserves_reconnect_recovery_evidence():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.record_reconnect_recovery()
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)

    continued = await restored.restore_snapshot(
        redis,
        {key: 1},
        now=BASE_TIME + timedelta(seconds=15),
    )

    assert continued is True
    assert restored.snapshot(now=BASE_TIME + timedelta(seconds=15))["reconnect_recovery_count"] == 1


@pytest.mark.asyncio
async def test_restart_recovery_requires_a_post_restore_live_candle():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.record_trades((_trade("BTC-USD", BASE_START),))
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))

    pending = restored.snapshot(now=BASE_TIME + timedelta(seconds=15))
    assert pending["restart_recovery_count"] == 0
    assert pending["restart_recovery_pending"] is True

    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=16))

    later_start = BASE_START + 60
    restored.record_trades((_trade("BTC-USD", later_start),))
    restored.record_candles(
        (_candle("BTC-USD", later_start),),
        published_at=BASE_TIME + timedelta(seconds=121),
    )
    still_pending = restored.snapshot(now=BASE_TIME + timedelta(seconds=121))
    assert still_pending["restart_recovery_count"] == 1
    assert still_pending["restart_recovery_pending"] is False


@pytest.mark.asyncio
async def test_restart_recovery_boundary_can_settle_from_its_canonical_close():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.record_trades((_trade("BTC-USD", BASE_START),))
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=16))
    later_start = BASE_START + 60
    restored.record_trades((_trade("BTC-USD", later_start),))
    restored.record_canonical_closes(
        (_candle("BTC-USD", later_start),),
        published_at=BASE_TIME + timedelta(seconds=121),
    )

    recovered = restored.snapshot(now=BASE_TIME + timedelta(seconds=121))

    assert recovered["canonical_finalized_closes"] == 1
    assert recovered["restart_recovery_count"] == 1
    assert recovered["restart_recovery_pending"] is False


def test_canonical_boundary_settlement_without_evidence_does_not_accrue_samples():
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)

    tracker.record_canonical_closes(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61),
        accrue_evidence=False,
    )

    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=61))
    assert snapshot["canonical_finalized_closes"] == 0


@pytest.mark.asyncio
async def test_restored_gap_cohort_blocks_boundary_probe_without_live_repair_sla_breach():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series=set(),
        restart_recovery=({}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    capturing = restored.snapshot(now=BASE_TIME + timedelta(seconds=16))
    assert capturing["restart_gap_capture_pending"] is True
    assert capturing["restart_capture_next_bucket"] is False

    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=17),
    )
    blocked = restored.snapshot(now=BASE_TIME + timedelta(seconds=317))

    assert blocked["restart_recovery_pending"] is True
    assert blocked["restart_recovery_gap_count"] == 1
    assert blocked["restart_capture_next_bucket"] is False
    assert blocked["degraded_series_count"] == 1
    assert blocked["repair_sla_breach_count"] == 0

    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=318))
    ready = restored.snapshot(now=BASE_TIME + timedelta(seconds=318))
    assert ready["window_started_at"] == BASE_TIME.isoformat()
    assert ready["restart_recovery_gap_count"] == 0
    assert ready["restart_capture_next_bucket"] is True
    assert ready["repair_sla_breach_count"] == 0

    live_start = BASE_START + 360
    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=421),
    )
    recovered = restored.snapshot(now=BASE_TIME + timedelta(seconds=422))
    assert recovered["restart_recovery_count"] == 1
    assert recovered["restart_recovery_pending"] is False

    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=423),
    )
    steady = restored.snapshot(now=BASE_TIME + timedelta(seconds=423))

    assert steady["restart_recovery_count"] == 1
    assert steady["restart_recovery_pending"] is False
    assert steady["restart_recovery_gap_count"] == 0
    assert steady["degraded_series_count"] == 0


def test_fresh_evidence_generation_ignores_only_post_restore_restart_backlog():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(
        {key: 1},
        started_at=BASE_TIME,
        reset_reason="evidence_generation_changed",
    )

    # A fresh evidence cohort is configured before the pipeline restores its
    # restart checkpoint. The supervisor must explicitly hand off that exact
    # restored backlog before health publication begins.
    tracker.set_initial_restart_backlog(({key: frozenset({BASE_START})}, False))

    tracker.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=1),
    )
    initial = tracker.snapshot(now=BASE_TIME + timedelta(seconds=1))

    assert initial["degraded_series_count"] == 0
    assert initial["restart_recovery_gap_count"] == 0

    tracker.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START, BASE_START + 60})}, False),
        now=BASE_TIME + timedelta(seconds=2),
    )
    live = tracker.snapshot(now=BASE_TIME + timedelta(seconds=2))

    assert live["degraded_series_count"] == 1


def test_fresh_evidence_generation_collects_startup_backlog_until_sealed():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(
        {key: 1},
        started_at=BASE_TIME,
        reset_reason="evidence_generation_changed",
    )

    tracker.set_initial_restart_backlog(({key: frozenset({BASE_START})}, False))
    tracker.set_initial_restart_backlog(({key: frozenset({BASE_START + 60})}, False))
    tracker.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START, BASE_START + 60})}, False),
        now=BASE_TIME + timedelta(seconds=2),
    )
    startup = tracker.snapshot(now=BASE_TIME + timedelta(seconds=2))

    assert tracker.initial_restart_backlog_pending is True
    assert startup["degraded_series_count"] == 0
    assert startup["evidence_started_at"] is None

    tracker.seal_initial_restart_backlog()
    tracker.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START, BASE_START + 60, BASE_START + 120})}, False),
        now=BASE_TIME + timedelta(seconds=3),
    )
    live = tracker.snapshot(now=BASE_TIME + timedelta(seconds=3))

    assert tracker.initial_restart_backlog_pending is False
    assert live["degraded_series_count"] == 1


def test_late_first_live_startup_bucket_is_exempted_after_socket_baseline_seals():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(
        {key: 1},
        started_at=BASE_TIME,
        reset_reason="evidence_generation_changed",
    )
    tracker.seal_initial_restart_backlog()
    tracker.record_initial_restart_buckets((("BTC-USD", "ONE_MINUTE", BASE_START),))

    tracker.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=2),
    )
    startup = tracker.snapshot(now=BASE_TIME + timedelta(seconds=2))

    assert startup["degraded_series_count"] == 0
    assert startup["restart_recovery_gap_count"] == 0


def test_fresh_evidence_generation_fails_closed_without_post_restore_baseline():
    key = ("BTC-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker()
    tracker.configure_series(
        {key: 1},
        started_at=BASE_TIME,
        reset_reason="evidence_generation_changed",
    )

    tracker.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=1),
    )
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=1))

    assert snapshot["degraded_series_count"] == 1
    assert snapshot["restart_recovery_gap_count"] == 1


def test_initial_inherited_gap_is_diagnostic_only_until_it_clears_and_recurs():
    key = ("GNO-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300)
    tracker.configure_series(
        {key: 1},
        started_at=BASE_TIME,
        reset_reason="evidence_generation_changed",
    )
    tracker.set_initial_evidence_gap_baseline({key})
    tracker.seal_initial_restart_backlog()

    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=1))
    inherited = tracker.snapshot(now=BASE_TIME + timedelta(seconds=302))

    assert inherited["degraded_series_count"] == 0
    assert inherited["inherited_startup_gap_count"] == 1
    assert inherited["inherited_startup_gaps"] == ["GNO-USD|ONE_MINUTE"]
    assert inherited["repair_sla_breach_count"] == 0

    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=303))
    tracker.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=304))
    recurring = tracker.snapshot(now=BASE_TIME + timedelta(seconds=605))

    assert recurring["inherited_startup_gap_count"] == 0
    assert recurring["repair_sla_breach_count"] == 1
    assert recurring["active_repair_sla_breaches"] == ["GNO-USD|ONE_MINUTE"]


@pytest.mark.asyncio
async def test_repaired_restart_gap_does_not_breach_while_warming_still_blocks_recovery():
    gap_key = ("BTC-USD", "ONE_MINUTE")
    warming_key = ("BTC-USD", "ONE_HOUR")
    requirements = {gap_key: 1, warming_key: 2}
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series={gap_key},
        warming_series={warming_key},
        restart_recovery=({gap_key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(
        degraded_series=set(),
        warming_series={warming_key},
        restart_recovery=({}, False),
        now=BASE_TIME + timedelta(seconds=318),
    )
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=318))

    assert snapshot["restart_recovery_pending"] is True
    assert snapshot["restart_recovery_gap_count"] == 0
    assert snapshot["warming_series_count"] == 1
    assert snapshot["repair_sla_breach_count"] == 0


@pytest.mark.asyncio
async def test_late_discovered_prestart_series_joins_pending_restart_recovery():
    late_key = ("BTC-USD", "ONE_MINUTE")
    warming_key = ("BTC-USD", "ONE_HOUR")
    requirements = {late_key: 1, warming_key: 2}
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))
    restored.observe(
        degraded_series=set(),
        warming_series={warming_key},
        restart_recovery=({}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(
        degraded_series=set(),
        warming_series={warming_key},
        restart_recovery=({}, False),
        now=BASE_TIME + timedelta(seconds=17),
    )

    restored.observe(
        degraded_series={late_key},
        warming_series={warming_key},
        restart_recovery=({late_key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=18),
    )
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=319))

    assert snapshot["restart_gap_capture_pending"] is False
    assert snapshot["restart_recovery_gaps"] == ["BTC-USD|ONE_MINUTE"]
    assert snapshot["repair_sla_breach_count"] == 0


@pytest.mark.asyncio
async def test_new_gap_outside_restored_cohort_retains_live_repair_sla():
    restart_gap = ("BTC-USD", "ONE_MINUTE")
    live_gap = ("ETH-USD", "ONE_MINUTE")
    requirements = {restart_gap: 1, live_gap: 1}
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series={restart_gap},
        restart_recovery=({restart_gap: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(
        degraded_series={restart_gap, live_gap},
        restart_recovery=({restart_gap: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=20),
    )
    restored.observe(
        degraded_series={restart_gap, live_gap},
        restart_recovery=({restart_gap: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=21),
    )
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=322))

    assert snapshot["restart_recovery_gap_count"] == 1
    assert snapshot["restart_recovery_pending"] is True
    assert snapshot["repair_sla_breach_count"] == 0
    assert snapshot["active_repair_sla_breach_count"] == 0


@pytest.mark.asyncio
async def test_repaired_restart_gap_cannot_reenter_exempt_cohort_while_capture_remains_open():
    key = ("BTC-USD", "ONE_MINUTE")
    pending_key = ("ETH-USD", "ONE_MINUTE")
    requirements = {key: 1, pending_key: 1}
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(
        degraded_series=set(),
        restart_recovery=({}, True),
        now=BASE_TIME + timedelta(seconds=20),
    )
    restored.observe(
        degraded_series={key, pending_key},
        restart_recovery=({
            key: frozenset({BASE_START}),
            pending_key: frozenset({BASE_START}),
        }, True),
        now=BASE_TIME + timedelta(seconds=21),
    )
    restored.observe(
        degraded_series={key, pending_key},
        restart_recovery=({
            key: frozenset({BASE_START}),
            pending_key: frozenset({BASE_START}),
        }, False),
        now=BASE_TIME + timedelta(seconds=22),
    )
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=322))

    assert snapshot["restart_recovery_gaps"] == ["ETH-USD|ONE_MINUTE"]
    assert snapshot["restart_capture_next_bucket"] is False
    assert snapshot["restart_recovery_pending"] is True
    assert snapshot["repair_sla_breach_count"] == 0


@pytest.mark.asyncio
async def test_new_prestart_bucket_can_reenter_restart_cohort_after_same_series_repairs():
    key = ("BTC-USD", "ONE_MINUTE")
    requirements = {key: 1}
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(
        degraded_series=set(),
        restart_recovery=({}, True),
        now=BASE_TIME + timedelta(seconds=20),
    )
    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START + 60})}, True),
        now=BASE_TIME + timedelta(seconds=21),
    )
    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START + 60})}, False),
        now=BASE_TIME + timedelta(seconds=22),
    )
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=322))

    assert snapshot["restart_recovery_gaps"] == ["BTC-USD|ONE_MINUTE"]
    assert snapshot["restart_capture_next_bucket"] is False
    assert snapshot["repair_sla_breach_count"] == 0
    assert snapshot["active_repair_sla_breaches"] == []


@pytest.mark.asyncio
async def test_requirement_change_preserves_active_restart_bucket_attribution():
    key = ("BTC-USD", "ONE_MINUTE")
    added_key = ("ETH-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))
    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )

    restored.configure_series(
        {key: 1, added_key: 1},
        started_at=BASE_TIME + timedelta(seconds=20),
        reset_reason="requirements_changed",
    )
    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=21),
    )
    attributed = restored.snapshot(now=BASE_TIME + timedelta(seconds=322))

    assert attributed["window_reset_reason"] == "requirements_changed"
    assert attributed["restart_recovery_pending"] is False
    assert attributed["restart_recovery_gaps"] == ["BTC-USD|ONE_MINUTE"]
    assert attributed["repair_sla_breach_count"] == 0

    restored.observe(
        degraded_series={key},
        restart_recovery=({}, False),
        now=BASE_TIME + timedelta(seconds=323),
    )
    live = restored.snapshot(now=BASE_TIME + timedelta(seconds=624))

    assert live["restart_recovery_gaps"] == []
    assert live["repair_sla_breach_count"] == 1
    assert live["active_repair_sla_breaches"] == ["BTC-USD|ONE_MINUTE"]


@pytest.mark.asyncio
async def test_requirement_change_does_not_let_repaired_restart_bucket_reenter():
    key = ("BTC-USD", "ONE_MINUTE")
    added_key = ("ETH-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))
    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.configure_series(
        {key: 1, added_key: 1},
        started_at=BASE_TIME + timedelta(seconds=20),
        reset_reason="requirements_changed",
    )
    restored.observe(
        degraded_series=set(),
        restart_recovery=({}, False),
        now=BASE_TIME + timedelta(seconds=21),
    )

    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=22),
    )
    replayed = restored.snapshot(now=BASE_TIME + timedelta(seconds=323))

    assert replayed["restart_recovery_gaps"] == []
    assert replayed["repair_sla_breach_count"] == 1
    assert replayed["active_repair_sla_breaches"] == ["BTC-USD|ONE_MINUTE"]


@pytest.mark.asyncio
async def test_captured_restart_series_loses_exemption_when_exact_window_expands():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series={key},
        restart_recovery=({key: frozenset({BASE_START})}, True),
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(
        degraded_series={key},
        restart_recovery=({}, True),
        now=BASE_TIME + timedelta(seconds=20),
    )
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=321))

    assert snapshot["restart_recovery_gap_count"] == 0
    assert snapshot["restart_recovery_pending"] is True
    assert snapshot["repair_sla_breach_count"] == 0


@pytest.mark.asyncio
async def test_live_gap_expanding_old_restart_gap_starts_fresh_repair_sla_clock():
    key = ("BTC-USD", "ONE_MINUTE")
    warming_key = ("BTC-USD", "ONE_HOUR")
    requirements = {key: 1, warming_key: 2}
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))

    restored.observe(
        degraded_series={key},
        warming_series={warming_key},
        restart_recovery=({key: frozenset({BASE_START})}, False),
        now=BASE_TIME + timedelta(seconds=16),
    )
    exempt = restored.snapshot(now=BASE_TIME + timedelta(seconds=317))
    assert exempt["repair_sla_breach_count"] == 0

    restored.observe(
        degraded_series={key},
        warming_series={warming_key},
        restart_recovery=({}, False),
        now=BASE_TIME + timedelta(seconds=318),
    )
    live = restored.snapshot(now=BASE_TIME + timedelta(seconds=318))

    assert live["restart_recovery_gap_count"] == 0
    assert live["gap_started_at"] == {
        "BTC-USD|ONE_MINUTE": (BASE_TIME + timedelta(seconds=318)).isoformat(),
    }
    assert live["repair_sla_breach_count"] == 0
    assert live["active_repair_sla_breach_count"] == 0

    overdue = restored.snapshot(now=BASE_TIME + timedelta(seconds=619))
    assert overdue["restart_recovery_pending"] is True
    assert overdue["repair_sla_breach_count"] == 0


def test_recovery_exercise_holds_repair_sla_then_resets_clock():
    """Planned shard reconnect must not latch live SLA on a bystander series."""
    key = ("WLD-USD", "ONE_MINUTE")
    tracker = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    tracker.configure_series({key: 1}, started_at=BASE_TIME)
    tracker.observe(
        degraded_series={key},
        recovery_exercise_pending=True,
        now=BASE_TIME + timedelta(seconds=10),
    )
    held = tracker.snapshot(now=BASE_TIME + timedelta(seconds=400))
    assert held["repair_sla_breach_count"] == 0
    assert held["gates"]["no_gap_over_repair_sla"] is True

    tracker.observe(
        degraded_series={key},
        recovery_exercise_pending=False,
        now=BASE_TIME + timedelta(seconds=401),
    )
    fresh = tracker.snapshot(now=BASE_TIME + timedelta(seconds=401))
    assert fresh["gap_started_at"] == {
        "WLD-USD|ONE_MINUTE": (BASE_TIME + timedelta(seconds=401)).isoformat(),
    }
    overdue = tracker.snapshot(now=BASE_TIME + timedelta(seconds=702))
    assert overdue["repair_sla_breach_count"] == 1
    assert overdue["active_repair_sla_breaches"] == ["WLD-USD|ONE_MINUTE"]


@pytest.mark.asyncio
async def test_live_gap_after_restart_proof_can_still_breach_repair_sla():
    """After restart recovery proves, remaining live gaps use a fresh SLA clock."""
    key = ("ETH-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=600)
    original.configure_series({key: 1, ("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)
    await restored.restore_snapshot(
        redis,
        {key: 1, ("BTC-USD", "ONE_MINUTE"): 1},
        now=BASE_TIME + timedelta(seconds=15),
    )
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=16))
    live_start = BASE_START + 60
    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=76),
    )
    restored.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=80))
    overdue = restored.snapshot(now=BASE_TIME + timedelta(seconds=381))

    assert overdue["restart_recovery_pending"] is False
    assert overdue["repair_sla_breach_count"] == 1
    assert overdue["active_repair_sla_breaches"] == ["ETH-USD|ONE_MINUTE"]


@pytest.mark.asyncio
async def test_clean_restart_boundary_falls_forward_to_first_new_trade_bucket():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)
    await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=15))
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=16))

    live_start = BASE_START + 60
    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=121),
    )

    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=122))
    assert snapshot["restart_recovery_count"] == 1
    assert snapshot["restart_recovery_pending"] is False


@pytest.mark.asyncio
async def test_restart_recovery_discards_delayed_non_boundary_startup_trades():
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("ETH-USD", "ONE_MINUTE"): 1,
    }
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)

    assert await restored.restore_snapshot(
        redis,
        requirements,
        now=BASE_TIME + timedelta(seconds=15),
    ) is True
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=16))

    boundary_start = BASE_START + 60
    restored.record_trades((_trade("BTC-USD", boundary_start),))
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=76))
    restored.record_candles(
        (_candle("BTC-USD", boundary_start),),
        published_at=BASE_TIME + timedelta(seconds=121),
    )
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=136))
    assert restored.snapshot(now=BASE_TIME + timedelta(seconds=121))["restart_recovery_pending"] is False

    assert restored.record_trades((_trade("ETH-USD", boundary_start),)) == 0
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=121))

    assert snapshot["expected_closes"] == 0
    assert snapshot["missing_closes"] == 0

    clean_start = boundary_start + 120
    assert restored.record_trades((_trade("ETH-USD", clean_start),)) == 1
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=181))
    restored.record_candles(
        (_candle("ETH-USD", clean_start),),
        published_at=BASE_TIME + timedelta(seconds=241),
    )
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=241))
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=301))
    resumed = restored.snapshot(now=BASE_TIME + timedelta(seconds=301))

    assert resumed["expected_closes"] == 1
    assert resumed["emitted_closes"] == 1
    assert resumed["missing_closes"] == 0


@pytest.mark.asyncio
async def test_restart_recovery_survives_warming_and_requires_a_post_ready_live_candle():
    one_minute = ("BTC-USD", "ONE_MINUTE")
    one_hour = ("BTC-USD", "ONE_HOUR")
    requirements = {one_minute: 1, one_hour: 2}
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.record_trades((_trade("BTC-USD", BASE_START),))
    original.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61),
    )
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=62))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=62)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=70))

    restored.observe(
        degraded_series=set(),
        warming_series={one_hour},
        now=BASE_TIME + timedelta(seconds=71),
    )
    first_warming = restored.snapshot(now=BASE_TIME + timedelta(seconds=71))
    assert first_warming["expected_closes"] == 1
    assert first_warming["restart_recovery_count"] == 0
    assert first_warming["restart_recovery_pending"] is True
    # Warming pauses evidence accrual; the restored window itself survives.
    assert first_warming["window_reset_reason"] == "series_configured"
    assert first_warming["evidence_accruing"] is False

    restored.observe(
        degraded_series=set(),
        warming_series={one_hour},
        now=BASE_TIME + timedelta(seconds=76),
    )
    repeated_warming = restored.snapshot(now=BASE_TIME + timedelta(seconds=76))
    assert repeated_warming["window_started_at"] == BASE_TIME.isoformat()
    assert repeated_warming["restart_recovery_pending"] is True
    assert repeated_warming["window_reset_count"] == first_warming["window_reset_count"]

    restored.observe(
        degraded_series=set(),
        warming_series=set(),
        now=BASE_TIME + timedelta(seconds=80),
    )
    ready = restored.snapshot(now=BASE_TIME + timedelta(seconds=80))
    assert ready["window_started_at"] == BASE_TIME.isoformat()
    assert ready["gates"]["history_ready_100"] is True
    assert ready["restart_recovery_pending"] is True
    assert ready["restart_capture_next_bucket"] is True
    assert ready["window_reset_reason"] == "series_configured"
    assert ready["window_reset_count"] == first_warming["window_reset_count"]
    assert ready["evidence_accruing"] is False

    live_start = BASE_START + 120
    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=181),
    )
    recovered = restored.snapshot(now=BASE_TIME + timedelta(seconds=182))
    assert recovered["restart_recovery_count"] == 1
    assert recovered["restart_recovery_pending"] is False


@pytest.mark.asyncio
async def test_observation_gap_disqualifies_pending_restart_recovery_during_warming_transition():
    one_minute = ("BTC-USD", "ONE_MINUTE")
    one_hour = ("BTC-USD", "ONE_HOUR")
    requirements = {one_minute: 1, one_hour: 2}
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), warming_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))
    restored.observe(degraded_series=set(), warming_series=set(), now=BASE_TIME + timedelta(seconds=16))

    restored.observe(
        degraded_series=set(),
        warming_series={one_hour},
        now=BASE_TIME + timedelta(seconds=80),
    )

    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=80))
    assert snapshot["restart_recovery_count"] == 0
    assert snapshot["restart_recovery_pending"] is False


@pytest.mark.asyncio
async def test_same_cohort_recovery_proofs_survive_warming_and_membership_change_but_not_staleness():
    one_minute = ("BTC-USD", "ONE_MINUTE")
    one_hour = ("BTC-USD", "ONE_HOUR")
    requirements = {one_minute: 1, one_hour: 2}
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), warming_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    first_restart = StreamAcceptanceTracker(continuity_gap_seconds=60)
    assert await first_restart.restore_snapshot(
        redis,
        requirements,
        now=BASE_TIME + timedelta(seconds=15),
    ) is True
    first_restart.observe(degraded_series=set(), warming_series=set(), now=BASE_TIME + timedelta(seconds=16))
    live_start = BASE_START + 60
    first_restart.record_trades((_trade("BTC-USD", live_start),))
    assert first_restart.snapshot(
        now=BASE_TIME + timedelta(seconds=17),
    )["restart_recovery_boundary_pending_count"] == 1
    first_restart.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=60))
    first_restart.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=120))
    assert first_restart.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=121),
    ) == 1
    first_restart.record_reconnect_recovery()
    first_restart.observe(degraded_series={one_hour}, now=BASE_TIME + timedelta(seconds=122))
    first_restart.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=123))
    completed_payload = first_restart.snapshot(now=BASE_TIME + timedelta(seconds=123))
    assert completed_payload["repaired_gap_count"] == 1
    assert completed_payload["restart_recovery_count"] == 1
    assert completed_payload["reconnect_recovery_count"] == 1

    redis.get.return_value = json.dumps(completed_payload)
    second_restart = StreamAcceptanceTracker(continuity_gap_seconds=60)
    assert await second_restart.restore_snapshot(
        redis,
        requirements,
        now=BASE_TIME + timedelta(seconds=130),
    ) is True
    second_restart.observe(
        degraded_series=set(),
        warming_series={one_hour},
        now=BASE_TIME + timedelta(seconds=131),
    )
    second_restart.observe(
        degraded_series=set(),
        warming_series={one_hour},
        now=BASE_TIME + timedelta(seconds=136),
    )
    second_restart.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=140))
    preserved = second_restart.snapshot(now=BASE_TIME + timedelta(seconds=140))
    assert preserved["expected_closes"] == completed_payload["expected_closes"]
    assert preserved["repaired_gap_count"] == 1
    assert preserved["restart_recovery_count"] == 1
    assert preserved["reconnect_recovery_count"] == 1
    assert preserved["restart_recovery_pending"] is True

    second_restart.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=201))
    disqualified = second_restart.snapshot(now=BASE_TIME + timedelta(seconds=201))
    assert disqualified["repaired_gap_count"] == 0
    assert disqualified["restart_recovery_count"] == 0
    assert disqualified["reconnect_recovery_count"] == 0
    assert disqualified["restart_recovery_pending"] is False

    stale = StreamAcceptanceTracker(continuity_gap_seconds=60)
    assert await stale.restore_snapshot(
        redis,
        requirements,
        now=BASE_TIME + timedelta(seconds=244),
    ) is False
    stale_snapshot = stale.snapshot(now=BASE_TIME + timedelta(seconds=244))
    assert stale_snapshot["restart_recovery_count"] == 0
    assert stale_snapshot["restart_recovery_pending"] is True

    # Cohort drift across restart retains the surviving series' proofs; the
    # added series seeds fresh instead of disqualifying the whole snapshot.
    changed = StreamAcceptanceTracker(continuity_gap_seconds=60)
    changed_requirements = dict(requirements)
    changed_requirements[("ETH-USD", "ONE_MINUTE")] = 1
    assert await changed.restore_snapshot(
        redis,
        changed_requirements,
        now=BASE_TIME + timedelta(seconds=130),
    ) is True
    changed_snapshot = changed.snapshot(now=BASE_TIME + timedelta(seconds=130))
    assert changed_snapshot["repaired_gap_count"] == 1
    assert changed_snapshot["restart_recovery_count"] == 1
    assert changed_snapshot["reconnect_recovery_count"] == 1
    assert changed_snapshot["restart_recovery_pending"] is True
    assert "ETH-USD|ONE_MINUTE" in changed_snapshot["series"]


@pytest.mark.asyncio
async def test_restart_recovery_requires_exact_post_ready_live_trade_and_candle_key():
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("ETH-USD", "ONE_MINUTE"): 1,
        ("BTC-USD", "ONE_HOUR"): 2,
    }
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series(requirements, started_at=BASE_TIME)
    original.observe(degraded_series=set(), warming_series=set(), now=BASE_TIME + timedelta(seconds=10))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=10)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)
    await restored.restore_snapshot(redis, requirements, now=BASE_TIME + timedelta(seconds=15))
    restored.observe(
        degraded_series=set(),
        warming_series={("BTC-USD", "ONE_HOUR")},
        now=BASE_TIME + timedelta(seconds=16),
    )
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=20))
    live_start = BASE_START + 60

    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=121),
    )
    assert restored.snapshot(now=BASE_TIME + timedelta(seconds=121))["restart_recovery_count"] == 0

    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("ETH-USD", live_start), _candle("BTC-USD", live_start + 60)),
        published_at=BASE_TIME + timedelta(seconds=181),
    )
    assert restored.snapshot(now=BASE_TIME + timedelta(seconds=181))["restart_recovery_count"] == 0

    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=182),
    )
    recovered = restored.snapshot(now=BASE_TIME + timedelta(seconds=182))
    assert recovered["restart_recovery_count"] == 1
    assert recovered["restart_recovery_pending"] is False


@pytest.mark.asyncio
async def test_snapshot_restore_discards_pre_restart_pending_quantitative_bucket():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.record_trades((_trade("BTC-USD", BASE_START),))
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=30))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=30)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)

    continued = await restored.restore_snapshot(
        redis,
        {key: 1},
        now=BASE_TIME + timedelta(seconds=35),
    )
    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=62))
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=62))

    assert continued is True
    assert snapshot["expected_closes"] == 0
    assert snapshot["missing_closes"] == 0


@pytest.mark.asyncio
async def test_snapshot_restore_rejects_malformed_pending_bucket_state():
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    payload = tracker.snapshot(now=BASE_TIME + timedelta(seconds=1))
    payload["pending_latency"] = {"not-a-bucket": None}
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)

    with pytest.raises(ValueError, match="pending latency"):
        await StreamAcceptanceTracker().restore_snapshot(
            redis,
            {("BTC-USD", "ONE_MINUTE"): 1},
            now=BASE_TIME + timedelta(seconds=5),
        )


@pytest.mark.asyncio
async def test_pre_snapshot_filter_schema_starts_clean_and_arms_restart_challenge():
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker(continuity_gap_seconds=60)
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=10))
    payload = original.snapshot(now=BASE_TIME + timedelta(seconds=10))
    payload.update({
        "version": ACCEPTANCE_SCHEMA_VERSION - 1,
        "expected_closes": 1_682,
        "emitted_closes": 1_560,
        "missing_closes": 122,
        "canonical_finalized_closes": 265,
        "restart_recovery_count": 1,
    })
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = StreamAcceptanceTracker(continuity_gap_seconds=60)

    continued = await restored.restore_snapshot(
        redis,
        {key: 1},
        now=BASE_TIME + timedelta(seconds=15),
    )

    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=15))
    assert continued is False
    assert snapshot["version"] == ACCEPTANCE_SCHEMA_VERSION
    assert snapshot["window_started_at"] == "2026-07-12T12:00:15+00:00"
    assert snapshot["window_reset_reason"] == "snapshot_incompatible"
    assert snapshot["expected_closes"] == 0
    assert snapshot["emitted_closes"] == 0
    assert snapshot["missing_closes"] == 0
    assert snapshot["canonical_finalized_closes"] == 0
    assert snapshot["restart_recovery_count"] == 0
    assert snapshot["restart_recovery_pending"] is True


@pytest.mark.asyncio
async def test_incompatible_snapshot_startup_gaps_do_not_consume_repair_sla():
    """Startup gaps after a schema-bump restart are diagnostic until they clear."""
    key = ("BTC-USD", "ONE_MINUTE")
    original = StreamAcceptanceTracker()
    original.configure_series({key: 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    payload = original.snapshot(now=BASE_TIME + timedelta(seconds=1))
    payload["version"] = ACCEPTANCE_SCHEMA_VERSION - 1
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = StreamAcceptanceTracker(repair_sla_seconds=300, continuity_gap_seconds=600)

    assert await restored.restore_snapshot(redis, {key: 1}, now=BASE_TIME + timedelta(seconds=5)) is False
    restored.set_initial_evidence_gap_baseline({key})
    restored.observe(degraded_series={key}, now=BASE_TIME + timedelta(seconds=62))
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=400))

    assert snapshot["window_reset_reason"] == "snapshot_incompatible"
    assert snapshot["restart_recovery_pending"] is True
    assert snapshot["repair_sla_breach_count"] == 0
    assert snapshot["gates"]["no_gap_over_repair_sla"] is True

    restored.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=401))
    live_start = BASE_START + 480
    restored.record_trades((_trade("BTC-USD", live_start),))
    restored.record_candles(
        (_candle("BTC-USD", live_start),),
        published_at=BASE_TIME + timedelta(seconds=541),
    )
    recovered = restored.snapshot(now=BASE_TIME + timedelta(seconds=541))
    assert recovered["restart_recovery_pending"] is False
    assert recovered["restart_recovery_count"] == 1
    assert recovered["evidence_accruing"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_count", [True, -1, 1.5])
async def test_snapshot_restore_rejects_malformed_product_close_counts(invalid_count):
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    payload = tracker.snapshot(now=BASE_TIME + timedelta(seconds=1))
    payload["product_expected_closes"]["BTC-USD"] = invalid_count
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)

    with pytest.raises(ValueError, match="product close counters"):
        await StreamAcceptanceTracker().restore_snapshot(
            redis,
            {("BTC-USD", "ONE_MINUTE"): 1},
            now=BASE_TIME + timedelta(seconds=5),
        )


@pytest.mark.asyncio
async def test_production_sized_restart_restores_beyond_live_observation_gap():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=1)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=30)
    restart_time = BASE_TIME + timedelta(seconds=88)

    continued = await restored.restore_snapshot(
        redis,
        {("BTC-USD", "ONE_MINUTE"): 1},
        now=restart_time,
    )

    assert continued is True
    snapshot = restored.snapshot(now=restart_time)
    assert snapshot["window_started_at"] == BASE_TIME.isoformat()
    assert snapshot["expected_closes"] == 0
    assert snapshot["restart_restore_max_age_seconds"] == 120
    assert snapshot["restart_recovery_pending"] is True
    assert snapshot["window_reset_reason"] == "series_configured"
    assert snapshot["window_reset_count"] == 1

    restored.observe(degraded_series=set(), now=restart_time)
    restored.observe(degraded_series=set(), now=restart_time + timedelta(seconds=31))
    after_live_gap = restored.snapshot(now=restart_time + timedelta(seconds=31))
    assert after_live_gap["restart_recovery_pending"] is False
    assert after_live_gap["window_reset_reason"] == "continuity_gap"


@pytest.mark.asyncio
async def test_snapshot_older_than_restart_restore_bound_starts_clean():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=1)))
    restored = StreamAcceptanceTracker(
        continuity_gap_seconds=30,
        restart_restore_max_age_seconds=120,
    )
    restart_time = BASE_TIME + timedelta(seconds=122)

    continued = await restored.restore_snapshot(
        redis,
        {("BTC-USD", "ONE_MINUTE"): 1},
        now=restart_time,
    )

    assert continued is False
    snapshot = restored.snapshot(now=restart_time)
    assert snapshot["window_started_at"] == restart_time.isoformat()
    assert snapshot["restart_recovery_pending"] is True


@pytest.mark.asyncio
async def test_requirement_change_across_restart_retains_overlapping_cohort():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=1)))
    restored = StreamAcceptanceTracker()
    restart_time = BASE_TIME + timedelta(seconds=5)

    continued = await restored.restore_snapshot(redis, REQUIREMENTS, now=restart_time)

    # The overlapping series restores and the new one seeds fresh; only a
    # fully disjoint cohort is incompatible.
    assert continued is True
    snapshot = restored.snapshot(now=restart_time)
    assert snapshot["eligible_one_minute_series"] == 2
    assert snapshot["window_reset_reason"] == "series_configured"
    assert snapshot["restart_recovery_pending"] is True

    disjoint = StreamAcceptanceTracker()
    assert await disjoint.restore_snapshot(
        redis, {("SOL-USD", "ONE_MINUTE"): 1}, now=restart_time,
    ) is False
    disjoint_snapshot = disjoint.snapshot(now=restart_time)
    assert disjoint_snapshot["window_reset_reason"] == "snapshot_incompatible"


@pytest.mark.asyncio
async def test_malformed_next_bucket_snapshot_is_rejected_without_coercion():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    payload = original.snapshot(now=BASE_TIME + timedelta(seconds=1))
    payload["next_bucket"]["BTC-USD"] = str(payload["next_bucket"]["BTC-USD"])
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)
    restored = StreamAcceptanceTracker()

    with pytest.raises(ValueError, match="next-bucket"):
        await restored.restore_snapshot(
            redis,
            {("BTC-USD", "ONE_MINUTE"): 1},
            now=BASE_TIME + timedelta(seconds=5),
        )


@pytest.mark.asyncio
async def test_snapshot_restore_rejects_future_trade_progress_timestamp():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    payload = original.snapshot(now=BASE_TIME + timedelta(seconds=1))
    payload["last_trade_at"] = (BASE_TIME + timedelta(minutes=1)).isoformat()
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)

    with pytest.raises(ValueError, match="last trade"):
        await StreamAcceptanceTracker().restore_snapshot(
            redis,
            {("BTC-USD", "ONE_MINUTE"): 1},
            now=BASE_TIME + timedelta(seconds=5),
        )


@pytest.mark.asyncio
async def test_publish_uses_durable_but_expiring_redis_snapshot():
    redis = AsyncMock()
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)

    await tracker.publish(redis, ttl_seconds=1_296_000, now=BASE_TIME)

    redis.set.assert_awaited_once()
    key, payload = redis.set.await_args.args
    assert key == ACCEPTANCE_REDIS_KEY
    assert json.loads(payload)["version"] == ACCEPTANCE_SCHEMA_VERSION
    assert redis.set.await_args.kwargs == {"ex": 1_296_000}


def test_acceptance_rejects_invalid_limits_and_naive_timestamps():
    with pytest.raises(ValueError, match="positive"):
        StreamAcceptanceTracker(close_sla_seconds=0)
    with pytest.raises(ValueError, match="positive"):
        StreamAcceptanceTracker(restart_restore_max_age_seconds=0)
    tracker = StreamAcceptanceTracker()
    with pytest.raises(ValueError, match="timezone-aware"):
        tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="one-minute"):
        tracker.configure_series({("BTC-USD", "FIVE_MINUTE"): 1}, started_at=BASE_TIME)


def test_pending_publications_are_bounded_when_observation_loop_is_unavailable():
    tracker = StreamAcceptanceTracker(max_series=1, max_pending=2)
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    tracker.record_trades(tuple(
        _trade("BTC-USD", BASE_START + offset) for offset in (0, 60, 120)
    ))

    tracker.record_candles(
        tuple(_candle("BTC-USD", BASE_START + offset) for offset in (0, 60, 120)),
        published_at=BASE_TIME + timedelta(seconds=181),
    )
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=181))

    assert snapshot["pending_closes"] == 2
    assert snapshot["dropped_pending_closes"] == 1


def test_acceptance_assessment_requires_all_automated_gates_and_explicit_resource_review():
    checked_at = BASE_TIME + timedelta(hours=6)
    required_series = [f"{product_id}|{timeframe}" for product_id, timeframe in PARITY_REQUIREMENTS]
    health = {
        "checked_at": checked_at.isoformat(),
        "shadow_mode": True,
        "last_heartbeat_at": checked_at.isoformat(),
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
        "candle_builder": {
            "closed_dedup_trade_ids": 100,
            "max_closed_dedup_trade_ids": 250_000,
            "closed_dedup_capacity_evictions": 0,
            "checkpoint_pending": 0,
            "checkpoint_retries": 1,
            "checkpoint_failures": 0,
        },
        "shards": {"0": {"connected": True}},
        "rest_budget": {
            "rate_limit_events": 0,
            "cooldown_remaining_seconds": 0,
        },
        "shadow_evaluation": {
            "enabled": True,
            "available": True,
            "failures": 0,
            "capture_pending": 0,
            "decision_evidence_version": 1,
            "decision_evidence_started_at": BASE_TIME.isoformat(),
            "decision_evidence_comparisons": 3_024,
            "decision_evidence_matches": 3_024,
            "decision_evidence_divergences": 0,
            "decision_evidence_input_mismatches": 0,
            "decision_evidence_config_mismatches": 0,
            "decision_evidence_prior_mismatches": 0,
            "decision_evidence_position_mismatches": 0,
        },
    }
    acceptance = {
        "version": ACCEPTANCE_SCHEMA_VERSION,
        "window_started_at": BASE_TIME.isoformat(),
        "last_observed_at": checked_at.isoformat(),
        "last_trade_at": checked_at.isoformat(),
        "window_age_seconds": 6 * 60 * 60,
        "evidence_accrued_seconds": 6 * 60 * 60,
        "expected_closes": 3_024,
        "canonical_finalized_closes": 3_024,
        "canonical_skipped_closes": 0,
        "repaired_gap_count": 1,
        "restart_recovery_count": 1,
        "restart_recovery_pending": False,
        "reconnect_recovery_count": 1,
        "coinbase_rate_limit_count": 0,
        "last_coinbase_rate_limit_at": None,
        "eligible_one_minute_series": 24,
        "product_sample_coverage_pct": 100.0,
        "gates": {
            "evidence_window": True,
            "sample_volume": True,
            "product_sample_coverage_95": True,
            "history_ready_100": True,
            "availability_99_9": True,
            "on_time_99_9": True,
            "no_gap_over_repair_sla": True,
            "no_coinbase_throttling": True,
            "canonical_sample_volume": True,
            "canonical_no_skips": True,
        },
    }
    parity = {
        "evidence_version": 1,
        "evidence_started_at": BASE_TIME.isoformat(),
        "required_series": required_series,
        "checked_at": checked_at.isoformat(),
        "last_comparison_at": checked_at.isoformat(),
        "capacity_exhausted": False,
        "required_series_count": 96,
        "validated_series_count": 96,
        "totals": {"match": 4_637, "missing": 0, "diverged": 0},
        "series": {series: {"validated": True, "quarantined": False} for series in required_series},
    }

    pending_review = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=False,
    )
    approved = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )

    assert pending_review["automated_gates_pass"] is True
    assert pending_review["ready_for_phase_4"] is False
    assert pending_review["checks"]["resource_budget_reviewed"] is False
    assert approved["ready_for_phase_4"] is True
    assert approved["required_sample_volume"] == 3_024
    assert approved["required_parity_comparisons"] == 3_024
    assert approved["required_decision_comparisons"] == 3_024
    assert approved["parity_match_pct"] == 100.0
    assert approved["decision_match_pct"] == 100.0

    acceptance["gates"]["history_ready_100"] = False
    unavailable_strategy_history = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )

    assert unavailable_strategy_history["checks"]["history_ready_100"] is False
    assert unavailable_strategy_history["automated_gates_pass"] is True
    assert unavailable_strategy_history["ready_for_phase_4"] is True
    acceptance["gates"]["history_ready_100"] = True

    decision_evidence = health["shadow_evaluation"]
    health["shadow_evaluation"] = {
        "enabled": True,
        "available": True,
        "failures": 0,
        "capture_pending": 0,
    }
    unavailable_decision_evidence = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )

    assert unavailable_decision_evidence["checks"]["decision_evaluation_available"] is True
    assert unavailable_decision_evidence["checks"]["no_shadow_evaluation_failures"] is True
    assert unavailable_decision_evidence["checks"]["shadow_capture_drained"] is True
    assert unavailable_decision_evidence["checks"]["decision_sample_volume"] is False
    assert unavailable_decision_evidence["automated_gates_pass"] is True
    assert unavailable_decision_evidence["ready_for_phase_4"] is True
    assert unavailable_decision_evidence["blocking_failed_checks"] == []
    assert unavailable_decision_evidence["observational_failed_checks"] == [
        "decision_evidence_generation",
        "decision_sample_volume",
        "decision_context_identical",
        "decision_match_99_9",
    ]
    health["shadow_evaluation"] = decision_evidence

    readiness_at = BASE_TIME + timedelta(seconds=30)
    acceptance["evidence_started_at"] = readiness_at.isoformat()
    parity["evidence_started_at"] = readiness_at.isoformat()
    health["shadow_evaluation"]["decision_evidence_started_at"] = readiness_at.isoformat()
    post_warmup = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )

    assert post_warmup["checks"]["parity_evidence_generation"] is True
    assert post_warmup["checks"]["decision_evidence_generation"] is True
    assert post_warmup["ready_for_phase_4"] is True

    health["shadow_evaluation"]["decision_evidence_started_at"] = BASE_TIME.isoformat()
    cross_generation = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )

    assert cross_generation["checks"]["decision_evidence_generation"] is False
    assert cross_generation["automated_gates_pass"] is True
    assert cross_generation["ready_for_phase_4"] is True
    health["shadow_evaluation"]["decision_evidence_started_at"] = readiness_at.isoformat()

    health["shadow_evaluation"]["capture_pending"] = 1
    capture_pending = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert capture_pending["checks"]["shadow_capture_drained"] is False
    assert capture_pending["automated_gates_pass"] is True
    assert capture_pending["ready_for_phase_4"] is True
    health["shadow_evaluation"]["capture_pending"] = 0

    health["shadow_evaluation"]["failures"] = 1
    shadow_failed = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert shadow_failed["checks"]["no_shadow_evaluation_failures"] is False
    assert shadow_failed["automated_gates_pass"] is True
    assert shadow_failed["ready_for_phase_4"] is True

    health["shadow_evaluation"].pop("failures")
    shadow_failure_missing = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert shadow_failure_missing["checks"]["no_shadow_evaluation_failures"] is False

    health["shadow_evaluation"]["failures"] = False
    shadow_failure_malformed = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert shadow_failure_malformed["checks"]["no_shadow_evaluation_failures"] is False
    health["shadow_evaluation"]["failures"] = 0

    health["shadow_evaluation"]["decision_evidence_matches"] = 9_989
    health["shadow_evaluation"]["decision_evidence_divergences"] = 11
    decision_degraded = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert decision_degraded["checks"]["decision_match_99_9"] is False
    assert decision_degraded["automated_gates_pass"] is True
    assert decision_degraded["ready_for_phase_4"] is True
    health["shadow_evaluation"]["decision_evidence_matches"] = 9_999
    health["shadow_evaluation"]["decision_evidence_divergences"] = 1

    health["subscription"]["redundant_coverage_pct"] = 99.0
    redundancy_degraded = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert redundancy_degraded["checks"]["subscription_redundancy_100"] is False
    assert redundancy_degraded["ready_for_phase_4"] is False
    health["subscription"]["redundant_coverage_pct"] = 100.0

    health["candle_builder"]["closed_dedup_capacity_evictions"] = 1
    dedup_exhausted = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert dedup_exhausted["checks"]["dedup_capacity_available"] is False
    assert dedup_exhausted["ready_for_phase_4"] is False
    health["candle_builder"]["closed_dedup_capacity_evictions"] = 0

    health["candle_builder"]["checkpoint_pending"] = 1
    checkpoint_pending = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert checkpoint_pending["checks"]["checkpoint_delivery_clean"] is False
    assert checkpoint_pending["ready_for_phase_4"] is False
    health["candle_builder"]["checkpoint_pending"] = 0

    health["candle_builder"]["checkpoint_failures"] = 1
    checkpoint_failed = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert checkpoint_failed["checks"]["checkpoint_delivery_clean"] is False
    assert checkpoint_failed["ready_for_phase_4"] is False
    health["candle_builder"]["checkpoint_failures"] = 0

    health["candle_builder"]["checkpoint_retries"] = False
    checkpoint_retry_malformed = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert checkpoint_retry_malformed["checks"]["checkpoint_delivery_clean"] is False
    health["candle_builder"]["checkpoint_retries"] = 1

    health["rest_budget"]["rate_limit_events"] = 1
    health["rest_budget"]["cooldown_remaining_seconds"] = 10
    throttled = assess_acceptance(
        health,
        acceptance,
        parity,
        now=checked_at,
        resource_budget_approved=True,
    )
    assert throttled["checks"]["no_coinbase_throttling"] is False
    assert throttled["ready_for_phase_4"] is False


def test_acceptance_assessment_rejects_missing_cross_generation_or_context_drift_decision_evidence():
    checked_at = BASE_TIME + timedelta(hours=6)
    health = {
        "checked_at": checked_at.isoformat(),
        "shadow_mode": True,
        "last_heartbeat_at": checked_at.isoformat(),
        "subscription": {"coverage_pct": 100.0, "redundant_coverage_pct": 100.0},
        "candle_builder": {
            "closed_dedup_trade_ids": 100,
            "max_closed_dedup_trade_ids": 250_000,
            "closed_dedup_capacity_evictions": 0,
        },
        "shards": {"0": {"connected": True}},
        "rest_budget": {"rate_limit_events": 0, "cooldown_remaining_seconds": 0},
        "shadow_evaluation": {
            "enabled": True,
            "available": True,
            "decision_evidence_version": 1,
            "decision_evidence_started_at": (BASE_TIME + timedelta(seconds=1)).isoformat(),
            "decision_evidence_comparisons": 10_001,
            "decision_evidence_matches": 10_000,
            "decision_evidence_divergences": 0,
            "decision_evidence_input_mismatches": 1,
            "decision_evidence_config_mismatches": 0,
            "decision_evidence_prior_mismatches": 0,
            "decision_evidence_position_mismatches": 0,
        },
    }
    acceptance = {
        "version": ACCEPTANCE_SCHEMA_VERSION,
        "window_started_at": BASE_TIME.isoformat(),
        "last_observed_at": checked_at.isoformat(),
        "last_trade_at": checked_at.isoformat(),
        "window_age_seconds": 6 * 60 * 60,
        "evidence_accrued_seconds": 6 * 60 * 60,
        "expected_closes": 100_000,
        "repaired_gap_count": 1,
        "restart_recovery_count": 1,
        "restart_recovery_pending": False,
        "reconnect_recovery_count": 1,
        "coinbase_rate_limit_count": 0,
        "last_coinbase_rate_limit_at": None,
        "product_sample_coverage_pct": 100.0,
        "gates": {
            "evidence_window": True,
            "sample_volume": True,
            "product_sample_coverage_95": True,
            "history_ready_100": True,
            "availability_99_9": True,
            "on_time_99_9": True,
            "no_gap_over_repair_sla": True,
        },
    }
    parity = {
        "evidence_version": 1,
        "evidence_started_at": BASE_TIME.isoformat(),
        "required_series": ["BTC-USD|ONE_MINUTE"],
        "checked_at": checked_at.isoformat(),
        "last_comparison_at": checked_at.isoformat(),
        "capacity_exhausted": False,
        "required_series_count": 1,
        "validated_series_count": 1,
        "totals": {"match": 10_000, "missing": 0, "diverged": 0},
        "series": {"BTC-USD|ONE_MINUTE": {"validated": True, "quarantined": False}},
    }

    result = assess_acceptance(
        health, acceptance, parity, now=checked_at, resource_budget_approved=True,
    )

    assert result["checks"]["decision_evidence_generation"] is False
    assert result["checks"]["decision_context_identical"] is False
    assert result["ready_for_phase_4"] is False


def test_acceptance_assessment_rejects_insufficient_samples_and_missing_edge_evidence():
    checked_at = BASE_TIME + timedelta(hours=6)
    result = assess_acceptance(
        {
            "checked_at": checked_at.isoformat(),
            "shadow_mode": True,
            "last_heartbeat_at": checked_at.isoformat(),
            "subscription": {"coverage_pct": 100.0},
            "shards": {"0": {"connected": True}},
        },
        {
            "last_observed_at": checked_at.isoformat(),
            "last_trade_at": checked_at.isoformat(),
            "window_age_seconds": 6 * 60 * 60,
            "expected_closes": 99_999,
            "eligible_one_minute_series": 2,
            "repaired_gap_count": 0,
            "restart_recovery_count": 0,
            "restart_recovery_pending": True,
            "reconnect_recovery_count": 0,
            "product_sample_coverage_pct": 94.0,
            "gates": {
                "evidence_window": True,
                "sample_volume": False,
                "product_sample_coverage_95": False,
                "history_ready_100": True,
                "availability_99_9": True,
                "on_time_99_9": True,
                "no_gap_over_repair_sla": True,
            },
        },
        {
            "evidence_version": 1,
            "evidence_started_at": BASE_TIME.isoformat(),
            "required_series": ["BTC-USD|ONE_MINUTE", "ETH-USD|ONE_MINUTE"],
            "checked_at": checked_at.isoformat(),
            "last_comparison_at": checked_at.isoformat(),
            "capacity_exhausted": False,
            "required_series_count": 2,
            "validated_series_count": 1,
            "totals": {"match": 2_999, "missing": 0, "diverged": 0},
            "series": {"BTC-USD|ONE_MINUTE": {"quarantined": False}},
        },
        now=checked_at,
        resource_budget_approved=True,
    )

    assert result["ready_for_phase_4"] is False
    assert result["checks"]["sample_volume"] is False
    assert result["checks"]["product_sample_coverage_95"] is False
    assert result["checks"]["gap_recovery_observed"] is False
    assert result["checks"]["restart_recovery_observed"] is False
    assert result["checks"]["reconnect_recovery_observed"] is False
    assert result["checks"]["parity_sample_volume"] is False
    assert result["checks"]["parity_series_coverage_100"] is False


def test_acceptance_assessment_rejects_wrong_schema_and_malformed_parity_cardinality():
    checked_at = BASE_TIME + timedelta(hours=6)
    result = assess_acceptance(
        {
            "checked_at": checked_at.isoformat(), "shadow_mode": True,
            "last_heartbeat_at": checked_at.isoformat(),
            "subscription": {"coverage_pct": 100.0}, "shards": {"0": {"connected": True}},
        },
        {
            "version": True, "last_observed_at": checked_at.isoformat(),
            "last_trade_at": checked_at.isoformat(), "window_started_at": BASE_TIME.isoformat(),
            "window_age_seconds": 6 * 60 * 60, "expected_closes": 100_000,
            "product_sample_coverage_pct": 100.0, "repaired_gap_count": 1,
            "restart_recovery_count": 1, "restart_recovery_pending": False,
            "reconnect_recovery_count": 1,
            "gates": {
                "evidence_window": True, "sample_volume": True, "product_sample_coverage_95": True,
                "history_ready_100": True, "availability_99_9": True,
                "on_time_99_9": True, "no_gap_over_repair_sla": True,
            },
        },
        {
            "evidence_version": 1, "evidence_started_at": "malformed",
            "required_series": ["BTC-USD|ONE_MINUTE"],
            "checked_at": checked_at.isoformat(), "last_comparison_at": checked_at.isoformat(),
            "capacity_exhausted": False, "required_series_count": 1,
            "validated_series_count": True, "totals": {"match": 10_000, "missing": 0, "diverged": 0},
            "series": {"BTC-USD|ONE_MINUTE": {"validated": True, "quarantined": False}},
        },
        now=checked_at,
        resource_budget_approved=True,
    )

    assert result["checks"][f"acceptance_schema_v{ACCEPTANCE_SCHEMA_VERSION}"] is False
    assert result["checks"]["parity_evidence_generation"] is False
    assert result["checks"]["parity_series_coverage_100"] is False


def test_acceptance_assessment_fails_closed_on_stale_health_and_quarantine():
    checked_at = BASE_TIME + timedelta(minutes=10)
    result = assess_acceptance(
        {
            "checked_at": BASE_TIME.isoformat(),
            "shadow_mode": True,
            "last_heartbeat_at": None,
            "subscription": {"coverage_pct": 100.0},
            "shards": {"0": {"connected": True}},
        },
        {
            "version": 1,
            "last_observed_at": BASE_TIME.isoformat(),
            "last_trade_at": BASE_TIME.isoformat(),
            "gates": {
                "evidence_window": True,
                "sample_volume": True,
                "history_ready_100": True,
                "availability_99_9": True,
                "on_time_99_9": True,
                "no_gap_over_repair_sla": True,
            },
        },
        {
            "checked_at": checked_at.isoformat(),
            "last_comparison_at": BASE_TIME.isoformat(),
            "capacity_exhausted": False,
            "totals": {"match": 998, "missing": 2, "diverged": 0},
            "series": {"BTC-USD|ONE_MINUTE": {"quarantined": True}},
        },
        now=checked_at,
        resource_budget_approved=True,
    )

    assert result["ready_for_phase_4"] is False
    assert result["checks"]["health_fresh"] is False
    assert result["checks"]["heartbeat_fresh"] is False
    assert result["checks"]["parity_match_99_9"] is False
    assert result["checks"]["no_parity_quarantine"] is False


def test_acceptance_assessment_rejects_fresh_publish_with_stalled_comparison_and_candle_progress():
    checked_at = BASE_TIME + timedelta(minutes=10)
    result = assess_acceptance(
        {
            "checked_at": checked_at.isoformat(),
            "shadow_mode": True,
            "last_heartbeat_at": checked_at.isoformat(),
            "subscription": {"coverage_pct": 100.0},
            "shards": {"0": {"connected": True}},
        },
        {
            "last_observed_at": checked_at.isoformat(),
            "last_trade_at": BASE_TIME.isoformat(),
            "gates": {
                "evidence_window": True,
                "sample_volume": True,
                "history_ready_100": True,
                "availability_99_9": True,
                "on_time_99_9": True,
                "no_gap_over_repair_sla": True,
            },
        },
        {
            "checked_at": checked_at.isoformat(),
            "last_comparison_at": BASE_TIME.isoformat(),
            "capacity_exhausted": False,
            "totals": {"match": 10, "missing": 0, "diverged": 0},
            "series": {"BTC-USD|ONE_MINUTE": {"quarantined": False}},
        },
        now=checked_at,
    )

    assert result["checks"]["parity_fresh"] is True
    assert result["checks"]["parity_comparison_fresh"] is False
    assert result["checks"]["candle_progress_fresh"] is False
    assert result["ready_for_phase_4"] is False
