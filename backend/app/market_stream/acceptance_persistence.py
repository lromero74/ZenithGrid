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
