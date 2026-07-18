"""Shared low-rate budget for background streaming REST consumers."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable


class StreamRestRequestBudget:
    def __init__(
        self,
        *,
        max_requests_per_minute: int = 15,
        min_interval_seconds: float = 1,
        repair_requests_per_minute: int | None = None,
        parity_requests_per_minute: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_requests_per_minute <= 0 or min_interval_seconds <= 0:
            raise ValueError("stream REST budget and minimum interval must be positive")
        repair_limit = (
            max(1, (max_requests_per_minute + 1) // 2)
            if repair_requests_per_minute is None
            else repair_requests_per_minute
        )
        parity_limit = (
            max(1, max_requests_per_minute // 2)
            if parity_requests_per_minute is None
            else parity_requests_per_minute
        )
        if repair_limit <= 0 or parity_limit <= 0 or repair_limit + parity_limit > max_requests_per_minute:
            raise ValueError("repair and parity sub-budgets must be positive and fit the shared cap")
        self.max_requests_per_minute = max_requests_per_minute
        self.min_interval_seconds = min_interval_seconds
        self.owner_limits = {"repair": repair_limit, "parity": parity_limit}
        self.clock = clock
        self.sleep = sleep
        self._lock = asyncio.Lock()
        self._last_request_at: float | None = None
        self._total_requests = 0
        self._requests_by_owner = {"repair": 0, "parity": 0}
        self._request_times: deque[float] = deque()
        self._request_times_by_owner = {"repair": deque(), "parity": deque()}

    def set_owner_limits(self, *, repair: int, parity: int) -> None:
        """Reallocate the fixed global cap without permitting extra requests."""
        limits = (repair, parity)
        if (
            any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in limits)
            or sum(limits) <= 0
            or sum(limits) > self.max_requests_per_minute
        ):
            raise ValueError("stream REST owner limits must be non-negative and fit the shared cap")
        self.owner_limits = {"repair": repair, "parity": parity}

    async def reserve_request(self, owner: str) -> None:
        if owner not in self._requests_by_owner:
            raise ValueError("stream REST request owner must be repair or parity")
        while True:
            async with self._lock:
                now = self.clock()
                cutoff = now - 60
                while self._request_times and self._request_times[0] <= cutoff:
                    self._request_times.popleft()
                for owner_times in self._request_times_by_owner.values():
                    while owner_times and owner_times[0] <= cutoff:
                        owner_times.popleft()

                waits = []
                if len(self._request_times) >= self.max_requests_per_minute:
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
        return {
            "max_requests_per_minute": self.max_requests_per_minute,
            "min_interval_seconds": self.min_interval_seconds,
            "window_requests": len(self._request_times),
            "owner_limits": dict(self.owner_limits),
            "total_requests": self._total_requests,
            "requests_by_owner": dict(self._requests_by_owner),
        }
