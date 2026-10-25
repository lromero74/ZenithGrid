import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.market_stream.coinbase_protocol import parse_coinbase_message
from app.market_stream.health import StreamHealthTracker, read_published_stream_health


FIXTURE_DIR = Path(__file__).parent / "fixtures"
BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)


def test_health_snapshot_tracks_messages_products_and_staleness():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    received_at = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    message = parse_coinbase_message((FIXTURE_DIR / "market_trades_snapshot.json").read_text())

    tracker.record_message(message, received_at=received_at)
    healthy = tracker.snapshot(now=received_at + timedelta(seconds=5))
    stale = tracker.snapshot(now=received_at + timedelta(seconds=11))

    assert healthy["products"]["BTC-USD"]["state"] == "healthy"
    assert stale["products"]["BTC-USD"]["state"] == "stale"
    assert healthy["messages_received"] == 1
    assert healthy["shadow_mode"] is True


def test_health_counts_unknown_parse_failures_and_reconnects():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    now = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    unknown = parse_coinbase_message((FIXTURE_DIR / "unknown_channel.json").read_text())

    tracker.record_message(unknown, received_at=now)
    tracker.record_parse_failure()
    tracker.record_reconnect(shard_id=2)
    snapshot = tracker.snapshot(now=now)

    assert snapshot["unknown_messages"] == 1
    assert snapshot["parse_failures"] == 1
    assert snapshot["reconnects"] == 1
    assert snapshot["shards"]["2"]["reconnects"] == 1


def test_health_snapshot_exposes_adaptive_rest_budget_and_active_throttle_alert():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    budget = {
        "max_requests_per_minute": 15,
        "effective_max_requests_per_minute": 12,
        "min_interval_seconds": 1,
        "window_requests": 7,
        "owner_limits": {"repair": 12, "canonical": 0, "parity": 0, "replay": 3},
        "total_requests": 42,
        "requests_by_owner": {"repair": 42, "canonical": 0, "parity": 0, "replay": 1},
        "rate_limit_events": 1,
        "cooldown_remaining_seconds": 45,
    }

    tracker.record_rest_budget(budget)
    snapshot = tracker.snapshot(now=BASE_TIME)

    assert snapshot["rest_budget"] == budget
    assert "stream_rest_rate_limited" in snapshot["alerts"]


def test_health_rejects_malformed_rest_budget_telemetry():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    with pytest.raises(ValueError, match="REST budget"):
        tracker.record_rest_budget({"rate_limit_events": -1})


def test_health_exposes_canonical_finalizer_queue_and_outcomes():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    telemetry = {
        "pending": 17,
        "ready": 12,
        "attempted": 50,
        "finalized": 43,
        "deferred": 7,
        "capacity_deferred": 2,
        "rest_errors": 3,
        "exact_candle_missing": 2,
        "requests": 50,
    }

    tracker.record_canonical_finalizer(telemetry)

    assert tracker.snapshot(now=BASE_TIME)["canonical_finalizer"] == telemetry


@pytest.mark.parametrize("telemetry", (
    {
        "pending": 1, "ready": 2, "attempted": 0, "finalized": 0, "deferred": 0,
        "capacity_deferred": 0, "rest_errors": 0, "exact_candle_missing": 0, "requests": 0,
    },
    {
        "pending": 0, "ready": 0, "attempted": 1, "finalized": 2, "deferred": 0,
        "capacity_deferred": 0, "rest_errors": 0, "exact_candle_missing": 0, "requests": 1,
    },
))
def test_health_rejects_inconsistent_canonical_finalizer_telemetry(telemetry):
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    with pytest.raises(ValueError, match="canonical finalizer"):
        tracker.record_canonical_finalizer(telemetry)


def test_health_exposes_failed_exchange_trade_replays_as_an_acceptance_alert():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    tracker.record_trade_replay({"started": 3, "completed": 2, "failed": 1, "in_flight": 0})

    snapshot = tracker.snapshot(now=BASE_TIME)
    assert snapshot["trade_replay"]["failed"] == 1
    assert "stream_trade_replay_failures" in snapshot["alerts"]


