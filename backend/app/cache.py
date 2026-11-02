"""
Simple in-memory cache for API responses

Reduces API spam by caching balance and price checks.
Includes persistent portfolio cache that survives restarts.
"""

import asyncio
from app.utils.timeutil import utcnow
from datetime import datetime
import json
import logging
import os
import threading
import time
from datetime import timedelta
from typing import Any, Awaitable, Callable, Dict, Optional, Set

logger = logging.getLogger(__name__)


class CacheEntry:
    """Single cache entry with TTL"""

    def __init__(self, value: Any, ttl_seconds: int):
        self.value = value
        self.expires_at = utcnow() + timedelta(seconds=ttl_seconds)

    def is_expired(self) -> bool:
        return utcnow() >= self.expires_at


class SimpleCache:
    """
    Simple in-memory cache with TTL support

    Thread-safe for asyncio use. Supports single-flight pattern to prevent
    thundering herd on cache expiry (multiple concurrent fetches for same key).
    """

    def __init__(self):
        self._cache: Dict[str, CacheEntry] = {}
        # threading.Lock (not asyncio.Lock) so cache is safe from both the
        # main event loop and the secondary event loop.  No `await` expression
        # appears inside any of the lock-guarded blocks — all operations are
        # pure dict reads/writes, which are fine under a threading.Lock.
        self._lock = threading.Lock()
        # In-flight futures: (loop_id, key) -> Future (prevents thundering herd).
        # Keyed by (id(loop), key) so Futures from different event loops never
        # share a slot — awaiting a Future from the wrong loop raises RuntimeError.
        self._in_flight: Dict[tuple, asyncio.Future] = {}
        # Fire-and-forget background tasks (cache.set bridges): asyncio holds
        # tasks weakly, so an unreferenced task can be GC'd before it runs.
        # Discarded via done-callback when each task finishes.
        self._background_tasks: Set[asyncio.Task] = set()
        # Negative cache: key -> monotonic expiry time
        self._not_found: Dict[str, float] = {}

    async def get(self, key: str) -> Optional[Any]:
        """Get value from cache if not expired"""
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None

            if entry.is_expired():
                del self._cache[key]
                return None

            return entry.value

    async def set(self, key: str, value: Any, ttl_seconds: int):
        """Set value in cache with TTL"""
        with self._lock:
            self._cache[key] = CacheEntry(value, ttl_seconds)

    async def delete(self, key: str):
        """Delete a cache entry"""
        with self._lock:
            if key in self._cache:
                del self._cache[key]

    async def mark_not_found(self, key: str, ttl_seconds: int):
        """Mark a key as not-found with a TTL (negative cache)."""
        with self._lock:
            self._not_found[key] = time.monotonic() + ttl_seconds

    async def is_not_found(self, key: str) -> bool:
        """Check if a key is negative-cached. Lazily removes expired entries."""
        with self._lock:
            expiry = self._not_found.get(key)
            if expiry is None:
                return False
            if time.monotonic() >= expiry:
                del self._not_found[key]
                return False
            return True

    async def clear(self):
        """Clear all cache entries"""
        with self._lock:
            self._cache.clear()
            self._not_found.clear()

    async def delete_prefix(self, prefix: str):
        """Delete all cache entries whose keys start with the given prefix.

        Covers the negative cache too — otherwise an invalidated scope
        keeps serving stale "not found" verdicts past the invalidation.
        """
        with self._lock:
            keys_to_delete = [key for key in self._cache if key.startswith(prefix)]
            for key in keys_to_delete:
                del self._cache[key]
            nf_to_delete = [key for key in self._not_found if key.startswith(prefix)]
            for key in nf_to_delete:
                del self._not_found[key]

    async def cleanup_expired(self):
        """Remove all expired entries"""
        with self._lock:
            expired_keys = [key for key, entry in self._cache.items() if entry.is_expired()]
            for key in expired_keys:
                del self._cache[key]
            now = time.monotonic()
            expired_nf = [key for key, expiry in self._not_found.items() if now >= expiry]
            for key in expired_nf:
                del self._not_found[key]

    async def get_or_fetch(
        self, key: str, fetch_fn: Callable[[], Awaitable[Any]], ttl_seconds: int
    ) -> Any:
        """
        Get from cache or fetch with single-flight protection.

        If the key is cached and valid, returns immediately.
        If not cached, the first caller fetches via fetch_fn while subsequent
        concurrent callers await the same result (no thundering herd).

        Args:
            key: Cache key
            fetch_fn: Async callable that produces the value
            ttl_seconds: TTL for the cached result
        """
        # Fast path: check cache
        cached = await self.get(key)
        if cached is not None:
            return cached

        # Key by (loop_id, key) so Futures from different event loops never share
        # a slot.  Within one loop asyncio is cooperative — no preemption between
        # the dict check and the dict write — so the single-flight guarantee holds.
        loop = asyncio.get_running_loop()
        loop_key = (id(loop), key)

        # Check if another coroutine on THIS loop is already fetching this key
        if loop_key in self._in_flight:
            return await self._in_flight[loop_key]

        # We're the first on this loop — create a future and fetch.
        # The fetch runs as a loop-owned task awaited through a shield, so a
        # leader killed by a wait_for budget does NOT kill the shared fetch:
        # followers stay parked on the future until the task completes and
        # still get the value (previously they got TimeoutError and the next
        # caller restarted the whole fetch).
        future: asyncio.Future = loop.create_future()
        # Prevent "Future exception was never retrieved" when no concurrent
        # waiters exist — the caller handles the error via re-raise below.
        future.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
        self._in_flight[loop_key] = future
        # ensure_future (not create_task) so any awaitable fetch_fn keeps
        # working, not just coroutine functions.
        fetch_task = asyncio.ensure_future(fetch_fn())

        def _bridge(done_task: asyncio.Task) -> None:
            if future.done():
                # Leader already settled the future; consume the outcome so
                # a failed task never warns about an unretrieved exception.
                if not done_task.cancelled():
                    done_task.exception()
                return
            try:
                result = done_task.result()
            except asyncio.CancelledError:
                # The shared fetch itself died: followers must get a catchable
                # error, not CancelledError (which looks like their own
                # cancellation and slips past `except Exception` handlers at
                # call sites) — the old single-flight contract.
                future.set_exception(
                    asyncio.TimeoutError(
                        f"single-flight fetch for {key!r} cancelled; retry"
                    )
                )
                return
            except Exception as exc:
                future.set_exception(exc)
                return
            # Leader is gone (cancelled) but the shared fetch succeeded: warm
            # the cache for the next caller (scheduled before the follower
            # wakeups below, so it lands first), then serve the followers.
            # The set task is strongly referenced until done (see __init__).
            if not loop.is_closed():
                bg_task = loop.create_task(self.set(key, result, ttl_seconds))
                self._background_tasks.add(bg_task)
                bg_task.add_done_callback(self._background_tasks.discard)
            future.set_result(result)

        def _release_slot() -> None:
            # Evict only our own generation: never drop a newer slot.
            if self._in_flight.get(loop_key) is future:
                self._in_flight.pop(loop_key, None)

        _orig_bridge = _bridge

        def _bridge_and_release(done_task: asyncio.Task) -> None:
            try:
                _orig_bridge(done_task)
            finally:
                _release_slot()

        fetch_task.add_done_callback(_bridge_and_release)

        try:
            result = await asyncio.shield(fetch_task)
        except BaseException as exc:
            # The shared future must ALWAYS complete: a bare `except
            # Exception` misses CancelledError (BaseException), so a leader
            # killed by a wait_for budget left followers hanging on a
            # never-completing future until their own budgets fired.
            if isinstance(exc, asyncio.CancelledError):
                # Leader cancelled: the shared task runs on; _bridge settles
                # the future when it finishes. Re-raise for the leader.
                raise
            if not future.done():
                if isinstance(exc, Exception):
                    future.set_exception(exc)
                else:
                    future.cancel()
            raise
        else:
            if not future.done():
                # _bridge has not run yet (slow callback scheduling): settle
                # here so the cache is warm before any follower resumes.
                await self.set(key, result, ttl_seconds)
                future.set_result(result)
            return result
        finally:
            # Preserve single-flight for late arrivals: while the shared
            # fetch is still running, keep the slot so a newcomer attaches
            # to it instead of starting a second fetch. _bridge_and_release
            # pops the slot (identity-checked) once the fetch settles.
            if fetch_task.done():
                self._in_flight.pop(loop_key, None)


