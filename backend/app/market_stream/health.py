"""In-process health accounting and bounded Redis publication for market streams."""

import json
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


class StreamHealthTracker:
    def __init__(
        self,
        *,
        stale_after_seconds: int,
        shadow_mode: bool,
        shadow_evaluation_enabled: bool = False,
        execution_enabled: bool = False,
    ) -> None:
        self.stale_after_seconds = stale_after_seconds
        self.shadow_mode = shadow_mode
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
        self._requested_products: dict[int, set[str]] = {}
        self._confirmed_products: dict[int, set[str]] = {}
        self._last_sequence: dict[int, int] = {}
        self._shadow_evaluation: dict[str, Any] = {
            "enabled": shadow_evaluation_enabled,
            "available": not shadow_evaluation_enabled,
        }
        self._execution: dict[str, Any] = {
            "enabled": execution_enabled,
            "available": not execution_enabled,
        }
        self._rest_budget: dict[str, Any] | None = None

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
        expected_owners = {"repair", "parity"}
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

    def record_execution(self, telemetry: dict[str, Any]) -> None:
        required = {
            "enabled", "target_routes", "active_routes", "renewal_running",
            "activation_failures", "renewal_failures", "renewal_losses", "handback_failures",
        }
        if not isinstance(telemetry, dict) or set(telemetry) != required:
            raise ValueError("stream execution telemetry is invalid")
        if telemetry["enabled"] is not True or not isinstance(telemetry["renewal_running"], bool):
            raise ValueError("stream execution telemetry state is invalid")
        for field in required - {"enabled", "renewal_running"}:
            value = telemetry[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("stream execution telemetry counters must be non-negative integers")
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
            "failed", "timed_out", "overflowed", "stale", "capture_failures",
            "commit_observer_failures", "terminal_acknowledgement_failures", "terminal_recovery_pending",
            "decision_comparisons", "decision_matches", "decision_divergences",
            "input_mismatches", "config_mismatches", "prior_mismatches", "position_mismatches",
            "rest_comparison_accepted", "rest_comparison_completed", "rest_comparison_failed",
            "rest_comparison_overflowed",
            "comparison_pending", "comparison_results", "comparison_capacity",
            "rest_comparison_not_comparable", "stream_comparison_recorded",
            "stream_comparison_not_comparable", "rest_comparison_rejected",
        }
        if not isinstance(telemetry, dict) or not required.issubset(telemetry):
            raise ValueError("shadow evaluation telemetry is incomplete")
        if telemetry["enabled"] is not True:
            raise ValueError("active shadow evaluation telemetry must be enabled")
        for field in (allowed - {"enabled"}) & telemetry.keys():
            value = telemetry[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("shadow evaluation telemetry counters must be non-negative integers")
        if telemetry["route_capacity"] <= 0 or telemetry["pending_capacity"] <= 0:
            raise ValueError("shadow evaluation telemetry capacities must be positive")
        if (
            telemetry["routes"] > telemetry["route_capacity"]
            or telemetry["pending"] > telemetry["pending_capacity"]
            or telemetry.get("peak_scheduler_pending", 0) > telemetry["pending_capacity"]
        ):
            raise ValueError("shadow evaluation telemetry exceeds configured capacity")
        recorded = {field: telemetry[field] for field in allowed if field in telemetry}
        recorded["available"] = True
        recorded["telemetry_failures"] = self._shadow_evaluation.get("telemetry_failures", 0)
        recorded["route_usage_pct"] = round((telemetry["routes"] / telemetry["route_capacity"]) * 100, 6)
        recorded["pending_usage_pct"] = round((telemetry["pending"] / telemetry["pending_capacity"]) * 100, 6)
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
        sequence_gaps = self._record_sequence(message, shard_id=shard_id)
        if shard_id is not None and message.channel == "market_trades":
            requested = self._requested_products.get(shard_id, set())
            self._confirmed_products.setdefault(shard_id, set()).update(product_ids & requested)
        if shard_id is not None and message.channel == "subscriptions":
            requested = self._requested_products.get(shard_id, set())
            acknowledged = set(dict(message.subscriptions).get("market_trades", ()))
            self._confirmed_products.setdefault(shard_id, set()).update(acknowledged & requested)
        return sequence_gaps

    def record_raw_message(self, byte_count: int) -> None:
        if not isinstance(byte_count, int) or isinstance(byte_count, bool) or byte_count < 0:
            raise ValueError("stream raw message byte count must be a non-negative integer")
        self.bytes_received += byte_count

    def record_parse_failure(self) -> None:
        self.parse_failures += 1

    def record_connected(self, shard_id: int, product_count: int) -> None:
        state = self.shards.setdefault(shard_id, {"reconnects": 0, "sequence_gaps": 0})
        state.update({"connected": True, "product_count": product_count})

    def record_disconnected(self, shard_id: int) -> None:
        state = self.shards.setdefault(shard_id, {"reconnects": 0})
        state["connected"] = False
        self._requested_products.pop(shard_id, None)
        self._confirmed_products.pop(shard_id, None)
        self._last_sequence.pop(shard_id, None)

    def record_subscription_requested(self, shard_id: int, product_ids: tuple[str, ...]) -> None:
        state = self.shards.get(shard_id)
        products = set(product_ids)
        if state is None or state.get("connected") is not True:
            raise ValueError("stream shard must be connected before subscription is recorded")
        if not products or products - self.registered_products:
            raise ValueError("stream subscription products must be registered")
        if len(products) != state.get("product_count"):
            raise ValueError("stream subscription coverage does not match the shard plan")
        self._requested_products[shard_id] = products
        self._confirmed_products[shard_id] = set()

    def record_subscription_added(self, shard_id: int, product_ids: tuple[str, ...]) -> None:
        state = self.shards.get(shard_id)
        products = set(product_ids)
        if state is None or state.get("connected") is not True:
            raise ValueError("stream shard must be connected before adding subscriptions")
        if not products or products - self.registered_products:
            raise ValueError("added stream subscription products must be registered")
        requested = self._requested_products.setdefault(shard_id, set())
        requested.update(products)
        self._confirmed_products.setdefault(shard_id, set())
        state["product_count"] = len(requested)

    def record_subscription_removed(self, shard_id: int, product_ids: tuple[str, ...]) -> None:
        removed = set(product_ids)
        requested = self._requested_products.setdefault(shard_id, set())
        requested.difference_update(removed)
        self._confirmed_products.setdefault(shard_id, set()).difference_update(removed)
        state = self.shards.get(shard_id)
        if state is not None:
            state["product_count"] = len(requested)

    def record_reconnect(self, shard_id: int) -> None:
        self.reconnects += 1
        state = self.shards.setdefault(
            shard_id,
            {"connected": False, "product_count": 0, "reconnects": 0, "sequence_gaps": 0},
        )
        state["reconnects"] += 1

    def _record_sequence(
        self,
        message: ParsedProtocolMessage,
        *,
        shard_id: int | None,
    ) -> tuple[str, ...]:
        if shard_id is None or message.sequence_num is None:
            return ()
        previous = self._last_sequence.get(shard_id)
        if previous is not None and message.sequence_num <= previous:
            self.out_of_order_messages += 1
            return ()
        gaps = ()
        if previous is not None and message.sequence_num > previous + 1:
            self.sequence_gaps += 1
            self.shards[shard_id]["sequence_gaps"] += 1
            gaps = tuple(sorted(self._requested_products.get(shard_id, set())))
        self._last_sequence[shard_id] = message.sequence_num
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
        intended_count = len(self.registered_products)
        requested_count = len(requested_products & self.registered_products)
        active_count = len(active_products & self.registered_products)
        request_coverage_pct = round((requested_count / intended_count) * 100, 6) if intended_count else None
        coverage_pct = round((active_count / intended_count) * 100, 6) if intended_count else None
        alerts = []
        if intended_count and active_count != intended_count:
            alerts.append("subscription_coverage_incomplete")
        if (
            self._shadow_evaluation.get("route_usage_pct", 0) >= 80
            or self._shadow_evaluation.get("pending_usage_pct", 0) >= 80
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
        return {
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
            },
            "shadow_evaluation": dict(self._shadow_evaluation),
            "execution": dict(self._execution),
            "rest_budget": dict(self._rest_budget) if self._rest_budget is not None else None,
            "alerts": alerts,
        }

    async def publish(self, redis: Any, *, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError("health ttl_seconds must be positive")
        await redis.set(HEALTH_REDIS_KEY, json.dumps(self.snapshot(), separators=(",", ":")), ex=ttl_seconds)
