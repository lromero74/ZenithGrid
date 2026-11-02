"""
Tests for backend/app/cache.py

Covers:
- CacheEntry (TTL expiry logic)
- SimpleCache (get, set, delete, clear, delete_prefix, cleanup_expired, get_or_fetch)
- PersistentPortfolioCache (get, save, invalidate)
"""

import asyncio
from app.utils.timeutil import utcnow
import os
import time
import pytest
from datetime import timedelta
from unittest.mock import AsyncMock

from app.cache import CacheEntry, SimpleCache, PersistentPortfolioCache


# ---------------------------------------------------------------------------
# CacheEntry
# ---------------------------------------------------------------------------


class TestCacheEntry:
    """Tests for CacheEntry."""

    def test_not_expired_within_ttl(self):
        """Happy path: entry is not expired within TTL."""
        entry = CacheEntry("value", ttl_seconds=60)
        assert entry.is_expired() is False

    def test_expired_after_ttl(self):
        """Happy path: entry is expired when expires_at is in the past."""
        entry = CacheEntry("value", ttl_seconds=60)
        entry.expires_at = utcnow() - timedelta(seconds=1)
        assert entry.is_expired() is True

    def test_stores_value(self):
        """Happy path: value is stored correctly."""
        entry = CacheEntry({"key": "data"}, ttl_seconds=30)
        assert entry.value == {"key": "data"}

    def test_zero_ttl_immediately_expired(self):
        """Edge case: TTL of 0 means expires immediately (or near-immediately)."""
        entry = CacheEntry("value", ttl_seconds=0)
        # Might not be expired instantly due to timing, but should be expired very soon
        entry.expires_at = utcnow() - timedelta(milliseconds=1)
        assert entry.is_expired() is True


# ---------------------------------------------------------------------------
# SimpleCache
# ---------------------------------------------------------------------------


class TestSimpleCache:
    """Tests for SimpleCache."""

    @pytest.mark.asyncio
    async def test_set_and_get(self):
        """Happy path: set a value and get it back."""
        cache = SimpleCache()
        await cache.set("key1", "value1", ttl_seconds=60)
        result = await cache.get("key1")
        assert result == "value1"

    @pytest.mark.asyncio
    async def test_get_missing_key_returns_none(self):
        """Failure: missing key returns None."""
        cache = SimpleCache()
        result = await cache.get("nonexistent")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_expired_key_returns_none(self):
        """Edge case: expired entry returns None and is deleted."""
        cache = SimpleCache()
        await cache.set("key1", "value1", ttl_seconds=60)
        # Manually expire the entry
        cache._cache["key1"].expires_at = utcnow() - timedelta(seconds=1)
        result = await cache.get("key1")
        assert result is None
        assert "key1" not in cache._cache

    @pytest.mark.asyncio
    async def test_delete(self):
        """Happy path: delete removes entry."""
        cache = SimpleCache()
        await cache.set("key1", "value1", ttl_seconds=60)
        await cache.delete("key1")
        result = await cache.get("key1")
        assert result is None

    @pytest.mark.asyncio
    async def test_delete_nonexistent_key_no_error(self):
        """Edge case: deleting a missing key does not raise."""
        cache = SimpleCache()
        await cache.delete("nonexistent")  # Should not raise

    @pytest.mark.asyncio
    async def test_clear(self):
        """Happy path: clear removes all entries."""
        cache = SimpleCache()
        await cache.set("key1", "value1", ttl_seconds=60)
        await cache.set("key2", "value2", ttl_seconds=60)
        await cache.clear()
        assert await cache.get("key1") is None
        assert await cache.get("key2") is None

    @pytest.mark.asyncio
    async def test_delete_prefix(self):
        """Happy path: delete_prefix removes matching keys."""
        cache = SimpleCache()
        await cache.set("user:1:balance", 100, ttl_seconds=60)
        await cache.set("user:1:orders", [], ttl_seconds=60)
        await cache.set("user:2:balance", 200, ttl_seconds=60)
        await cache.delete_prefix("user:1:")
        assert await cache.get("user:1:balance") is None
        assert await cache.get("user:1:orders") is None
        assert await cache.get("user:2:balance") == 200

    @pytest.mark.asyncio
    async def test_delete_prefix_no_matches(self):
        """Edge case: no matching prefix does nothing."""
        cache = SimpleCache()
        await cache.set("key1", "value1", ttl_seconds=60)
        await cache.delete_prefix("nomatch:")
        assert await cache.get("key1") == "value1"

    @pytest.mark.asyncio
    async def test_delete_prefix_clears_negative_cache(self):
        """Failure (pre-fix): invalidation left stale not-found verdicts."""
        cache = SimpleCache()
        await cache.mark_not_found("balance_USD", 60)
        await cache.mark_not_found("other_USD", 60)
        await cache.delete_prefix("balance_")
        assert await cache.is_not_found("balance_USD") is False
        assert await cache.is_not_found("other_USD") is True

    @pytest.mark.asyncio
    async def test_cleanup_expired(self):
        """Happy path: cleanup_expired removes expired entries only."""
        cache = SimpleCache()
        await cache.set("fresh", "value1", ttl_seconds=60)
        await cache.set("stale", "value2", ttl_seconds=60)
        cache._cache["stale"].expires_at = utcnow() - timedelta(seconds=1)
        await cache.cleanup_expired()
        assert await cache.get("fresh") == "value1"
        assert "stale" not in cache._cache