# Global cache instance
api_cache = SimpleCache()


class PersistentPortfolioCache:
    """
    Disk-backed portfolio cache that survives backend restarts.

    Stores portfolio responses as JSON files so the first request after a
    restart can return data immediately instead of waiting for Coinbase API.
    """

    def __init__(self):
        _backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._cache_dir = os.path.join(_backend_dir, ".portfolio_cache")
        os.makedirs(self._cache_dir, exist_ok=True)
        # threading.Lock: all lock-guarded blocks contain only sync file I/O
        # (no await), so threading.Lock is correct and works from any event loop.
        self._lock = threading.Lock()

    # Reject entries older than this so a restart can't serve hours-old data.
    # Keep generous vs the 25s in-memory TTL — this is the cold-start fallback.
    _MAX_AGE_SECONDS = 120

    def _path(self, key: str) -> str:
        # key is namespaced by the caller (e.g. "acct_5" vs "user_5") so an
        # account-scoped portfolio and a user-aggregate never collide on disk.
        return os.path.join(self._cache_dir, f"{key}.json")

    async def get(self, key: str) -> Optional[dict]:
        """Load cached portfolio from disk. Returns None if missing or stale.

        Runs the blocking file I/O in a thread so it never stalls the event loop.
        """
        return await asyncio.to_thread(self._get_sync, key)

    def _get_sync(self, key: str) -> Optional[dict]:
        with self._lock:
            path = self._path(key)
            if not os.path.exists(path):
                return None
            try:
                with open(path, "r") as f:
                    data = json.load(f)
                saved_at = data.get("_saved_at", "")
                try:
                    age = (utcnow() - datetime.fromisoformat(saved_at)).total_seconds() if saved_at else None
                except Exception:
                    age = None
                if age is None or age > self._MAX_AGE_SECONDS:
                    return None  # missing/unparseable timestamp or too old → treat as miss
                logger.info(
                    f"Loaded persistent portfolio cache for {key} "
                    f"(saved {saved_at}, age {age:.0f}s)"
                )
                # Remove internal metadata before returning
                data.pop("_saved_at", None)
                return data
            except Exception as e:
                logger.warning(f"Failed to read portfolio cache: {e}")
                return None

    async def save(self, key: str, portfolio_data: dict):
        """Persist portfolio response to disk (blocking I/O off the event loop)."""
        await asyncio.to_thread(self._save_sync, key, portfolio_data)

    def _save_sync(self, key: str, portfolio_data: dict):
        with self._lock:
            path = self._path(key)
            try:
                data = dict(portfolio_data)
                data["_saved_at"] = utcnow().isoformat()
                with open(path, "w") as f:
                    json.dump(data, f)
            except Exception as e:
                logger.warning(f"Failed to write portfolio cache: {e}")

    async def invalidate(self, key: Optional[str] = None):
        """Remove cached portfolio files."""
        with self._lock:
            if key is not None:
                path = self._path(key)
                if os.path.exists(path):
                    os.remove(path)
            else:
                # Clear all
                for f in os.listdir(self._cache_dir):
                    if f.endswith(".json"):
                        os.remove(os.path.join(self._cache_dir, f))


portfolio_cache = PersistentPortfolioCache()
