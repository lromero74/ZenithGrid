"""Event-loop starvation alarm.

The trader runs on a single asyncio loop. When that loop is CPU-starved, bot cycles stretch
from minutes to hours without any error. This module makes that visible:

* ``LoopLagSampler`` -- sleeps a fixed interval and measures the overshoot (event-loop lag).
* ``BotCycleTracker`` -- per-bot cycle duration and time since the last completed cycle.

Both expose a ``snapshot()`` for the trader ``/api/health`` payload and log a WARNING when the
loop lag is sustained or a bot's last completed cycle is older than
``BOT_CYCLE_STALE_INTERVAL_MULTIPLIER`` x its check interval.
"""
import asyncio
import logging
import time
from typing import Any, Dict

from app.constants import (
    BOT_CYCLE_STALE_INTERVAL_MULTIPLIER,
    BOT_CYCLE_STALE_WARN_THROTTLE_SECONDS,
    LOOP_LAG_SAMPLE_INTERVAL_SECONDS,
    LOOP_LAG_SUSTAINED_SAMPLES,
    LOOP_LAG_WARN_SECONDS,
)

logger = logging.getLogger(__name__)


class LoopLagSampler:
    """Measures event-loop lag as the overshoot of a periodic ``asyncio.sleep``."""

    def __init__(self, interval: float = LOOP_LAG_SAMPLE_INTERVAL_SECONDS):
        self.interval = interval
        self.samples = 0
        self.last_lag = 0.0
        self.max_lag = 0.0
        self._over_streak = 0
        self._warned_in_streak = False

    def record(self, elapsed: float) -> float:
        """Record one sample (wall time a ``sleep(interval)`` really took); returns the lag."""
        lag = max(0.0, elapsed - self.interval)
        self.samples += 1
        self.last_lag = lag
        self.max_lag = max(self.max_lag, lag)
        if lag > LOOP_LAG_WARN_SECONDS:
            self._over_streak += 1
            if self._over_streak >= LOOP_LAG_SUSTAINED_SAMPLES and not self._warned_in_streak:
                self._warned_in_streak = True
                logger.warning(
                    "Event loop lag sustained: %.2fs over the last %d samples (limit %.1fs) -- "
                    "the trader loop is starved; bot cycles and exits will be delayed",
                    lag, self._over_streak, LOOP_LAG_WARN_SECONDS,
                )
        else:
            self._over_streak = 0
            self._warned_in_streak = False
        return lag

    async def run(self) -> None:
        while True:
            start = time.monotonic()
            await asyncio.sleep(self.interval)
            self.record(time.monotonic() - start)
            bot_cycles.check_stale()

    def snapshot(self) -> Dict[str, Any]:
        return {
            "samples": self.samples,
            "last_s": round(self.last_lag, 3),
            "max_s": round(self.max_lag, 3),
            "sustained": self._over_streak >= LOOP_LAG_SUSTAINED_SAMPLES,
        }


class BotCycleTracker:
    """Per-bot last-completed-cycle bookkeeping and staleness detection."""

    def __init__(self) -> None:
        self._cycles: Dict[int, Dict[str, float]] = {}
        self._last_warned: Dict[int, float] = {}

    def record_cycle(self, bot_id: int, duration: float, interval: float, now: float | None = None) -> None:
        self._cycles[bot_id] = {
            "completed_at": time.time() if now is None else now,
            "duration": duration,
            "interval": interval,
        }
        self._last_warned.pop(bot_id, None)

    def forget(self, bot_id: int) -> None:
        self._cycles.pop(bot_id, None)
        self._last_warned.pop(bot_id, None)

    @staticmethod
    def _stale_after(interval: float) -> float:
        return interval * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER

    def snapshot(self, now: float | None = None) -> Dict[str, Dict[str, Any]]:
        now = time.time() if now is None else now
        out: Dict[str, Dict[str, Any]] = {}
        for bot_id, c in self._cycles.items():
            age = now - c["completed_at"]
            out[str(bot_id)] = {
                "last_duration_s": round(c["duration"], 3),
                "interval_s": c["interval"],
                "seconds_since_last_cycle": round(age, 1),
                "stale": age > self._stale_after(c["interval"]),
            }
        return out

    def check_stale(self, now: float | None = None) -> None:
        """Log a (throttled) WARNING for each bot whose last completed cycle is too old."""
        now = time.time() if now is None else now
        for bot_id, info in self.snapshot(now).items():
            if not info["stale"]:
                continue
            bid = int(bot_id)
            if now - self._last_warned.get(bid, float("-inf")) < BOT_CYCLE_STALE_WARN_THROTTLE_SECONDS:
                continue
            self._last_warned[bid] = now
            logger.warning(
                "Bot %s cycle is stale: last completed %.0fs ago (check interval %ss, limit %dx) -- "
                "possible event-loop starvation",
                bid, info["seconds_since_last_cycle"], info["interval_s"],
                BOT_CYCLE_STALE_INTERVAL_MULTIPLIER,
            )


bot_cycles = BotCycleTracker()
lag_sampler = LoopLagSampler()


def health_snapshot() -> Dict[str, Any]:
    """Payload fragment for the trader /api/health response."""
    return {"event_loop_lag": lag_sampler.snapshot(), "bot_cycles": bot_cycles.snapshot()}