def test_repair_telemetry_is_validated_and_published():
    tracker = StreamHealthTracker(stale_after_seconds=30, shadow_mode=True)
    telemetry = {
        "live_gap_attempts": 3,
        "live_gap_completed": 2,
        "live_gap_repaired": 1,
        "live_gap_still_degraded": 1,
        "live_gap_errors": 1,
        "live_gap_deferred": 1,
        "iteration_failures": 0,
        "telemetry_failures": 0,
        "active_live_gap_count": 1,
        "active_live_gaps": {
            "DIA-USD|ONE_MINUTE": {
                "attempts": 3,
                "last_outcome": "completed_degraded",
                "last_attempt_at": "2026-07-26T03:00:00+00:00",
                "gap_window": [1785033900, 1785033960],
            },
        },
    }

    tracker.record_repair_telemetry(telemetry)

    assert tracker.snapshot()["repair"] == telemetry


@pytest.mark.parametrize(
    "mutate",
    [
        lambda payload: payload.pop("iteration_failures"),
        lambda payload: payload.update(live_gap_attempts=-1),
        lambda payload: payload.update(live_gap_attempts=2),
        lambda payload: payload.update(live_gap_completed=2),
        lambda payload: payload.update(active_live_gap_count=0),
        lambda payload: payload.update(active_live_gap_count=2),
        lambda payload: payload["active_live_gaps"].update({
            "|ONE_MINUTE": payload["active_live_gaps"].pop("DIA-USD|ONE_MINUTE"),
        }),
        lambda payload: payload["active_live_gaps"].update({"DIA-USD|ONE_MINUTE": []}),
        lambda payload: payload["active_live_gaps"]["DIA-USD|ONE_MINUTE"].update(last_outcome="unknown"),
        lambda payload: payload["active_live_gaps"]["DIA-USD|ONE_MINUTE"].update(last_attempt_at="not-a-timestamp"),
        lambda payload: payload["active_live_gaps"]["DIA-USD|ONE_MINUTE"].update(gap_window=[60]),
    ],
)
def test_repair_telemetry_rejects_malformed_payload(mutate):
    tracker = StreamHealthTracker(stale_after_seconds=30, shadow_mode=True)
    telemetry = {
        "live_gap_attempts": 1,
        "live_gap_completed": 1,
        "live_gap_repaired": 0,
        "live_gap_still_degraded": 1,
        "live_gap_errors": 0,
        "live_gap_deferred": 0,
        "iteration_failures": 0,
        "telemetry_failures": 0,
        "active_live_gap_count": 1,
        "active_live_gaps": {
            "DIA-USD|ONE_MINUTE": {
                "attempts": 1,
                "last_outcome": "completed_degraded",
                "last_attempt_at": "2026-07-26T03:00:00+00:00",
                "gap_window": [1785033900, 1785033960],
            },
        },
    }
    mutate(telemetry)

    with pytest.raises(ValueError, match="repair telemetry"):
        tracker.record_repair_telemetry(telemetry)


def test_health_snapshot_includes_bounded_shadow_evaluation_usage_and_alerts():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, shadow_evaluation_enabled=True)
    tracker.record_shadow_evaluation({
        "enabled": True,
        "routes": 4_500,
        "route_capacity": 5_000,
        "pending": 4_100,
        "terminal_pending": 2,
        "peak_scheduler_pending": 4_300,
        "pending_capacity": 5_000,
        "durable_pending": 4_100,
        "durable_accounts": 2,
        "durable_memory_bytes": 10_000,
        "capture_pending": 4_500,
        "capture_pending_capacity": 5_000,
        "capture_peak_pending": 4_700,
        "capture_retries": 2,
        "capture_failures": 1,
        "failures": 3,
        "decision_comparisons": 10,
        "decision_matches": 9,
        "decision_divergences": 1,
        "decision_evidence_version": 1,
        "decision_evidence_started_at": BASE_TIME.isoformat(),
        "decision_evidence_comparisons": 10,
        "decision_evidence_matches": 9,
        "decision_evidence_divergences": 1,
        "decision_evidence_input_mismatches": 0,
        "decision_evidence_config_mismatches": 0,
        "decision_evidence_prior_mismatches": 0,
        "decision_evidence_position_mismatches": 0,
        "rest_comparison_overflowed": 2,
        "comparison_pending": 100,
        "comparison_results": 1_000,
        "comparison_capacity": 2_000,
        "commit_observer_failures": 1,
        "terminal_acknowledgement_retries": 4,
        "terminal_acknowledgement_failures": 2,
        "bot_telemetry_publish_retries": 6,
        "bot_telemetry_publish_failures": 5,
        "terminal_recovery_pending": 2,
    })

    snapshot = tracker.snapshot(now=BASE_TIME)

    assert snapshot["shadow_evaluation"]["route_usage_pct"] == 90.0
    assert snapshot["shadow_evaluation"]["pending_usage_pct"] == 82.0
    assert snapshot["shadow_evaluation"]["capture_pending_usage_pct"] == 90.0
    assert snapshot["shadow_evaluation"]["capture_retries"] == 2
    assert snapshot["shadow_evaluation"]["terminal_pending"] == 2
    assert snapshot["shadow_evaluation"]["peak_scheduler_usage_pct"] == 86.0
    assert snapshot["shadow_evaluation"]["decision_matches"] == 9
    assert snapshot["shadow_evaluation"]["decision_evidence_matches"] == 9
    assert snapshot["shadow_evaluation"]["decision_evidence_started_at"] == BASE_TIME.isoformat()
    assert snapshot["shadow_evaluation"]["rest_comparison_overflowed"] == 2
    assert snapshot["shadow_evaluation"]["terminal_acknowledgement_retries"] == 4
    assert snapshot["shadow_evaluation"]["terminal_acknowledgement_failures"] == 2
    assert snapshot["shadow_evaluation"]["bot_telemetry_publish_retries"] == 6
    assert snapshot["shadow_evaluation"]["bot_telemetry_publish_failures"] == 5
    assert snapshot["shadow_evaluation"]["terminal_recovery_pending"] == 2
    assert snapshot["shadow_evaluation"]["comparison_usage_pct"] == 55.0
    assert "shadow_evaluation_capacity_high" in snapshot["alerts"]
    assert "shadow_evaluation_failures" in snapshot["alerts"]
    assert "decision_comparison_failures" in snapshot["alerts"]


