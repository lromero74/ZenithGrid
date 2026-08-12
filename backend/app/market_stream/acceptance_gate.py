"""Phase 3 production-acceptance gate assessment.

Split out of `acceptance.py` (which owns `StreamAcceptanceTracker`'s live
bookkeeping) so neither module needed to grow past the repo's file-size
ratchet. This module is pure evaluation: it reads the three bounded Redis
snapshots (health, acceptance, parity) and reports which gates pass.
"""

from datetime import datetime, timezone
from typing import Any

from app.market_stream.acceptance import (
    ACCEPTANCE_SCHEMA_VERSION,
    MIN_EVIDENCE_WINDOW_SECONDS,
    MIN_PRODUCT_SAMPLE_COVERAGE_PCT,
    _parse_aware,
    _ratio_pct,
    _require_aware,
)
from app.market_stream.acceptance_targets import (
    required_decision_comparisons,
    required_evidence_closes,
    required_parity_comparisons,
)
from app.market_stream.acceptance_gate_support import canonical_parity_snapshot


OBSERVATIONAL_CHECKS = frozenset({
    "history_ready_100",
    "parity_fresh",
    "parity_comparison_fresh",
    "parity_sample_volume",
    "parity_evidence_generation",
    "parity_series_coverage_100",
    "parity_match_99_9",
    "no_parity_quarantine",
    "parity_capacity_available",
    "decision_evaluation_available",
    "no_shadow_evaluation_failures",
    "shadow_capture_drained",
    "decision_evidence_generation",
    "decision_sample_volume",
    "decision_context_identical",
    "decision_match_99_9",
})
DECISION_EVIDENCE_FIELDS = (
    "comparisons",
    "matches",
    "divergences",
    "input_mismatches",
    "config_mismatches",
    "prior_mismatches",
    "position_mismatches",
)
DECISION_CONTEXT_FIELDS = (
    "input_mismatches",
    "config_mismatches",
    "prior_mismatches",
    "position_mismatches",
)


def _acceptance_schema_check(acceptance: dict[str, Any]) -> tuple[str, bool]:
    version = acceptance.get("version")
    return f"acceptance_schema_v{ACCEPTANCE_SCHEMA_VERSION}", (
        version == ACCEPTANCE_SCHEMA_VERSION and not isinstance(version, bool)
    )


def _acceptance_targets(
    acceptance: dict[str, Any],
    *,
    canonical_requests_per_minute: int,
) -> tuple[int | None, int | None]:
    eligible_one_minute_series = acceptance.get("eligible_one_minute_series")
    published_evidence_target = acceptance.get("required_sample_volume")
    evidence_target = (
        published_evidence_target
        if isinstance(published_evidence_target, int)
        and not isinstance(published_evidence_target, bool)
        and published_evidence_target > 0
        else (
            required_evidence_closes(eligible_one_minute_series, canonical_requests_per_minute)
            if isinstance(eligible_one_minute_series, int)
            and not isinstance(eligible_one_minute_series, bool)
            and eligible_one_minute_series > 0
            else None
        )
    )
    published_decision_target = acceptance.get("required_decision_comparisons")
    decision_target = (
        published_decision_target
        if isinstance(published_decision_target, int)
        and not isinstance(published_decision_target, bool)
        and published_decision_target > 0
        else (
            required_decision_comparisons(eligible_one_minute_series, canonical_requests_per_minute)
            if evidence_target is not None else None
        )
    )
    return evidence_target, decision_target


