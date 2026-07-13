import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.acceptance import ACCEPTANCE_REDIS_KEY, StreamAcceptanceTracker, assess_acceptance
from app.market_stream.models import ClosedCandle


BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
BASE_START = int(BASE_TIME.timestamp())
REQUIREMENTS = {
    ("BTC-USD", "ONE_MINUTE"): 20,
    ("ETH-USD", "ONE_MINUTE"): 20,
    ("BTC-USD", "FIVE_MINUTE"): 10,
}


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


def test_acceptance_counts_exact_boundary_series_availability_and_close_latency():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series(REQUIREMENTS, started_at=BASE_TIME)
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


def test_partial_startup_bucket_is_excluded_and_late_close_fails_latency_gate():
    tracker = StreamAcceptanceTracker(allowed_lateness_seconds=2)
    tracker.configure_series(
        {("BTC-USD", "ONE_MINUTE"): 1},
        started_at=BASE_TIME + timedelta(milliseconds=1),
    )
    next_start = BASE_START + 60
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
    assert snapshot["gates"]["no_gap_over_repair_sla"] is False


@pytest.mark.asyncio
async def test_healed_repair_sla_breach_survives_snapshot_restore():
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
    assert snapshot["gates"]["no_gap_over_repair_sla"] is False


@pytest.mark.asyncio
async def test_snapshot_restore_preserves_short_continuity_and_counters():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.record_candles(
        (_candle("BTC-USD", BASE_START),),
        published_at=BASE_TIME + timedelta(seconds=61),
    )
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=62))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=62)))
    restored = StreamAcceptanceTracker()

    continued = await restored.restore_snapshot(
        redis,
        {("BTC-USD", "ONE_MINUTE"): 1},
        now=BASE_TIME + timedelta(seconds=70),
    )

    assert continued is True
    snapshot = restored.snapshot(now=BASE_TIME + timedelta(seconds=70))
    assert snapshot["expected_closes"] == 1
    assert snapshot["emitted_closes"] == 1
    assert snapshot["window_started_at"] == BASE_TIME.isoformat()


@pytest.mark.asyncio
async def test_stale_snapshot_resets_continuity_instead_of_false_green_resume():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=1)))
    restored = StreamAcceptanceTracker(continuity_gap_seconds=30)
    restart_time = BASE_TIME + timedelta(seconds=32)

    continued = await restored.restore_snapshot(
        redis,
        {("BTC-USD", "ONE_MINUTE"): 1},
        now=restart_time,
    )

    assert continued is False
    snapshot = restored.snapshot(now=restart_time)
    assert snapshot["window_started_at"] == restart_time.isoformat()
    assert snapshot["expected_closes"] == 0


@pytest.mark.asyncio
async def test_requirement_change_resets_acceptance_window():
    original = StreamAcceptanceTracker()
    original.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)
    original.observe(degraded_series=set(), now=BASE_TIME + timedelta(seconds=1))
    redis = AsyncMock()
    redis.get.return_value = json.dumps(original.snapshot(now=BASE_TIME + timedelta(seconds=1)))
    restored = StreamAcceptanceTracker()
    restart_time = BASE_TIME + timedelta(seconds=5)

    continued = await restored.restore_snapshot(redis, REQUIREMENTS, now=restart_time)

    assert continued is False
    assert restored.snapshot(now=restart_time)["eligible_one_minute_series"] == 2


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
async def test_publish_uses_durable_but_expiring_redis_snapshot():
    redis = AsyncMock()
    tracker = StreamAcceptanceTracker()
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)

    await tracker.publish(redis, ttl_seconds=1_296_000, now=BASE_TIME)

    redis.set.assert_awaited_once()
    key, payload = redis.set.await_args.args
    assert key == ACCEPTANCE_REDIS_KEY
    assert json.loads(payload)["version"] == 1
    assert redis.set.await_args.kwargs == {"ex": 1_296_000}


def test_acceptance_rejects_invalid_limits_and_naive_timestamps():
    with pytest.raises(ValueError, match="positive"):
        StreamAcceptanceTracker(close_sla_seconds=0)
    tracker = StreamAcceptanceTracker()
    with pytest.raises(ValueError, match="timezone-aware"):
        tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="one-minute"):
        tracker.configure_series({("BTC-USD", "FIVE_MINUTE"): 1}, started_at=BASE_TIME)


def test_pending_publications_are_bounded_when_observation_loop_is_unavailable():
    tracker = StreamAcceptanceTracker(max_series=1, max_pending=2)
    tracker.configure_series({("BTC-USD", "ONE_MINUTE"): 1}, started_at=BASE_TIME)

    tracker.record_candles(
        tuple(_candle("BTC-USD", BASE_START + offset) for offset in (0, 60, 120)),
        published_at=BASE_TIME + timedelta(seconds=181),
    )
    snapshot = tracker.snapshot(now=BASE_TIME + timedelta(seconds=181))

    assert snapshot["pending_closes"] == 2
    assert snapshot["dropped_pending_closes"] == 1


def test_acceptance_assessment_requires_all_automated_gates_and_explicit_resource_review():
    checked_at = BASE_TIME + timedelta(days=7)
    health = {
        "checked_at": checked_at.isoformat(),
        "shadow_mode": True,
        "last_heartbeat_at": checked_at.isoformat(),
        "subscription": {"coverage_pct": 100.0},
        "shards": {"0": {"connected": True}},
    }
    acceptance = {
        "version": 1,
        "last_observed_at": checked_at.isoformat(),
        "gates": {
            "seven_day_window": True,
            "availability_99_9": True,
            "on_time_99_9": True,
            "no_gap_over_repair_sla": True,
        },
    }
    parity = {
        "checked_at": checked_at.isoformat(),
        "capacity_exhausted": False,
        "totals": {"match": 1_000, "missing": 0, "diverged": 0},
        "series": {"BTC-USD|ONE_MINUTE": {"quarantined": False}},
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
    assert approved["parity_match_pct"] == 100.0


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
            "gates": {
                "seven_day_window": True,
                "availability_99_9": True,
                "on_time_99_9": True,
                "no_gap_over_repair_sla": True,
            },
        },
        {
            "checked_at": checked_at.isoformat(),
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