def test_health_rejects_incomplete_or_inconsistent_decision_evidence():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, shadow_evaluation_enabled=True)
    telemetry = {
        "enabled": True,
        "routes": 1,
        "route_capacity": 5_000,
        "pending": 0,
        "pending_capacity": 5_000,
        "durable_pending": 0,
        "durable_accounts": 1,
        "durable_memory_bytes": 512,
        "failures": 0,
        "decision_evidence_version": 1,
        "decision_evidence_started_at": BASE_TIME.isoformat(),
        "decision_evidence_comparisons": 2,
        "decision_evidence_matches": 1,
        "decision_evidence_divergences": 0,
        "decision_evidence_input_mismatches": 0,
        "decision_evidence_config_mismatches": 0,
        "decision_evidence_prior_mismatches": 0,
        "decision_evidence_position_mismatches": 0,
    }

    with pytest.raises(ValueError, match="decision evidence"):
        tracker.record_shadow_evaluation(telemetry)

    telemetry["decision_evidence_comparisons"] = 1
    telemetry["decision_evidence_started_at"] = "not-a-timestamp"
    with pytest.raises(ValueError, match="valid timestamp"):
        tracker.record_shadow_evaluation(telemetry)


def test_health_snapshot_includes_aggregate_execution_ownership_alerts():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=False, execution_enabled=True)
    tracker.record_execution({
        "enabled": True,
        "target_routes": 4,
        "active_routes": 3,
        "renewal_running": False,
        "activation_failures": 0,
        "renewal_failures": 1,
        "renewal_losses": 0,
        "handback_failures": 0,
        "renewal_sweep_seconds": 0.25,
        "renewal_sweep_max_seconds": 0.5,
    })

    snapshot = tracker.snapshot(now=BASE_TIME)

    assert snapshot["execution"]["active_routes"] == 3
    assert snapshot["execution"]["available"] is True
    assert "stream_execution_routes_incomplete" in snapshot["alerts"]
    assert "stream_execution_renewal_stopped" in snapshot["alerts"]
    assert "stream_execution_ownership_failures" in snapshot["alerts"]


def test_execution_telemetry_failure_stays_visible_without_hiding_base_health():
    tracker = StreamHealthTracker(
        stale_after_seconds=10,
        shadow_mode=False,
        execution_enabled=True,
    )

    tracker.record_execution_failure()
    snapshot = tracker.snapshot(now=BASE_TIME)

    assert snapshot["execution"] == {
        "enabled": True,
        "available": False,
        "telemetry_failures": 1,
    }
    assert "stream_execution_telemetry_unavailable" in snapshot["alerts"]