def assess_acceptance(
    health: dict[str, Any],
    acceptance: dict[str, Any],
    parity: dict[str, Any],
    *,
    now: datetime | None = None,
    resource_budget_approved: bool = False,
) -> dict[str, Any]:
    """Evaluate the Phase 3 production gate from the three bounded Redis snapshots."""
    checked_at = _require_aware(now or datetime.now(timezone.utc), "acceptance assessment time")
    acceptance_gates = acceptance.get("gates") if isinstance(acceptance.get("gates"), dict) else {}
    shards = health.get("shards") if isinstance(health.get("shards"), dict) else {}
    subscription = health.get("subscription") if isinstance(health.get("subscription"), dict) else {}
    candle_builder = health.get("candle_builder") if isinstance(health.get("candle_builder"), dict) else {}
    rest_budget = health.get("rest_budget") if isinstance(health.get("rest_budget"), dict) else {}
    canonical_requests_per_minute = rest_budget.get("max_requests_per_minute", 48)
    if (
        not isinstance(canonical_requests_per_minute, int)
        or isinstance(canonical_requests_per_minute, bool)
        or canonical_requests_per_minute <= 0
    ):
        canonical_requests_per_minute = 48
    decision_evidence = (
        health.get("shadow_evaluation")
        if isinstance(health.get("shadow_evaluation"), dict)
        else {}
    )
    parity_match_pct = _parity_match_pct(parity)
    parity_totals = parity.get("totals") if isinstance(parity.get("totals"), dict) else {}
    comparable_values = [parity_totals.get(name) for name in ("match", "missing", "diverged")]
    parity_comparisons = (
        sum(comparable_values)
        if all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in comparable_values)
        else -1
    )
    canonical_parity = canonical_parity_snapshot(parity)
    canonical_parity_series = canonical_parity["required"]
    canonical_parity_states = canonical_parity["states"]
    evidence_target, decision_target = _acceptance_targets(
        acceptance,
        canonical_requests_per_minute=canonical_requests_per_minute,
    )
    try:
        parity_target = (
            required_parity_comparisons(
                canonical_parity_series,
                canonical_requests_per_minute,
            )
            if canonical_parity_series
            else None
        )
    except ValueError:
        parity_target = None
    decision_summary = _decision_evidence_summary(decision_evidence)
    decision_comparisons = decision_summary["comparisons"]
    decision_match_pct = decision_summary["match_pct"]
    context_mismatches = decision_summary["context_mismatches"]
    decision_evidence_valid = decision_summary["valid"]
    schema_check_name, schema_check_passed = _acceptance_schema_check(acceptance)
    checks = {
        schema_check_name: schema_check_passed,
        "health_fresh": _is_fresh(health.get("checked_at"), checked_at, 30),
        "acceptance_fresh": _is_fresh(acceptance.get("last_observed_at"), checked_at, 30),
        "candle_progress_fresh": _is_fresh(acceptance.get("last_trade_at"), checked_at, 300),
        "parity_fresh": _is_fresh(parity.get("checked_at"), checked_at, 180),
        "parity_comparison_fresh": _is_fresh(parity.get("last_comparison_at"), checked_at, 180),
        "shadow_mode": health.get("shadow_mode") is True,
        "heartbeat_fresh": _is_fresh(health.get("last_heartbeat_at"), checked_at, 30),
        "subscription_coverage_100": subscription.get("coverage_pct") == 100.0,
        "subscription_redundancy_100": subscription.get("redundant_coverage_pct") == 100.0,
        "dedup_capacity_available": (
            isinstance(candle_builder.get("closed_dedup_capacity_evictions"), int)
            and not isinstance(candle_builder.get("closed_dedup_capacity_evictions"), bool)
            and candle_builder["closed_dedup_capacity_evictions"] == 0
            and isinstance(candle_builder.get("closed_dedup_trade_ids"), int)
            and not isinstance(candle_builder.get("closed_dedup_trade_ids"), bool)
            and isinstance(candle_builder.get("max_closed_dedup_trade_ids"), int)
            and not isinstance(candle_builder.get("max_closed_dedup_trade_ids"), bool)
            and 0 <= candle_builder["closed_dedup_trade_ids"] <= candle_builder["max_closed_dedup_trade_ids"]
        ),
        "checkpoint_delivery_clean": (
            isinstance(candle_builder.get("checkpoint_pending"), int)
            and not isinstance(candle_builder.get("checkpoint_pending"), bool)
            and candle_builder["checkpoint_pending"] == 0
            and isinstance(candle_builder.get("checkpoint_failures"), int)
            and not isinstance(candle_builder.get("checkpoint_failures"), bool)
            and candle_builder["checkpoint_failures"] == 0
            and isinstance(candle_builder.get("checkpoint_retries"), int)
            and not isinstance(candle_builder.get("checkpoint_retries"), bool)
            and candle_builder["checkpoint_retries"] >= 0
        ),
        "all_shards_connected": bool(shards) and all(
            isinstance(state, dict) and state.get("connected") is True
            for state in shards.values()
        ),
        "evidence_window": (
            acceptance_gates.get("evidence_window") is True
            and isinstance(acceptance.get("evidence_accrued_seconds"), (int, float))
            and not isinstance(acceptance.get("evidence_accrued_seconds"), bool)
            and acceptance["evidence_accrued_seconds"] >= MIN_EVIDENCE_WINDOW_SECONDS
        ),
        "sample_volume": (
            acceptance_gates.get("sample_volume") is True
            and isinstance(acceptance.get("expected_closes"), int)
            and not isinstance(acceptance.get("expected_closes"), bool)
            and evidence_target is not None
            and acceptance["expected_closes"] >= evidence_target
        ),
        "product_sample_coverage_95": (
            acceptance_gates.get("product_sample_coverage_95") is True
            and isinstance(acceptance.get("product_sample_coverage_pct"), (int, float))
            and not isinstance(acceptance.get("product_sample_coverage_pct"), bool)
            and acceptance["product_sample_coverage_pct"] >= MIN_PRODUCT_SAMPLE_COVERAGE_PCT
        ),
        "history_ready_100": acceptance_gates.get("history_ready_100") is True,
        "availability_99_9": acceptance_gates.get("availability_99_9") is True,
        "on_time_99_9": acceptance_gates.get("on_time_99_9") is True,
        "no_gap_over_repair_sla": acceptance_gates.get("no_gap_over_repair_sla") is True,
        "no_coinbase_throttling": _coinbase_throttle_evidence_clean(health, acceptance),
        "gap_recovery_observed": (
            isinstance(acceptance.get("repaired_gap_count"), int)
            and not isinstance(acceptance.get("repaired_gap_count"), bool)
            and acceptance["repaired_gap_count"] >= 1
        ),
        "restart_recovery_observed": (
            isinstance(acceptance.get("restart_recovery_count"), int)
            and not isinstance(acceptance.get("restart_recovery_count"), bool)
            and acceptance["restart_recovery_count"] >= 1
            and acceptance.get("restart_recovery_pending") is False
        ),
        "reconnect_recovery_observed": (
            isinstance(acceptance.get("reconnect_recovery_count"), int)
            and not isinstance(acceptance.get("reconnect_recovery_count"), bool)
            and acceptance["reconnect_recovery_count"] >= 1
        ),
        "canonical_sample_volume": (
            acceptance_gates.get("canonical_sample_volume") is True
            and isinstance(acceptance.get("canonical_finalized_closes"), int)
            and not isinstance(acceptance.get("canonical_finalized_closes"), bool)
            and evidence_target is not None
            and acceptance["canonical_finalized_closes"] >= evidence_target
        ),
        "canonical_no_skips": (
            acceptance_gates.get("canonical_no_skips") is True
            and acceptance.get("canonical_skipped_closes") == 0
        ),
        "parity_sample_volume": parity_target is not None and parity_comparisons >= parity_target,
        "parity_evidence_generation": _same_evidence_generation(acceptance, parity),
        "parity_series_coverage_100": (
            canonical_parity["metadata_valid"]
            and _valid_parity_series_coverage(
                canonical_parity_states,
                canonical_parity["required_keys"],
                len(canonical_parity_series),
                canonical_parity["validated_count"],
            )
        ),
        "parity_match_99_9": parity_match_pct is not None and parity_match_pct >= 99.9,
        "no_parity_quarantine": bool(canonical_parity_states) and all(
            isinstance(state, dict) and state.get("quarantined") is not True
            for state in canonical_parity_states.values()
        ),
        "parity_capacity_available": parity.get("capacity_exhausted") is False,
        "decision_evaluation_available": (
            decision_evidence.get("enabled") is True
            and decision_evidence.get("available") is True
        ),
        "no_shadow_evaluation_failures": (
            isinstance(decision_evidence.get("failures"), int)
            and not isinstance(decision_evidence.get("failures"), bool)
            and decision_evidence["failures"] == 0
        ),
        "shadow_capture_drained": (
            isinstance(decision_evidence.get("capture_pending"), int)
            and not isinstance(decision_evidence.get("capture_pending"), bool)
            and decision_evidence["capture_pending"] == 0
        ),
        "decision_evidence_generation": _same_evidence_generation(acceptance, {
            "evidence_version": decision_evidence.get("decision_evidence_version"),
            "evidence_started_at": decision_evidence.get("decision_evidence_started_at"),
        }),
        "decision_sample_volume": (
            decision_evidence_valid
            and decision_target is not None
            and decision_comparisons >= decision_target
        ),
        "decision_context_identical": decision_evidence_valid and context_mismatches == 0,
        "decision_match_99_9": decision_match_pct is not None and decision_match_pct >= 99.9,
        "resource_budget_reviewed": resource_budget_approved is True,
    }
    automated_checks = {
        name: passed
        for name, passed in checks.items()
        if name not in OBSERVATIONAL_CHECKS | {"resource_budget_reviewed"}
    }
    blocking_failed_checks = [
        name for name, passed in checks.items()
        if not passed and name not in OBSERVATIONAL_CHECKS
    ]
    observational_failed_checks = [
        name for name, passed in checks.items()
        if not passed and name in OBSERVATIONAL_CHECKS
    ]
    return {
        "checked_at": checked_at.isoformat(),
        "automated_gates_pass": all(automated_checks.values()),
        "ready_for_phase_4": all(automated_checks.values()) and checks["resource_budget_reviewed"],
        "parity_match_pct": parity_match_pct,
        "parity_comparisons": parity_comparisons,
        "required_parity_comparisons": parity_target,
        "decision_comparisons": decision_comparisons,
        "required_decision_comparisons": decision_target,
        "required_sample_volume": evidence_target,
        "decision_match_pct": decision_match_pct,
        "checks": checks,
        "failed_checks": blocking_failed_checks,
        "blocking_failed_checks": blocking_failed_checks,
        "observational_failed_checks": observational_failed_checks,
    }


