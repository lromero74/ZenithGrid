"""Cyclic-GC tuning for the trader process.

Prod stalls were full (gen2) collections scanning a ~1.8 GB long-lived heap. This module

* raises the gen0/gen1/gen2 thresholds (fewer collection passes during allocation bursts), and
* periodically runs ``gc.unfreeze(); gc.collect(); gc.freeze()`` so the long-lived heap sits in the
  permanent generation (routine gen2 passes then only scan objects created since the last freeze),
  while cyclic garbage that ended up frozen is reclaimed at most once per interval.
"""
import asyncio
import gc
import logging
import sys
import time
from typing import Any, Dict, Optional, Tuple

try:
    import resource
except ImportError:  # Windows has no resource module; _rss_mb() reports None there.
    resource = None  # type: ignore[assignment]

from app.constants import GC_FREEZE_COLLECT_WARN_SECONDS

logger = logging.getLogger(__name__)


def _rss_mb() -> Optional[float]:
    if resource is None:
        return None
    try:
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # peak RSS: bytes on macOS, KiB on Linux
    except (OSError, ValueError):
        return None
    return round(raw / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


class GcTuner:
    def __init__(
        self,
        enabled: bool = True,
        thresholds: Tuple[int, int, int] = (20000, 20, 20),
        initial_delay: float = 300.0,
        interval: float = 1200.0,
    ) -> None:
        self.enabled = enabled
        self.thresholds = tuple(thresholds)
        self.initial_delay = initial_delay
        self.interval = interval
        self.freezes = 0
        self.last_collect_seconds = 0.0
        self.max_collect_seconds = 0.0
        self._last_freeze_at: Optional[float] = None
        self._prev_thresholds: Optional[Tuple[int, int, int]] = None

    @classmethod
    def from_settings(cls, settings: Any) -> "GcTuner":
        return cls(
            enabled=settings.gc_tuning_enabled,
            thresholds=(settings.gc_threshold0, settings.gc_threshold1, settings.gc_threshold2),
            initial_delay=settings.gc_freeze_initial_delay_seconds,
            interval=settings.gc_freeze_interval_seconds,
        )

    def apply_thresholds(self) -> None:
        if not self.enabled or self._prev_thresholds is not None:
            return
        self._prev_thresholds = gc.get_threshold()
        gc.set_threshold(*self.thresholds)

    def restore(self) -> None:
        """Undo thresholds and the frozen generation (shutdown / tests)."""
        if self._prev_thresholds is not None:
            gc.set_threshold(*self._prev_thresholds)
            self._prev_thresholds = None
        if self.freezes:
            gc.unfreeze()

    def freeze_cycle(self) -> float:
        """unfreeze + full collect + freeze, synchronously; returns the collect seconds."""
        gc.unfreeze()
        start = time.perf_counter()
        collected = gc.collect()
        took = time.perf_counter() - start
        gc.freeze()
        self.freezes += 1
        self.last_collect_seconds = took
        self.max_collect_seconds = max(self.max_collect_seconds, took)
        self._last_freeze_at = time.monotonic()
        level = logging.WARNING if took > GC_FREEZE_COLLECT_WARN_SECONDS else logging.INFO
        logger.log(level, "GC freeze cycle: collect %.2fs (collected %d), frozen objects %d, peak RSS %s MB",
                   took, collected, gc.get_freeze_count(), _rss_mb())
        return took

    async def run(self) -> None:
        if not self.enabled:
            return
        self.apply_thresholds()
        try:
            await asyncio.sleep(self.initial_delay)
            while True:
                self.freeze_cycle()
                await asyncio.sleep(self.interval)
        finally:
            self.restore()

    def snapshot(self) -> Dict[str, Any]:
        age = None if self._last_freeze_at is None else round(time.monotonic() - self._last_freeze_at, 1)
        return {
            "enabled": self.enabled,
            "thresholds": list(gc.get_threshold()),
            "freezes": self.freezes,
            "last_freeze_age_seconds": age,
            "last_collect_seconds": round(self.last_collect_seconds, 3),
            "max_collect_seconds": round(self.max_collect_seconds, 3),
            "frozen_objects": gc.get_freeze_count(),
        }


def build_gc_tuner() -> GcTuner:
    from app.config import settings
    return GcTuner.from_settings(settings)


gc_tuner = build_gc_tuner()