@pytest.mark.asyncio
async def test_read_published_stream_health_accepts_bytes_and_rejects_non_object():
    redis = AsyncMock()
    redis.get.side_effect = [b'{"shadow_mode":true,"alerts":[]}', b'[]']

    assert await read_published_stream_health(redis) == {"shadow_mode": True, "alerts": []}
    with pytest.raises(ValueError, match="JSON object"):
        await read_published_stream_health(redis)


def test_health_shadow_evaluation_telemetry_drops_unapproved_account_scope_details():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, shadow_evaluation_enabled=True)
    tracker.record_shadow_evaluation({
        "enabled": True,
        "routes": 1,
        "route_capacity": 5_000,
        "pending": 1,
        "pending_capacity": 5_000,
        "durable_pending": 1,
        "durable_accounts": 1,
        "durable_memory_bytes": 512,
        "failures": 0,
        "account_ids": [10],
        "per_account_pending": {"10": 1},
    })

    telemetry = tracker.snapshot(now=BASE_TIME)["shadow_evaluation"]

    assert "account_ids" not in telemetry
    assert "per_account_pending" not in telemetry


@pytest.mark.parametrize("invalid_peak", [-1, True, 5_001])
def test_health_shadow_evaluation_rejects_invalid_scheduler_peak(invalid_peak):
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, shadow_evaluation_enabled=True)
    telemetry = {
        "enabled": True,
        "routes": 1,
        "route_capacity": 5_000,
        "pending": 0,
        "peak_scheduler_pending": invalid_peak,
        "pending_capacity": 5_000,
        "durable_pending": 0,
        "durable_accounts": 0,
        "durable_memory_bytes": 0,
        "failures": 0,
    }

    with pytest.raises(ValueError, match="counters|capacity"):
        tracker.record_shadow_evaluation(telemetry)


def test_enabled_shadow_evaluation_fails_closed_when_telemetry_is_unavailable():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, shadow_evaluation_enabled=True)

    initial = tracker.snapshot(now=BASE_TIME)
    tracker.record_shadow_evaluation_failure()
    failed = tracker.snapshot(now=BASE_TIME)

    assert initial["shadow_evaluation"] == {"enabled": True, "available": False}
    assert failed["shadow_evaluation"]["telemetry_failures"] == 1
    assert "shadow_evaluation_telemetry_unavailable" in failed["alerts"]


def test_registered_product_is_warming_until_first_event():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    tracker.register_products(["ETH-USD", "BTC-USD"])
    snapshot = tracker.snapshot()

    assert snapshot["products"]["BTC-USD"] == {"state": "warming", "last_event_at": None, "age_seconds": None}
    assert snapshot["products"]["ETH-USD"]["state"] == "warming"


def test_subscription_coverage_and_raw_bandwidth_are_visible_and_disconnect_safe():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD", "ETH-USD"])
    tracker.record_connected(shard_id=0, product_count=1)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",))
    tracker.record_raw_message(512)

    requested = tracker.snapshot()
    acknowledgement = parse_coinbase_message((FIXTURE_DIR / "subscriptions.json").read_text())
    tracker.record_message(acknowledgement, received_at=datetime.now(timezone.utc), shard_id=0)
    confirmed = tracker.snapshot()
    tracker.record_disconnected(shard_id=0)
    disconnected = tracker.snapshot()

    assert requested["bytes_received"] == 512
    assert requested["subscription"] == {
        "intended_products": 2,
        "requested_products": 1,
        "active_products": 0,
        "request_coverage_pct": 50.0,
        "coverage_pct": 0.0,
        "market_trade_sources": 1,
        "redundant_active_products": 0,
        "redundant_coverage_pct": 0.0,
    }
    assert confirmed["subscription"] == {
        "intended_products": 2,
        "requested_products": 1,
        "active_products": 1,
        "request_coverage_pct": 50.0,
        "coverage_pct": 50.0,
        "market_trade_sources": 1,
        "redundant_active_products": 1,
        "redundant_coverage_pct": 50.0,
    }
    assert confirmed["alerts"] == ["subscription_coverage_incomplete"]
    assert disconnected["subscription"]["active_products"] == 0


