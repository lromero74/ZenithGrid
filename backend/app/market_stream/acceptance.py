"""Durable production-acceptance accounting for shadow stream ingestion."""

import json
import math
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.models import ClosedCandle, RestartGapBuckets, TradeEvent


ACCEPTANCE_REDIS_KEY = "zenith:market-stream:acceptance"
ACCEPTANCE_TTL_SECONDS = 15 * 24 * 60 * 60
ONE_MINUTE_SECONDS = 60
MIN_EVIDENCE_WINDOW_SECONDS = 6 * 60 * 60
MIN_EXPECTED_CLOSES = 100_000
MIN_PARITY_COMPARISONS = 10_000
MIN_DECISION_COMPARISONS = 10_000
MIN_PRODUCT_EXPECTED_CLOSES = 3
MIN_PRODUCT_SAMPLE_COVERAGE_PCT = 95.0


class StreamAcceptanceTracker:
    def __init__(
        self,
        *,
        allowed_lateness_seconds: float = 1,
        close_sla_seconds: float = 2,
        repair_sla_seconds: float = 300,
        continuity_gap_seconds: float = 30,
        restart_restore_max_age_seconds: float = 120,
        max_series: int = 5_000,
        max_pending: int = 25_000,
    ) -> None:
        limits = (
            close_sla_seconds,
            repair_sla_seconds,
            continuity_gap_seconds,
            restart_restore_max_age_seconds,
            max_series,
            max_pending,
        )
        if allowed_lateness_seconds < 0 or any(value <= 0 for value in limits):
            raise ValueError("acceptance limits must be positive and allowed lateness cannot be negative")
        self.allowed_lateness_seconds = allowed_lateness_seconds
        self.close_sla_seconds = close_sla_seconds
        self.repair_sla_seconds = repair_sla_seconds
        self.continuity_gap_seconds = continuity_gap_seconds
        self.restart_restore_max_age_seconds = restart_restore_max_age_seconds
        self.max_series = max_series
        self.max_pending = max_pending
        self._requirements: tuple[tuple[str, str], ...] = ()
        self._one_minute_products: tuple[str, ...] = ()
        self._next_bucket: dict[str, int] = {}
        self._product_expected_closes: dict[str, int] = {}
        self._pending_latency: dict[tuple[str, int], float | None] = {}
        self._gap_started_at: dict[tuple[str, str], datetime] = {}
        self._active_repair_sla_breaches: set[tuple[str, str]] = set()
        self._warming_series: set[tuple[str, str]] = set()
        self._readiness_observed = False
        self._last_trade_at: datetime | None = None
        self._window_started_at: datetime | None = None
        self._last_observed_at: datetime | None = None
        self._window_reset_reason: str | None = None
        self._window_reset_count = 0
        self._expected_closes = 0
        self._emitted_closes = 0
        self._missing_closes = 0
        self._on_time_closes = 0
        self._early_closes = 0
        self._dropped_pending_closes = 0
        self._repair_sla_breach_count = 0
        self._repaired_gap_count = 0
        self._restart_recovery_count = 0
        self._reconnect_recovery_count = 0
        self._coinbase_rate_limit_count = 0
        self._last_coinbase_rate_limit_at: datetime | None = None
        self._restart_recovery_pending = False
        self._restart_recovery_gap_series: set[tuple[str, str]] = set()
        self._restart_recovery_seen_buckets: set[tuple[str, str, int]] = set()
        self._restart_gap_capture_pending = False
        self._restart_boundary_buckets: set[tuple[str, int]] = set()
        self._restart_capture_next_bucket = False

    @property
    def window_started_at(self) -> datetime | None:
        return self._window_started_at

    def configure_series(
        self,
        requirements: dict[tuple[str, str], int],
        *,
        started_at: datetime,
        reset_reason: str = "series_configured",
    ) -> None:
        checked_at = _require_aware(started_at, "acceptance started_at")
        if not reset_reason:
            raise ValueError("acceptance reset reason cannot be empty")
        series = tuple(sorted(requirements))
        one_minute_products = tuple(sorted({
            product_id for product_id, timeframe in series if timeframe == "ONE_MINUTE"
        }))
        if not one_minute_products:
            raise ValueError("acceptance requires at least one one-minute series")
        if len(series) > self.max_series:
            raise ValueError("acceptance series exceed bounded capacity")
        configured = set(series)
        preserve_restart_attribution = reset_reason == "requirements_changed"
        restart_gap_series = self._restart_recovery_gap_series & configured
        restart_seen_buckets = {
            bucket_id
            for bucket_id in self._restart_recovery_seen_buckets
            if bucket_id[:2] in configured
        }
        self._requirements = series
        self._one_minute_products = one_minute_products
        self._product_expected_closes = {product_id: 0 for product_id in one_minute_products}
        self._warming_series = set()
        self._readiness_observed = False
        self._reset_window(checked_at, reason=reset_reason)
        if preserve_restart_attribution:
            self._restart_recovery_gap_series = restart_gap_series
            self._restart_recovery_seen_buckets = restart_seen_buckets

    def clear_series(self) -> None:
        self._requirements = ()
        self._one_minute_products = ()
        self._next_bucket.clear()
        self._product_expected_closes.clear()
        self._pending_latency.clear()
        self._gap_started_at.clear()
        self._active_repair_sla_breaches.clear()
        self._warming_series.clear()
        self._readiness_observed = False
        self._last_trade_at = None
        self._window_started_at = None
        self._last_observed_at = None
        self._window_reset_reason = "series_cleared"
        self._window_reset_count += 1
        self._expected_closes = 0
        self._emitted_closes = 0
        self._missing_closes = 0
        self._on_time_closes = 0
        self._early_closes = 0
        self._dropped_pending_closes = 0
        self._repair_sla_breach_count = 0
        self._repaired_gap_count = 0
        self._restart_recovery_count = 0
        self._reconnect_recovery_count = 0
        self._coinbase_rate_limit_count = 0
        self._last_coinbase_rate_limit_at = None
        self._restart_recovery_pending = False
        self._restart_recovery_gap_series.clear()
        self._restart_recovery_seen_buckets.clear()
        self._restart_gap_capture_pending = False
        self._restart_boundary_buckets.clear()
        self._restart_capture_next_bucket = False

    def record_reconnect_recovery(self) -> None:
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording reconnect recovery")
        self._reconnect_recovery_count += 1

    def record_coinbase_rate_limit(self, *, observed_at: datetime) -> None:
        checked_at = _require_aware(observed_at, "Coinbase rate-limit observation time")
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording Coinbase rate limits")
        self._reset_window(checked_at, preserve_recovery=True, reason="coinbase_rate_limit")
        self._coinbase_rate_limit_count += 1
        self._last_coinbase_rate_limit_at = checked_at

    def record_candles(self, candles: Iterable[ClosedCandle], *, published_at: datetime) -> int:
        checked_at = _require_aware(published_at, "acceptance candle publication time")
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording candles")
        added = 0
        completed_restart_boundary = False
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
            completed_restart_boundary = completed_restart_boundary or key in self._restart_boundary_buckets
            self._restart_boundary_buckets.discard(key)
            added += 1
        if completed_restart_boundary and self._restart_recovery_pending and not self._restart_boundary_buckets:
            self._restart_recovery_count += 1
            self._restart_recovery_pending = False
            self._restart_recovery_gap_series.clear()
            self._restart_recovery_seen_buckets.clear()
            self._restart_gap_capture_pending = False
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
                self._product_expected_closes[oldest[0]] += 1
                self._missing_closes += 1
                self._dropped_pending_closes += 1
            self._pending_latency[key] = None
            if self._restart_capture_next_bucket:
                self._restart_boundary_buckets.add(key)
                self._restart_capture_next_bucket = False
            if self._last_trade_at is None or trade.event_time > self._last_trade_at:
                self._last_trade_at = trade.event_time
            added += 1
        return added

    def observe(
        self,
        *,
        degraded_series: set[tuple[str, str]],
        warming_series: set[tuple[str, str]] | None = None,
        restart_recovery: tuple[RestartGapBuckets, bool] | None = None,
        now: datetime | None = None,
    ) -> bool:
        checked_at = _require_aware(now or datetime.now(timezone.utc), "acceptance observation time")
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before observation")
        configured = set(self._requirements)
        warming = (warming_series or set()) & configured
        degraded = degraded_series & configured
        restart_buckets, restart_quarantine_pending = restart_recovery or ({}, False)
        restart_buckets = {
            key: buckets
            for key, buckets in restart_buckets.items()
            if key in degraded and buckets
        }
        restart_degraded = set(restart_buckets)
        restart_bucket_ids = {
            (key[0], key[1], start)
            for key, buckets in restart_buckets.items()
            for start in buckets
        }
        was_warming = bool(self._warming_series)
        restart_exempt_before = set(self._restart_recovery_gap_series)
        restart_was_blocked = self._restart_recovery_pending and bool(
            self._warming_series
            or self._restart_recovery_gap_series
            or self._restart_gap_capture_pending
        )
        continuous = not warming and not was_warming
        reset_window = False
        if (
            self._last_observed_at is not None
            and (checked_at - self._last_observed_at).total_seconds() > self.continuity_gap_seconds
        ):
            self._reset_window(checked_at, reason="continuity_gap")
            continuous = False
            reset_window = True
        elif self._readiness_observed and bool(warming) != was_warming:
            self._reset_window(
                checked_at, preserve_recovery=True, reason="history_readiness_transition",
            )
            continuous = False
            reset_window = True

        self._restart_recovery_gap_series &= restart_degraded
        self._restart_recovery_gap_series.update(
            key
            for key, buckets in restart_buckets.items()
            if any(
                (key[0], key[1], start) not in self._restart_recovery_seen_buckets
                for start in buckets
            )
        )
        self._restart_recovery_seen_buckets.update(restart_bucket_ids)
        if self._restart_recovery_pending:
            if self._restart_gap_capture_pending and not restart_quarantine_pending:
                self._restart_gap_capture_pending = False
        newly_live_degraded = (
            restart_exempt_before - self._restart_recovery_gap_series
        ) & degraded
        for key in newly_live_degraded:
            self._gap_started_at[key] = checked_at
            self._active_repair_sla_breaches.discard(key)
        restart_blocked = self._restart_recovery_pending and bool(
            warming
            or self._restart_recovery_gap_series
            or self._restart_gap_capture_pending
        )
        if restart_was_blocked and not restart_blocked:
            if not reset_window:
                self._reset_window(
                    checked_at, preserve_recovery=True, reason="restart_ready_transition",
                )
            continuous = False
        if not restart_blocked and self._restart_recovery_pending and not self._restart_boundary_buckets:
            self._restart_capture_next_bucket = True
        self._warming_series = warming
        self._readiness_observed = True
        self._audit_closed_buckets(checked_at)
        repaired = set(self._gap_started_at) - degraded
        self._repaired_gap_count += len(repaired)
        for key in restart_exempt_before & repaired:
            self._gap_started_at.pop(key, None)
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
        sampled_products = sum(
            count >= MIN_PRODUCT_EXPECTED_CLOSES
            for count in self._product_expected_closes.values()
        )
        product_sample_coverage_pct = _ratio_pct(sampled_products, len(self._one_minute_products))
        gates = {
            "evidence_window": window_age >= MIN_EVIDENCE_WINDOW_SECONDS,
            "sample_volume": self._expected_closes >= MIN_EXPECTED_CLOSES,
            "product_sample_coverage_95": (
                product_sample_coverage_pct is not None
                and product_sample_coverage_pct >= MIN_PRODUCT_SAMPLE_COVERAGE_PCT
            ),
            "history_ready_100": self._readiness_observed and not self._warming_series,
            "availability_99_9": availability_pct is not None and availability_pct >= 99.9,
            "on_time_99_9": on_time_pct is not None and on_time_pct >= 99.9,
            "no_gap_over_repair_sla": self._repair_sla_breach_count == 0,
            "no_coinbase_throttling": (
                self._last_coinbase_rate_limit_at is None
                or self._last_coinbase_rate_limit_at <= self._window_started_at
            ),
        }
        return {
            "version": 4,
            "checked_at": checked_at.isoformat(),
            "window_started_at": self._window_started_at.isoformat() if self._window_started_at else None,
            "window_reset_reason": self._window_reset_reason,
            "window_reset_count": self._window_reset_count,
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
            "product_expected_closes": dict(sorted(self._product_expected_closes.items())),
            "sampled_product_count": sampled_products,
            "product_sample_coverage_pct": product_sample_coverage_pct,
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
            "restart_restore_max_age_seconds": self.restart_restore_max_age_seconds,
            "degraded_series_count": len(gap_ages),
            "oldest_degraded_age_seconds": round(max(gap_ages.values()), 3) if gap_ages else None,
            "repair_sla_breach_count": self._repair_sla_breach_count,
            "repaired_gap_count": self._repaired_gap_count,
            "restart_recovery_count": self._restart_recovery_count,
            "reconnect_recovery_count": self._reconnect_recovery_count,
            "coinbase_rate_limit_count": self._coinbase_rate_limit_count,
            "last_coinbase_rate_limit_at": (
                self._last_coinbase_rate_limit_at.isoformat() if self._last_coinbase_rate_limit_at else None
            ),
            "restart_recovery_pending": self._restart_recovery_pending,
            "restart_recovery_gap_count": len(self._restart_recovery_gap_series),
            "restart_recovery_gaps": [
                _serialize_series(key) for key in sorted(self._restart_recovery_gap_series)
            ],
            "restart_gap_capture_pending": self._restart_gap_capture_pending,
            "restart_recovery_boundary_pending_count": len(self._restart_boundary_buckets),
            "restart_capture_next_bucket": self._restart_capture_next_bucket,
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
            self.configure_series(
                requirements, started_at=checked_at, reset_reason="snapshot_missing",
            )
            return False
        payload = json.loads(raw)
        expected_series = [_serialize_series(key) for key in sorted(requirements)]
        last_observed_at = _parse_aware(payload.get("last_observed_at"), "last_observed_at")
        if payload.get("version") != 4 or payload.get("series") != expected_series:
            self.configure_series(
                requirements, started_at=checked_at, reset_reason="snapshot_incompatible",
            )
            return False
        observation_gap = (checked_at - last_observed_at).total_seconds() if last_observed_at else None
        if observation_gap is None or not 0 <= observation_gap <= self.restart_restore_max_age_seconds:
            self.configure_series(
                requirements, started_at=checked_at, reset_reason="snapshot_stale",
            )
            return False
        self.configure_series(
            requirements, started_at=checked_at, reset_reason="restart_restore_prepare",
        )
        self._restore_state(payload, checked_at=checked_at, last_observed_at=last_observed_at)
        self._reset_window(checked_at, preserve_recovery=True, reason="restart_restored")
        self._restart_recovery_pending = True
        self._restart_gap_capture_pending = True
        return True

    def _reset_window(
        self,
        started_at: datetime,
        *,
        preserve_recovery: bool = False,
        reason: str,
    ) -> None:
        recovery = (
            self._repaired_gap_count,
            self._restart_recovery_count,
            self._reconnect_recovery_count,
            self._restart_recovery_pending,
            set(self._restart_recovery_gap_series),
            set(self._restart_recovery_seen_buckets),
            self._restart_gap_capture_pending,
        )
        self._window_started_at = started_at
        self._window_reset_reason = reason
        self._window_reset_count += 1
        self._last_observed_at = None
        first_bucket = _next_full_bucket(started_at)
        self._next_bucket = {product_id: first_bucket for product_id in self._one_minute_products}
        self._product_expected_closes = {product_id: 0 for product_id in self._one_minute_products}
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
        self._repaired_gap_count = 0
        self._restart_recovery_count = 0
        self._reconnect_recovery_count = 0
        self._restart_recovery_pending = False
        self._restart_recovery_gap_series.clear()
        self._restart_recovery_seen_buckets.clear()
        self._restart_gap_capture_pending = False
        self._restart_boundary_buckets.clear()
        self._restart_capture_next_bucket = False
        if preserve_recovery:
            (
                self._repaired_gap_count,
                self._restart_recovery_count,
                self._reconnect_recovery_count,
                self._restart_recovery_pending,
                self._restart_recovery_gap_series,
                self._restart_recovery_seen_buckets,
                self._restart_gap_capture_pending,
            ) = recovery

    def _update_repair_breaches(self, checked_at: datetime) -> None:
        for key, started_at in self._gap_started_at.items():
            if key in self._restart_recovery_gap_series:
                continue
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
            self._product_expected_closes[product_id] += 1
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
        rate_limit_count = payload.get("coinbase_rate_limit_count", 0)
        if not isinstance(rate_limit_count, int) or isinstance(rate_limit_count, bool) or rate_limit_count < 0:
            raise ValueError("acceptance Coinbase rate-limit counter is invalid")
        last_rate_limit = _parse_aware(
            payload.get("last_coinbase_rate_limit_at"), "last_coinbase_rate_limit_at",
        )
        if last_rate_limit is not None and last_rate_limit > checked_at:
            raise ValueError("acceptance Coinbase rate-limit timestamp is invalid")
        if (rate_limit_count == 0) != (last_rate_limit is None):
            raise ValueError("acceptance Coinbase rate-limit state is inconsistent")
        self._coinbase_rate_limit_count = rate_limit_count
        self._last_coinbase_rate_limit_at = last_rate_limit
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
            "repaired_gap_count",
            "restart_recovery_count",
            "reconnect_recovery_count",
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
        self._repaired_gap_count = values["repaired_gap_count"]
        self._restart_recovery_count = values["restart_recovery_count"]
        self._reconnect_recovery_count = values["reconnect_recovery_count"]
        product_counts = payload.get("product_expected_closes")
        if not isinstance(product_counts, dict) or set(product_counts) != set(self._one_minute_products):
            raise ValueError("acceptance product close counters are invalid")
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in product_counts.values()):
            raise ValueError("acceptance product close counters are invalid")
        if sum(product_counts.values()) != self._expected_closes:
            raise ValueError("acceptance product close counters are inconsistent")
        self._product_expected_closes = dict(product_counts)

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
    candle_builder = health.get("candle_builder") if isinstance(health.get("candle_builder"), dict) else {}
    decision_evidence = (
        health.get("shadow_evaluation")
        if isinstance(health.get("shadow_evaluation"), dict)
        else {}
    )
    parity_series = parity.get("series") if isinstance(parity.get("series"), dict) else {}
    parity_match_pct = _parity_match_pct(parity)
    parity_totals = parity.get("totals") if isinstance(parity.get("totals"), dict) else {}
    comparable_values = [parity_totals.get(name) for name in ("match", "missing", "diverged")]
    parity_comparisons = (
        sum(comparable_values)
        if all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in comparable_values)
        else -1
    )
    required_series_count = parity.get("required_series_count")
    validated_series_count = parity.get("validated_series_count")
    required_series = parity.get("required_series")
    decision_fields = {
        name: decision_evidence.get(f"decision_evidence_{name}")
        for name in (
            "comparisons", "matches", "divergences", "input_mismatches",
            "config_mismatches", "prior_mismatches", "position_mismatches",
        )
    }
    valid_decision_fields = all(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in decision_fields.values()
    )
    decision_comparisons = decision_fields["matches"] + decision_fields["divergences"] if valid_decision_fields else -1
    decision_match_pct = (
        _ratio_pct(decision_fields["matches"], decision_comparisons)
        if decision_comparisons >= 0
        else None
    )
    context_mismatches = (
        sum(decision_fields[name] for name in (
            "input_mismatches", "config_mismatches", "prior_mismatches", "position_mismatches",
        ))
        if valid_decision_fields
        else -1
    )
    decision_evidence_valid = (
        valid_decision_fields
        and decision_fields["comparisons"] == decision_comparisons + context_mismatches
    )
    checks = {
        "acceptance_schema_v4": acceptance.get("version") == 4 and not isinstance(acceptance.get("version"), bool),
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
            and isinstance(acceptance.get("window_age_seconds"), (int, float))
            and not isinstance(acceptance.get("window_age_seconds"), bool)
            and acceptance["window_age_seconds"] >= MIN_EVIDENCE_WINDOW_SECONDS
        ),
        "sample_volume": (
            acceptance_gates.get("sample_volume") is True
            and isinstance(acceptance.get("expected_closes"), int)
            and not isinstance(acceptance.get("expected_closes"), bool)
            and acceptance["expected_closes"] >= MIN_EXPECTED_CLOSES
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
        "parity_sample_volume": parity_comparisons >= MIN_PARITY_COMPARISONS,
        "parity_evidence_generation": _same_evidence_generation(acceptance, parity),
        "parity_series_coverage_100": _valid_parity_series_coverage(
            parity_series,
            required_series,
            required_series_count,
            validated_series_count,
        ),
        "parity_match_99_9": parity_match_pct is not None and parity_match_pct >= 99.9,
        "no_parity_quarantine": bool(parity_series) and all(
            isinstance(state, dict) and state.get("quarantined") is not True
            for state in parity_series.values()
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
        "decision_sample_volume": decision_evidence_valid and decision_comparisons >= MIN_DECISION_COMPARISONS,
        "decision_context_identical": decision_evidence_valid and context_mismatches == 0,
        "decision_match_99_9": decision_match_pct is not None and decision_match_pct >= 99.9,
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
        "parity_comparisons": parity_comparisons,
        "decision_comparisons": decision_comparisons,
        "decision_match_pct": decision_match_pct,
        "checks": checks,
        "failed_checks": failed,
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


def _same_evidence_generation(acceptance: dict[str, Any], parity: dict[str, Any]) -> bool:
    if parity.get("evidence_version") != 1 or isinstance(parity.get("evidence_version"), bool):
        return False
    try:
        acceptance_start = _parse_aware(acceptance.get("window_started_at"), "window_started_at")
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
