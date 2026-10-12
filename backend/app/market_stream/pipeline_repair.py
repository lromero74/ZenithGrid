"""Repair-gap introspection for the streaming candle pipeline."""

import logging
from collections.abc import Iterable
from datetime import datetime

from app.market_stream.candle_builder import ONE_MINUTE_SECONDS
from app.market_stream.close_finalizer import CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS
from app.market_stream.models import ClosedCandle, ProductStreamState
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)


class StreamRepairIntrospectionMixin:
    """Read-only repair views over store gaps, watermarks, and requirements."""

    def get_repair_fences(
        self,
        requirements: dict[tuple[str, str], int],
    ) -> dict[tuple[str, str], int | None]:
        return {
            key: history[-1].start if (history := self.store.get_history(*key)) else None
            for key in requirements
        }

    def get_repair_gap_anchors(self, requirements: dict[tuple[str, str], int]) -> dict[tuple[str, str], int]:
        return {
            key: min(buckets) for key in requirements if (buckets := self._repair_gap_buckets(key))
        }

    def get_repair_gap_windows(
        self, requirements: dict[tuple[str, str], int], *, now: datetime | None = None,
    ) -> dict[tuple[str, str], tuple[int, int]]:
        windows = {
            key: (min(buckets), max(buckets) + TIMEFRAME_MAP[key[1]])
            for key in requirements if (buckets := self._repair_gap_buckets(key))
        }
        for key in requirements:
            if key not in windows and (window := self._mature_missing_candle_window(key, now=now)):
                windows[key] = window
        return windows

    def _mature_missing_candle_window(
        self, key: tuple[str, str], *, now: datetime | None,
    ) -> tuple[int, int] | None:
        """Repair a complete target history's overdue tail within verified close bounds."""
        if now is None or key[1] == "ONE_MINUTE":
            return None
        watermark = self._product_close_watermarks.get(key[0])
        if watermark is None:
            return None
        lookback = self._requirements.get(key, 1)
        history = self.store.get_history(*key, limit=lookback, contiguous=True)
        if len(history) < lookback:
            return None
        interval = TIMEFRAME_MAP[key[1]]
        mature_clock = min(
            now.timestamp() - CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS - self.builder.allowed_lateness_seconds,
            watermark.timestamp(),
        )
        mature_end = int(mature_clock // interval) * interval
        missing_start = history[-1].start + interval
        return (missing_start, mature_end) if missing_start < mature_end else None

    def _repair_gap_buckets(self, key: tuple[str, str]) -> frozenset[int] | None:
        if not (gap_buckets := self.store.get_gap_bucket_starts(*key)):
            return None
        return gap_buckets - self._reconnect_inherited_gap_buckets.get(key, set()) or gap_buckets

    def get_restart_repair_prior_candles(
        self,
        requirements: Iterable[tuple[str, str]],
    ) -> dict[tuple[str, str], ClosedCandle]:
        """Return contiguous local seeds for exact one-minute restart repairs only."""
        restart_gaps = self.get_gap_requirements(restart_only=True)
        prior_candles = {}
        for key in set(requirements) & set(restart_gaps):
            if key[1] != "ONE_MINUTE":
                continue
            gap_window = self.store.get_gap_bucket_window(*key)
            if gap_window is None:
                continue
            gap_start, _gap_end = gap_window
            prior = next(
                (
                    candle
                    for candle in reversed(self.store.get_history(*key))
                    if candle.start + ONE_MINUTE_SECONDS == gap_start and not candle._synthetic
                ),
                None,
            )
            if prior is not None:
                prior_candles[key] = prior
        return prior_candles

    def get_repair_requirements(
        self,
        *,
        now: datetime | None = None,
    ) -> dict[tuple[str, str], int]:
        degraded = {
            ProductStreamState.WARMING,
            ProductStreamState.GAP,
        }
        return {
            key: lookback
            for key, lookback in self._requirements.items()
            if self.store.contiguous_count(*key, lookback) < lookback
            or self._mature_missing_candle_window(key, now=now) is not None
            or self.store.get_health(
                    *key,
                    now=now,
                    stale_after_seconds=max(
                        300,
                        (TIMEFRAME_MAP[key[1]] * 2) + self.builder.allowed_lateness_seconds,
                    ),
                    include_parity_quarantine=False,
                ) in degraded
        }

    def get_gap_requirements(self, *, restart_only: bool = False) -> dict[tuple[str, str], int]:
        if restart_only:
            if self._restart_gap_capacity_exhausted:
                return {}
            return {
                key: self._requirements.get(key, 1)
                for key, restart_buckets in self._restart_gap_buckets.items()
                if (
                    (gap_buckets := self.store.get_gap_bucket_starts(*key)) is not None
                    and gap_buckets.issubset(restart_buckets)
                )
            }
        gaps = {
            key: lookback
            for key, lookback in self._requirements.items()
            if self.store.get_health(*key, include_parity_quarantine=False) is ProductStreamState.GAP
        }
        return gaps

    def get_warming_requirements(self) -> dict[tuple[str, str], int]:
        return {
            key: lookback
            for key, lookback in self._requirements.items()
            if self.store.get_health(*key, include_parity_quarantine=False) is not ProductStreamState.GAP
            and self.store.contiguous_count(*key, lookback) < lookback
        }