def test_redundant_sources_preserve_logical_coverage_when_one_disconnects():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, market_trade_sources=2)
    tracker.register_products(["BTC-USD"])
    acknowledgement = parse_coinbase_message((FIXTURE_DIR / "subscriptions.json").read_text())
    for source_id in (0, 1):
        tracker.record_connected(shard_id=0, product_count=1, source_id=source_id)
        tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",), source_id=source_id)
        tracker.record_message(acknowledgement, received_at=BASE_TIME, shard_id=0, source_id=source_id)

    redundant = tracker.snapshot(now=BASE_TIME)
    lost_products = tracker.record_disconnected(shard_id=0, source_id=0)
    degraded = tracker.snapshot(now=BASE_TIME)

    assert redundant["subscription"]["coverage_pct"] == 100.0
    assert redundant["subscription"]["redundant_coverage_pct"] == 100.0
    assert lost_products == ()
    assert degraded["subscription"]["coverage_pct"] == 100.0
    assert degraded["subscription"]["redundant_coverage_pct"] == 0.0
    assert degraded["shards"]["0"]["connected"] is True
    assert degraded["shards"]["0"]["sources"]["0"]["connected"] is False
    assert degraded["shards"]["0"]["sources"]["1"]["connected"] is True


def test_last_confirmed_source_disconnect_reports_only_newly_uncovered_products():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, market_trade_sources=2)
    tracker.register_products(["BTC-USD"])
    acknowledgement = parse_coinbase_message((FIXTURE_DIR / "subscriptions.json").read_text())
    for source_id in (0, 1):
        tracker.record_connected(shard_id=0, product_count=1, source_id=source_id)
        tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",), source_id=source_id)
        tracker.record_message(acknowledgement, received_at=BASE_TIME, shard_id=0, source_id=source_id)

    assert tracker.record_disconnected(shard_id=0, source_id=0) == ()
    assert tracker.record_disconnected(shard_id=0, source_id=1) == ("BTC-USD",)
    assert tracker.products_without_confirmation(("BTC-USD",)) == ("BTC-USD",)


def test_sequence_state_is_independent_per_physical_source():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, market_trade_sources=2)
    tracker.register_products(["BTC-USD"])
    first = parse_coinbase_message((FIXTURE_DIR / "market_trades_snapshot.json").read_text())
    gap_payload = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    gap_payload["sequence_num"] = 103
    gap = parse_coinbase_message(json.dumps(gap_payload))
    for source_id in (0, 1):
        tracker.record_connected(shard_id=0, product_count=1, source_id=source_id)
        tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",), source_id=source_id)
        tracker.record_message(first, received_at=BASE_TIME, shard_id=0, source_id=source_id)

    affected = tracker.record_message(gap, received_at=BASE_TIME, shard_id=0, source_id=0)

    assert affected == ("BTC-USD",)
    assert tracker.products_without_confirmation(affected) == ()
    assert tracker.snapshot(now=BASE_TIME)["subscription"]["coverage_pct"] == 100.0


def test_incremental_subscription_preserves_existing_confirmation_and_updates_coverage():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD"])
    tracker.record_connected(shard_id=0, product_count=1)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",))
    acknowledgement = parse_coinbase_message((FIXTURE_DIR / "subscriptions.json").read_text())
    tracker.record_message(acknowledgement, received_at=BASE_TIME, shard_id=0)

    tracker.register_products(["ETH-USD"])
    tracker.record_subscription_added(shard_id=0, product_ids=("ETH-USD",))
    snapshot = tracker.snapshot(now=BASE_TIME)

    assert snapshot["shards"]["0"]["product_count"] == 2
    assert snapshot["subscription"]["requested_products"] == 2
    assert snapshot["subscription"]["active_products"] == 1
    assert "BTC-USD" in tracker._confirmed_products[(0, 0)]


def test_retain_products_removes_stale_transport_and_health_membership():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD", "ETH-USD"])
    tracker.record_connected(shard_id=0, product_count=2)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD", "ETH-USD"))

    tracker.retain_products(("BTC-USD",))
    tracker.record_subscription_removed(0, ("ETH-USD",))

    snapshot = tracker.snapshot(now=BASE_TIME)
    assert tracker.registered_products == {"BTC-USD"}
    assert snapshot["shards"]["0"]["product_count"] == 1
    assert snapshot["subscription"]["intended_products"] == 1
    assert snapshot["subscription"]["requested_products"] == 1


def test_health_rejects_negative_raw_message_size():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    with pytest.raises(ValueError, match="byte count"):
        tracker.record_raw_message(-1)


