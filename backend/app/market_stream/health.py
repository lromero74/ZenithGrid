"""In-process health accounting and bounded Redis publication for market streams."""

import json
import math
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.coinbase_protocol import ParsedProtocolMessage


HEALTH_REDIS_KEY = "zenith:market-stream:health"


async def read_published_stream_health(redis: Any) -> dict[str, Any] | None:
    """Read the split-process-safe stream health snapshot from Redis."""
    payload = await redis.get(HEALTH_REDIS_KEY)
    if payload is None:
        return None
    try:
        decoded = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise ValueError("published stream health is invalid JSON") from exc
    if not isinstance(decoded, dict):
        raise ValueError("published stream health must be a JSON object")
    return decoded


def _is_counter(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_seconds(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def pipeline_history_telemetry(pipeline: Any) -> dict[str, int | float] | None:
    """Extract durable-window write counters from a candle pipeline, if present.

    Returns None for anything without well-shaped counters (test doubles,
    partially constructed pipelines): the caller simply leaves the health
    section empty that cycle. No type checks against doubles live here — a
    MagicMock's attributes are not numbers, so they are naturally excluded.
    """
    telemetry = {
        "write_failures": getattr(pipeline, "history_write_failures", None),
        "write_dropped": getattr(pipeline, "history_write_dropped", None),
        "chunks_written": getattr(pipeline, "history_chunks_written", None),
        "last_chunk_seconds": getattr(pipeline, "history_last_chunk_seconds", None),
        "max_chunk_seconds": getattr(pipeline, "history_max_chunk_seconds", None),
        "last_call_seconds": getattr(pipeline, "history_last_call_seconds", None),
        "buffer_evicted": getattr(pipeline, "history_buffer_evicted", None),
        "buffer_pruned": getattr(pipeline, "history_buffer_pruned", None),
        "flush_cycles": getattr(pipeline, "history_flush_cycles", None),
        "last_flush_rows": getattr(pipeline, "history_last_flush_rows", None),
        "flush_deadline_hits": getattr(pipeline, "history_flush_deadline_hits", None),
    }
    depth_fn = getattr(pipeline, "history_buffer_depth", None)
    age_fn = getattr(pipeline, "history_last_flush_age_seconds", None)
    telemetry["buffer_depth"] = depth_fn() if callable(depth_fn) else None
    telemetry["last_flush_age_seconds"] = age_fn() if callable(age_fn) else None
    complete_fn = getattr(pipeline, "history_last_cycle_complete_age_seconds", None)
    telemetry["last_cycle_complete_age_seconds"] = (
        complete_fn() if callable(complete_fn) else None
    )
    counters = (
        "write_failures", "write_dropped", "chunks_written",
        "buffer_depth", "buffer_evicted", "buffer_pruned", "flush_cycles", "last_flush_rows",
        "flush_deadline_hits",
    )
    durations = (
        "last_chunk_seconds", "max_chunk_seconds", "last_call_seconds",
        "last_flush_age_seconds", "last_cycle_complete_age_seconds",
    )
    if all(_is_counter(telemetry[key]) for key in counters) and all(
        _is_seconds(telemetry[key]) for key in durations
    ):
        return telemetry
    return None


class StreamHealthTracker:
    def __init__(
        self,
        *,
        stale_after_seconds: int,
        shadow_mode: bool,
        shadow_evaluation_enabled: bool = False,
        execution_enabled: bool = False,
        market_trade_sources: int = 1,
    ) -> None:
        if market_trade_sources <= 0:
            raise ValueError("market_trade_sources must be positive")
        self.stale_after_seconds = stale_after_seconds
        self.shadow_mode = shadow_mode
        self.market_trade_sources = market_trade_sources
        self.messages_received = 0
        self.unknown_messages = 0
        self.parse_failures = 0
        self.reconnects = 0
        self.bytes_received = 0
        self.sequence_gaps = 0
        self.out_of_order_messages = 0
        self.last_message_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None
        self.registered_products: set[str] = set()
        self.product_last_event_at: dict[str, datetime] = {}
        self.shards: dict[int, dict[str, Any]] = {}
        self._requested_products: dict[tuple[int, int], set[str]] = {}
        self._confirmed_products: dict[tuple[int, int], set[str]] = {}
        self._last_sequence: dict[tuple[int, int], int] = {}
        self._shadow_evaluation: dict[str, Any] = {
            "enabled": shadow_evaluation_enabled,
            "available": not shadow_evaluation_enabled,
        }
        self._execution: dict[str, Any] = {
            "enabled": execution_enabled,
            "available": not execution_enabled,
        }
        self._rest_budget: dict[str, Any] | None = None
        self._canonical_finalizer: dict[str, int] | None = None
        self._history: dict[str, int] | None = None
        self._candle_builder: dict[str, int | float] = {}
        self._repair: dict[str, Any] | None = None
        self._checkpoint_incr: dict[str, int] | None = None
        self._warmup: dict[str, Any] | None = None
        self._external_source: dict[str, Any] | None = None
        self._trade_replay = {"started": 0, "completed": 0, "failed": 0, "in_flight": 0}

    def record_candle_builder(self, telemetry: dict[str, int | float]) -> None:
        required = {
            "duplicate_trades", "late_after_close", "closed_dedup_trade_ids",
            "max_closed_dedup_trade_ids", "closed_dedup_capacity_evictions",
            "late_published_source_timely", "late_published_source_late", "late_deadline",
            "max_late_source_overage_seconds",
            "checkpoint_pending", "checkpoint_retries", "checkpoint_failures",
        }
        overage = telemetry.get("max_late_source_overage_seconds") if isinstance(telemetry, dict) else None
        integer_values = (
            value
            for key, value in telemetry.items()
            if key != "max_late_source_overage_seconds"
        ) if isinstance(telemetry, dict) else ()
        if (
            not isinstance(telemetry, dict)
            or set(telemetry) != required
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in integer_values)
            or not isinstance(overage, (int, float))
            or isinstance(overage, bool)
            or not math.isfinite(overage)
            or overage < 0
            or telemetry["max_closed_dedup_trade_ids"] <= 0
            or telemetry["closed_dedup_trade_ids"] > telemetry["max_closed_dedup_trade_ids"]
            or telemetry["late_after_close"] != sum(
                telemetry[key]
                for key in ("late_published_source_timely", "late_published_source_late", "late_deadline")
            )
        ):
            raise ValueError("candle builder telemetry is invalid")
        self._candle_builder = dict(telemetry)

    def record_rest_budget(self, telemetry: dict[str, Any]) -> None:
        required = {
            "max_requests_per_minute", "effective_max_requests_per_minute", "min_interval_seconds",
            "window_requests", "owner_limits", "total_requests", "requests_by_owner",
            "rate_limit_events", "cooldown_remaining_seconds",
        }
        if not isinstance(telemetry, dict) or set(telemetry) != required:
            raise ValueError("stream REST budget telemetry is invalid")
        numeric = required - {"owner_limits", "requests_by_owner"}
        if any(
            not isinstance(telemetry[field], (int, float))
            or isinstance(telemetry[field], bool)
            or telemetry[field] < 0
            for field in numeric
        ):
            raise ValueError("stream REST budget counters must be non-negative")
        expected_owners = {"repair", "canonical", "parity", "replay"}
        if any(
            not isinstance(telemetry[field], dict)
            or set(telemetry[field]) != expected_owners
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 0
                   for value in telemetry[field].values())
            for field in ("owner_limits", "requests_by_owner")
        ):
            raise ValueError("stream REST budget owner telemetry is invalid")
        if telemetry["effective_max_requests_per_minute"] > telemetry["max_requests_per_minute"]:
            raise ValueError("stream REST budget effective limit exceeds its ceiling")
        self._rest_budget = {
            **telemetry,
            "owner_limits": dict(telemetry["owner_limits"]),
            "requests_by_owner": dict(telemetry["requests_by_owner"]),
        }

    def record_canonical_finalizer(self, telemetry: dict[str, int | float]) -> None:
        """Record canonical close queue and result counters for stream health."""
        required = {
            "pending", "ready", "attempted", "finalized", "deferred",
            "capacity_deferred", "rest_errors", "exact_candle_missing", "requests",
        }
        # Optional pass-cost fields (additive); absent in older producers.
        cost_ints = {"passes", "plan_calls_total", "requirements_max"}
        cost_floats = {"pass_seconds_total", "pass_seconds_max", "plan_seconds_total"}
        if (
            not isinstance(telemetry, dict)
            or not required <= set(telemetry) <= required | cost_ints | cost_floats
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 0
                   for key, value in telemetry.items() if key not in cost_floats)
            or any(not isinstance(value, (int, float)) or isinstance(value, bool) or not value >= 0
                   for key, value in telemetry.items() if key in cost_floats)
            or telemetry["ready"] > telemetry["pending"]
            or telemetry["finalized"] > telemetry["attempted"]
            or telemetry["deferred"] > telemetry["attempted"]
            or telemetry["capacity_deferred"] + telemetry["rest_errors"]
            + telemetry["exact_candle_missing"] != telemetry["deferred"]
        ):
            raise ValueError("canonical finalizer telemetry is invalid")
        self._canonical_finalizer = dict(telemetry)

    def record_history_telemetry(self, telemetry: dict[str, int | float]) -> None:
        """Record durable-candle-window write outcomes for stream health."""
        counters = (
            "write_failures", "write_dropped", "chunks_written",
            "buffer_depth", "buffer_evicted", "buffer_pruned", "flush_cycles", "last_flush_rows",
            "flush_deadline_hits",
        )
        durations = (
            "last_chunk_seconds", "max_chunk_seconds", "last_call_seconds",
            "last_flush_age_seconds", "last_cycle_complete_age_seconds",
        )
        if (
            not isinstance(telemetry, dict)
            or set(telemetry) != set(counters) | set(durations)
            or any(not _is_counter(telemetry[key]) for key in counters)
            or any(not _is_seconds(telemetry[key]) for key in durations)
        ):
            raise ValueError("history telemetry is invalid")
        self._history = dict(telemetry)

    def record_trade_replay(self, telemetry: dict[str, int]) -> None:
        """Record bounded Exchange trade-replay outcomes for operational acceptance."""
        required = {"started", "completed", "failed", "in_flight"}
        if (
            not isinstance(telemetry, dict)
            or set(telemetry) != required
            or any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in telemetry.values())
            or telemetry["completed"] + telemetry["failed"] + telemetry["in_flight"] > telemetry["started"]
        ):
            raise ValueError("stream trade replay telemetry is invalid")
        self._trade_replay = dict(telemetry)

    def record_external_source(self, telemetry: dict[str, Any]) -> None:
        """External close-feed consumer telemetry; only present in external mode."""
        self._external_source = dict(telemetry)

    def record_warmup(self, progress: dict[str, Any]) -> None:
        """Quote warmup progress for admins (see market_stream/warmup.py)."""
        self._warmup = dict(progress)

    def record_repair_telemetry(self, telemetry: dict[str, Any]) -> None:
        counters = {
            "live_gap_attempts", "live_gap_completed", "live_gap_repaired",
            "live_gap_still_degraded", "live_gap_errors", "live_gap_deferred",
            "iteration_failures", "telemetry_failures", "active_live_gap_count",
        }
        if not isinstance(telemetry, dict) or set(telemetry) != counters | {"active_live_gaps"}:
            raise ValueError("stream repair telemetry is invalid")
        if any(
            not isinstance(telemetry[field], int) or isinstance(telemetry[field], bool) or telemetry[field] < 0
            for field in counters
        ):
            raise ValueError("stream repair telemetry counters are invalid")
        active = telemetry["active_live_gaps"]
        valid_outcomes = {"completed_degraded", "deferred", "error", "iteration_failed"}
        if (
            not isinstance(active, dict)
            or len(active) > 100
            or len(active) != min(telemetry["active_live_gap_count"], 100)
            or telemetry["live_gap_attempts"]
            != telemetry["live_gap_completed"] + telemetry["live_gap_errors"]
            or telemetry["live_gap_completed"]
            != telemetry["live_gap_repaired"] + telemetry["live_gap_still_degraded"]
        ):
            raise ValueError("stream repair telemetry active series are invalid")
        for key, state in active.items():
            try:
                attempted_at = datetime.fromisoformat(
                    state.get("last_attempt_at", "") if isinstance(state, dict) else ""
                )
            except (TypeError, ValueError):
                attempted_at = None
            scope = key.split("|") if isinstance(key, str) else []
            if (
                len(scope) != 2
                or not all(scope)
                or not isinstance(state, dict)
                or set(state) != {"attempts", "last_outcome", "last_attempt_at", "gap_window"}
                or not isinstance(state["attempts"], int)
                or isinstance(state["attempts"], bool)
                or state["attempts"] < 0
                or state["last_outcome"] not in valid_outcomes
                or attempted_at is None
                or attempted_at.tzinfo is None
                or attempted_at.utcoffset() is None
                or (
                    state["gap_window"] is not None
                    and (
                        not isinstance(state["gap_window"], list)
                        or len(state["gap_window"]) != 2
                        or any(
                            not isinstance(value, int) or isinstance(value, bool) or value < 0
                            for value in state["gap_window"]
                        )
                        or state["gap_window"][0] >= state["gap_window"][1]
                    )
                )
            ):
                raise ValueError("stream repair telemetry active series are invalid")
        self._repair = {
            **telemetry,
            "active_live_gaps": {
                key: {
                    **state,
                    "gap_window": list(state["gap_window"]) if state["gap_window"] is not None else None,
                }
                for key, state in active.items()
            },
        }

    def record_checkpoint_telemetry(self, telemetry: dict[str, Any]) -> None:
        """O(1) checkpoint fast-path counters (P1c): per-kind EVAL counts
        plus wire bytes, batch counts, client-side microseconds, full-send
        budget deferrals, and the per-reason divert breakdown (v3.57.36)."""
        counters = {
            "incremental", "diverted", "forced", "healed", "full", "set",
            "eval_bytes", "eval_batches", "eval_usec_total", "full_deferred", "full_deferred_bytes",
            "eval_usec_incr_total", "eval_usec_incr_count",
            "eval_usec_full_total", "eval_usec_full_count",
        }
        reasons = {
            "no_history_key", "short_history", "tail_mismatch",
            "no_desc", "shape_none", "prior_none",
        }
        shapes = {"1", "3", "4", "5"}
        if not isinstance(telemetry, dict) or set(telemetry) != counters | {
            "divert_reasons", "prior_none_by_shape",
        }:
            raise ValueError("stream checkpoint telemetry is invalid")
        if any(
            not isinstance(telemetry[field], int) or isinstance(telemetry[field], bool) or telemetry[field] < 0
            for field in counters
        ):
            raise ValueError("stream checkpoint telemetry counters are invalid")
        breakdown = telemetry["divert_reasons"]
        if (
            not isinstance(breakdown, dict) or set(breakdown) != reasons
            or any(
                not isinstance(breakdown[reason], int) or isinstance(breakdown[reason], bool)
                or breakdown[reason] < 0
                for reason in reasons
            )
        ):
            raise ValueError("stream checkpoint divert reasons are invalid")
        by_shape = telemetry["prior_none_by_shape"]
        if (
            not isinstance(by_shape, dict) or set(by_shape) != shapes
            or any(
                not isinstance(by_shape[shape], int) or isinstance(by_shape[shape], bool)
                or by_shape[shape] < 0
                for shape in shapes
            )
        ):
            raise ValueError("stream checkpoint prior-none shape counters are invalid")
        self._checkpoint_incr = {
            **dict(telemetry), "divert_reasons": dict(breakdown), "prior_none_by_shape": dict(by_shape),
        }

    def record_execution(self, telemetry: dict[str, Any]) -> None:
        required = {
            "enabled", "target_routes", "active_routes", "renewal_running",
            "activation_failures", "renewal_failures", "renewal_losses", "handback_failures",
            "renewal_sweep_seconds", "renewal_sweep_max_seconds",
        }
        if not isinstance(telemetry, dict) or set(telemetry) != required:
            raise ValueError("stream execution telemetry is invalid")
        if telemetry["enabled"] is not True or not isinstance(telemetry["renewal_running"], bool):
            raise ValueError("stream execution telemetry state is invalid")
        for field in required - {"enabled", "renewal_running", "renewal_sweep_seconds", "renewal_sweep_max_seconds"}:
            value = telemetry[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("stream execution telemetry counters must be non-negative integers")
        for field in ("renewal_sweep_seconds", "renewal_sweep_max_seconds"):
            value = telemetry[field]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
                raise ValueError("stream execution renewal sweep durations must be finite and non-negative")
        if telemetry["active_routes"] > telemetry["target_routes"]:
            raise ValueError("stream execution active routes exceed target routes")
        self._execution = {
            **telemetry,
            "available": True,
            "telemetry_failures": self._execution.get("telemetry_failures", 0),
        }

    def record_execution_failure(self) -> None:
        if self._execution.get("enabled") is not True:
            raise ValueError("stream execution telemetry is not enabled")
        self._execution["available"] = False
        self._execution["telemetry_failures"] = self._execution.get("telemetry_failures", 0) + 1

    def record_shadow_evaluation(self, telemetry: dict[str, Any]) -> None:
        required = {
            "enabled", "routes", "route_capacity", "pending", "pending_capacity",
            "durable_pending", "durable_accounts", "durable_memory_bytes", "failures",
        }
        allowed = required | {
            "scheduler_pending", "terminal_pending", "deferred_pending", "peak_scheduler_pending",
            "completed", "deduplicated",
            "failed", "timed_out", "overflowed", "stale",
            "capture_pending", "capture_pending_closes", "capture_pending_capacity", "capture_peak_pending",
            "capture_retries", "capture_failures",
            "commit_observer_failures", "terminal_acknowledgement_retries",
            "terminal_acknowledgement_failures", "bot_telemetry_publish_retries",
            "bot_telemetry_publish_failures",
            "terminal_recovery_pending",
            "decision_comparisons", "decision_matches", "decision_divergences",
            "input_mismatches", "config_mismatches", "prior_mismatches", "position_mismatches",
            "rest_comparison_accepted", "rest_comparison_completed", "rest_comparison_failed",
            "rest_comparison_overflowed",
            "comparison_pending", "comparison_results", "comparison_capacity",
            "rest_comparison_not_comparable", "stream_comparison_recorded",
            "stream_comparison_not_comparable", "rest_comparison_rejected",
            "decision_evidence_version", "decision_evidence_started_at",
            "decision_evidence_comparisons", "decision_evidence_matches",
            "decision_evidence_divergences", "decision_evidence_input_mismatches",
            "decision_evidence_config_mismatches", "decision_evidence_prior_mismatches",
            "decision_evidence_position_mismatches",
        }
        if not isinstance(telemetry, dict) or not required.issubset(telemetry):
            raise ValueError("shadow evaluation telemetry is incomplete")
        if telemetry["enabled"] is not True:
            raise ValueError("active shadow evaluation telemetry must be enabled")
        numeric_fields = allowed - {"enabled", "decision_evidence_started_at"}
        for field in numeric_fields & telemetry.keys():
            value = telemetry[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("shadow evaluation telemetry counters must be non-negative integers")
        evidence_start = telemetry.get("decision_evidence_started_at")
        if evidence_start is not None and (not isinstance(evidence_start, str) or not evidence_start):
            raise ValueError("shadow decision evidence start must be a timestamp string")
        if evidence_start is not None:
            try:
                evidence_started_at = datetime.fromisoformat(evidence_start)
            except ValueError as exc:
                raise ValueError("shadow decision evidence start must be a valid timestamp") from exc
            if evidence_started_at.tzinfo is None or evidence_started_at.utcoffset() is None:
                raise ValueError("shadow decision evidence start must be timezone-aware")
        evidence_fields = {
            field: telemetry.get(field)
            for field in (
                "decision_evidence_comparisons", "decision_evidence_matches",
                "decision_evidence_divergences", "decision_evidence_input_mismatches",
                "decision_evidence_config_mismatches", "decision_evidence_prior_mismatches",
                "decision_evidence_position_mismatches",
            )
        }
        if any(value is not None for value in evidence_fields.values()) and (
            telemetry.get("decision_evidence_version") != 1
            or evidence_start is None
            or any(value is None for value in evidence_fields.values())
            or evidence_fields["decision_evidence_comparisons"] != sum(
                value for field, value in evidence_fields.items() if field != "decision_evidence_comparisons"
            )
        ):
            raise ValueError("shadow decision evidence telemetry is incomplete or inconsistent")
        if telemetry["route_capacity"] <= 0 or telemetry["pending_capacity"] <= 0:
            raise ValueError("shadow evaluation telemetry capacities must be positive")
        if telemetry.get("capture_pending_capacity", 1) <= 0:
            raise ValueError("shadow close capture telemetry capacity must be positive")
        if (
            telemetry["routes"] > telemetry["route_capacity"]
            or telemetry["pending"] > telemetry["pending_capacity"]
            or telemetry.get("peak_scheduler_pending", 0) > telemetry["pending_capacity"]
            or telemetry.get("capture_pending", 0) > telemetry.get("capture_pending_capacity", 1)
            or telemetry.get("capture_peak_pending", 0) > telemetry.get("capture_pending_capacity", 1)
        ):
            raise ValueError("shadow evaluation telemetry exceeds configured capacity")
        recorded = {field: telemetry[field] for field in allowed if field in telemetry}
        recorded["available"] = True
        recorded["telemetry_failures"] = self._shadow_evaluation.get("telemetry_failures", 0)
        recorded["route_usage_pct"] = round((telemetry["routes"] / telemetry["route_capacity"]) * 100, 6)
        recorded["pending_usage_pct"] = round((telemetry["pending"] / telemetry["pending_capacity"]) * 100, 6)
        capture_capacity = telemetry.get("capture_pending_capacity")
        if capture_capacity is not None:
            recorded["capture_pending_usage_pct"] = round(
                (telemetry.get("capture_pending", 0) / capture_capacity) * 100,
                6,
            )
        if "peak_scheduler_pending" in telemetry:
            recorded["peak_scheduler_usage_pct"] = round(
                (telemetry["peak_scheduler_pending"] / telemetry["pending_capacity"]) * 100,
                6,
            )
        comparison_capacity = telemetry.get("comparison_capacity", 0)
        if comparison_capacity > 0:
            comparison_used = telemetry.get("comparison_pending", 0) + telemetry.get("comparison_results", 0)
            recorded["comparison_usage_pct"] = round((comparison_used / comparison_capacity) * 100, 6)
        self._shadow_evaluation = recorded

    def record_shadow_evaluation_failure(self) -> None:
        if self._shadow_evaluation.get("enabled") is not True:
            raise ValueError("shadow evaluation telemetry is not enabled")
        self._shadow_evaluation["available"] = False
        self._shadow_evaluation["telemetry_failures"] = self._shadow_evaluation.get("telemetry_failures", 0) + 1

    def register_products(self, product_ids: list[str] | tuple[str, ...]) -> None:
        self.registered_products.update(product_ids)

    def retain_products(self, product_ids: tuple[str, ...]) -> None:
        retained = set(product_ids)
        self.registered_products.intersection_update(retained)
        self.product_last_event_at = {
            product_id: event_at
            for product_id, event_at in self.product_last_event_at.items()
            if product_id in retained
        }

    def record_message(
        self,
        message: ParsedProtocolMessage,
        *,
        received_at: datetime,
        shard_id: int | None = None,
        source_id: int = 0,
    ) -> tuple[str, ...]:
        self.messages_received += 1
        self.last_message_at = received_at
        if message.unknown:
            self.unknown_messages += 1
        if message.heartbeat:
            self.last_heartbeat_at = received_at
        product_ids = {
            event.product_id
            for event in (*message.trades, *message.tickers, *message.statuses)
        }
        for product_id in product_ids:
            self.product_last_event_at[product_id] = received_at
        sequence_gaps = self._record_sequence(message, shard_id=shard_id, source_id=source_id)
        if shard_id is not None and message.channel == "market_trades" and not sequence_gaps:
            source_key = (shard_id, source_id)
            requested = self._requested_products.get(source_key, set())
            self._confirmed_products.setdefault(source_key, set()).update(product_ids & requested)
        # A frame that reveals a sequence gap confirms nothing (either channel):
        # the gap's products must stay unconfirmed so the caller quarantines them.
        if shard_id is not None and message.channel == "subscriptions" and not sequence_gaps:
            source_key = (shard_id, source_id)
            requested = self._requested_products.get(source_key, set())
            acknowledged = set(dict(message.subscriptions).get("market_trades", ()))
            self._confirmed_products.setdefault(source_key, set()).update(acknowledged & requested)
        return sequence_gaps

    def record_raw_message(self, byte_count: int) -> None:
        if not isinstance(byte_count, int) or isinstance(byte_count, bool) or byte_count < 0:
            raise ValueError("stream raw message byte count must be a non-negative integer")
        self.bytes_received += byte_count

    def record_parse_failure(self) -> None:
        self.parse_failures += 1

    def record_connected(self, shard_id: int, product_count: int, *, source_id: int = 0) -> None:
        source = self._source_state(shard_id, source_id)
        source.update({"connected": True, "product_count": product_count})
        self._refresh_shard_state(shard_id)

    def record_disconnected(self, shard_id: int, *, source_id: int = 0) -> tuple[str, ...]:
        source_key = (shard_id, source_id)
        previously_confirmed = set(self._confirmed_products.get(source_key, set()))
        source = self._source_state(shard_id, source_id)
        source["connected"] = False
        self._requested_products.pop(source_key, None)
        self._confirmed_products.pop(source_key, None)
        self._last_sequence.pop(source_key, None)
        self._refresh_shard_state(shard_id)
        return self.products_without_confirmation(previously_confirmed)

    def record_subscription_requested(
        self,
        shard_id: int,
        product_ids: tuple[str, ...],
        *,
        source_id: int = 0,
    ) -> None:
        source = self._source_state(shard_id, source_id)
        products = set(product_ids)
        if source.get("connected") is not True:
            raise ValueError("stream shard must be connected before subscription is recorded")
        if not products or products - self.registered_products:
            raise ValueError("stream subscription products must be registered")
        if len(products) != source.get("product_count"):
            raise ValueError("stream subscription coverage does not match the shard plan")
        source_key = (shard_id, source_id)
        self._requested_products[source_key] = products
        self._confirmed_products[source_key] = set()

    def record_subscription_added(
        self,
        shard_id: int,
        product_ids: tuple[str, ...],
        *,
        source_id: int = 0,
    ) -> None:
        source = self._source_state(shard_id, source_id)
        products = set(product_ids)
        if source.get("connected") is not True:
            raise ValueError("stream shard must be connected before adding subscriptions")
        if not products or products - self.registered_products:
            raise ValueError("added stream subscription products must be registered")
        source_key = (shard_id, source_id)
        requested = self._requested_products.setdefault(source_key, set())
        requested.update(products)
        self._confirmed_products.setdefault(source_key, set())
        source["product_count"] = len(requested)
        self._refresh_shard_state(shard_id)

    def record_subscription_removed(
        self,
        shard_id: int,
        product_ids: tuple[str, ...],
        *,
        source_id: int = 0,
    ) -> None:
        removed = set(product_ids)
        source_key = (shard_id, source_id)
        requested = self._requested_products.setdefault(source_key, set())
        requested.difference_update(removed)
        self._confirmed_products.setdefault(source_key, set()).difference_update(removed)
        self._source_state(shard_id, source_id)["product_count"] = len(requested)
        self._refresh_shard_state(shard_id)

    def record_reconnect(self, shard_id: int, *, source_id: int = 0) -> None:
        self.reconnects += 1
        source = self._source_state(shard_id, source_id)
        source["reconnects"] += 1
        self._refresh_shard_state(shard_id)

    def products_without_confirmation(self, product_ids: Iterable[str]) -> tuple[str, ...]:
        confirmed = set().union(*self._confirmed_products.values()) if self._confirmed_products else set()
        return tuple(sorted(set(product_ids) - confirmed))

    def requested_products(self, shard_id: int, *, source_id: int = 0) -> tuple[str, ...]:
        return tuple(sorted(self._requested_products.get((shard_id, source_id), ())))

    def confirmed_products(self, shard_id: int, *, source_id: int = 0) -> tuple[str, ...]:
        return tuple(sorted(self._confirmed_products.get((shard_id, source_id), ())))

    def record_subscription_confirmed(
        self,
        shard_id: int,
        product_ids: tuple[str, ...],
        *,
        source_id: int = 0,
    ) -> None:
        source_key = (shard_id, source_id)
        products = set(product_ids)
        requested = self._requested_products.get(source_key, set())
        if not products or products - requested:
            raise ValueError("confirmed stream subscription products must be requested")
        self._confirmed_products.setdefault(source_key, set()).update(products)

    def _source_state(self, shard_id: int, source_id: int) -> dict[str, Any]:
        shard = self.shards.setdefault(shard_id, {"sources": {}})
        return shard["sources"].setdefault(
            str(source_id),
            {"connected": False, "product_count": 0, "reconnects": 0, "sequence_gaps": 0},
        )

    def _refresh_shard_state(self, shard_id: int) -> None:
        shard = self.shards[shard_id]
        sources = tuple(shard["sources"].values())
        shard.update({
            "connected": any(source["connected"] for source in sources),
            "product_count": max((source["product_count"] for source in sources), default=0),
            "reconnects": sum(source["reconnects"] for source in sources),
            "sequence_gaps": sum(source["sequence_gaps"] for source in sources),
        })

    def _record_sequence(
        self,
        message: ParsedProtocolMessage,
        *,
        shard_id: int | None,
        source_id: int,
    ) -> tuple[str, ...]:
        if shard_id is None or message.sequence_num is None:
            return ()
        source_key = (shard_id, source_id)
        previous = self._last_sequence.get(source_key)
        if previous is not None and message.sequence_num <= previous:
            self.out_of_order_messages += 1
            return ()
        gaps = ()
        if previous is not None and message.sequence_num > previous + 1:
            self.sequence_gaps += 1
            self._source_state(shard_id, source_id)["sequence_gaps"] += 1
            self._refresh_shard_state(shard_id)
            gaps = tuple(sorted(self._requested_products.get(source_key, set())))
            self._confirmed_products.setdefault(source_key, set()).difference_update(gaps)
        self._last_sequence[source_key] = message.sequence_num
        return gaps

    def snapshot(self, *, now: datetime | None = None) -> dict[str, Any]:
        checked_at = now or datetime.now(timezone.utc)
        products = {
            product_id: {"state": "warming", "last_event_at": None, "age_seconds": None}
            for product_id in sorted(self.registered_products)
        }
        for product_id, last_event_at in sorted(self.product_last_event_at.items()):
            age = max(0.0, (checked_at - last_event_at).total_seconds())
            products[product_id] = {
                "state": "stale" if age > self.stale_after_seconds else "healthy",
                "last_event_at": last_event_at.isoformat(),
                "age_seconds": round(age, 3),
            }
        requested_products = set().union(*self._requested_products.values()) if self._requested_products else set()
        active_products = set().union(*self._confirmed_products.values()) if self._confirmed_products else set()
        confirmation_counts = {
            product_id: sum(product_id in confirmed for confirmed in self._confirmed_products.values())
            for product_id in self.registered_products
        }
        redundant_products = {
            product_id for product_id, count in confirmation_counts.items()
            if count >= self.market_trade_sources
        }
        intended_count = len(self.registered_products)
        requested_count = len(requested_products & self.registered_products)
        active_count = len(active_products & self.registered_products)
        request_coverage_pct = round((requested_count / intended_count) * 100, 6) if intended_count else None
        coverage_pct = round((active_count / intended_count) * 100, 6) if intended_count else None
        redundant_count = len(redundant_products)
        redundant_coverage_pct = round((redundant_count / intended_count) * 100, 6) if intended_count else None
        alerts = []
        if intended_count and active_count != intended_count:
            alerts.append("subscription_coverage_incomplete")
        if self.market_trade_sources > 1 and intended_count and redundant_count != intended_count:
            alerts.append("subscription_redundancy_incomplete")
        if self._candle_builder.get("closed_dedup_capacity_evictions", 0) > 0:
            alerts.append("stream_dedup_capacity_exhausted")
        if self._candle_builder.get("checkpoint_failures", 0) > 0:
            alerts.append("stream_checkpoint_failures")
        if self._trade_replay["failed"] > 0:
            alerts.append("stream_trade_replay_failures")
        if (
            self._shadow_evaluation.get("route_usage_pct", 0) >= 80
            or self._shadow_evaluation.get("pending_usage_pct", 0) >= 80
            or self._shadow_evaluation.get("capture_pending_usage_pct", 0) >= 80
        ):
            alerts.append("shadow_evaluation_capacity_high")
        if self._shadow_evaluation.get("failures", 0) > 0:
            alerts.append("shadow_evaluation_failures")
        if (
            self._shadow_evaluation.get("commit_observer_failures", 0) > 0
            or self._shadow_evaluation.get("rest_comparison_overflowed", 0) > 0
        ):
            alerts.append("decision_comparison_failures")
        if self._shadow_evaluation.get("enabled") is True and self._shadow_evaluation.get("available") is not True:
            alerts.append("shadow_evaluation_telemetry_unavailable")
        if self._execution.get("active_routes", 0) < self._execution.get("target_routes", 0):
            alerts.append("stream_execution_routes_incomplete")
        if self._execution.get("target_routes", 0) and self._execution.get("renewal_running") is not True:
            alerts.append("stream_execution_renewal_stopped")
        if any(self._execution.get(field, 0) for field in (
            "activation_failures", "renewal_failures", "renewal_losses", "handback_failures",
        )):
            alerts.append("stream_execution_ownership_failures")
        if self._execution.get("enabled") is True and self._execution.get("available") is not True:
            alerts.append("stream_execution_telemetry_unavailable")
        if self._rest_budget is not None and self._rest_budget.get("cooldown_remaining_seconds", 0) > 0:
            alerts.append("stream_rest_rate_limited")
        if self._external_source is not None and self._external_source.get("blocked") is True:
            alerts.append("stream_external_feed_stale")
        document = {
            "shadow_mode": self.shadow_mode,
            "checked_at": checked_at.isoformat(),
            "messages_received": self.messages_received,
            "unknown_messages": self.unknown_messages,
            "parse_failures": self.parse_failures,
            "reconnects": self.reconnects,
            "bytes_received": self.bytes_received,
            "sequence_gaps": self.sequence_gaps,
            "out_of_order_messages": self.out_of_order_messages,
            "last_message_at": self.last_message_at.isoformat() if self.last_message_at else None,
            "last_heartbeat_at": self.last_heartbeat_at.isoformat() if self.last_heartbeat_at else None,
            "products": products,
            "shards": {str(shard_id): dict(state) for shard_id, state in sorted(self.shards.items())},
            "subscription": {
                "intended_products": intended_count,
                "requested_products": requested_count,
                "active_products": active_count,
                "request_coverage_pct": request_coverage_pct,
                "coverage_pct": coverage_pct,
                "market_trade_sources": self.market_trade_sources,
                "redundant_active_products": redundant_count,
                "redundant_coverage_pct": redundant_coverage_pct,
            },
            "candle_builder": dict(self._candle_builder),
            "shadow_evaluation": dict(self._shadow_evaluation),
            "execution": dict(self._execution),
            "rest_budget": dict(self._rest_budget) if self._rest_budget is not None else None,
            "canonical_finalizer": (
                dict(self._canonical_finalizer) if self._canonical_finalizer is not None else None
            ),
            "history": dict(self._history) if self._history is not None else None,
            "repair": dict(self._repair) if self._repair is not None else None,
            "checkpoint_incremental": (
                dict(self._checkpoint_incr) if self._checkpoint_incr is not None else None
            ),
            "trade_replay": dict(self._trade_replay),
            "warmup": dict(self._warmup) if self._warmup is not None else None,
            "alerts": alerts,
        }
        if self._external_source is not None:
            document["external_source"] = dict(self._external_source)
        return document

    async def publish(self, redis: Any, *, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError("health ttl_seconds must be positive")
        await redis.set(HEALTH_REDIS_KEY, json.dumps(self.snapshot(), separators=(",", ":")), ex=ttl_seconds)
