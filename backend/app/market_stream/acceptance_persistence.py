"""Redis persistence lifecycle for stream-acceptance accounting."""

import json
from datetime import datetime, timezone
from typing import Any

from app.market_stream.acceptance_support import (
    ACCEPTANCE_REDIS_KEY,
    ACCEPTANCE_SCHEMA_VERSION,
    next_full_bucket,
    parse_aware,
    require_aware,
    serialize_series,
)


class StreamAcceptancePersistenceMixin:
    """Persist and restore acceptance state without coupling it to live accounting."""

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
        checked_at = require_aware(now or datetime.now(timezone.utc), "acceptance restore time")
        raw = await redis.get(ACCEPTANCE_REDIS_KEY)
        if not raw:
            self.configure_series(requirements, started_at=checked_at, reset_reason="snapshot_missing")
            return False
        payload = json.loads(raw)
        expected_series = [serialize_series(key) for key in sorted(requirements)]
        last_observed_at = parse_aware(payload.get("last_observed_at"), "last_observed_at")
        if payload.get("version") != ACCEPTANCE_SCHEMA_VERSION or not isinstance(payload.get("series"), list):
            self.configure_series(requirements, started_at=checked_at, reset_reason="snapshot_incompatible")
            return False
        if not set(expected_series) & set(payload["series"]):
            self.configure_series(requirements, started_at=checked_at, reset_reason="snapshot_incompatible")
            return False
        observation_gap = (checked_at - last_observed_at).total_seconds() if last_observed_at else None
        if observation_gap is None or not 0 <= observation_gap <= self.restart_restore_max_age_seconds:
            self.configure_series(requirements, started_at=checked_at, reset_reason="snapshot_stale")
            return False
        self.configure_series(requirements, started_at=checked_at, reset_reason="restart_restore_prepare")
        payload = self._retained_snapshot_payload(payload, checked_at=checked_at)
        self._restore_state(payload, checked_at=checked_at, last_observed_at=last_observed_at)
        self._last_observed_at = None
        self._last_trade_at = None
        self._pending_latency.clear()
        first_bucket = next_full_bucket(checked_at)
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
            raise ValueError("acceptance product close counters are inconsistent")
        self._product_expected_closes = dict(product_counts)
        if (not isinstance(canonical_product_counts := payload.get("product_canonical_finalized_closes"), dict)
                or set(canonical_product_counts) != set(self._one_minute_products)
                or any(not isinstance(value, int) or isinstance(value, bool) or value < 0
                       for value in canonical_product_counts.values())):
            raise ValueError("acceptance canonical product close counters are invalid")
        if sum(canonical_product_counts.values()) > self._canonical_finalized_closes:
            raise ValueError("acceptance canonical product close counters are inconsistent")
        self._product_canonical_finalized_closes = dict(canonical_product_counts)