def test_candle_builder_dedup_capacity_telemetry_is_published_and_validated():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    telemetry = {
        "duplicate_trades": 25,
        "late_after_close": 2,
        "late_published_source_timely": 1,
        "late_published_source_late": 0,
        "max_late_source_overage_seconds": 0.0,
        "late_deadline": 1,
        "closed_dedup_trade_ids": 100,
        "max_closed_dedup_trade_ids": 250_000,
        "closed_dedup_capacity_evictions": 1,
        "checkpoint_pending": 2,
        "checkpoint_retries": 3,
        "checkpoint_failures": 1,
    }

    tracker.record_candle_builder(telemetry)

    assert tracker.snapshot(now=BASE_TIME)["candle_builder"] == telemetry
    assert "stream_dedup_capacity_exhausted" in tracker.snapshot(now=BASE_TIME)["alerts"]
    assert "stream_checkpoint_failures" in tracker.snapshot(now=BASE_TIME)["alerts"]
    with pytest.raises(ValueError, match="candle builder"):
        tracker.record_candle_builder({**telemetry, "closed_dedup_trade_ids": -1})
    with pytest.raises(ValueError, match="candle builder"):
        tracker.record_candle_builder({**telemetry, "late_deadline": 0})
    with pytest.raises(ValueError, match="candle builder"):
        tracker.record_candle_builder({**telemetry, "max_late_source_overage_seconds": -0.1})
    without_cause = dict(telemetry)
    without_cause.pop("late_deadline")
    with pytest.raises(ValueError, match="candle builder"):
        tracker.record_candle_builder(without_cause)


def test_forward_sequence_gap_is_reported_and_out_of_order_does_not_move_high_water_mark():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD"])
    tracker.record_connected(shard_id=0, product_count=1)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",))
    first = parse_coinbase_message((FIXTURE_DIR / "market_trades_snapshot.json").read_text())
    gap_payload = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    gap_payload["sequence_num"] = 103
    gap = parse_coinbase_message(json.dumps(gap_payload))
    out_of_order_payload = dict(gap_payload)
    out_of_order_payload["sequence_num"] = 102
    out_of_order = parse_coinbase_message(json.dumps(out_of_order_payload))

    assert tracker.record_message(first, received_at=BASE_TIME, shard_id=0) == ()
    assert tracker.record_message(gap, received_at=BASE_TIME, shard_id=0) == ("BTC-USD",)
    assert tracker.record_message(out_of_order, received_at=BASE_TIME, shard_id=0) == ()
    snapshot = tracker.snapshot(now=BASE_TIME)

    assert snapshot["sequence_gaps"] == 1
    assert snapshot["out_of_order_messages"] == 1
    assert snapshot["shards"]["0"]["sequence_gaps"] == 1


def test_subscriptions_frame_that_reveals_a_gap_does_not_reconfirm_products():
    """A frame proving messages were lost must not confirm coverage in the same
    breath: the gap's products stay unconfirmed so the caller quarantines them
    (market_trades frames already behaved this way)."""
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD", "ETH-USD"])
    tracker.record_connected(shard_id=0, product_count=2)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD", "ETH-USD"))
    first_payload = json.loads((FIXTURE_DIR / "market_trades_snapshot.json").read_text())
    first_payload["sequence_num"] = 0
    tracker.record_message(parse_coinbase_message(json.dumps(first_payload)), received_at=BASE_TIME, shard_id=0)
    ack_after_gap = {
        "channel": "subscriptions",
        "timestamp": "2026-07-12T12:00:00Z",
        "sequence_num": 5,
        "events": [{"subscriptions": {"market_trades": ["BTC-USD", "ETH-USD"]}}],
    }

    gaps = tracker.record_message(
        parse_coinbase_message(json.dumps(ack_after_gap)), received_at=BASE_TIME, shard_id=0,
    )

    assert gaps == ("BTC-USD", "ETH-USD")
    assert tracker.products_without_confirmation(gaps) == ("BTC-USD", "ETH-USD")
    assert tracker.confirmed_products(0) == ()


def test_subscriptions_frame_without_gap_still_confirms_acknowledged_products():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD", "ETH-USD"])
    tracker.record_connected(shard_id=0, product_count=2)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD", "ETH-USD"))
    ack = {
        "channel": "subscriptions",
        "timestamp": "2026-07-12T12:00:00Z",
        "sequence_num": 1,
        "events": [{"subscriptions": {"market_trades": ["BTC-USD", "SOL-USD"]}}],
    }

    assert tracker.record_message(parse_coinbase_message(json.dumps(ack)), received_at=BASE_TIME, shard_id=0) == ()
    assert tracker.confirmed_products(0) == ("BTC-USD",)