class TestSimpleCacheNegativeCache:
    """Tests for SimpleCache negative cache (not-found tracking)."""

    @pytest.mark.asyncio
    async def test_mark_and_check_not_found(self):
        """Happy path: marking a key as not-found makes is_not_found return True."""
        cache = SimpleCache()
        await cache.mark_not_found("price_TON-BTC", ttl_seconds=300)
        assert await cache.is_not_found("price_TON-BTC") is True

    @pytest.mark.asyncio
    async def test_unknown_key_not_found_returns_false(self):
        """Happy path: unknown key returns False."""
        cache = SimpleCache()
        assert await cache.is_not_found("price_ETH-BTC") is False

    @pytest.mark.asyncio
    async def test_expired_not_found_returns_false(self):
        """Edge case: expired not-found entry returns False and is cleaned up."""
        cache = SimpleCache()
        await cache.mark_not_found("price_OLD-BTC", ttl_seconds=300)
        # Manually expire
        cache._not_found["price_OLD-BTC"] = time.monotonic() - 1
        assert await cache.is_not_found("price_OLD-BTC") is False
        assert "price_OLD-BTC" not in cache._not_found

    @pytest.mark.asyncio
    async def test_clear_removes_not_found(self):
        """Happy path: clear() removes not-found entries too."""
        cache = SimpleCache()
        await cache.mark_not_found("price_TON-BTC", ttl_seconds=300)
        await cache.clear()
        assert await cache.is_not_found("price_TON-BTC") is False

    @pytest.mark.asyncio
    async def test_cleanup_expired_removes_stale_not_found(self):
        """Happy path: cleanup_expired removes expired not-found entries."""
        cache = SimpleCache()
        await cache.mark_not_found("price_STALE-BTC", ttl_seconds=300)
        cache._not_found["price_STALE-BTC"] = time.monotonic() - 1
        await cache.mark_not_found("price_FRESH-BTC", ttl_seconds=300)
        await cache.cleanup_expired()
        assert "price_STALE-BTC" not in cache._not_found
        assert await cache.is_not_found("price_FRESH-BTC") is True

    @pytest.mark.asyncio
    async def test_not_found_independent_of_positive_cache(self):
        """Edge case: not-found and positive cache are independent."""
        cache = SimpleCache()
        await cache.set("price_ETH-BTC", 0.05, ttl_seconds=60)
        await cache.mark_not_found("price_TON-BTC", ttl_seconds=300)
        # Positive cache unaffected
        assert await cache.get("price_ETH-BTC") == 0.05
        assert await cache.is_not_found("price_ETH-BTC") is False
        # Negative cache unaffected
        assert await cache.is_not_found("price_TON-BTC") is True
        assert await cache.get("price_TON-BTC") is None


