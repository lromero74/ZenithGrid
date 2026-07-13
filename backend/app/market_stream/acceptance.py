"""Durable production-acceptance accounting for shadow stream ingestion."""

import json
import math
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.models import ClosedCandle, TradeEvent


ACCEPTANCE_REDIS_KEY = "zenith:market-stream:acceptance"
ACCEPTANCE_TTL_SECONDS = 15 * 24 * 60 * 60
ONE_MINUTE_SECONDS = 60
SEVEN_DAYS_SECONDS = 7 * 24 * 60 * 60


class StreamAcceptanceTracker:
    def __init__(
        self,
        *,
        allowed_lateness_seconds: float = 1,
        close_sla_seconds: float = 2,
        repair_sla_seconds: float = 300,
        continuity_gap_seconds: float = 30,
        max_series: int = 5_000,
        max_pending: int = 25_000,
    ) -> None:
        limits = (
            close_sla_seconds,
            repair_sla_seconds,
            continuity_gap_seconds,
            max_series,
            max_pending,
        )
        if allowed_lateness_seconds < 0 or any(value <= 0 for value in limits):
            raise ValueError("acceptance limits must be positive and allowed lateness cannot be negative")
        self.allowed_lateness_seconds = allowed_lateness_seconds
        self.close_sla_seconds = close_sla_seconds
        self.repair_sla_seconds = repair_sla_seconds
        self.continuity_gap_seconds = continuity_gap_seconds
        self.max_series = max_series
        self.max_pending = max_pending
        self._requirements: tuple[tuple[str, str], ...] = ()
        self._one_minute_products: tuple[str, ...] = ()
        self._next_bucket: dict[str, int] = {}
        self._pending_latency: dict[tuple[str, int], float | None] = {}
        self._gap_started_at: dict[tuple[str, str], datetime] = {}
        self._active_repair_sla_breaches: set[tuple[str, str]] = set()
        self._warming_series: set[tuple[str, str]] = set()
        self._readiness_observed = False
        self._last_trade_at: datetime | None = None
        self._window_started_at: datetime | None = None
        self._last_observed_at: datetime | None = None
        self._expected_closes = 0
        self._emitted_closes = 0
        self._missing_closes = 0
        self._on_time_closes = 0
        self._early_closes = 0
        self._dropped_pending_closes = 0
        self._repair_sla_breach_count = 0

    def configure_series(
        self,
        requirements: dict[tuple[str, str], int],
        *,
        started_at: datetime,
    ) -> None:
        checked_at = _require_aware(started_at, "acceptance started_at")
        series = tuple(sorted(requirements))
        one_minute_products = tuple(sorted({
            product_id for product_id, timeframe in series if timeframe == "ONE_MINUTE"
        }))
        if not one_minute_products:
            raise ValueError("acceptance requires at least one one-minute series")
        if len(series) > self.max_series:
            raise ValueError("acceptance series exceed bounded capacity")
        self._requirements = series
        self._one_minute_products = one_minute_products
        self._warming_series = set()
        self._readiness_observed = False
        self._reset_window(checked_at)

    def clear_series(self) -> None:
        self._requirements = ()
        self._one_minute_products = ()
        self._next_bucket.clear()
        self._pending_latency.clear()
        self._gap_started_at.clear()
        self._active_repair_sla_breaches.clear()
        self._warming_series.clear()
        self._readiness_observed = False
        self._last_trade_at = None
        self._window_started_at = None
        self._last_observed_at = None
        self._expected_closes = 0
        self._emitted_closes = 0
        self._missing_closes = 0
        self._on_time_closes = 0
        self._early_closes = 0
        self._dropped_pending_closes = 0
        self._repair_sla_breach_count = 0

    def record_candles(self, candles: Iterable[ClosedCandle], *, published_at: datetime) -> int:
        checked_at = _require_aware(published_at, "acceptance candle publication time")
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording candles")
        added = 0
        for candle in candles:
            if candle.timeframe != "ONE_MINUTE" or candle.product_id not in self._next_bucket:
                continue
            if candle.start < self._next_bucket[candle.product_id]:
                continue
            key = (candle.product_id, candle.start)
            if key not in self._pending_latency or self._pending_latency[key] is not None:
                continue
            close_at = datetime.fromtimestamp(candle.start + ONE_MINUTE_SECONDS, tz=timezone.utc)
            self._pending_latency[key] = (checked_at - close_at).total_seconds()
            added += 1
        return added

    def record_trades(self, trades: Iterable[TradeEvent]) -> int:
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording trades")
        added = 0
        for trade in trades:
            if trade.product_id not in self._next_bucket:
                continue
            start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
            if start < self._next_bucket[trade.product_id]:
                continue
            key = (trade.product_id, start)
            if key in self._pending_latency:
                continue
            if len(self._pending_latency) >= self.max_pending:
                oldest = min(self._pending_latency, key=lambda pending: (pending[1], pending[0]))
                self._pending_latency.pop(oldest)
                self._expected_closes += 1
                self._missing_closes += 1
                self._dropped_pending_closes += 1
            self._pending_latency[key] = None
            if self._last_trade_at is None or trade.event_time > self._last_trade_at:
                self._last_trade_at = trade.event_time
            added += 1
        return added

    def observe(
        self,
        *,
        degraded_series: set[tuple[str, str]],
        warming_series: set[tuple[str, str]] | None = None,
        now: datetime | None = None,
    ) -> bool:
        checked_at = _require_aware(now or datetime.now(timezone.utc), "acceptance observation time")
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before observation")
        configured = set(self._requirements)
        warming = (warming_series or set()) & configured
        continuous = not warming and not self._warming_series
        if warming or (self._readiness_observed and self._warming_series):
            self._reset_window(checked_at)
        elif (
            self._last_observed_at is not None
            and (checked_at - self._last_observed_at).total_seconds() > self.continuity_gap_seconds
        ):
            self._reset_window(checked_at)
            continuous = False
        self._warming_series = warming
        self._readiness_observed = True
        self._audit_closed_buckets(checked_at)
        degraded = degraded_series & configured
        for key in degraded:
            self._gap_started_at.setdefault(key, checked_at)
        self._update_repair_breaches(checked_at)
        self._active_repair_sla_breaches &= degraded
        self._gap_started_at = {
            key: started_at
            for key, started_at in self._gap_started_at.items()
            if key in degraded
        }
        self._last_observed_at = checked_at
        return continuous

    def snapshot(self, *, now: datetime | None = None) -> dict[str, Any]:
        checked_at = _require_aware(now or datetime.now(timezone.utc), "acceptance snapshot time")
        self._update_repair_breaches(checked_at)
        window_age = (
            max(0.0, (checked_at - self._window_started_at).total_seconds())
            if self._window_started_at is not None
            else 0.0
        )
        gap_ages = {
            _serialize_series(key): max(0.0, (checked_at - started_at).total_seconds())
            for key, started_at in self._gap_started_at.items()
        }
        availability_pct = _ratio_pct(self._emitted_closes, self._expected_closes)
        on_time_pct = _ratio_pct(self._on_time_closes, self._emitted_closes)
        gates = {
            "seven_day_window": window_age >= SEVEN_DAYS_SECONDS,
            "history_ready_100": self._readiness_observed and not self._warming_series,
            "availability_99_9": availability_pct is not None and availability_pct >= 99.9,
            "on_time_99_9": on_time_pct is not None and on_time_pct >= 99.9,
            "no_gap_over_repair_sla": self._repair_sla_breach_count == 0,
        }
        return {
            "version": 2,
            "checked_at": checked_at.isoformat(),
            "window_started_at": self._window_started_at.isoformat() if self._window_started_at else None,
            "last_observed_at": self._last_observed_at.isoformat() if self._last_observed_at else None,
            "last_trade_at": self._last_trade_at.isoformat() if self._last_trade_at else None,
            "window_age_seconds": round(window_age, 3),
            "series": [_serialize_series(key) for key in self._requirements],
            "eligible_one_minute_series": len(self._one_minute_products),
            "warming_series_count": len(self._warming_series),
            "warming_series": [_serialize_series(key) for key in sorted(self._warming_series)],
            "readiness_observed": self._readiness_observed,
            "next_bucket": dict(self._next_bucket),
            "pending_latency": {
                _serialize_bucket(key): latency
                for key, latency in sorted(self._pending_latency.items())
            },
            "expected_closes": self._expected_closes,
            "emitted_closes": self._emitted_closes,
            "missing_closes": self._missing_closes,
            "on_time_closes": self._on_time_closes,
            "early_closes": self._early_closes,
            "pending_closes": len(self._pending_latency),
            "dropped_pending_closes": self._dropped_pending_closes,
            "availability_pct": availability_pct,
            "on_time_pct": on_time_pct,
            "close_sla_seconds": self.close_sla_seconds,
            "repair_sla_seconds": self.repair_sla_seconds,
            "degraded_series_count": len(gap_ages),
            "oldest_degraded_age_seconds": round(max(gap_ages.values()), 3) if gap_ages else None,
            "repair_sla_breach_count": self._repair_sla_breach_count,
            "active_repair_sla_breach_count": len(self._active_repair_sla_breaches),
            "degraded_series": dict(sorted(gap_ages.items())[:100]),
            "gap_started_at": {
                _serialize_series(key): started_at.isoformat()
                for key, started_at in self._gap_started_at.items()
            },
            "active_repair_sla_breaches": [
                _serialize_series(key) for key in sorted(self._active_repair_sla_breaches)
            ],
            "gates": gates,
        }

    async def publish(self, redis: Any, *, ttl_seconds: int, now: datetime | None = None) -> None:
        if ttl_seconds <= 0:
            raise ValueError("acceptance snapshot TTL must be positive")
        payload = json.dumps(self.snapshot(now=now), separators=(",", ":"))
        await redis.set(ACCEPTANCE_REDIS_KEY, payload, ex=ttl_seconds)

    async def restore_snapshot(
        self,
        redis: Any,
        requirements: dict[tuple[str, str], int],
        *,
        now: datetime | None = None,
    ) -> bool:
        checked_at = _require_aware(now or datetime.now(timezone.utc), "acceptance restore time")
        raw = await redis.get(ACCEPTANCE_REDIS_KEY)
        if not raw:
            self.configure_series(requirements, started_at=checked_at)
            return False
        payload = json.loads(raw)
        expected_series = [_serialize_series(key) for key in sorted(requirements)]
        last_observed_at = _parse_aware(payload.get("last_observed_at"), "last_observed_at")
        if payload.get("version") != 2 or payload.get("series") != expected_series:
            self.configure_series(requirements, started_at=checked_at)
            return False
        observation_gap = (checked_at - last_observed_at).total_seconds() if last_observed_at else None
        if observation_gap is None or not 0 <= observation_gap <= self.continuity_gap_seconds:
            self.configure_series(requirements, started_at=checked_at)
            return False
        self.configure_series(requirements, started_at=checked_at)
        self._restore_state(payload, checked_at=checked_at, last_observed_at=last_observed_at)
        return True

    def _reset_window(self, started_at: datetime) -> None:
        self._window_started_at = started_at
        self._last_observed_at = None
        first_bucket = _next_full_bucket(started_at)
        self._next_bucket = {product_id: first_bucket for product_id in self._one_minute_products}
        self._pending_latency.clear()
        self._last_trade_at = None
        self._gap_started_at.clear()
        self._active_repair_sla_breaches.clear()
        self._expected_closes = 0
        self._emitted_closes = 0
        self._missing_closes = 0
        self._on_time_closes = 0
        self._early_closes = 0
        self._dropped_pending_closes = 0
        self._repair_sla_breach_count = 0

    def _update_repair_breaches(self, checked_at: datetime) -> None:
        for key, started_at in self._gap_started_at.items():
            age = (checked_at - started_at).total_seconds()
            if age > self.repair_sla_seconds and key not in self._active_repair_sla_breaches:
                self._active_repair_sla_breaches.add(key)
                self._repair_sla_breach_count += 1

    def _audit_closed_buckets(self, checked_at: datetime) -> None:
        deadline = checked_at.timestamp() - ONE_MINUTE_SECONDS - self.allowed_lateness_seconds
        last_due_bucket = math.floor(deadline / ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
        due = sorted(key for key in self._pending_latency if key[1] <= last_due_bucket)
        for product_id, start in due:
            latency = self._pending_latency.pop((product_id, start))
            self._expected_closes += 1
            if latency is None:
                self._missing_closes += 1
            else:
                self._emitted_closes += 1
                if latency < 0:
                    self._early_closes += 1
                elif latency <= self.close_sla_seconds:
                    self._on_time_closes += 1
            self._next_bucket[product_id] = max(self._next_bucket[product_id], start + ONE_MINUTE_SECONDS)

    def _restore_state(
        self,
        payload: dict[str, Any],
        *,
        checked_at: datetime,
        last_observed_at: datetime,
    ) -> None:
        window_started_at = _parse_aware(payload.get("window_started_at"), "window_started_at")
        if window_started_at is None or window_started_at > last_observed_at:
            raise ValueError("acceptance window timestamp is invalid")
        next_bucket = payload.get("next_bucket")
        if not isinstance(next_bucket, dict) or set(next_bucket) != set(self._one_minute_products):
            raise ValueError("acceptance next-bucket state is invalid")
        if any(not isinstance(start, int) or isinstance(start, bool) for start in next_bucket.values()):
            raise ValueError("acceptance next-bucket state is invalid")
        restored_buckets = dict(next_bucket)
        if any(start < 0 or start % ONE_MINUTE_SECONDS for start in restored_buckets.values()):
            raise ValueError("acceptance next-bucket state is misaligned")
        self._window_started_at = window_started_at
        self._last_observed_at = last_observed_at
        self._next_bucket = restored_buckets
        self._pending_latency = self._restore_pending_latency(payload)
        raw_warming = payload.get("warming_series")
        if not isinstance(raw_warming, list):
            raise ValueError("acceptance warming state is invalid")
        self._warming_series = {_deserialize_series(value) for value in raw_warming}
        if len(self._warming_series) != len(raw_warming) or self._warming_series - set(self._requirements):
            raise ValueError("acceptance warming state is invalid")
        if not isinstance(payload.get("readiness_observed"), bool):
            raise ValueError("acceptance readiness state is invalid")
        self._readiness_observed = payload["readiness_observed"]
        last_trade_at = _parse_aware(payload.get("last_trade_at"), "last_trade_at")
        if last_trade_at is not None and last_trade_at > checked_at:
            raise ValueError("acceptance last trade timestamp is invalid")
        self._last_trade_at = last_trade_at
        self._restore_counters(payload)
        self._gap_started_at = self._restore_gaps(payload, checked_at=checked_at)
        self._active_repair_sla_breaches = self._restore_active_breaches(payload)

    def _restore_pending_latency(self, payload: dict[str, Any]) -> dict[tuple[str, int], float | None]:
        raw_pending = payload.get("pending_latency")
        if not isinstance(raw_pending, dict) or len(raw_pending) > self.max_pending:
            raise ValueError("acceptance pending latency state is invalid")
        restored = {}
        for serialized, latency in raw_pending.items():
            key = _deserialize_bucket(serialized)
            if key[0] not in self._next_bucket or key[1] < self._next_bucket[key[0]]:
                raise ValueError("acceptance pending latency state is invalid")
            if latency is not None and (not isinstance(latency, (int, float)) or isinstance(latency, bool)):
                raise ValueError("acceptance pending latency state is invalid")
            restored[key] = float(latency) if latency is not None else None
        return restored

    def _restore_counters(self, payload: dict[str, Any]) -> None:
        fields = (
            "expected_closes",
            "emitted_closes",
            "missing_closes",
            "on_time_closes",
            "early_closes",
            "dropped_pending_closes",
            "repair_sla_breach_count",
        )
        values = {}
        for field in fields:
            value = payload.get(field)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"acceptance counter {field} is invalid")
            values[field] = value
        if values["emitted_closes"] + values["missing_closes"] != values["expected_closes"]:
            raise ValueError("acceptance close counters are inconsistent")
        if values["on_time_closes"] + values["early_closes"] > values["emitted_closes"]:
            raise ValueError("acceptance latency counters are inconsistent")
        self._expected_closes = values["expected_closes"]
        self._emitted_closes = values["emitted_closes"]
        self._missing_closes = values["missing_closes"]
        self._on_time_closes = values["on_time_closes"]
        self._early_closes = values["early_closes"]
        self._dropped_pending_closes = values["dropped_pending_closes"]
        self._repair_sla_breach_count = values["repair_sla_breach_count"]

    def _restore_gaps(self, payload: dict[str, Any], *, checked_at: datetime) -> dict[tuple[str, str], datetime]:
        raw_gaps = payload.get("gap_started_at", {})
        if not isinstance(raw_gaps, dict):
            raise ValueError("acceptance gap state is invalid")
        configured = set(self._requirements)
        restored = {}
        for serialized, value in raw_gaps.items():
            key = _deserialize_series(serialized)
            started_at = _parse_aware(value, "gap_started_at")
            if key not in configured or started_at is None or started_at > checked_at:
                raise ValueError("acceptance gap state is invalid")
            restored[key] = started_at
        return restored

    def _restore_active_breaches(self, payload: dict[str, Any]) -> set[tuple[str, str]]:
        raw_breaches = payload.get("active_repair_sla_breaches")
        if not isinstance(raw_breaches, list):
            raise ValueError("acceptance active repair breaches are invalid")
        restored = {_deserialize_series(value) for value in raw_breaches}
        if len(restored) != len(raw_breaches) or restored - set(self._gap_started_at):
            raise ValueError("acceptance active repair breaches are invalid")
        if len(restored) > self._repair_sla_breach_count:
            raise ValueError("acceptance repair breach counters are inconsistent")
        return restored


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
    parity_series = parity.get("series") if isinstance(parity.get("series"), dict) else {}
    parity_match_pct = _parity_match_pct(parity)
    checks = {
        "health_fresh": _is_fresh(health.get("checked_at"), checked_at, 30),
        "acceptance_fresh": _is_fresh(acceptance.get("last_observed_at"), checked_at, 30),
        "candle_progress_fresh": _is_fresh(acceptance.get("last_trade_at"), checked_at, 300),
        "parity_fresh": _is_fresh(parity.get("checked_at"), checked_at, 180),
        "parity_comparison_fresh": _is_fresh(parity.get("last_comparison_at"), checked_at, 180),
        "shadow_mode": health.get("shadow_mode") is True,
        "heartbeat_fresh": _is_fresh(health.get("last_heartbeat_at"), checked_at, 30),
        "subscription_coverage_100": subscription.get("coverage_pct") == 100.0,
        "all_shards_connected": bool(shards) and all(
            isinstance(state, dict) and state.get("connected") is True
            for state in shards.values()
        ),
        "seven_day_window": acceptance_gates.get("seven_day_window") is True,
        "history_ready_100": acceptance_gates.get("history_ready_100") is True,
        "availability_99_9": acceptance_gates.get("availability_99_9") is True,
        "on_time_99_9": acceptance_gates.get("on_time_99_9") is True,
        "no_gap_over_repair_sla": acceptance_gates.get("no_gap_over_repair_sla") is True,
        "parity_match_99_9": parity_match_pct is not None and parity_match_pct >= 99.9,
        "no_parity_quarantine": bool(parity_series) and all(
            isinstance(state, dict) and state.get("quarantined") is not True
            for state in parity_series.values()
        ),
        "parity_capacity_available": parity.get("capacity_exhausted") is False,
        "resource_budget_reviewed": resource_budget_approved is True,
    }
    automated_checks = {
        name: passed for name, passed in checks.items() if name != "resource_budget_reviewed"
    }
    failed = [name for name, passed in checks.items() if not passed]
    return {
        "checked_at": checked_at.isoformat(),
        "automated_gates_pass": all(automated_checks.values()),
        "ready_for_phase_4": all(checks.values()),
        "parity_match_pct": parity_match_pct,
        "checks": checks,
        "failed_checks": failed,
    }