def test_connection_global_control_message_advances_sequence_without_false_product_gap():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD", "ETH-USD"])
    tracker.record_connected(shard_id=0, product_count=2)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD", "ETH-USD"))
    first_payload = json.loads((FIXTURE_DIR / "market_trades_snapshot.json").read_text())
    first_payload["sequence_num"] = 0
    control = {
        "channel": "subscriptions",
        "timestamp": "2026-07-12T12:00:00Z",
        "sequence_num": 1,
        "events": [{"subscriptions": {"market_trades": ["BTC-USD", "ETH-USD"]}}],
    }
    update_payload = json.loads((FIXTURE_DIR / "market_trades_update_multiple.json").read_text())
    update_payload["sequence_num"] = 2

    tracker.record_message(parse_coinbase_message(json.dumps(first_payload)), received_at=BASE_TIME, shard_id=0)
    tracker.record_message(parse_coinbase_message(json.dumps(control)), received_at=BASE_TIME, shard_id=0)
    gaps = tracker.record_message(
        parse_coinbase_message(json.dumps(update_payload)),
        received_at=BASE_TIME,
        shard_id=0,
    )

    assert gaps == ()
    assert tracker.snapshot(now=BASE_TIME)["sequence_gaps"] == 0


def test_exchange_match_sequences_do_not_trigger_false_gap_recovery():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD"])
    tracker.record_connected(shard_id=0, product_count=1)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",))

    first = parse_coinbase_message(json.dumps({
        "type": "match", "sequence": 1, "trade_id": 1, "product_id": "BTC-USD",
        "price": "100", "size": "1", "side": "buy", "time": "2026-07-12T12:00:00Z",
    }))
    later = parse_coinbase_message(json.dumps({
        "type": "match", "sequence": 99, "trade_id": 2, "product_id": "BTC-USD",
        "price": "101", "size": "1", "side": "buy", "time": "2026-07-12T12:00:01Z",
    }))

    assert tracker.record_message(first, received_at=BASE_TIME, shard_id=0) == ()
    assert tracker.record_message(later, received_at=BASE_TIME, shard_id=0) == ()
    assert tracker.snapshot(now=BASE_TIME)["sequence_gaps"] == 0


def test_disconnect_resets_sequence_high_water_mark_for_new_connection():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    tracker.register_products(["BTC-USD"])
    tracker.record_connected(shard_id=0, product_count=1)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",))
    first_payload = json.loads((FIXTURE_DIR / "market_trades_snapshot.json").read_text())
    tracker.record_message(parse_coinbase_message(json.dumps(first_payload)), received_at=BASE_TIME, shard_id=0)
    tracker.record_disconnected(shard_id=0)
    tracker.record_connected(shard_id=0, product_count=1)
    tracker.record_subscription_requested(shard_id=0, product_ids=("BTC-USD",))
    first_payload["sequence_num"] = 500

    gaps = tracker.record_message(
        parse_coinbase_message(json.dumps(first_payload)),
        received_at=BASE_TIME,
        shard_id=0,
    )

    assert gaps == ()
    assert tracker.snapshot(now=BASE_TIME)["sequence_gaps"] == 0


@pytest.mark.asyncio
async def test_health_publish_uses_bounded_redis_ttl():
    redis = AsyncMock()
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    await tracker.publish(redis, ttl_seconds=15)

    redis.set.assert_awaited_once()
    key, payload = redis.set.await_args.args
    assert key == "zenith:market-stream:health"
    assert json.loads(payload)["shadow_mode"] is True
    assert redis.set.await_args.kwargs == {"ex": 15}


def test_warmup_progress_is_published_once_recorded():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    assert tracker.snapshot(now=BASE_TIME)["warmup"] is None

    tracker.record_warmup({"series_total": 2, "series_ready": 1, "progress_pct": 50.0})

    assert tracker.snapshot(now=BASE_TIME)["warmup"] == {
        "series_total": 2, "series_ready": 1, "progress_pct": 50.0,
    }


def test_recorded_warmup_is_copied_not_aliased():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    progress = {"progress_pct": 10.0}
    tracker.record_warmup(progress)
    progress["progress_pct"] = 99.0

    assert tracker.snapshot(now=BASE_TIME)["warmup"]["progress_pct"] == 10.0


