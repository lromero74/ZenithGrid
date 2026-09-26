"""Quote warmup progress for admins: how much of every required candle
lookback the stream holds, and when it should be complete.

Each health tick the supervisor passes one row per required series:
(product, timeframe, required lookback, contiguous candles held, health
state). Progress counts held candles up to each lookback, so extra history
never inflates it; a series is ready only when healthy (a gap blocks it even
with full history). The completion estimate extrapolates the fill rate over a
recent window, and restarts whenever held candles drop (new requirements or a
gap) rather than reporting a negative rate.
"""

from collections import deque
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

READY_STATES = frozenset({"healthy", "stale"})
MIN_ESTIMATE_SPAN_SECONDS = 60.0


class WarmupProgressTracker:
    def __init__(self, *, window_seconds: float = 600.0) -> None:
        if window_seconds < MIN_ESTIMATE_SPAN_SECONDS:
            raise ValueError("warmup estimate window must cover at least a minute")
        self.window_seconds = window_seconds
        self._samples: deque[tuple[datetime, int]] = deque()
        self._started_at: datetime | None = None
        self._completed_at: datetime | None = None

    def observe(self, series: Iterable[tuple[str, str, int, int, str]], *, now: datetime) -> dict[str, Any]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("warmup observation time must be timezone-aware")
        if self._started_at is None:
            self._started_at = now
        total = ready = gap = needed = have = 0
        for _product, _timeframe, required, held, state in series:
            total += 1
            needed += required
            have += min(held, required)
            if state == "gap":
                gap += 1
            elif state in READY_STATES and held >= required:
                ready += 1
        complete = ready == total
        if complete:
            self._completed_at = self._completed_at or now
        else:
            self._completed_at = None

        if self._samples and have < self._samples[-1][1]:
            self._samples.clear()  # held candles dropped: restart the estimate
        self._samples.append((now, have))
        cutoff = now - timedelta(seconds=self.window_seconds)
        while len(self._samples) > 1 and self._samples[0][0] < cutoff:
            self._samples.popleft()

        rate = None
        span = (now - self._samples[0][0]).total_seconds()
        if span >= MIN_ESTIMATE_SPAN_SECONDS:
            rate = round((have - self._samples[0][1]) / span * 60, 3)
        eta = None
        if not complete and rate:
            eta = round((needed - have) / rate * 60, 1)
        return {
            "series_total": total,
            "series_ready": ready,
            "series_warming": total - ready - gap,
            "series_gap": gap,
            "candles_needed": needed,
            "candles_have": have,
            "progress_pct": round(100.0 * have / needed, 1) if needed else 100.0,
            "complete": complete,
            "started_at": self._started_at.isoformat(),
            "completed_at": self._completed_at.isoformat() if self._completed_at else None,
            "rate_candles_per_minute": rate,
            "eta_seconds": eta,
            "estimated_complete_at": (now + timedelta(seconds=eta)).isoformat() if eta is not None else None,
        }