class TestSimpleCacheGetOrFetch:
    """Tests for SimpleCache.get_or_fetch()."""

    @pytest.mark.asyncio
    async def test_get_or_fetch_cache_hit(self):
        """Happy path: returns cached value without calling fetch_fn."""
        cache = SimpleCache()
        await cache.set("key1", "cached_value", ttl_seconds=60)
        fetch_fn = AsyncMock(return_value="new_value")
        result = await cache.get_or_fetch("key1", fetch_fn, ttl_seconds=60)
        assert result == "cached_value"
        fetch_fn.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_or_fetch_cache_miss_calls_fetch(self):
        """Happy path: cache miss calls fetch_fn and caches result."""
        cache = SimpleCache()
        fetch_fn = AsyncMock(return_value="fetched_value")
        result = await cache.get_or_fetch("key1", fetch_fn, ttl_seconds=60)
        assert result == "fetched_value"
        fetch_fn.assert_called_once()
        # Verify it was cached
        assert await cache.get("key1") == "fetched_value"

    @pytest.mark.asyncio
    async def test_get_or_fetch_propagates_exception(self):
        """Failure: exception from fetch_fn propagates and cleans up in-flight."""
        import asyncio as _asyncio
        cache = SimpleCache()
        fetch_fn = AsyncMock(side_effect=ValueError("fetch failed"))
        loop = _asyncio.get_running_loop()
        with pytest.raises(ValueError, match="fetch failed"):
            await cache.get_or_fetch("key1", fetch_fn, ttl_seconds=60)
        # In-flight must be cleaned up — key is (loop_id, cache_key) after fix
        assert (id(loop), "key1") not in cache._in_flight

    @pytest.mark.asyncio
    async def test_get_or_fetch_single_flight(self):
        """Edge case: concurrent callers share a single fetch."""
        cache = SimpleCache()
        call_count = 0

        async def slow_fetch():
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.05)
            return "result"

        # Launch two concurrent get_or_fetch calls
        results = await asyncio.gather(
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60),
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60),
        )
        assert results[0] == "result"
        assert results[1] == "result"
        assert call_count == 1  # Only one actual fetch

    @pytest.mark.asyncio
    async def test_get_or_fetch_cancelled_leader_keeps_shared_fetch(self):
        """A leader cancelled mid-fetch (pair fetch-budget timeout) must NOT
        kill the shared fetch: it runs on as a loop-owned task under shield,
        the follower still gets the value, and the key ends up cached
        (RED pre-fix: follower gets TimeoutError, key uncached, next caller
        restarts the whole fetch)."""
        cache = SimpleCache()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_fetch():
            entered.set()
            await release.wait()
            return "shared-value"

        leader = asyncio.create_task(
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60)
        )
        await entered.wait()
        follower = asyncio.create_task(
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60)
        )
        await asyncio.sleep(0.05)  # let the follower attach to the future
        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader
        # Shared fetch survived the leader: release it, follower served.
        release.set()
        assert await asyncio.wait_for(follower, timeout=5) == "shared-value"
        assert await cache.get("key1") == "shared-value"

    @pytest.mark.asyncio
    async def test_get_or_fetch_cancelled_leader_propagates_fetch_failure(self):
        """If the shared fetch itself fails after the leader is gone,
        followers get the fetch error (not a hang, not CancelledError),
        and nothing is cached.
        (Supersedes the old releases-followers contract: since the shield
        fix, followers wait for the shared fetch instead of failing fast.)"""
        cache = SimpleCache()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def failing_fetch():
            entered.set()
            await release.wait()
            raise ValueError("boom")

        leader = asyncio.create_task(
            cache.get_or_fetch("key1", failing_fetch, ttl_seconds=60)
        )
        await entered.wait()
        follower = asyncio.create_task(
            cache.get_or_fetch("key1", failing_fetch, ttl_seconds=60)
        )
        await asyncio.sleep(0.05)  # let the follower attach to the future
        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader
        release.set()
        with pytest.raises(ValueError, match="boom"):
            await asyncio.wait_for(follower, timeout=5)
        assert await cache.get("key1") is None
        assert not cache._in_flight  # no stranded single-flight slots

    @pytest.mark.asyncio
    async def test_get_or_fetch_late_arrival_shares_running_fetch(self):
        """A caller arriving after the leader was cancelled, while the
        shared fetch still runs, must attach to it: exactly one fetch
        call, late arrival served, cache warm. (RED pre-fix: the leader's
        finally pops the slot, so the late arrival starts a 2nd fetch.)"""
        cache = SimpleCache()
        calls = 0
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_fetch():
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return "v"

        leader = asyncio.create_task(
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60)
        )
        await entered.wait()
        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader
        late = asyncio.create_task(
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60)
        )
        await asyncio.sleep(0.05)  # let the late arrival attach
        release.set()
        assert await asyncio.wait_for(late, timeout=5) == "v"
        assert calls == 1, f"single-flight broken: fetch ran {calls}x"
        assert await cache.get("key1") == "v"
        assert not cache._in_flight  # slot released once the fetch settled

    @pytest.mark.asyncio
    async def test_get_or_fetch_cancelled_fetch_gives_followers_timeout_error(self):
        """If the SHARED fetch task itself is cancelled (not just the
        leader), parked followers must get a catchable TimeoutError — not
        CancelledError, which looks like their own cancellation and slips
        past `except Exception` handlers. (RED pre-fix: future.cancel().)"""
        cache = SimpleCache()
        entered = asyncio.Event()
        release = asyncio.Event()
        fetch_tasks = []

        async def doomed_fetch():
            fetch_tasks.append(asyncio.current_task())
            entered.set()
            await release.wait()
            return "v"

        leader = asyncio.create_task(
            cache.get_or_fetch("key1", doomed_fetch, ttl_seconds=60)
        )
        await entered.wait()
        follower = asyncio.create_task(
            cache.get_or_fetch("key1", doomed_fetch, ttl_seconds=60)
        )
        await asyncio.sleep(0.05)  # let the follower attach
        assert len(fetch_tasks) == 1
        fetch_tasks[0].cancel()  # kill the shared fetch itself
        with pytest.raises(asyncio.TimeoutError, match="single-flight"):
            await asyncio.wait_for(follower, timeout=5)
        with pytest.raises(asyncio.CancelledError):
            await leader
        assert await cache.get("key1") is None  # failure warms nothing
        assert not cache._in_flight

    @pytest.mark.asyncio
    async def test_bridge_cache_set_task_tracked_and_released(self):
        """The fire-and-forget cache.set task scheduled by _bridge must be
        strongly referenced until done (asyncio holds tasks weakly; an
        unreferenced task can be GC'd before it runs), then discarded.
        (RED pre-fix: no tracking set.)"""
        cache = SimpleCache()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_fetch():
            entered.set()
            await release.wait()
            return "v"

        leader = asyncio.create_task(
            cache.get_or_fetch("key1", slow_fetch, ttl_seconds=60)
        )
        await entered.wait()
        leader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader
        release.set()
        await asyncio.sleep(0.2)  # flush the bg set task + discard callback
        assert await cache.get("key1") == "v"  # bg set ran, not GC'd
        assert cache._background_tasks == set()  # discard wired


