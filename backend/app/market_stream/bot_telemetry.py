"""Bounded exact-account telemetry for per-bot streaming evaluation coverage."""

import asyncio
import json
import logging
import math
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.market_stream.evaluation_scheduler import ShadowEvaluationWork
from app.market_stream.shadow_state import ShadowEvaluationResult
from app.market_stream.subscriptions import StreamSubscriptionIndex
from app.redis_client import get_redis
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)
BOT_STREAM_TELEMETRY_TTL_SECONDS = 86_400
DEFAULT_ROLLING_PASSES = 60
MAX_TELEMETRY_BYTES = 32_768
PUBLISH_TIMEOUT_SECONDS = 1.0
PUBLISH_MAX_ATTEMPTS = 2
PUBLISH_FLUSH_WAVES = 2
PUBLISH_FLUSH_TIMEOUT_CAP_SECONDS = 30.0
PUBLISH_DEBOUNCE_SECONDS = 5.0
ALLOWED_DEGRADED_REASONS = {
    "warming", "disconnected", "stale_timeframe", "gap_repair", "product_offline",
    "category_excluded", "capacity_gated", "evaluation_failed", "policy_suppressed",
}
LATEST_FIELDS = {
    "candle_close", "eligible_pairs", "captured_pairs", "evaluated_pairs", "suppressed_pairs",
    "failed_pairs", "pending_pairs", "coverage_pct", "evaluation_latency_ms_p95",
    "evaluation_latency_ms_max", "degraded_reasons",
}
ROLLING_FIELDS = {
    "passes", "eligible_pair_events", "completed_pair_events", "evaluated_pair_events",
    "suppressed_pair_events", "failed_pair_events", "coverage_pct", "evaluation_latency_ms_p95",
    "evaluation_latency_ms_max", "degraded_reasons",
}


async def load_bot_stream_telemetry(
    account_id: int,
    bot_id: int,
    category_user_id: int,
) -> dict[str, Any] | None:
    """Read an exact-account bot snapshot without making telemetry availability user-facing fatal."""
    try:
        return await StreamBotTelemetryStore(await get_redis()).read_bot_stream_telemetry(
            account_id,
            bot_id,
            category_user_id,
        )
    except Exception:
        logger.debug(
            "Stream bot telemetry read failed for account=%s bot=%s",
            account_id,
            bot_id,
            exc_info=True,
        )
        return None


@dataclass
class _PassState:
    candle_close: int
    eligible_pairs: int
    captured_products: set[str] = field(default_factory=set)
    outcomes: dict[str, tuple[str, float | None, str | None]] = field(default_factory=dict)


