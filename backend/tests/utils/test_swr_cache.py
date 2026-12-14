"""Tests for app.utils.swr_cache: stale-while-revalidate on top of api_cache single-flight.

All time is a fake monotonic clock and all fetchers are in-process fakes; no network.
"""

import asyncio
import logging

import pytest

from app.cache import api_cache
from app.utils import swr_cache
from app.utils.swr_cache import swr_get, swr_peek

PREFIX = "swr_test:"
FRESH = 45
STALE = 600


class FakeClock:
    """Controllable replacement for time.monotonic."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
async def _isolate(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(swr_cache, "_monotonic", clock)
    await api_cache.delete_prefix(PREFIX)
    swr_cache._refresh_tasks.clear()
    yield clock
    await _drain_refreshes()
    await api_cache.delete_prefix(PREFIX)
    swr_cache._refresh_tasks.clear()


async def _drain_refreshes():
    tasks = list(swr_cache._refresh_tasks.values())
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=5)  # bounded: a parked refresh must not hang teardown
        for task in pending:
            task.cancel()
        await asyncio.sleep(0)


class CountingFetcher:
    """fetch_fn double: returns successive values, records reasons, optionally gated."""

    def __init__(self, values=("v1", "v2", "v3"), gate=None, usable=True):
        self.values = list(values)
        self.calls = []
        self.gate = gate
        self.usable = usable
        self.fail_on = set()

    async def __call__(self, reason):
        self.calls.append(reason)
        n = len(self.calls)
        if self.gate is not None:
            await self.gate.wait()
        if n in self.fail_on:
            raise RuntimeError("boom https://rpc.example/v2/SECRETKEY")
        return self.values[min(n, len(self.values)) - 1], self.usable


async def _get(key, fetcher):
    return await swr_get(key, fetcher, fresh_seconds=FRESH, stale_seconds=STALE, label="swr_test")


class TestFreshHit:
    async def test_miss_fetches_then_hit_skips_fetcher(self):
        fetcher = CountingFetcher()
        first = await _get(PREFIX + "a", fetcher)
        second = await _get(PREFIX + "a", fetcher)
        assert first == ("v1", "miss")
        assert second == ("v1", "hit")
        assert fetcher.calls == ["miss"]

    async def test_peek_reports_none_fresh_stale_and_expired(self, _isolate):
        clock = _isolate
        key = PREFIX + "peek"
        assert await swr_peek(key) == (None, "none")
        await _get(key, CountingFetcher())
        assert await swr_peek(key) == ("v1", "fresh")
        clock.advance(FRESH + 1)
        assert await swr_peek(key) == ("v1", "stale")
        clock.advance(STALE)
        assert await swr_peek(key) == (None, "none")

    async def test_separate_keys_never_share_entries(self):
        a, b = CountingFetcher(values=("A",)), CountingFetcher(values=("B",))
        assert (await _get(PREFIX + "ka", a))[0] == "A"
        assert (await _get(PREFIX + "kb", b))[0] == "B"
        assert (await _get(PREFIX + "ka", a)) == ("A", "hit")
        assert (await _get(PREFIX + "kb", b)) == ("B", "hit")
        assert a.calls == ["miss"] and b.calls == ["miss"]


class TestSingleFlight:
    async def test_two_concurrent_cold_callers_trigger_one_fetch(self):
        gate = asyncio.Event()
        fetcher = CountingFetcher(gate=gate)
        t1 = asyncio.ensure_future(_get(PREFIX + "sf", fetcher))
        t2 = asyncio.ensure_future(_get(PREFIX + "sf", fetcher))
        await asyncio.sleep(0.01)
        gate.set()
        r1, r2 = await asyncio.gather(t1, t2)
        assert len(fetcher.calls) == 1
        assert r1[0] == r2[0] == "v1"

    async def test_many_cold_callers_one_fetch(self):
        gate = asyncio.Event()
        fetcher = CountingFetcher(gate=gate)
        tasks = [asyncio.ensure_future(_get(PREFIX + "many", fetcher)) for _ in range(10)]
        await asyncio.sleep(0.01)
        gate.set()
        results = await asyncio.gather(*tasks)
        assert len(fetcher.calls) == 1
        assert {r[0] for r in results} == {"v1"}


class TestStaleWhileRevalidate:
    async def test_stale_value_served_while_exactly_one_refresh_runs(self, _isolate):
        clock = _isolate
        key = PREFIX + "swr"
        fetcher = CountingFetcher(values=("old", "new"))
        await _get(key, fetcher)
        clock.advance(FRESH + 1)

        gate = asyncio.Event()
        fetcher.gate = gate
        try:
            served = [await _get(key, fetcher)]
            first_refresh_tasks = list(swr_cache._refresh_tasks.values())
            served += [await _get(key, fetcher) for _ in range(2)]
            assert served == [("old", "stale")] * 3
            await asyncio.sleep(0.01)
            # one initial fetch + exactly one background refresh, not three
            assert fetcher.calls == ["miss", "refresh"]
            # and the later stale callers reused the running refresh task instead of spawning more
            assert len(first_refresh_tasks) == 1
            assert list(swr_cache._refresh_tasks.values()) == first_refresh_tasks
        finally:
            gate.set()  # never leave a refresh parked on the gate (it would hang teardown)

        await _drain_refreshes()
        assert await _get(key, fetcher) == ("new", "hit")
        assert fetcher.calls == ["miss", "refresh"]

    async def test_refresh_failure_keeps_last_good_value_and_logs(self, _isolate, caplog):
        clock = _isolate
        key = PREFIX + "fail"
        fetcher = CountingFetcher(values=("good", "never"))
        fetcher.fail_on = {2}
        await _get(key, fetcher)
        clock.advance(FRESH + 1)

        with caplog.at_level(logging.INFO, logger="app.utils.swr_cache"):
            assert await _get(key, fetcher) == ("good", "stale")
            await _drain_refreshes()

        assert any("background refresh failed" in r.getMessage() for r in caplog.records)
        # the error text (it can carry an RPC URL with an API key) must not be logged
        assert "SECRETKEY" not in caplog.text
        assert "RuntimeError" in caplog.text
        # the failure was not cached as a value: still serving the last good one
        assert await swr_peek(key) == ("good", "stale")

    async def test_unusable_refresh_result_is_not_cached(self, _isolate):
        clock = _isolate
        key = PREFIX + "unusable"
        fetcher = CountingFetcher(values=("good", "bad"))
        await _get(key, fetcher)
        clock.advance(FRESH + 1)
        fetcher.usable = False
        assert await _get(key, fetcher) == ("good", "stale")
        await _drain_refreshes()
        assert await swr_peek(key) == ("good", "stale")

    async def test_value_older_than_stale_window_is_refetched_in_foreground(self, _isolate):
        clock = _isolate
        key = PREFIX + "expired"
        fetcher = CountingFetcher(values=("old", "new"))
        await _get(key, fetcher)
        clock.advance(FRESH + STALE + 1)
        assert await _get(key, fetcher) == ("new", "miss")
        assert fetcher.calls == ["miss", "miss"]


class TestErrorsAreNeverCached:
    async def test_cold_exception_propagates_and_is_not_cached(self):
        key = PREFIX + "coldfail"
        fetcher = CountingFetcher()
        fetcher.fail_on = {1}
        with pytest.raises(RuntimeError):
            await _get(key, fetcher)
        assert await swr_peek(key) == (None, "none")
        # next caller fetches again (not served an error)
        assert await _get(key, fetcher) == ("v2", "miss")

    async def test_cold_unusable_result_is_returned_but_not_cached(self):
        key = PREFIX + "coldbad"
        fetcher = CountingFetcher(values=("partial", "whole"), usable=False)
        assert await _get(key, fetcher) == ("partial", "miss")
        assert await swr_peek(key) == (None, "none")
        fetcher.usable = True
        assert await _get(key, fetcher) == ("whole", "miss")
        assert await _get(key, fetcher) == ("whole", "hit")