# ---------------------------------------------------------------------------
# PersistentPortfolioCache
# ---------------------------------------------------------------------------


class TestPersistentPortfolioCache:
    """Tests for PersistentPortfolioCache."""

    @pytest.mark.asyncio
    async def test_save_and_get(self, tmp_path):
        """Happy path: save portfolio and retrieve it."""
        cache = PersistentPortfolioCache()
        cache._cache_dir = str(tmp_path)

        portfolio = {"total_value": 10000, "positions": []}
        await cache.save(1, portfolio)
        result = await cache.get(1)
        assert result is not None
        assert result["total_value"] == 10000
        # _saved_at metadata should be removed
        assert "_saved_at" not in result

    @pytest.mark.asyncio
    async def test_get_missing_user_returns_none(self, tmp_path):
        """Failure: user with no cached data returns None."""
        cache = PersistentPortfolioCache()
        cache._cache_dir = str(tmp_path)
        assert await cache.get(999) is None

    @pytest.mark.asyncio
    async def test_invalidate_single_user(self, tmp_path):
        """Happy path: invalidate removes specific user cache."""
        cache = PersistentPortfolioCache()
        cache._cache_dir = str(tmp_path)

        await cache.save(1, {"total_value": 10000})
        await cache.save(2, {"total_value": 20000})
        await cache.invalidate(key=1)
        assert await cache.get(1) is None
        assert (await cache.get(2))["total_value"] == 20000

    @pytest.mark.asyncio
    async def test_invalidate_all_users(self, tmp_path):
        """Happy path: invalidate with no user_id clears all."""
        cache = PersistentPortfolioCache()
        cache._cache_dir = str(tmp_path)

        await cache.save(1, {"total_value": 10000})
        await cache.save(2, {"total_value": 20000})
        await cache.invalidate()
        assert await cache.get(1) is None
        assert await cache.get(2) is None

    @pytest.mark.asyncio
    async def test_get_corrupt_json_returns_none(self, tmp_path):
        """Failure: corrupt JSON file returns None gracefully."""
        cache = PersistentPortfolioCache()
        cache._cache_dir = str(tmp_path)

        # Write corrupt JSON
        path = os.path.join(str(tmp_path), "user_1.json")
        with open(path, "w") as f:
            f.write("not valid json{{{")

        result = await cache.get(1)
        assert result is None

    @pytest.mark.asyncio
    async def test_save_does_not_mutate_input(self, tmp_path):
        """Edge case: save does not permanently mutate the input dict."""
        cache = PersistentPortfolioCache()
        cache._cache_dir = str(tmp_path)

        portfolio = {"total_value": 10000}
        await cache.save(1, portfolio)
        # Original dict should not have _saved_at (save creates a copy)
        assert "_saved_at" not in portfolio