def test_health_exposes_history_write_counters():
    from app.market_stream.health import StreamHealthTracker

    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    assert tracker.snapshot(now=BASE_TIME)["history"] is None

    tracker.record_history_telemetry({
        "write_failures": 3,
        "write_dropped": 12,
        "chunks_written": 1200,
        "last_chunk_seconds": 0.042,
        "max_chunk_seconds": 1.31,
        "last_call_seconds": 6.02,
        "buffer_depth": 17,
        "buffer_evicted": 2,
        "buffer_pruned": 1,
        "flush_cycles": 44,
        "last_flush_rows": 120,
        "flush_deadline_hits": 7,
        "last_flush_age_seconds": 3.5,
        "last_cycle_complete_age_seconds": 9.5,
    })

    assert tracker.snapshot(now=BASE_TIME)["history"] == {
        "write_failures": 3,
        "write_dropped": 12,
        "chunks_written": 1200,
        "last_chunk_seconds": 0.042,
        "max_chunk_seconds": 1.31,
        "last_call_seconds": 6.02,
        "buffer_depth": 17,
        "buffer_evicted": 2,
        "buffer_pruned": 1,
        "flush_cycles": 44,
        "last_flush_rows": 120,
        "flush_deadline_hits": 7,
        "last_flush_age_seconds": 3.5,
        "last_cycle_complete_age_seconds": 9.5,
    }


def _valid_history_telemetry(**overrides):
    telemetry = {
        "write_failures": 0,
        "write_dropped": 0,
        "chunks_written": 0,
        "last_chunk_seconds": 0.0,
        "max_chunk_seconds": 0.0,
        "last_call_seconds": 0.0,
        "buffer_depth": 0,
        "buffer_evicted": 0,
        "buffer_pruned": 0,
        "flush_cycles": 0,
        "last_flush_rows": 0,
        "flush_deadline_hits": 0,
        "last_flush_age_seconds": 0.0,
        "last_cycle_complete_age_seconds": 0.0,
    }
    telemetry.update(overrides)
    return telemetry


@pytest.mark.parametrize("telemetry", (
    _valid_history_telemetry(extra=1),
    _valid_history_telemetry(write_failures=-1),
    _valid_history_telemetry(write_failures=True),
    _valid_history_telemetry(write_failures=1.5),
    _valid_history_telemetry(last_chunk_seconds=-0.1),
    _valid_history_telemetry(max_chunk_seconds=True),
    _valid_history_telemetry(last_call_seconds=float("inf")),
    _valid_history_telemetry(buffer_depth=-1),
    _valid_history_telemetry(buffer_evicted=1.5),
    _valid_history_telemetry(flush_cycles=True),
    _valid_history_telemetry(last_flush_rows=-2),
    _valid_history_telemetry(last_flush_age_seconds=float("inf")),
    {"write_failures": 0},
))
def test_health_rejects_malformed_history_telemetry(telemetry):
    from app.market_stream.health import StreamHealthTracker

    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    with pytest.raises(ValueError, match="history telemetry"):
        tracker.record_history_telemetry(telemetry)


def test_pipeline_history_telemetry_extracts_counters_or_none():
    from unittest.mock import MagicMock

    from app.market_stream.health import pipeline_history_telemetry
    from app.market_stream.pipeline import StreamCandlePipeline

    pipeline = StreamCandlePipeline(redis=MagicMock())
    pipeline.history_write_failures = 2
    pipeline.history_write_dropped = 5
    pipeline.history_chunks_written = 7
    pipeline.history_last_chunk_seconds = 0.042
    pipeline.history_max_chunk_seconds = 1.31
    pipeline.history_last_call_seconds = 0.09
    pipeline.history_buffer_evicted = 1
    pipeline.history_buffer_pruned = 4
    pipeline.history_flush_cycles = 9
    pipeline.history_last_flush_rows = 21

    extracted = pipeline_history_telemetry(pipeline)
    assert extracted is not None
    assert extracted["write_failures"] == 2
    assert extracted["write_dropped"] == 5
    assert extracted["chunks_written"] == 7
    assert extracted["last_chunk_seconds"] == 0.042
    assert extracted["max_chunk_seconds"] == 1.31
    assert extracted["last_call_seconds"] == 0.09
    assert extracted["buffer_depth"] == 0
    assert extracted["buffer_evicted"] == 1
    assert extracted["buffer_pruned"] == 4
    assert extracted["flush_cycles"] == 9
    assert extracted["last_flush_rows"] == 21
    assert extracted["last_flush_age_seconds"] == 0.0
    assert pipeline_history_telemetry(MagicMock()) is None
    assert pipeline_history_telemetry(None) is None
