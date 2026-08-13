"""Startup baseline exclusions for stream-acceptance evidence cohorts."""

from collections.abc import Iterable

from app.market_stream.models import RestartGapBuckets


class StreamAcceptanceStartupBaselineMixin:
    """Own bounded startup exclusions without coupling them to live accounting."""

    def set_initial_restart_backlog(
        self,
        restart_recovery: tuple[RestartGapBuckets, bool],
    ) -> None:
        """Exempt exact restart buckets restored before a fresh cohort begins."""
        restart_buckets, _restart_quarantine_pending = restart_recovery
        configured = set(self._requirements)
        initial_bucket_ids = {
            (product_id, timeframe, bucket_start)
            for (product_id, timeframe), bucket_starts in restart_buckets.items()
            if (product_id, timeframe) in configured
            for bucket_start in bucket_starts
        }
        self.record_initial_restart_buckets(initial_bucket_ids)

    def set_initial_evidence_gap_baseline(
        self,
        degraded_series: Iterable[tuple[str, str]],
    ) -> None:
        """Keep startup-inherited gaps diagnostic-only until they first clear."""
        if not self._capture_initial_evidence_restart_gaps:
            return
        configured = set(self._requirements)
        self._initial_evidence_inherited_gap_series.update(
            key for key in degraded_series if key in configured
        )

    def record_initial_restart_buckets(
        self,
        bucket_ids: Iterable[tuple[str, str, int]],
    ) -> None:
        """Record exact first-live startup buckets excluded from fresh evidence."""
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
        """End the bounded startup baseline; later gaps remain live."""
        self._capture_initial_evidence_restart_gaps = False
