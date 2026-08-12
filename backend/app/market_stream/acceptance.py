"""Durable production-acceptance accounting for shadow stream ingestion."""

import json
import math
from datetime import datetime, timezone
from typing import Any, Iterable

from app.market_stream.models import ClosedCandle, RestartGapBuckets, TradeEvent
from app.market_stream.acceptance_targets import (
    MIN_EVIDENCE_WINDOW_SECONDS,
    ONE_MINUTE_SECONDS,
    required_decision_comparisons,
    required_evidence_closes,
)


ACCEPTANCE_REDIS_KEY = "zenith:market-stream:acceptance"
ACCEPTANCE_SCHEMA_VERSION = 15
ACCEPTANCE_TTL_SECONDS = 15 * 24 * 60 * 60
MIN_PRODUCT_EXPECTED_CLOSES = 30
MIN_PRODUCT_SAMPLE_COVERAGE_PCT = 95.0


class StreamAcceptanceTracker:
    def __init__(
        self,
        *,
        allowed_lateness_seconds: float = 1.5,
        close_sla_seconds: float = 2,
        repair_sla_seconds: float = 300,
        continuity_gap_seconds: float = 30,
        restart_restore_max_age_seconds: float = 120,
        max_series: int = 5_000,
        max_pending: int = 25_000,
        canonical_requests_per_minute: int = 48,
    ) -> None:
        limits = (
            close_sla_seconds,
            repair_sla_seconds,
            continuity_gap_seconds,
            restart_restore_max_age_seconds,
            max_series,
            max_pending,
            canonical_requests_per_minute,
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
        self.canonical_requests_per_minute = canonical_requests_per_minute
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
        self._canonical_finalized_closes = 0
        self._canonical_skipped_closes = 0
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
        self._capture_initial_evidence_restart_gaps = False
        self._initial_evidence_restart_bucket_ids: set[tuple[str, str, int]] = set()
        self._reconnect_quarantined_products: set[str] = set()
        self._evidence_accrued_seconds = 0.0
        self._accrual_resumed_at: datetime | None = None
        self._evidence_started_at: datetime | None = None
        self._breached_series: set[tuple[str, str]] = set()
        self._series_retention_count = 0

    @property
    def window_started_at(self) -> datetime | None:
        return self._window_started_at

    @property
    def evidence_started_at(self) -> datetime | None:
        """Return when this generation first became fully ready to accrue evidence."""
        return self._evidence_started_at

    @property
    def has_pending_restart_boundary(self) -> bool:
        """Whether a canonical close can complete the post-restart recovery proof."""
        return bool(self._restart_boundary_buckets)

    @property
    def initial_restart_backlog_pending(self) -> bool:
        """Whether a fresh cohort is still collecting bounded startup restart state."""
        return self._capture_initial_evidence_restart_gaps

    @property
    def restart_recovery_pending(self) -> bool:
        """Whether a managed process restart is still awaiting bounded repair proof."""
        return self._restart_recovery_pending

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
        self._reconnect_quarantined_products.clear()
        self._warming_series = set()
        self._readiness_observed = False
        self._reset_window(checked_at, reason=reset_reason)
        self._capture_initial_evidence_restart_gaps = reset_reason == "evidence_generation_changed"
        if preserve_restart_attribution:
            self._restart_recovery_gap_series = restart_gap_series
            self._restart_recovery_seen_buckets = restart_seen_buckets

    def set_initial_restart_backlog(
        self,
        restart_recovery: tuple[RestartGapBuckets, bool],
    ) -> None:
        """Exempt exact restart buckets restored before a fresh cohort begins.

        This is intentionally an explicit post-restore handoff from the candle
        pipeline. If startup does not provide it, restart gaps remain live and
        block the cohort rather than being inferred from a later observation.
        """
        restart_buckets, _restart_quarantine_pending = restart_recovery
        configured = set(self._requirements)
        initial_bucket_ids = {
            (product_id, timeframe, bucket_start)
            for (product_id, timeframe), bucket_starts in restart_buckets.items()
            if (product_id, timeframe) in configured
            for bucket_start in bucket_starts
        }
        self.record_initial_restart_buckets(initial_bucket_ids)

    def record_initial_restart_buckets(
        self,
        bucket_ids: Iterable[tuple[str, str, int]],
    ) -> None:
        """Record exact first-live startup buckets excluded from fresh evidence.

        The first non-snapshot trade for a newly started product can arrive after
        its socket becomes active. Its partial minute is intentionally quarantined
        by the supervisor, so it must retain the same startup exemption as the
        restored restart backlog even when the socket baseline has already sealed.
        Only that explicit startup handoff may call this method; reconnect gaps
        continue through normal fail-closed recovery accounting.
        """
        configured = set(self._requirements)
        initial_bucket_ids = {
            (product_id, timeframe, bucket_start)
            for product_id, timeframe, bucket_start in bucket_ids
            if (product_id, timeframe) in configured
        }
        if not initial_bucket_ids:
            return
        self._initial_evidence_restart_bucket_ids.update(initial_bucket_ids)
        for product_id, timeframe, _bucket_start in initial_bucket_ids:
            key = (product_id, timeframe)
            self._restart_recovery_gap_series.discard(key)
            self._gap_started_at.pop(key, None)
            self._active_repair_sla_breaches.discard(key)

    def seal_initial_restart_backlog(self) -> None:
        """End the bounded startup baseline; later restart gaps remain live."""
        self._capture_initial_evidence_restart_gaps = False

    def retain_series(
        self,
        requirements: dict[tuple[str, str], int],
        *,
        observed_at: datetime,
    ) -> None:
        """Adopt a changed requirement cohort without resetting the evidence window.

        Surviving series keep every accumulated sample and proof; departed
        series' per-series state (gaps, breach latches, warming, restart
        attribution) is pruned; added one-minute products start at the next
        full bucket so they cannot contribute false missing closes. Genuine
        discontinuities (continuity gaps, Coinbase throttling, restarts)
        still reset the window through their existing paths.
        """
        checked_at = _require_aware(observed_at, "acceptance retention time")
        if self._window_started_at is None:
            self.configure_series(requirements, started_at=checked_at)
            return
        series = tuple(sorted(requirements))
        one_minute_products = tuple(sorted({
            product_id for product_id, timeframe in series if timeframe == "ONE_MINUTE"
        }))
        if not one_minute_products:
            raise ValueError("acceptance requires at least one one-minute series")
        if len(series) > self.max_series:
            raise ValueError("acceptance series exceed bounded capacity")
        configured = set(series)
        products = set(one_minute_products)
        self._requirements = series
        self._one_minute_products = one_minute_products
        first_bucket = _next_full_bucket(checked_at)
        self._next_bucket = {
            product_id: self._next_bucket.get(product_id, first_bucket)
            for product_id in one_minute_products
        }
        self._product_expected_closes = {
            product_id: self._product_expected_closes.get(product_id, 0)
            for product_id in one_minute_products
        }
        self._pending_latency = {
            key: latency for key, latency in self._pending_latency.items() if key[0] in products
        }
        self._restart_boundary_buckets = {
            key for key in self._restart_boundary_buckets if key[0] in products
        }
        self._gap_started_at = {
            key: started_at for key, started_at in self._gap_started_at.items() if key in configured
        }
        self._active_repair_sla_breaches &= configured
        self._breached_series &= configured
        self._warming_series &= configured
        self._reconnect_quarantined_products &= products
        self._restart_recovery_gap_series &= configured
        self._restart_recovery_seen_buckets = {
            bucket_id for bucket_id in self._restart_recovery_seen_buckets
            if bucket_id[:2] in configured
        }
        self._series_retention_count += 1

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
        self._canonical_finalized_closes = 0
        self._canonical_skipped_closes = 0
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
        self._capture_initial_evidence_restart_gaps = False
        self._initial_evidence_restart_bucket_ids.clear()
        self._reconnect_quarantined_products.clear()
        self._evidence_accrued_seconds = 0.0
        self._accrual_resumed_at = None
        self._evidence_started_at = None
        self._breached_series.clear()
        self._series_retention_count = 0

    def begin_reconnect_recovery(
        self,
        product_ids: Iterable[str],
        *,
        observed_at: datetime,
    ) -> None:
        checked_at = _require_aware(observed_at, "reconnect recovery observation time")
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before reconnect recovery")
        products = set(product_ids) & set(self._one_minute_products)
        if not products:
            return
        self._pending_latency = {
            key: latency for key, latency in self._pending_latency.items() if key[0] not in products
        }
        first_bucket = _next_full_bucket(checked_at)
        for product_id in products:
            self._next_bucket[product_id] = max(self._next_bucket[product_id], first_bucket)
        self._reconnect_quarantined_products.update(products)

    def record_reconnect_recovery(
        self,
        product_ids: Iterable[str] | None = None,
        *,
        observed_at: datetime | None = None,
    ) -> None:
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording reconnect recovery")
        if product_ids is not None:
            checked_at = _require_aware(
                observed_at or datetime.now(timezone.utc),
                "reconnect recovery completion time",
            )
            products = set(product_ids) & self._reconnect_quarantined_products
            first_bucket = _next_full_bucket(checked_at)
            for product_id in products:
                self._next_bucket[product_id] = max(self._next_bucket[product_id], first_bucket)
            self._reconnect_quarantined_products.difference_update(products)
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
            if (
                candle.timeframe != "ONE_MINUTE"
                or candle.product_id not in self._next_bucket
                or candle.product_id in self._reconnect_quarantined_products
            ):
                continue
            if candle.start < self._next_bucket[candle.product_id]:
                continue
            key = (candle.product_id, candle.start)
            if key not in self._pending_latency or self._pending_latency[key] is not None:
                continue
            close_at = datetime.fromtimestamp(candle.start + ONE_MINUTE_SECONDS, tz=timezone.utc)
            self._pending_latency[key] = (checked_at - close_at).total_seconds()
            is_restart_boundary = key in self._restart_boundary_buckets
            if is_restart_boundary:
                completed_restart_boundary = self._settle_restart_boundary(candle) or completed_restart_boundary
            added += 1
        if completed_restart_boundary:
            self._complete_restart_recovery(checked_at)
        return added

    def record_trades(self, trades: Iterable[TradeEvent]) -> int:
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before recording trades")
        added = 0
        for trade in trades:
            if trade.snapshot:
                continue
            if trade.product_id not in self._next_bucket:
                continue
            if trade.product_id in self._reconnect_quarantined_products:
                if self._last_trade_at is None or trade.event_time > self._last_trade_at:
                    self._last_trade_at = trade.event_time
                continue
            if self._accrual_resumed_at is None:
                start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
                if (
                    self._restart_recovery_pending
                    and self._restart_capture_next_bucket
                    and start >= self._next_bucket[trade.product_id]
                ):
                    key = (trade.product_id, start)
                    self._pending_latency[key] = None
                    self._restart_boundary_buckets.add(key)
                    self._restart_capture_next_bucket = False
                    added += 1
                # Paused (warming/restart-blocked): keep trade freshness for the
                # candle-progress check but credit no evidence buckets.
                if self._last_trade_at is None or trade.event_time > self._last_trade_at:
                    self._last_trade_at = trade.event_time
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

    def record_canonical_closes(
        self,
        finalized: Iterable[ClosedCandle],
        *,
        skipped: Iterable[tuple[str, str, int]] = (),
        published_at: datetime | None = None,
        accrue_evidence: bool = True,
    ) -> int:
        """Record terminal canonical one-minute finalization outcomes for this cohort."""
        if self._window_started_at is None:
            raise RuntimeError("acceptance series must be configured before canonical close recording")
        if not isinstance(accrue_evidence, bool):
            raise ValueError("canonical close evidence accrual flag must be boolean")
        finalized = tuple(finalized)
        finalized_count = sum(candle.timeframe == "ONE_MINUTE" for candle in finalized)
        skipped_count = sum(timeframe == "ONE_MINUTE" for _product_id, timeframe, _start in skipped)
        if accrue_evidence:
            self._canonical_finalized_closes += finalized_count
            self._canonical_skipped_closes += skipped_count
        if published_at is not None:
            checked_at = _require_aware(published_at, "canonical close publication time")
            if any(self._settle_restart_boundary(candle) for candle in finalized):
                self._complete_restart_recovery(checked_at)
        return finalized_count + skipped_count

    def _settle_restart_boundary(self, candle: ClosedCandle) -> bool:
        key = (candle.product_id, candle.start)
        if candle.timeframe != "ONE_MINUTE" or key not in self._restart_boundary_buckets:
            return False
        self._restart_boundary_buckets.discard(key)
        self._pending_latency.pop(key, None)
        self._next_bucket[candle.product_id] = max(
            self._next_bucket[candle.product_id], candle.start + ONE_MINUTE_SECONDS,
        )
        return True

    def _complete_restart_recovery(self, checked_at: datetime) -> None:
        if not self._restart_recovery_pending or self._restart_boundary_buckets:
            return
        self._restart_recovery_count += 1
        self._restart_recovery_pending = False
        self._restart_recovery_gap_series.clear()
        self._restart_gap_capture_pending = False
        self._accrual_resumed_at = checked_at
        first_clean_bucket = _next_full_bucket(checked_at)
        self._next_bucket = {
            product_id: max(next_bucket, first_clean_bucket)
            for product_id, next_bucket in self._next_bucket.items()
        }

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
        restart_was_blocked = self._restart_recovery_pending
        continuous = not warming and not was_warming
        if (
            self._last_observed_at is not None
            and (checked_at - self._last_observed_at).total_seconds() > self.continuity_gap_seconds
        ):
            self._reset_window(checked_at, reason="continuity_gap")
            continuous = False

        settled_restart_degraded = {
            key for key, buckets in restart_buckets.items()
            if self._restart_recovery_count > 0
            and not self._restart_recovery_pending
            and all((key[0], key[1], start) in self._restart_recovery_seen_buckets for start in buckets)
        }
        initial_evidence_restart_degraded = {
            key for key, buckets in restart_buckets.items()
            if all(
                (key[0], key[1], start) in self._initial_evidence_restart_bucket_ids
                for start in buckets
            )
        }
        self._restart_recovery_gap_series &= restart_degraded
        self._restart_recovery_gap_series.update(
            key
            for key, buckets in restart_buckets.items()
            if any(
                (key[0], key[1], start) not in self._restart_recovery_seen_buckets
                and (key[0], key[1], start) not in self._initial_evidence_restart_bucket_ids
                for start in buckets
            )
        )
        self._restart_recovery_seen_buckets.update(restart_bucket_ids)
        degraded -= settled_restart_degraded | initial_evidence_restart_degraded
        if self._restart_recovery_pending:
            if self._restart_gap_capture_pending and not restart_quarantine_pending:
                self._restart_gap_capture_pending = False
        newly_live_degraded = (
            restart_exempt_before - self._restart_recovery_gap_series
        ) & degraded
        for key in newly_live_degraded:
            self._gap_started_at[key] = checked_at
            self._active_repair_sla_breaches.discard(key)
        restart_blocked = self._restart_recovery_pending
        if restart_was_blocked and not restart_blocked:
            continuous = False
        if (
            self._restart_recovery_pending
            and not warming
            and not self._restart_recovery_gap_series
            and not self._restart_gap_capture_pending
            and not self._restart_boundary_buckets
        ):
            self._restart_capture_next_bucket = True
        self._warming_series = warming
        first_observation = not self._readiness_observed
        self._readiness_observed = True
        # Evidence accrues only while every series is warmed and no restart
        # challenge blocks; blips pause the clock instead of resetting it.
        blocked = bool(warming) or restart_blocked or self._capture_initial_evidence_restart_gaps
        if blocked and self._accrual_resumed_at is not None:
            if not first_observation:
                # The span before the very first observation is unproven
                # (history state was unknown); it is discarded, not credited.
                self._evidence_accrued_seconds += max(
                    0.0, (checked_at - self._accrual_resumed_at).total_seconds(),
                )
            self._accrual_resumed_at = None
            # Pending buckets spanning the pause are uncredited, not counted.
            # Keep the dedicated restart boundary until its live close proves
            # recovery; it is discarded without becoming a quantitative sample.
            self._pending_latency = {
                key: latency for key, latency in self._pending_latency.items()
                if key in self._restart_boundary_buckets
            }
        elif not blocked and self._accrual_resumed_at is None:
            self._accrual_resumed_at = checked_at
            first_bucket = _next_full_bucket(checked_at)
            self._next_bucket = {
                product_id: max(self._next_bucket.get(product_id, first_bucket), first_bucket)
                for product_id in self._one_minute_products
            }
        if not blocked and self._evidence_started_at is None:
            self._evidence_started_at = checked_at
        self._audit_closed_buckets(checked_at)
        repaired = set(self._gap_started_at) - degraded
        self._repaired_gap_count += len(repaired)
        for key in restart_exempt_before & repaired:
            self._gap_started_at.pop(key, None)
        if warming:
            for key in degraded - newly_live_degraded:
                self._gap_started_at.pop(key, None)
        else:
            for key in degraded:
                self._gap_started_at.setdefault(key, checked_at)
            self._update_repair_breaches(checked_at)
        self._active_repair_sla_breaches &= degraded
        self._gap_started_at = {key: started_at for key, started_at in self._gap_started_at.items() if key in degraded}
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
        evidence_accruing = self._accrual_resumed_at is not None
        evidence_accrued = self._evidence_accrued_seconds + (
            max(0.0, (checked_at - self._accrual_resumed_at).total_seconds())
            if evidence_accruing
            else 0.0
        )
        evidence_target = (
            required_evidence_closes(
                len(self._one_minute_products), self.canonical_requests_per_minute,
            )
            if self._one_minute_products
            else None
        )
        decision_target = (
            required_decision_comparisons(
                len(self._one_minute_products), self.canonical_requests_per_minute,
            )
            if self._one_minute_products
            else None
        )
        gates = {
            "evidence_window": evidence_accrued >= MIN_EVIDENCE_WINDOW_SECONDS,
            "sample_volume": evidence_target is not None and self._expected_closes >= evidence_target,
            "product_sample_coverage_95": (
                product_sample_coverage_pct is not None
                and product_sample_coverage_pct >= MIN_PRODUCT_SAMPLE_COVERAGE_PCT
            ),
            "history_ready_100": self._readiness_observed and not self._warming_series,
            "availability_99_9": availability_pct is not None and availability_pct >= 99.9,
            "on_time_99_9": on_time_pct is not None and on_time_pct >= 99.9,
            "no_gap_over_repair_sla": not self._breached_series,
            "no_coinbase_throttling": (
                self._last_coinbase_rate_limit_at is None
                or self._last_coinbase_rate_limit_at <= self._window_started_at
            ),
            "canonical_sample_volume": (
                evidence_target is not None and self._canonical_finalized_closes >= evidence_target
            ),
            "canonical_no_skips": self._canonical_skipped_closes == 0,
        }
        return {
            "version": ACCEPTANCE_SCHEMA_VERSION,
            "checked_at": checked_at.isoformat(),
            "evidence_accrued_seconds": round(evidence_accrued, 3),
            "evidence_accruing": evidence_accruing,
            "evidence_started_at": self._evidence_started_at.isoformat() if self._evidence_started_at else None,
            "series_retention_count": self._series_retention_count,
            "breached_series_count": len(self._breached_series),
            "breached_series": [
                _serialize_series(key) for key in sorted(self._breached_series)
            ][:100],
            "window_started_at": self._window_started_at.isoformat() if self._window_started_at else None,
            "window_reset_reason": self._window_reset_reason,
            "window_reset_count": self._window_reset_count,
            "last_observed_at": self._last_observed_at.isoformat() if self._last_observed_at else None,
            "last_trade_at": self._last_trade_at.isoformat() if self._last_trade_at else None,
            "window_age_seconds": round(window_age, 3),
            "series": [_serialize_series(key) for key in self._requirements],
            "eligible_one_minute_series": len(self._one_minute_products),
            "required_sample_volume": evidence_target,
            "required_decision_comparisons": decision_target,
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
            "canonical_finalized_closes": self._canonical_finalized_closes,
            "canonical_skipped_closes": self._canonical_skipped_closes,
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
        if payload.get("version") != ACCEPTANCE_SCHEMA_VERSION or not isinstance(payload.get("series"), list):
            self.configure_series(
                requirements, started_at=checked_at, reset_reason="snapshot_incompatible",
            )
            return False
        if not set(expected_series) & set(payload["series"]):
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
        payload = self._retained_snapshot_payload(payload, checked_at=checked_at)
        self._restore_state(payload, checked_at=checked_at, last_observed_at=last_observed_at)
        self._last_observed_at = None
        self._last_trade_at = None
        self._pending_latency.clear()
        first_bucket = _next_full_bucket(checked_at)
        self._next_bucket = {
            product_id: max(start, first_bucket)
            for product_id, start in self._next_bucket.items()
        }
        self._gap_started_at.clear()
        self._active_repair_sla_breaches.clear()
        self._accrual_resumed_at = None
        self._restart_recovery_pending = True
        self._restart_recovery_gap_series.clear()
        self._restart_recovery_seen_buckets.clear()
        self._restart_gap_capture_pending = True
        self._restart_boundary_buckets.clear()
        self._restart_capture_next_bucket = False
        self._capture_initial_evidence_restart_gaps = False
        self._initial_evidence_restart_bucket_ids.clear()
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
        self._capture_initial_evidence_restart_gaps = False
        self._initial_evidence_restart_bucket_ids.clear()
        self._reconnect_quarantined_products.clear()
        self._evidence_accrued_seconds = 0.0
        # Accrual starts with the window; the first warming/blocked observation
        # pauses it (clearing uncounted pending buckets).
        self._accrual_resumed_at = started_at
        self._evidence_started_at = None
        self._breached_series.clear()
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
                self._breached_series.add(key)
                self._repair_sla_breach_count += 1

    def _audit_closed_buckets(self, checked_at: datetime) -> None:
        deadline = checked_at.timestamp() - ONE_MINUTE_SECONDS - max(
            self.allowed_lateness_seconds,
            self.close_sla_seconds,
        )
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

    def _retained_snapshot_payload(
        self,
        payload: dict[str, Any],
        *,
        checked_at: datetime,
    ) -> dict[str, Any]:
        """Prune a v6 snapshot to the current cohort so restart restore
        tolerates requirement drift: survivors restore, departed series drop,
        and added one-minute products seed at the next full bucket."""
        configured = {_serialize_series(key) for key in self._requirements}
        products = set(self._one_minute_products)
        filtered = dict(payload)
        first_bucket = _next_full_bucket(checked_at)
        raw_next = payload.get("next_bucket")
        if isinstance(raw_next, dict):
            filtered["next_bucket"] = {
                product_id: raw_next.get(product_id, first_bucket)
                for product_id in products
            }
        raw_product_counts = payload.get("product_expected_closes")
        if isinstance(raw_product_counts, dict):
            filtered["product_expected_closes"] = {
                product_id: raw_product_counts.get(product_id, 0)
                for product_id in products
            }

        def keep_bucket(serialized: Any) -> bool:
            # Only well-formed entries for departed products are pruned;
            # malformed entries pass through so restore still fails closed.
            try:
                product_id, _start = _deserialize_bucket(serialized)
            except (TypeError, ValueError):
                return True
            return product_id in products

        def keep_series(serialized: Any) -> bool:
            try:
                _deserialize_series(serialized)
            except (TypeError, ValueError):
                return True
            return serialized in configured

        raw_pending = payload.get("pending_latency")
        if isinstance(raw_pending, dict):
            filtered["pending_latency"] = {
                serialized: latency
                for serialized, latency in raw_pending.items()
                if keep_bucket(serialized)
            }
        for field in ("warming_series", "active_repair_sla_breaches"):
            raw_values = payload.get(field)
            if isinstance(raw_values, list):
                filtered[field] = [value for value in raw_values if keep_series(value)]
        raw_gaps = payload.get("gap_started_at")
        if isinstance(raw_gaps, dict):
            filtered["gap_started_at"] = {
                serialized: value
                for serialized, value in raw_gaps.items()
                if keep_series(serialized)
            }
            if isinstance(filtered.get("active_repair_sla_breaches"), list):
                def malformed_series(serialized: Any) -> bool:
                    try:
                        _deserialize_series(serialized)
                    except (TypeError, ValueError):
                        return True
                    return False

                filtered["active_repair_sla_breaches"] = [
                    value for value in filtered["active_repair_sla_breaches"]
                    if malformed_series(value) or value in filtered["gap_started_at"]
                ]
        return filtered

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
        window_reset_reason = payload.get("window_reset_reason")
        if window_reset_reason is not None and not isinstance(window_reset_reason, str):
            raise ValueError("acceptance window reset reason is invalid")
        window_reset_count = payload.get("window_reset_count")
        if not isinstance(window_reset_count, int) or isinstance(window_reset_count, bool) or window_reset_count < 0:
            raise ValueError("acceptance window reset count is invalid")
        evidence_accrued_seconds = payload.get("evidence_accrued_seconds")
        if (
            not isinstance(evidence_accrued_seconds, (int, float))
            or isinstance(evidence_accrued_seconds, bool)
            or not math.isfinite(evidence_accrued_seconds)
            or evidence_accrued_seconds < 0
        ):
            raise ValueError("acceptance accrued evidence is invalid")
        self._window_reset_reason = window_reset_reason
        self._window_reset_count = window_reset_count
        self._evidence_accrued_seconds = float(evidence_accrued_seconds)
        self._accrual_resumed_at = None
        evidence_started_at = _parse_aware(payload.get("evidence_started_at"), "evidence_started_at")
        if evidence_started_at is not None and (
            evidence_started_at < window_started_at or evidence_started_at > last_observed_at
        ):
            raise ValueError("acceptance evidence start timestamp is invalid")
        if evidence_started_at is None and self._evidence_accrued_seconds > 0:
            evidence_started_at = window_started_at
        self._evidence_started_at = evidence_started_at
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
        raw_breached = payload.get("breached_series")
        if not isinstance(raw_breached, list):
            raise ValueError("acceptance breached-series state is invalid")
        self._breached_series = {_deserialize_series(value) for value in raw_breached}
        if len(self._breached_series) != len(raw_breached) or self._breached_series - set(self._requirements):
            raise ValueError("acceptance breached-series state is invalid")
        if len(self._breached_series) > self._repair_sla_breach_count:
            raise ValueError("acceptance breached-series state is inconsistent")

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
        for field in ("canonical_finalized_closes", "canonical_skipped_closes"):
            value = payload.get(field, 0)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"acceptance counter {field} is invalid")
            setattr(self, f"_{field}", value)
        product_counts = payload.get("product_expected_closes")
        if not isinstance(product_counts, dict) or set(product_counts) != set(self._one_minute_products):
            raise ValueError("acceptance product close counters are invalid")
        if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in product_counts.values()):
            raise ValueError("acceptance product close counters are invalid")
        if sum(product_counts.values()) > self._expected_closes:
            # Departed products' contributions stay in the aggregate, so the
            # per-product sum over the current cohort may be smaller — never larger.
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