def _next_full_bucket(started_at: datetime) -> int:
    return math.ceil(started_at.timestamp() / ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS


def _serialize_series(key: tuple[str, str]) -> str:
    return f"{key[0]}|{key[1]}"


def _serialize_bucket(key: tuple[str, int]) -> str:
    return f"{key[0]}|{key[1]}"


def _deserialize_bucket(value: Any) -> tuple[str, int]:
    if not isinstance(value, str) or "|" not in value:
        raise ValueError("acceptance pending latency state is invalid")
    product_id, raw_start = value.rsplit("|", 1)
    try:
        start = int(raw_start)
    except ValueError as exc:
        raise ValueError("acceptance pending latency state is invalid") from exc
    if not product_id or start < 0 or start % ONE_MINUTE_SECONDS:
        raise ValueError("acceptance pending latency state is invalid")
    return product_id, start


def _deserialize_series(value: Any) -> tuple[str, str]:
    if not isinstance(value, str) or "|" not in value:
        raise ValueError("acceptance series key is invalid")
    product_id, timeframe = value.rsplit("|", 1)
    if not product_id or not timeframe:
        raise ValueError("acceptance series key is invalid")
    return product_id, timeframe


def _parse_aware(value: Any, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"acceptance {field} timestamp is invalid")
    return _require_aware(datetime.fromisoformat(value), f"acceptance {field}")


def _require_aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value


def _ratio_pct(numerator: int, denominator: int) -> float | None:
    return round((numerator / denominator) * 100, 6) if denominator else None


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