class StreamBotTelemetryStore:
    """Persist and validate product-free stream telemetry under an exact account key."""

    def __init__(self, redis: Any, *, ttl_seconds: int = BOT_STREAM_TELEMETRY_TTL_SECONDS) -> None:
        if not callable(getattr(redis, "get", None)) or not callable(getattr(redis, "set", None)):
            raise ValueError("stream bot telemetry requires Redis get/set support")
        if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or ttl_seconds <= 0:
            raise ValueError("stream bot telemetry TTL must be a positive integer")
        self.redis = redis
        self.ttl_seconds = ttl_seconds

    async def publish_bot_stream_telemetry(self, payload: dict[str, Any]) -> None:
        account_id, bot_id, category_user_id = self._validate_payload(payload)
        encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True, allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_TELEMETRY_BYTES:
            raise ValueError("stream bot telemetry exceeds its size bound")
        await self.redis.set(
            self._key(account_id, bot_id),
            encoded,
            ex=self.ttl_seconds,
        )

    async def read_bot_stream_telemetry(
        self,
        account_id: int,
        bot_id: int,
        category_user_id: int,
    ) -> dict[str, Any] | None:
        self._require_identity(account_id, "account_id")
        self._require_identity(bot_id, "bot_id")
        self._require_identity(category_user_id, "category_user_id")
        raw = await self.redis.get(self._key(account_id, bot_id))
        if not raw:
            return None
        try:
            if not isinstance(raw, (str, bytes, bytearray)):
                raise ValueError("stream bot telemetry Redis value must be encoded JSON")
            raw_size = len(raw.encode("utf-8")) if isinstance(raw, str) else len(raw)
            if raw_size > MAX_TELEMETRY_BYTES:
                raise ValueError("stream bot telemetry exceeds its size bound")
            payload = json.loads(raw)
            stored_scope = self._validate_payload(payload)
        except (TypeError, ValueError, json.JSONDecodeError):
            logger.warning("Ignoring malformed stream bot telemetry for account=%s bot=%s", account_id, bot_id)
            return None
        if stored_scope != (account_id, bot_id, category_user_id):
            return None
        return payload

    @staticmethod
    def _key(account_id: int, bot_id: int) -> str:
        return f"zenith:market-stream:bot-telemetry:account:{account_id}:bot:{bot_id}"

    @classmethod
    def _validated_scope(cls, payload: dict[str, Any]) -> tuple[int, int, int]:
        if not isinstance(payload, dict):
            raise ValueError("stream bot telemetry payload must be an object")
        values = tuple(payload.get(field) for field in ("account_id", "bot_id", "category_user_id"))
        for scope_field, value in zip(("account_id", "bot_id", "category_user_id"), values):
            cls._require_identity(value, scope_field)
        return values

    @classmethod
    def _validate_payload(cls, payload: dict[str, Any]) -> tuple[int, int, int]:
        scope = cls._validated_scope(payload)
        if set(payload) != {"account_id", "bot_id", "category_user_id", "latest", "rolling", "updated_at"}:
            raise ValueError("stream bot telemetry fields are invalid")
        cls._validate_timestamp(payload["updated_at"], "updated_at")
        cls._validate_pass(payload["latest"])
        cls._validate_rolling(payload["rolling"])
        return scope

    @classmethod
    def _validate_pass(cls, payload: Any) -> None:
        if not isinstance(payload, dict) or set(payload) != LATEST_FIELDS:
            raise ValueError("stream bot latest telemetry fields are invalid")
        cls._validate_timestamp(payload["candle_close"], "candle_close")
        integer_fields = (
            "eligible_pairs", "captured_pairs", "evaluated_pairs", "suppressed_pairs",
            "failed_pairs", "pending_pairs",
        )
        for field_name in integer_fields:
            cls._validate_metric(payload[field_name], field_name, integer=True)
        completed = payload["evaluated_pairs"] + payload["suppressed_pairs"] + payload["failed_pairs"]
        if completed + payload["pending_pairs"] != payload["eligible_pairs"]:
            raise ValueError("stream bot latest telemetry outcomes are inconsistent")
        if payload["captured_pairs"] > payload["eligible_pairs"]:
            raise ValueError("stream bot latest captured pairs exceed eligible pairs")
        cls._validate_percentage(payload["coverage_pct"])
        cls._validate_latencies(payload)
        cls._validate_reasons(payload["degraded_reasons"])

    @classmethod
    def _validate_rolling(cls, payload: Any) -> None:
        if not isinstance(payload, dict) or set(payload) != ROLLING_FIELDS:
            raise ValueError("stream bot rolling telemetry fields are invalid")
        for field_name in (
            "passes", "eligible_pair_events", "completed_pair_events", "evaluated_pair_events",
            "suppressed_pair_events", "failed_pair_events",
        ):
            cls._validate_metric(payload[field_name], field_name, integer=True)
        if not 1 <= payload["passes"] <= DEFAULT_ROLLING_PASSES:
            raise ValueError("stream bot rolling pass count is invalid")
        completed = (
            payload["evaluated_pair_events"]
            + payload["suppressed_pair_events"]
            + payload["failed_pair_events"]
        )
        if completed != payload["completed_pair_events"] or completed > payload["eligible_pair_events"]:
            raise ValueError("stream bot rolling telemetry outcomes are inconsistent")
        cls._validate_percentage(payload["coverage_pct"])
        cls._validate_latencies(payload)
        cls._validate_reasons(payload["degraded_reasons"])

    @staticmethod
    def _validate_reasons(payload: Any) -> None:
        if not isinstance(payload, dict) or set(payload) - ALLOWED_DEGRADED_REASONS:
            raise ValueError("stream bot telemetry degraded reasons are invalid")
        for value in payload.values():
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError("stream bot telemetry degraded reason counts are invalid")

    @staticmethod
    def _validate_timestamp(value: Any, field_name: str) -> None:
        if not isinstance(value, str):
            raise ValueError(f"stream bot telemetry {field_name} must be a timestamp")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"stream bot telemetry {field_name} must be a timestamp") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"stream bot telemetry {field_name} must be timezone-aware")

    @staticmethod
    def _validate_metric(value: Any, field_name: str, *, integer: bool = False) -> None:
        expected = int if integer else (int, float)
        if not isinstance(value, expected) or isinstance(value, bool) or value < 0:
            raise ValueError(f"stream bot telemetry {field_name} is invalid")
        if not integer and not math.isfinite(value):
            raise ValueError(f"stream bot telemetry {field_name} must be finite")

    @classmethod
    def _validate_percentage(cls, value: Any) -> None:
        if value is None:
            return
        cls._validate_metric(value, "coverage_pct")
        if value > 100:
            raise ValueError("stream bot telemetry coverage exceeds 100 percent")

    @classmethod
    def _validate_latencies(cls, payload: dict[str, Any]) -> None:
        p95 = payload["evaluation_latency_ms_p95"]
        maximum = payload["evaluation_latency_ms_max"]
        if (p95 is None) != (maximum is None):
            raise ValueError("stream bot telemetry latency fields are inconsistent")
        if p95 is None:
            return
        cls._validate_metric(p95, "evaluation_latency_ms_p95")
        cls._validate_metric(maximum, "evaluation_latency_ms_max")
        if p95 > maximum:
            raise ValueError("stream bot telemetry p95 latency exceeds maximum")

    @staticmethod
    def _require_identity(value: Any, field: str) -> None:
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"stream bot telemetry {field} must be a positive integer")


