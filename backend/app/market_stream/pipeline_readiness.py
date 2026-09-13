"""Read-only candle readiness and recovery evidence under the pipeline lock."""

from collections.abc import Mapping

from app.market_stream.candle_builder import ONE_MINUTE_SECONDS
from app.market_stream.models import ProductStreamState, RestartGapBuckets
from app.utils.candle_utils import TIMEFRAME_MAP


class StreamPipelineReadinessMixin:
    """Expose cohort-scoped readiness from the owning candle pipeline."""

    async def get_acceptance_state(self) -> tuple[
        set[tuple[str, str]],
        set[tuple[str, str]],
        tuple[RestartGapBuckets, bool],
    ]:
        async with self._mutation_lock:
            current_gaps = {
                key for key in self.get_gap_requirements()
                if (gap_buckets := self.store.get_gap_bucket_starts(*key)) is None
                or not gap_buckets.issubset(self._reconnect_inherited_gap_buckets.get(key, set()))
            }
            warming = set(self.get_warming_requirements())
            exact_restart_gaps = self.get_gap_requirements(restart_only=True)
            restart_buckets = {
                key: gap_buckets
                for key in exact_restart_gaps
                if (gap_buckets := self.store.get_gap_bucket_starts(*key)) is not None
            }
            restart_recovery = restart_buckets, bool(self._restart_quarantined_buckets)
            return current_gaps, warming, restart_recovery

    async def get_acceptance_state_for(
        self,
        requirements: Mapping[tuple[str, str], int],
    ) -> tuple[
        set[tuple[str, str]],
        set[tuple[str, str]],
        tuple[RestartGapBuckets, bool],
    ]:
        """Return gap and warm-up state for one explicit evidence cohort."""
        required = dict(requirements)
        if any(
            key not in self._requirements
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
            for key, lookback in required.items()
        ):
            raise ValueError("acceptance requirements must be subscribed positive lookbacks")
        async with self._mutation_lock:
            required_product_ids = {product_id for product_id, _timeframe in required}
            current_gaps = {
                key for key in required
                if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.GAP
                and (
                    (gap_buckets := self.store.get_gap_bucket_starts(*key)) is None
                    or not gap_buckets.issubset(self._reconnect_inherited_gap_buckets.get(key, set()))
                )
            }
            warming = {
                key for key, lookback in required.items()
                if key not in current_gaps
                and len(self.store.get_history(*key, limit=lookback, contiguous=True)) < lookback
            }
            exact_restart_gaps = self.get_gap_requirements(restart_only=True)
            restart_buckets = {
                key: gap_buckets
                for key in exact_restart_gaps
                if key in required and (gap_buckets := self.store.get_gap_bucket_starts(*key)) is not None
            }
            restart_quarantine_pending = any(
                product_id in required_product_ids
                for product_id, _bucket_start in self._restart_quarantined_buckets
            )
            restart_recovery = restart_buckets, restart_quarantine_pending
            return current_gaps, warming, restart_recovery

    async def get_restart_quarantine_state_for(
        self,
        requirements: Mapping[tuple[str, str], int],
    ) -> tuple[RestartGapBuckets, bool]:
        """Return exact startup restart buckets before or after gap materialization."""
        required = dict(requirements)
        if any(
            key not in self._requirements
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
            for key, lookback in required.items()
        ):
            raise ValueError("acceptance requirements must be subscribed positive lookbacks")
        required_product_ids = {product_id for product_id, _timeframe in required}
        async with self._mutation_lock:
            restart_bucket_sets: dict[tuple[str, str], set[int]] = {
                key: set(self._restart_gap_buckets.get(key, ()))
                for key in required
            }
            for product_id, timeframe in required:
                interval = TIMEFRAME_MAP[timeframe]
                restart_bucket_sets[(product_id, timeframe)].update(
                    (bucket_start // interval) * interval
                    for quarantined_product_id, bucket_start in self._restart_quarantined_buckets
                    if quarantined_product_id == product_id
                    and (
                        timeframe == "ONE_MINUTE"
                        or (bucket_start + ONE_MINUTE_SECONDS) % interval == 0
                    )
                )
            restart_buckets = {
                key: frozenset(bucket_starts)
                for key, bucket_starts in restart_bucket_sets.items()
                if bucket_starts
            }
            restart_quarantine_pending = any(
                product_id in required_product_ids
                for product_id, _bucket_start in self._restart_quarantined_buckets
            )
            return restart_buckets, restart_quarantine_pending

    async def get_initial_evidence_gap_baseline_for(
        self,
        requirements: Mapping[tuple[str, str], int],
    ) -> set[tuple[str, str]]:
        """Return gaps already present before fresh evidence sockets are ready."""
        required = dict(requirements)
        if any(
            key not in self._requirements
            or not isinstance(lookback, int)
            or isinstance(lookback, bool)
            or lookback <= 0
            for key, lookback in required.items()
        ):
            raise ValueError("acceptance requirements must be subscribed positive lookbacks")
        async with self._mutation_lock:
            return {
                key for key in required
                if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.GAP
            }