def _coinbase_throttle_evidence_clean(health: dict[str, Any], acceptance: dict[str, Any]) -> bool:
    rest_budget = health.get("rest_budget")
    if not isinstance(rest_budget, dict):
        return False
    events = rest_budget.get("rate_limit_events")
    cooldown = rest_budget.get("cooldown_remaining_seconds")
    total = acceptance.get("coinbase_rate_limit_count")
    if (
        not isinstance(events, int)
        or isinstance(events, bool)
        or events < 0
        or not isinstance(cooldown, (int, float))
        or isinstance(cooldown, bool)
        or cooldown != 0
        or not isinstance(total, int)
        or isinstance(total, bool)
        or total < 0
    ):
        return False
    last_raw = acceptance.get("last_coinbase_rate_limit_at")
    if total == 0:
        return last_raw is None
    try:
        last_rate_limit = _parse_aware(last_raw, "last_coinbase_rate_limit_at")
        window_started = _parse_aware(acceptance.get("window_started_at"), "window_started_at")
    except (TypeError, ValueError):
        return False
    return last_rate_limit is not None and window_started is not None and last_rate_limit <= window_started


def _decision_evidence_summary(evidence: dict[str, Any]) -> dict[str, int | float | bool | None]:
    fields = {name: evidence.get(f"decision_evidence_{name}") for name in DECISION_EVIDENCE_FIELDS}
    valid_fields = all(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in fields.values()
    )
    comparisons = fields["matches"] + fields["divergences"] if valid_fields else -1
    context_mismatches = sum(fields[name] for name in DECISION_CONTEXT_FIELDS) if valid_fields else -1
    return {
        "comparisons": comparisons,
        "match_pct": _ratio_pct(fields["matches"], comparisons) if comparisons >= 0 else None,
        "context_mismatches": context_mismatches,
        "valid": valid_fields and fields["comparisons"] == comparisons + context_mismatches,
    }


