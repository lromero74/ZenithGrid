"""Shared low-rate budget for background streaming REST consumers."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


STREAM_REPLAY_REQUESTS_PER_MINUTE = 3
STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE = 1
STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE = 1
STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE = 12
STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE = 12
STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE = 1
STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE = 120


class StreamRestRequestBudget:
    def __init__(
        self,
        *,
        max_requests_per_minute: int = 15,
        min_requests_per_minute: int | None = None,
        min_interval_seconds: float = 1,
        rate_limit_cooldown_seconds: float = 60,
        recovery_interval_seconds: float = 600,
        repair_requests_per_minute: int | None = None,
        canonical_requests_per_minute: int = 0,
        parity_requests_per_minute: int | None = None,
        replay_requests_per_minute: int = 0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        minimum_limit = min(5, max_requests_per_minute) if min_requests_per_minute is None else min_requests_per_minute
        if (
            max_requests_per_minute <= 0
            or minimum_limit <= 0
            or minimum_limit > max_requests_per_minute
            or min_interval_seconds <= 0
            or rate_limit_cooldown_seconds <= 0
            or recovery_interval_seconds <= 0
        ):
            raise ValueError("stream REST budget and minimum interval must be positive")
        if (
            not isinstance(replay_requests_per_minute, int)
            or isinstance(replay_requests_per_minute, bool)
            or replay_requests_per_minute < 0
            or replay_requests_per_minute >= max_requests_per_minute
        ):
            raise ValueError("stream replay sub-budget must leave capacity for another stream owner")
        remaining_requests_per_minute = max_requests_per_minute - replay_requests_per_minute
        repair_limit = (
            max(1, (remaining_requests_per_minute + 1) // 2)
            if repair_requests_per_minute is None
            else repair_requests_per_minute
        )
        parity_limit = (
            max(1, remaining_requests_per_minute // 2)
            if parity_requests_per_minute is None
            else parity_requests_per_minute
        )
        if (
            repair_limit < 0
            or not isinstance(canonical_requests_per_minute, int)
            or isinstance(canonical_requests_per_minute, bool)
            or canonical_requests_per_minute < 0
            or parity_limit < 0
            or repair_limit + canonical_requests_per_minute + parity_limit + replay_requests_per_minute
            > max_requests_per_minute
        ):
            raise ValueError("stream REST sub-budgets must be non-negative and fit the shared cap")
        self.max_requests_per_minute = max_requests_per_minute
        self.min_requests_per_minute = minimum_limit
        self.min_interval_seconds = min_interval_seconds
        self.rate_limit_cooldown_seconds = rate_limit_cooldown_seconds
        self.recovery_interval_seconds = recovery_interval_seconds
        self.owner_limits = {
            "repair": repair_limit,
            "canonical": canonical_requests_per_minute,
            "parity": parity_limit,
            "replay": replay_requests_per_minute,
        }
        self.clock = clock
        self.sleep = sleep
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        self._total_requests = 0
        self._requests_by_owner = {"repair": 0, "canonical": 0, "parity": 0, "replay": 0}
        self._request_times: deque[float] = deque()
        self._request_times_by_owner = {
            "repair": deque(), "canonical": deque(), "parity": deque(), "replay": deque(),
        }
        self._rate_limit_events = 0
        self._last_rate_limit_at: float | None = None
        self._throttled_limit = max_requests_per_minute

    def record_rate_limit(self) -> None:
        """Apply global feedback after Coinbase rejects one coordinated request."""
        now = self.clock()
        current_limit = self._effective_limit(now)
        self._throttled_limit = max(self.min_requests_per_minute, int(current_limit * 0.8))
        self._last_rate_limit_at = now
        self._rate_limit_events += 1

    def _effective_limit(self, now: float) -> int:
        if self._last_rate_limit_at is None:
            return self.max_requests_per_minute
        recovered = int(max(0.0, now - self._last_rate_limit_at) // self.recovery_interval_seconds)
        return min(self.max_requests_per_minute, self._throttled_limit + recovered)

    def set_owner_limits(self, *, repair: int, canonical: int = 0, parity: int, replay: int = 0) -> None:
        """Reallocate the fixed global cap without permitting extra requests."""
        limits = (repair, canonical, parity, replay)
        if (
            any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in limits)
            or sum(limits) <= 0
            or sum(limits) > self.max_requests_per_minute
        ):
            raise ValueError("stream REST owner limits must be non-negative and fit the shared cap")
        self.owner_limits = {"repair": repair, "canonical": canonical, "parity": parity, "replay": replay}

    async def reserve_request(self, owner: str) -> None:
        if owner not in self._requests_by_owner:
            raise ValueError("stream REST request owner must be repair, canonical, parity, or replay")
        while True:
            async with self._lock:
                now = self.clock()
                effective_limit = self._effective_limit(now)
                cutoff = now - 60
                while self._request_times and self._request_times[0] <= cutoff:
                    self._request_times.popleft()
                for owner_times in self._request_times_by_owner.values():
                    while owner_times and owner_times[0] <= cutoff:
                        owner_times.popleft()

                waits = []
                if (
                    self._last_rate_limit_at is not None
                    and now < self._last_rate_limit_at + self.rate_limit_cooldown_seconds
                ):
                    waits.append(self._last_rate_limit_at + self.rate_limit_cooldown_seconds - now)
                if len(self._request_times) >= effective_limit:
                    waits.append(self._request_times[0] + 60 - now)
                owner_times = self._request_times_by_owner[owner]
                owner_limit = self.owner_limits[owner]
                if owner_limit == 0:
                    waits.append(1.0)
                elif len(owner_times) >= owner_limit:
                    waits.append(owner_times[0] + 60 - now)
                if waits:
                    # Recheck dynamic owner allocations promptly without busy-waiting.
                    wait = min(max(waits), 1.0)
                else:
                    wait = 0
                    if self._last_request_at is not None:
                        wait = max(0, self.min_interval_seconds - (now - self._last_request_at))
                    if wait == 0:
                        self._request_times.append(now)
                        owner_times.append(now)
                        self._last_request_at = now
                        self._total_requests += 1
                        self._requests_by_owner[owner] += 1
                        return
            await self.sleep(wait)

    def snapshot(self) -> dict[str, object]:
        now = self.clock()
        cooldown_remaining = (
            max(0.0, self._last_rate_limit_at + self.rate_limit_cooldown_seconds - now)
            if self._last_rate_limit_at is not None
            else 0.0
        )
        return {
            "max_requests_per_minute": self.max_requests_per_minute,
            "effective_max_requests_per_minute": self._effective_limit(now),
            "min_interval_seconds": self.min_interval_seconds,
            "window_requests": len(self._request_times),
            "owner_limits": dict(self.owner_limits),
            "total_requests": self._total_requests,
            "requests_by_owner": dict(self._requests_by_owner),
            "rate_limit_events": self._rate_limit_events,
            "cooldown_remaining_seconds": round(cooldown_remaining, 3),
        }
