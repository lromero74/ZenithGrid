"""Shared low-rate budget for background streaming REST consumers."""

import asyncio
import logging
import time
from uuid import uuid4
from collections import deque
from collections.abc import Awaitable, Callable


STREAM_REPLAY_REQUESTS_PER_MINUTE = 3
STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE = 1
STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE = 1
STREAM_LIVE_GAP_REPAIR_REQUESTS_PER_MINUTE = 12
STREAM_RECOVERY_EXERCISE_REPAIR_REQUESTS_PER_MINUTE = 12
STREAM_RESTART_RECOVERY_CANONICAL_REQUESTS_PER_MINUTE = 1
STREAM_RESTART_RECOVERY_CANONICAL_FLOOR_REQUESTS_PER_MINUTE = 120
logger = logging.getLogger(__name__)


_SHARED_REST_RESERVE_SCRIPT = """
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local requested_cap = tonumber(ARGV[1])
local cap = tonumber(redis.call('GET', KEYS[4])) or requested_cap
cap = math.min(cap, requested_cap)
redis.call('SET', KEYS[4], cap, 'PX', 120000)
local requested_spacing = tonumber(ARGV[2])
local spacing = tonumber(redis.call('GET', KEYS[5])) or requested_spacing
spacing = math.max(spacing, requested_spacing)
redis.call('SET', KEYS[5], spacing, 'PX', 120000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - 60000)
local count = redis.call('ZCARD', KEYS[1])
local last = tonumber(redis.call('GET', KEYS[2])) or 0
local cooldown_until = tonumber(redis.call('GET', KEYS[3])) or 0
local wait_ms = math.max(0, cooldown_until - now, last + spacing - now)
if count >= cap then
    local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
    wait_ms = math.max(wait_ms, tonumber(oldest[2]) + 60000 - now)
end
if wait_ms > 0 then return math.max(1, math.ceil(wait_ms)) end
redis.call('ZADD', KEYS[1], now, ARGV[3])
redis.call('SET', KEYS[2], now, 'PX', 120000)
redis.call('PEXPIRE', KEYS[1], 120000)
return 0
"""

_SHARED_REST_RATE_LIMIT_SCRIPT = """
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local requested_until = now + tonumber(ARGV[1])
local current_until = tonumber(redis.call('GET', KEYS[1])) or 0
local until_ms = math.max(current_until, requested_until)
redis.call('SET', KEYS[1], until_ms, 'PX', until_ms - now + 60000)
return until_ms
"""


class SharedRedisRestRequestCoordinator:
    """Atomic Redis rolling-window cap and request spacing shared by stream processes."""

    def __init__(
        self,
        redis: object,
        *,
        max_requests_per_minute: int,
        min_interval_seconds: float,
        rate_limit_cooldown_seconds: float = 60,
        key_prefix: str = "zenith:market-stream:shared-rest-budget",
    ) -> None:
        if max_requests_per_minute <= 0 or min_interval_seconds <= 0 or rate_limit_cooldown_seconds <= 0:
            raise ValueError("shared stream REST limits must be positive")
        self.redis = redis
        self.max_requests_per_minute = max_requests_per_minute
        self.min_interval_ms = max(1, int(min_interval_seconds * 1000 + 0.999))
        self.rate_limit_cooldown_ms = max(1, int(rate_limit_cooldown_seconds * 1000 + 0.999))
        self.keys = (
            f"{key_prefix}:requests",
            f"{key_prefix}:last-request-ms",
            f"{key_prefix}:cooldown-until-ms",
            f"{key_prefix}:max-requests-per-minute",
            f"{key_prefix}:min-interval-ms",
        )

    async def reserve_request(self) -> None:
        """Wait for a globally coordinated slot; Redis errors deliberately propagate."""
        while True:
            wait_ms = await self.redis.eval(
                _SHARED_REST_RESERVE_SCRIPT,
                len(self.keys),
                *self.keys,
                self.max_requests_per_minute,
                self.min_interval_ms,
                uuid4().hex,
            )
            if int(wait_ms) <= 0:
                return
            await asyncio.sleep(int(wait_ms) / 1000)

    async def record_rate_limit(self) -> None:
        """Extend the shared 429 cooldown using Redis server time."""
        await self.redis.eval(
            _SHARED_REST_RATE_LIMIT_SCRIPT,
            1,
            f"{self.keys[2]}",
            self.rate_limit_cooldown_ms,
        )


class StreamRestRequestBudget:
    """Process-local rolling REST cap with per-owner sub-budgets and 429 feedback.

    A Coinbase 429 starts a cooldown and cuts the effective cap to 80% of its
    current value (never below ``min_requests_per_minute``). The cut heals
    additively: every ``recovery_interval_seconds`` (default 60) the cap rises
    by ``recovery_step`` (default ``max(1, max_requests_per_minute // 30)``,
    i.e. 10 req/min at a 300 cap, 1 at <= 59) until it is back at the maximum.
    """

    def __init__(
        self,
        *,
        max_requests_per_minute: int = 15,
        min_requests_per_minute: int | None = None,
        min_interval_seconds: float = 1,
        rate_limit_cooldown_seconds: float = 60,
        recovery_interval_seconds: float = 60,
        recovery_step: int | None = None,
        repair_requests_per_minute: int | None = None,
        canonical_requests_per_minute: int = 0,
        parity_requests_per_minute: int | None = None,
        replay_requests_per_minute: int = 0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        shared_coordinator: SharedRedisRestRequestCoordinator | None = None,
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
        step = max(1, max_requests_per_minute // 30) if recovery_step is None else recovery_step
        if not isinstance(step, int) or isinstance(step, bool) or step <= 0:
            raise ValueError("stream REST recovery step must be a positive integer")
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
        self.recovery_step = step
        self.owner_limits = {
            "repair": repair_limit,
            "canonical": canonical_requests_per_minute,
            "parity": parity_limit,
            "replay": replay_requests_per_minute,
        }
        self.clock = clock
        self.sleep = sleep
        self.shared_coordinator = shared_coordinator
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
        if self.shared_coordinator is not None:
            try:
                asyncio.get_running_loop().create_task(self._record_shared_rate_limit())
            except RuntimeError:
                logger.exception("shared stream REST cooldown could not be scheduled")

    async def _record_shared_rate_limit(self) -> None:
        try:
            await self.shared_coordinator.record_rate_limit()
        except Exception:
            logger.exception("shared stream REST cooldown update failed; requests remain Redis-gated")

    def _effective_limit(self, now: float) -> int:
        if self._last_rate_limit_at is None:
            return self.max_requests_per_minute
        recovered = int(max(0.0, now - self._last_rate_limit_at) // self.recovery_interval_seconds)
        return min(self.max_requests_per_minute, self._throttled_limit + recovered * self.recovery_step)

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
                        break
            await self.sleep(wait)
        if self.shared_coordinator is not None:
            await self.shared_coordinator.reserve_request()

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
