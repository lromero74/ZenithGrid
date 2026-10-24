"""Quote warmup progress for admins: how much of every required candle
lookback the stream holds, and when it should be complete.

Each health tick the supervisor passes one row per required series:
(product, timeframe, required lookback, contiguous candles held, health
state). Progress counts held candles up to each lookback, so extra history
never inflates it; a series is ready only when healthy (a gap blocks it even
with full history). Series the repair verdict marks parked-exempt (delisted,
no exchange history behind them) are excluded from every count, so they
cannot block completion; their count is reported separately. The completion estimate extrapolates the least-squares
fill trend over a recent window: held candles routinely dip while repairs
replace history, so dips must not reset it. Only a changed requirement set
(candles needed) restarts the estimate.
"""

from collections import deque
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any

READY_STATES = frozenset({"healthy", "stale"})


def confirmable_contiguous_count(
    starts: Sequence[int], interval: int, *, now_ts: float, window_seconds: float,
    authoritative_empty_starts: Iterable[int] | None = None, oldest_stored_start: int | None = None,
    count_limit: int | None = None,
) -> int:
    """Candles held from the tail back, stepping over holes whose every missing
    bucket closed within `window_seconds` (quiet minutes Coinbase has not yet
    confirmed over REST are not missing history yet).

    Buckets in `authoritative_empty_starts` (200-verified repair verdicts that
    proved those minutes traded nothing) count as covered: a hole whose EVERY
    missing bucket is verified-empty contributes its buckets to the held count,
    as does a verified-empty run older than the oldest stored candle. Anything
    unverified still blocks: emptiness is never assumed.
    """
    if window_seconds < 0:
        raise ValueError("warmup confirmation window must be non-negative")
    if count_limit is not None and count_limit < 0:
        raise ValueError("warmup count limit must be non-negative")
    if count_limit == 0:
        return 0
    verified = frozenset(authoritative_empty_starts or ())
    held = 0
    for index in range(len(starts) - 1, -1, -1):
        if index < len(starts) - 1 and starts[index + 1] - starts[index] != interval:
            missing = range(starts[index] + interval, starts[index + 1], interval)
            if verified and all(start in verified for start in missing):
                held += len(missing)
            else:
                oldest_missing_close = starts[index] + 2 * interval
                if now_ts - oldest_missing_close > window_seconds:
                    break
        held += 1
        if count_limit is not None and held >= count_limit:
            return count_limit
    if verified and starts:
        oldest_start = oldest_stored_start if oldest_stored_start is not None else starts[0]
        cursor = oldest_start - interval
        while cursor in verified:
            held += 1
            if count_limit is not None and held >= count_limit:
                return count_limit
            cursor -= interval
    return min(held, count_limit) if count_limit is not None else held


MIN_ESTIMATE_SPAN_SECONDS = 60.0
# Bounded list of the series holding warmup open, worst deficit first (health size stays small).
BLOCKING_SAMPLE_SIZE = 40


class WarmupProgressTracker:
    def __init__(self, *, window_seconds: float = 600.0) -> None:
        if window_seconds < MIN_ESTIMATE_SPAN_SECONDS:
            raise ValueError("warmup estimate window must cover at least a minute")
        self.window_seconds = window_seconds
        self._samples: deque[tuple[datetime, int]] = deque()
        self._needed: int | None = None
        self._started_at: datetime | None = None
        self._completed_at: datetime | None = None

    def observe(
        self,
        series: Iterable[tuple[str, str, int, int, str]],
        *,
        now: datetime,
        parked_exempt: Iterable[tuple[str, str]] = frozenset(),
    ) -> dict[str, Any]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("warmup observation time must be timezone-aware")
        if self._started_at is None:
            self._started_at = now
        exempt = set(parked_exempt or ())
        total = ready = gap = parked = needed = have = 0
        blocking: list[tuple[int, str]] = []
        for _product, _timeframe, required, held, state in series:
            if (_product, _timeframe) in exempt:
                parked += 1
                continue
            total += 1
            needed += required
            have += min(held, required)
            if state == "gap":
                gap += 1
            elif state in READY_STATES and held >= required:
                ready += 1
                continue
            deficit = max(0, required - held)
            blocking.append((deficit, f"{_product}/{_timeframe} {state} {min(held, required)}/{required}"))
        blocking.sort(key=lambda item: -item[0])  # stable: equal deficits keep input order
        complete = ready == total
        if complete:
            self._completed_at = self._completed_at or now
        else:
            self._completed_at = None

        if needed != self._needed:
            self._samples.clear()  # new requirements: earlier samples measure another target
            self._needed = needed
        self._samples.append((now, have))
        cutoff = now - timedelta(seconds=self.window_seconds)
        while len(self._samples) > 1 and self._samples[0][0] < cutoff:
            self._samples.popleft()

        rate = self._trend_per_minute(now)
        eta = None
        if not complete and rate is not None and rate > 0:
            eta = round((needed - have) / rate * 60, 1)
        return {
            "series_total": total,
            "series_ready": ready,
            "series_warming": total - ready - gap,
            "series_gap": gap,
            "series_parked_exempt": parked,
            "blocking": [label for _deficit, label in blocking[:BLOCKING_SAMPLE_SIZE]],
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

    def _trend_per_minute(self, now: datetime) -> float | None:
        """Least-squares slope of held candles over the window, per minute."""
        if (now - self._samples[0][0]).total_seconds() < MIN_ESTIMATE_SPAN_SECONDS:
            return None
        xs = [(at - self._samples[0][0]).total_seconds() for at, _ in self._samples]
        ys = [held for _, held in self._samples]
        mean_x, mean_y = sum(xs) / len(xs), sum(ys) / len(ys)
        spread = sum((x - mean_x) ** 2 for x in xs)
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / spread
        return round(slope * 60, 3)
