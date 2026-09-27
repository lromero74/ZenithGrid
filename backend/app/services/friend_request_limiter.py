"""Per-user friend-request rate limiting (in-process memory).

The limiter lives in the web process that serves friend requests. Scheduled
cleanup jobs run in the trader process, so the limiter prunes its own idle
users on the request path (at most once per window), like the auth rate
limiters do.
"""

import time
from collections import defaultdict

MAX_REQUESTS_PER_WINDOW = 20
WINDOW_SECONDS = 3600

_attempts: dict[int, list[float]] = defaultdict(list)
_last_prune = 0.0


def allow_friend_request(user_id: int) -> bool:
    """Record and allow one friend request, or refuse it once the user has
    sent MAX_REQUESTS_PER_WINDOW within WINDOW_SECONDS."""
    now = time.monotonic()
    _prune_if_due(now)
    cutoff = now - WINDOW_SECONDS
    attempts = _attempts[user_id]
    attempts[:] = [t for t in attempts if t > cutoff]
    if len(attempts) >= MAX_REQUESTS_PER_WINDOW:
        return False
    attempts.append(now)
    return True


def prune(now: float | None = None) -> int:
    """Drop users with no attempts inside the window; returns how many."""
    now = time.monotonic() if now is None else now
    cutoff = now - WINDOW_SECONDS
    stale = [uid for uid, times in _attempts.items() if not any(t > cutoff for t in times)]
    for uid in stale:
        del _attempts[uid]
    return len(stale)


def _prune_if_due(now: float) -> None:
    global _last_prune
    if now - _last_prune >= WINDOW_SECONDS:
        _last_prune = now
        prune(now)


def tracked_users() -> set[int]:
    return set(_attempts)


def tracked_attempts(user_id: int) -> int:
    return len(_attempts.get(user_id, ()))


def reset() -> None:
    """Clear all state (tests)."""
    global _last_prune
    _attempts.clear()
    _last_prune = 0.0
