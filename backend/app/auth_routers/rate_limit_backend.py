"""
RateLimitBackend abstraction — Phase 2.6 of the scalability roadmap.

Owns the rate-limit category configuration (_LIMITS) and the DB persistence
helpers, wrapped behind a protocol so that Phase 3 (multi-process) can swap
PostgresRateLimitBackend for RedisRateLimitBackend without touching any
call-site code.

The in-memory rate limit state (fast path) is NOT abstracted — it stays
in rate_limiters.py, which imports this module (one-directional; this module
must never import rate_limiters).

Usage (when migrating call sites in Phase 3):
    from app.auth_routers.rate_limit_backend import rate_limit_backend
    await rate_limit_backend.record_attempt("login", ip)
    count = await rate_limit_backend.count_recent("login", ip, window_seconds=900)
    await rate_limit_backend.cleanup()
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Protocol, runtime_checkable

from sqlalchemy import delete, func, select

from app.database import async_session_maker
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_LIMITS = {
    #  category           max   window_seconds
    "login":             (5,    900),    # 5 per 15 min
    "login_user":        (5,    900),    # per-username
    "signup":            (3,    3600),   # 3 per hour
    "forgot_pw":         (3,    3600),
    "forgot_pw_email":   (3,    3600),
    "resend":            (3,    3600),
    "mfa":               (5,    300),    # 5 per 5 min
    "disposable_email":  (2,    86400),  # 2 attempts per 24h — IP jail for throwaway emails
    "refresh":           (60,   3600),   # 60 per hour per user
    "change_pw":         (5,    900),    # 5 per 15 min per user
    "reset_pw_verify":   (10,   900),    # 10 per 15 min per IP — /reset-password token attempts
    "verify_email_token": (10,  900),    # 10 per 15 min per IP — /verify-email token attempts
}

# ---------------------------------------------------------------------------
# DB helpers (fire-and-forget writes, blocking reads only on cold cache)
# ---------------------------------------------------------------------------


async def _db_record(category: str, key: str):
    """Persist an attempt to the database (non-blocking best-effort)."""
    try:
        from app.models.auth import RateLimitAttempt
        async with async_session_maker() as db:
            db.add(RateLimitAttempt(
                category=category, key=key, attempted_at=utcnow(),
            ))
            await db.commit()
    except Exception as e:
        logger.warning(f"rate_limiter: failed to persist attempt ({category}/{key}): {e}")


async def _db_count(category: str, key: str, window_seconds: int) -> int:
    """Count recent attempts from DB for a key (used to warm cold cache)."""
    try:
        from app.models.auth import RateLimitAttempt
        cutoff = utcnow() - timedelta(seconds=window_seconds)
        async with async_session_maker() as db:
            result = await db.execute(
                select(func.count()).where(
                    RateLimitAttempt.category == category,
                    RateLimitAttempt.key == key,
                    RateLimitAttempt.attempted_at >= cutoff,
                )
            )
            return result.scalar() or 0
    except Exception as e:
        logger.warning(f"rate_limiter: DB count failed ({category}/{key}): {e}")
        return 0


async def _db_cleanup():
    """Delete attempts older than the largest window (1 hour)."""
    try:
        from app.models.auth import RateLimitAttempt
        cutoff = utcnow() - timedelta(hours=1)
        async with async_session_maker() as db:
            await db.execute(
                delete(RateLimitAttempt).where(
                    RateLimitAttempt.attempted_at < cutoff
                )
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"rate_limiter: DB cleanup failed: {e}")


# ---------------------------------------------------------------------------
# Protocol — the interface any backend must satisfy
# ---------------------------------------------------------------------------

@runtime_checkable
class RateLimitBackend(Protocol):
    """Persistence backend for rate limit attempt tracking.

    Implementations:
    - PostgresRateLimitBackend: delegates to RateLimitAttempt table (today)
    - RedisRateLimitBackend:    INCR/GET with TTL per key (Phase 3, multi-process)
    """

    async def record_attempt(self, category: str, key: str) -> None:
        """Persist one rate limit attempt for (category, key)."""
        ...

    async def count_recent(self, category: str, key: str, window_seconds: int) -> int:
        """Return the count of attempts in the last window_seconds for (category, key)."""
        ...

    async def cleanup(self) -> None:
        """Remove expired attempt records. Redis impl is a no-op (TTL handles it)."""
        ...


# ---------------------------------------------------------------------------
# Postgres implementation — delegates to existing rate_limiters DB helpers
# ---------------------------------------------------------------------------

class PostgresRateLimitBackend:
    """RateLimitBackend backed by the PostgreSQL RateLimitAttempt table.

    Delegates to the module-level DB helpers above.
    Zero behavior change — this is a pure delegation wrapper.
    """

    async def record_attempt(self, category: str, key: str) -> None:
        await _db_record(category, key)

    async def count_recent(self, category: str, key: str, window_seconds: int) -> int:
        return await _db_count(category, key, window_seconds)

    async def cleanup(self) -> None:
        await _db_cleanup()


# ---------------------------------------------------------------------------
# Redis stub — documented seam for Phase 3 multi-process deployment
# ---------------------------------------------------------------------------

class RedisRateLimitBackend:
    """RateLimitBackend backed by Redis.

    Uses atomic INCR + EXPIRE (fixed window) per (category, key) pair.
    TTL is set only on the first increment so the window isn't reset by
    subsequent attempts within the same window.

    Key pattern: rl:{category}:{key}
    DB: 0 (shared with general cache)
    """

    async def record_attempt(self, category: str, key: str) -> None:
        from app.redis_client import get_redis
        redis = await get_redis()
        rkey = f"rl:{category}:{key}"
        _, window = _LIMITS.get(category, (5, 900))
        count = await redis.incr(rkey)
        if count == 1:
            # First attempt — set TTL so the key expires after the window
            await redis.expire(rkey, window)

    async def count_recent(self, category: str, key: str, window_seconds: int) -> int:
        from app.redis_client import get_redis
        redis = await get_redis()
        val = await redis.get(f"rl:{category}:{key}")
        return int(val) if val else 0

    async def cleanup(self) -> None:
        pass  # Redis TTL handles expiry automatically


# ---------------------------------------------------------------------------
# Module-level singleton — same pattern as broadcast_backend and event_bus
# ---------------------------------------------------------------------------

rate_limit_backend: RateLimitBackend = PostgresRateLimitBackend()