class StreamBotTelemetryTracker:
    """Aggregate bounded latest and rolling per-bot close evaluation coverage."""

    def __init__(
        self,
        store: StreamBotTelemetryStore,
        subscription_index: StreamSubscriptionIndex,
        *,
        rolling_passes: int = DEFAULT_ROLLING_PASSES,
        publish_debounce_seconds: float = PUBLISH_DEBOUNCE_SECONDS,
    ) -> None:
        if not isinstance(store, StreamBotTelemetryStore):
            raise ValueError("stream bot telemetry tracker requires a store")
        if not isinstance(subscription_index, StreamSubscriptionIndex):
            raise ValueError("stream bot telemetry tracker requires a subscription index")
        if (
            not isinstance(rolling_passes, int)
            or isinstance(rolling_passes, bool)
            or not 1 <= rolling_passes <= DEFAULT_ROLLING_PASSES
        ):
            raise ValueError("stream bot telemetry rolling pass count must be within its bound")
        if (
            not isinstance(publish_debounce_seconds, (int, float))
            or isinstance(publish_debounce_seconds, bool)
            or not math.isfinite(publish_debounce_seconds)
            or publish_debounce_seconds < 0
        ):
            raise ValueError("stream bot telemetry publish debounce must be non-negative")
        self.store = store
        self.subscription_index = subscription_index
        self.rolling_passes = rolling_passes
        self.publish_debounce_seconds = float(publish_debounce_seconds)
        self._passes: dict[tuple[int, int, int], deque[_PassState]] = {}
        self._dirty: set[tuple[int, int, int]] = set()
        self._publish_event = asyncio.Event()
        self._flush_event = asyncio.Event()
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self._publisher_task: asyncio.Task | None = None
        self._publishing_scope: tuple[int, int, int] | None = None
        self._retrying: set[tuple[int, int, int]] = set()
        self.publish_retries = 0
        self.publish_failures = 0

    async def start(self) -> bool:
        if self._publisher_task is not None and not self._publisher_task.done():
            return False
        self._publisher_task = asyncio.create_task(self._run_publisher(), name="stream-bot-telemetry")
        if self._dirty:
            self._publish_event.set()
        return True

    async def stop(self) -> None:
        task = self._publisher_task
        if task is None:
            return
        if task.done():
            self._publisher_task = None
        if self._dirty or not self._idle_event.is_set():
            failures_before_flush = self.publish_failures
            try:
                await self.flush()
            except asyncio.TimeoutError:
                unpublished_scopes = set(self._dirty)
                if self._publishing_scope is not None:
                    unpublished_scopes.add(self._publishing_scope)
                self._dirty.clear()
                self._retrying.difference_update(unpublished_scopes)
                if unpublished_scopes:
                    self.publish_failures += len(unpublished_scopes)
                elif self.publish_failures == failures_before_flush:
                    self.publish_failures += 1
                logger.warning(
                    "Timed out flushing stream bot telemetry during shutdown; "
                    "counted %d unpublished exact-account scopes",
                    len(unpublished_scopes),
                )
        task = self._publisher_task
        self._publisher_task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._idle_event.set()

    async def flush(self) -> None:
        if self._publisher_task is None or self._publisher_task.done():
            await self.start()
        if self._dirty or not self._idle_event.is_set():
            self._flush_event.set()
            self._publish_event.set()
        scope_count = max(1, len(self.subscription_index.subscriptions))
        calculated_timeout = (
            PUBLISH_TIMEOUT_SECONDS
            * PUBLISH_MAX_ATTEMPTS
            * PUBLISH_FLUSH_WAVES
            * scope_count
        ) + 0.1
        await asyncio.wait_for(
            self._idle_event.wait(),
            timeout=min(calculated_timeout, PUBLISH_FLUSH_TIMEOUT_CAP_SECONDS),
        )

    def replace_subscription_index(self, subscription_index: StreamSubscriptionIndex) -> None:
        if not isinstance(subscription_index, StreamSubscriptionIndex):
            raise ValueError("stream bot telemetry subscription index is invalid")
        self.subscription_index = subscription_index
        active = {
            (item.account_id, item.bot_id, item.category_user_id)
            for item in subscription_index.subscriptions
        }
        self._passes = {scope: states for scope, states in self._passes.items() if scope in active}
        self._dirty.intersection_update(active)
        self._retrying.intersection_update(active)

    async def record_capture(self, work: ShadowEvaluationWork) -> None:
        await self.record_captures((work,))

    async def record_captures(self, works: tuple[ShadowEvaluationWork, ...]) -> None:
        for work in works:
            if not isinstance(work, ShadowEvaluationWork):
                raise ValueError("stream bot telemetry capture work is invalid")
            state = self._state_for(work)
            if state is None:
                continue
            state.captured_products.add(work.snapshot.product_id)
            self._mark_dirty(work)

    async def record_waiting(self, work: ShadowEvaluationWork) -> None:
        """Expose blocked history without claiming capture, evaluation, or completion."""
        if not isinstance(work, ShadowEvaluationWork) or work.snapshot.ready:
            raise ValueError("stream bot waiting telemetry requires a blocked snapshot")
        state = self._state_for(work)
        if state is None:
            return
        previous = state.outcomes.get(work.snapshot.product_id)
        if previous is not None and previous[0] != "waiting":
            return
        reason = self._degraded_reason(",".join(work.snapshot.blocked_reasons))
        state.outcomes[work.snapshot.product_id] = ("waiting", None, reason)
        self._mark_dirty(work)

    async def record_result(self, work: ShadowEvaluationWork, result: ShadowEvaluationResult) -> None:
        if result.route != work.shadow_route or result.candle_start != work.trigger_start:
            raise ValueError("stream bot telemetry result does not match work")
        state = self._state_for(work)
        if state is None:
            return
        close_at = datetime.fromtimestamp(work.snapshot.as_of_end, tz=timezone.utc)
        latency_ms = max(0.0, (result.evaluated_at - close_at).total_seconds() * 1000)
        if result.status == "evaluated":
            outcome, reason = "evaluated", None
        elif result.status == "error":
            outcome, reason = "failed", "evaluation_failed"
        else:
            outcome, reason = "suppressed", self._degraded_reason(result.reason)
        state.outcomes[work.snapshot.product_id] = (outcome, latency_ms, reason)
        self._mark_dirty(work)

    async def record_terminal(self, work: ShadowEvaluationWork, outcome: str) -> None:
        if outcome not in {"completed", "deduplicated", "stale", "failed"}:
            raise ValueError("stream bot telemetry terminal outcome is invalid")
        if outcome in {"completed", "deduplicated"}:
            return
        state = self._state_for(work)
        if state is None:
            return
        reason = "stale_timeframe" if outcome == "stale" else "evaluation_failed"
        state.outcomes[work.snapshot.product_id] = ("failed", None, reason)
        self._mark_dirty(work)

    def snapshot_for_bot(self, account_id: int, bot_id: int, category_user_id: int) -> dict[str, Any] | None:
        scope = (account_id, bot_id, category_user_id)
        states = self._passes.get(scope)
        if not states:
            return None
        return {
            "account_id": account_id,
            "bot_id": bot_id,
            "category_user_id": category_user_id,
            "latest": self._pass_snapshot(states[-1]),
            "rolling": self._rolling_snapshot(states),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def _state_for(self, work: ShadowEvaluationWork) -> _PassState | None:
        subscription = self.subscription_index.subscription_for_bot(work.subscription.bot_id)
        if subscription != work.subscription:
            return None
        scope = (subscription.account_id, subscription.bot_id, subscription.category_user_id)
        states = self._passes.setdefault(scope, deque(maxlen=self.rolling_passes))
        close = work.snapshot.as_of_end
        for state in reversed(states):
            if state.candle_close == close:
                return state
        if states and close < states[-1].candle_close:
            return None
        if not states:
            states.append(_PassState(close, self._eligible_pairs(subscription, close)))
        elif close > states[-1].candle_close:
            states.append(_PassState(close, self._eligible_pairs(subscription, close)))
        return states[-1]

    def _mark_dirty(self, work: ShadowEvaluationWork) -> None:
        scope = (work.subscription.account_id, work.subscription.bot_id, work.subscription.category_user_id)
        self._dirty.add(scope)
        self._idle_event.clear()
        self._publish_event.set()

    async def _run_publisher(self) -> None:
        while True:
            await self._publish_event.wait()
            self._publish_event.clear()
            if self.publish_debounce_seconds and not self._flush_event.is_set() and not self._retrying:
                try:
                    await asyncio.wait_for(
                        self._flush_event.wait(),
                        timeout=self.publish_debounce_seconds,
                    )
                except asyncio.TimeoutError:
                    pass
            flush_requested = self._flush_event.is_set()
            self._flush_event.clear()
            scopes = tuple(sorted(self._dirty))
            for scope in scopes:
                self._dirty.discard(scope)
                self._publishing_scope = scope
                try:
                    for attempt in range(PUBLISH_MAX_ATTEMPTS):
                        if attempt:
                            self._dirty.discard(scope)
                        payload = self.snapshot_for_bot(*scope)
                        if payload is None:
                            self._retrying.discard(scope)
                            break
                        if attempt or scope in self._retrying:
                            self.publish_retries += 1
                        try:
                            await asyncio.wait_for(
                                self.store.publish_bot_stream_telemetry(payload),
                                timeout=PUBLISH_TIMEOUT_SECONDS,
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            if attempt + 1 < PUBLISH_MAX_ATTEMPTS:
                                logger.warning(
                                    "Stream bot telemetry publish delayed for account=%s bot=%s; "
                                    "retrying once if the scope remains active",
                                    scope[0],
                                    scope[1],
                                    exc_info=True,
                                )
                                continue
                            active_subscription = self.subscription_index.subscription_for_bot(scope[1])
                            active_scope = (
                                active_subscription.account_id,
                                active_subscription.bot_id,
                                active_subscription.category_user_id,
                            ) if active_subscription is not None else None
                            if active_scope != scope:
                                self._dirty.discard(scope)
                                self._retrying.discard(scope)
                                break
                            if isinstance(exc, TimeoutError) and not flush_requested and active_scope == scope:
                                self._dirty.add(scope)
                                self._retrying.add(scope)
                                logger.warning(
                                    "Stream bot telemetry publish still delayed for account=%s bot=%s; "
                                    "retaining the newest snapshot for a later retry wave",
                                    scope[0],
                                    scope[1],
                                )
                                break
                            self.publish_failures += 1
                            self._retrying.discard(scope)
                            logger.warning(
                                "Stream bot telemetry publish failed for account=%s bot=%s",
                                scope[0],
                                scope[1],
                                exc_info=True,
                            )
                        else:
                            self._retrying.discard(scope)
                        break
                finally:
                    self._publishing_scope = None
            if self._dirty:
                self._publish_event.set()
            else:
                self._flush_event.clear()
                self._idle_event.set()

    @staticmethod
    def _eligible_pairs(subscription: Any, candle_close: int) -> int:
        fastest_by_product: dict[str, int] = {}
        for product_id, timeframe, _lookback in subscription.evaluation_requirements:
            interval = TIMEFRAME_MAP[timeframe]
            fastest_by_product[product_id] = min(fastest_by_product.get(product_id, interval), interval)
        return sum(candle_close % interval == 0 for interval in fastest_by_product.values())

    @classmethod
    def _pass_snapshot(cls, state: _PassState) -> dict[str, Any]:
        counts = Counter(outcome for outcome, _latency, _reason in state.outcomes.values())
        latencies = sorted(
            latency
            for _outcome, latency, _reason in state.outcomes.values()
            if latency is not None
        )
        reasons = Counter(
            reason
            for _outcome, _latency, reason in state.outcomes.values()
            if reason is not None
        )
        completed = counts["evaluated"] + counts["suppressed"] + counts["failed"]
        return {
            "candle_close": datetime.fromtimestamp(state.candle_close, tz=timezone.utc).isoformat(),
            "eligible_pairs": state.eligible_pairs,
            "captured_pairs": len(state.captured_products),
            "evaluated_pairs": counts["evaluated"],
            "suppressed_pairs": counts["suppressed"],
            "failed_pairs": counts["failed"],
            "pending_pairs": max(0, state.eligible_pairs - completed),
            "coverage_pct": cls._percentage(completed, state.eligible_pairs),
            "evaluation_latency_ms_p95": cls._percentile_95(latencies),
            "evaluation_latency_ms_max": round(max(latencies), 3) if latencies else None,
            "degraded_reasons": dict(sorted(reasons.items())),
        }

    @classmethod
    def _rolling_snapshot(cls, states: deque[_PassState]) -> dict[str, Any]:
        snapshots = [cls._pass_snapshot(state) for state in states]
        eligible = sum(item["eligible_pairs"] for item in snapshots)
        evaluated = sum(item["evaluated_pairs"] for item in snapshots)
        suppressed = sum(item["suppressed_pairs"] for item in snapshots)
        failed = sum(item["failed_pairs"] for item in snapshots)
        reasons = Counter()
        latencies = []
        for state, snapshot in zip(states, snapshots):
            reasons.update(snapshot["degraded_reasons"])
            latencies.extend(
                latency
                for _outcome, latency, _reason in state.outcomes.values()
                if latency is not None
            )
        completed = evaluated + suppressed + failed
        return {
            "passes": len(states),
            "eligible_pair_events": eligible,
            "completed_pair_events": completed,
            "evaluated_pair_events": evaluated,
            "suppressed_pair_events": suppressed,
            "failed_pair_events": failed,
            "coverage_pct": cls._percentage(completed, eligible),
            "evaluation_latency_ms_p95": cls._percentile_95(sorted(latencies)),
            "evaluation_latency_ms_max": round(max(latencies), 3) if latencies else None,
            "degraded_reasons": dict(sorted(reasons.items())),
        }

    @staticmethod
    def _percentage(numerator: int, denominator: int) -> float | None:
        return round((numerator / denominator) * 100, 2) if denominator else None

    @staticmethod
    def _percentile_95(values: list[float]) -> float | None:
        if not values:
            return None
        return round(values[max(0, math.ceil(len(values) * 0.95) - 1)], 3)

    @staticmethod
    def _degraded_reason(reason: str) -> str:
        normalized = reason.lower()
        if "category" in normalized:
            return "category_excluded"
        if "capacity" in normalized or "rebalancer" in normalized or "cooldown" in normalized:
            return "capacity_gated"
        if "no longer listed" in normalized or "listed-product" in normalized:
            return "product_offline"
        if "warming" in normalized or "incomplete" in normalized or "insufficient_history" in normalized:
            return "warming"
        if "gap" in normalized:
            return "gap_repair"
        if "stale" in normalized or "requirements" in normalized or "latest_closed_bucket_missing" in normalized:
            return "stale_timeframe"
        if "disconnected" in normalized:
            return "disconnected"
        return "policy_suppressed"