def _same_evidence_generation(acceptance: dict[str, Any], parity: dict[str, Any]) -> bool:
    if parity.get("evidence_version") != 1 or isinstance(parity.get("evidence_version"), bool):
        return False
    try:
        acceptance_start = _parse_aware(
            acceptance.get("evidence_started_at", acceptance.get("window_started_at")),
            "evidence_started_at",
        )
        parity_start = _parse_aware(parity.get("evidence_started_at"), "evidence_started_at")
    except (TypeError, ValueError):
        return False
    return acceptance_start is not None and parity_start == acceptance_start


def _valid_parity_series_coverage(
    parity_series: dict[str, Any],
    required_series: Any,
    required_series_count: Any,
    validated_series_count: Any,
) -> bool:
    if (
        not isinstance(required_series_count, int)
        or isinstance(required_series_count, bool)
        or required_series_count <= 0
        or not isinstance(validated_series_count, int)
        or isinstance(validated_series_count, bool)
        or validated_series_count != required_series_count
        or not isinstance(required_series, list)
        or len(required_series) != required_series_count
        or any(not isinstance(value, str) for value in required_series)
        or len(set(required_series)) != required_series_count
        or set(parity_series) != set(required_series)
    ):
        return False
    return all(
        isinstance(parity_series[key], dict)
        and parity_series[key].get("validated") is True
        and parity_series[key].get("quarantined") is False
        for key in required_series
    )


def _is_fresh(value: Any, checked_at: datetime, maximum_age_seconds: float) -> bool:
    try:
        timestamp = _parse_aware(value, "freshness")
    except (TypeError, ValueError):
        return False
    if timestamp is None:
        return False
    age = (checked_at - timestamp).total_seconds()
    return 0 <= age <= maximum_age_seconds


def _parity_match_pct(parity: dict[str, Any]) -> float | None:
    totals = parity.get("totals")
    if not isinstance(totals, dict):
        return None
    values = []
    for field in ("match", "missing", "diverged"):
        value = totals.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return None
        values.append(value)
    return _ratio_pct(values[0], sum(values))
