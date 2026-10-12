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

#: A bot that never completed a cycle reads stale once it has burned this many
#: full task-timeout budgets -- alive-yet-slow (or wedged) rather than merely young.
NEVER_COMPLETED_STALE_TIMEOUTS = 3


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
        self._cycles: Dict[int, Dict[str, Any]] = {}
        self._last_warned: Dict[int, float] = {}

    def record_cycle(self, bot_id: int, duration: float, interval: float, now: float | None = None) -> None:
        prev = self._cycles.get(bot_id, {})
        self._cycles[bot_id] = {
            "completed_at": time.time() if now is None else now,
            "duration": duration,
            "interval": interval,
            "timeout_count": 0,
            "completed_cycles": int(prev.get("completed_cycles", 0)) + 1,
            "last_timeout_at": None,
        }
        self._last_warned.pop(bot_id, None)

    def record_timeout(self, bot_id: int, interval: float, now: float | None = None) -> None:
        """Record a budgeted bot-task timeout: no cycle completed, but the bot
        provably burned its full wait_for budget this wave — alive-yet-slow,
        not loop-starved. Re-arms the stale warning so the next check_stale
        re-reads the bot as slow rather than dead."""
        prev = self._cycles.get(bot_id, {})
        self._cycles[bot_id] = {
            "completed_at": prev.get("completed_at"),
            "duration": prev.get("duration"),
            "interval": prev.get("interval", 0) if interval is None else interval,
            "timeout_count": int(prev.get("timeout_count", 0)) + 1,
            "completed_cycles": int(prev.get("completed_cycles", 0)),
            "last_timeout_at": time.time() if now is None else now,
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
            completed_at = c.get("completed_at")
            duration = c.get("duration")
            if completed_at is None:
                age = None
                stale = int(c.get("timeout_count", 0)) >= NEVER_COMPLETED_STALE_TIMEOUTS
            else:
                age = now - completed_at
                stale = age > self._stale_after(c["interval"])
            out[str(bot_id)] = {
                "last_duration_s": None if duration is None else round(duration, 3),
                "interval_s": c["interval"],
                "seconds_since_last_cycle": None if age is None else round(age, 1),
                "stale": stale,
                "timeout_count": c.get("timeout_count", 0),
                "completed_cycles": c.get("completed_cycles", 0),
            }
        return out

    def _recent_timeout_age(self, bot_id: int, now: float) -> float | None:
        """Seconds since the bot's last recorded timeout, or None when there is
        none recent enough to explain staleness (older than one stale window)."""
        entry = self._cycles.get(bot_id, {})
        last_timeout_at = entry.get("last_timeout_at")
        if last_timeout_at is None:
            return None
        age = now - last_timeout_at
        if age > self._stale_after(entry.get("interval") or 0):
            return None
        return age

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
            timeout_age = self._recent_timeout_age(bid, now)
            if info["seconds_since_last_cycle"] is None:
                # Never completed a cycle (stale via repeated timeouts): the
                # %.0fs template below cannot format a None age, so warn here.
                if timeout_age is not None:
                    logger.warning(
                        "Bot %s never completed a cycle (%s timeouts, check interval %ss) "
                        "but a task timeout fired %.0fs ago -- bot is slow and backing off",
                        bid, info["timeout_count"], info["interval_s"],
                        timeout_age,
                    )
                    continue
                logger.warning(
                    "Bot %s never completed a cycle (%s timeouts, check interval %ss) -- "
                    "possible event-loop starvation",
                    bid, info["timeout_count"], info["interval_s"],
                )
                continue
            if timeout_age is not None:
                logger.warning(
                    "Bot %s cycle is stale: last completed %.0fs ago (check interval %ss) "
                    "but a task timeout fired %.0fs ago -- bot is slow and backing off",
                    bid, info["seconds_since_last_cycle"], info["interval_s"],
                    timeout_age,
                )
                continue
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
