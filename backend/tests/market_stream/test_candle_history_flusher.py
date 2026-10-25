"""v3.57.30: persisted-candle writes run on ONE background flusher task.

Contract under test: ``persist_closed_history`` is enqueue-only (returns
ENQUEUED rows, never awaits the DB, never raises); a single writer task owns
all history writes on a 30s cadence plus a bounded drain at shutdown; the
buffer coalesces same-key rewrites (latest wins, distinct data never dropped
except oldest-first under the bound); failed chunks stay buffered for the
next flush; the loop never dies on an iteration failure.
"""

import asyncio
import time
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

import app.market_stream.pipeline_history as history_module
from app.market_stream.candle_history_store import load_history_windows
from app.market_stream.models import ClosedCandle


BASE_START = 1783857600  # aligned to every supported timeframe
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)


def _candle(
    start: int,
    *,
    product_id: str = "BTC-USD",
    timeframe: str = "FIVE_MINUTE",
    close: str = "100.5",
) -> ClosedCandle:
    close_decimal = Decimal(close)
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=Decimal("100.1"),
        high=max(Decimal("101.2"), close_decimal),
        low=min(Decimal("99.9"), close_decimal),
        close=close_decimal,
        volume=Decimal("1.25"),
        trade_count=12,
    )


def _mock_redis():
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    redis.lrange = AsyncMock(return_value=[])
    pipeline = MagicMock()
    pipeline.execute = AsyncMock()
    redis.pipeline.return_value = pipeline
    return redis


def _session_factory(async_engine):
    return async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)


def _series(starts, **kwargs):
    return [_candle(start, **kwargs) for start in starts]


async def _wait_until(predicate, timeout=5.0):
    started = time.monotonic()
    while not predicate():
        if time.monotonic() - started > timeout:
            raise TimeoutError("condition not met within timeout")
        await asyncio.sleep(0.02)


@pytest.fixture
async def pipeline_factory(async_engine):
    """Build history-configured pipelines; cancel stray flusher tasks after."""
    pipelines = []

    def _make(requirements, **overrides):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements(requirements)
        pipeline.configure_history_persistence(_session_factory(async_engine))
        for key, value in overrides.items():
            setattr(pipeline, key, value)
        pipelines.append(pipeline)
        return pipeline

    yield _make
    for pipeline in pipelines:
        task = pipeline._history_flusher_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class TestEnqueueContract:
    async def test_enqueue_returns_accepted_and_writes_nothing_until_flush(
        self, pipeline_factory, async_engine
    ):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)

        accepted = pipeline.persist_closed_history(_series([BASE_START, BASE_START + 300]))

        assert accepted == 2
        assert pipeline.history_write_failures == 0
        assert pipeline.history_write_dropped == 0
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert loaded[("BTC-USD", "FIVE_MINUTE")] == ()

    def test_unknown_series_are_not_accepted(self, pipeline_factory):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})

        accepted = pipeline.persist_closed_history(_series([BASE_START], product_id="NOPE-USD"))

        assert accepted == 0
        assert len(pipeline._history_buffer) == 0

    def test_no_factory_is_noop_and_starts_no_task(self):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})

        assert pipeline.persist_closed_history(_series([BASE_START])) == 0
        assert pipeline.start_history_flusher() is False
        assert pipeline._history_flusher_task is None

    def test_exploding_factory_enqueue_never_raises(self, async_engine):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})

        def _exploding_factory():
            raise ConnectionError("db is gone")

        pipeline.configure_history_persistence(_exploding_factory)

        assert pipeline.persist_closed_history(_series([BASE_START])) == 1
        assert pipeline.history_write_failures == 0


class TestCoalescing:
    async def test_same_key_rewrites_coalesce_to_one_write(
        self, pipeline_factory, async_engine, monkeypatch
    ):
        """Three enqueues of one key flush as a single write of the latest."""
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)

        real_one = history_module.persist_one_series
        calls = []

        async def _counting(factory_arg, product_id, timeframe, series_candles, lookback):
            calls.append(tuple(c.close for c in series_candles))
            return await real_one(factory_arg, product_id, timeframe, series_candles, lookback)

        monkeypatch.setattr(history_module, "persist_one_series", _counting)

        assert pipeline.persist_closed_history([_candle(BASE_START, close="100.5")]) == 1
        assert pipeline.persist_closed_history([_candle(BASE_START, close="101.5")]) == 1
        assert pipeline.persist_closed_history([_candle(BASE_START, close="102.5")]) == 1
        assert len(pipeline._history_buffer) == 1

        written = await pipeline.flush_history_buffer()

        assert written == 1
        assert len(calls) == 1
        assert calls[0] == (Decimal("102.5"),)
        assert pipeline.history_write_dropped == 0
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert loaded[("BTC-USD", "FIVE_MINUTE")][0].close == Decimal("102.5")

    async def test_distinct_keys_all_flush(self, pipeline_factory, async_engine):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)

        accepted = pipeline.persist_closed_history(_series([BASE_START, BASE_START + 300]))

        assert accepted == 2
        assert await pipeline.flush_history_buffer() == 2
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [BASE_START, BASE_START + 300]


class TestFlushCadence:
    async def test_background_task_drains_on_its_cadence(self, pipeline_factory, async_engine):
        pipeline = pipeline_factory(
            {("BTC-USD", "FIVE_MINUTE"): 5}, history_flush_interval_seconds=0.05
        )
        factory = _session_factory(async_engine)

        assert pipeline.persist_closed_history(_series([BASE_START])) == 1

        await _wait_until(lambda: pipeline.history_flush_cycles >= 1)
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})

        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [BASE_START]
        assert pipeline.history_last_flush_rows == 1

    async def test_flusher_task_starts_once(self, pipeline_factory):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})

        assert pipeline.start_history_flusher() is True
        first = pipeline._history_flusher_task
        assert pipeline.start_history_flusher() is True
        assert pipeline._history_flusher_task is first


class TestBufferBound:
    def test_over_bound_evicts_oldest_inserted_and_counts(
        self, pipeline_factory, monkeypatch
    ):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 200})
        monkeypatch.setattr(history_module, "HISTORY_BUFFER_CAPACITY", 4)

        for index in range(6):
            assert pipeline.persist_closed_history(_series([BASE_START + 300 * index])) == 1

        assert pipeline.history_buffer_evicted == 2
        starts = sorted(key[2] for key in pipeline._history_buffer)
        assert starts == [BASE_START + 300 * index for index in range(2, 6)]

    def test_rewrite_does_not_refresh_insertion_order(self, pipeline_factory, monkeypatch):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 200})
        monkeypatch.setattr(history_module, "HISTORY_BUFFER_CAPACITY", 2)

        pipeline.persist_closed_history(_series([BASE_START, BASE_START + 300]))
        pipeline.persist_closed_history([_candle(BASE_START, close="999.0")])
        pipeline.persist_closed_history(_series([BASE_START + 600]))

        assert pipeline.history_buffer_evicted == 1
        assert (("BTC-USD", "FIVE_MINUTE", BASE_START) not in pipeline._history_buffer)
        assert ("BTC-USD", "FIVE_MINUTE", BASE_START + 300) in pipeline._history_buffer
        assert ("BTC-USD", "FIVE_MINUTE", BASE_START + 600) in pipeline._history_buffer


class TestFailedChunksStayBuffered:
    async def test_failed_chunk_lands_on_next_flush(
        self, pipeline_factory, async_engine, monkeypatch
    ):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)
        pipeline.persist_closed_history(_series([BASE_START]))

        real_one = history_module.persist_one_series

        async def _explode(factory_arg, product_id, timeframe, series_candles, lookback):
            raise ConnectionError("db is gone")

        monkeypatch.setattr(history_module, "persist_one_series", _explode)
        assert await pipeline.flush_history_buffer() == 0
        assert pipeline.history_write_failures == 1
        assert len(pipeline._history_buffer) == 1

        monkeypatch.setattr(history_module, "persist_one_series", real_one)
        assert await pipeline.flush_history_buffer() == 1
        assert len(pipeline._history_buffer) == 0
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [BASE_START]


class TestHungDatabase:
    async def test_enqueue_stays_instant_while_flush_hangs(
        self, pipeline_factory, monkeypatch
    ):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _hang(factory_arg, product_id, timeframe, series_candles, lookback):
            entered.set()
            await release.wait()
            return len(series_candles)

        monkeypatch.setattr(history_module, "persist_one_series", _hang)
        pipeline.persist_closed_history(_series([BASE_START]))
        flush = asyncio.ensure_future(pipeline.flush_history_buffer())
        await entered.wait()

        started = time.monotonic()
        accepted = pipeline.persist_closed_history(_series([BASE_START + 300]))
        elapsed = time.monotonic() - started

        assert accepted == 1
        assert elapsed < 1.0
        assert pipeline.history_write_failures == 0
        release.set()
        assert await flush == 1

    async def test_shutdown_drain_completes_under_cap_with_hung_db(
        self, pipeline_factory, monkeypatch
    ):
        pipeline = pipeline_factory(
            {("BTC-USD", "FIVE_MINUTE"): 5},
            history_flush_chunk_timeout_seconds=0.2,
            history_call_deadline_seconds=0.5,
        )
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS", 2.0)

        async def _hang_forever(factory_arg, product_id, timeframe, series_candles, lookback):
            await asyncio.Event().wait()

        monkeypatch.setattr(history_module, "persist_one_series", _hang_forever)
        pipeline.persist_closed_history(_series([BASE_START]))

        started = time.monotonic()
        await pipeline.stop_history_flusher()
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
        assert len(pipeline._history_buffer) == 1

    async def test_shutdown_drain_persists_buffered_rows(
        self, pipeline_factory, async_engine
    ):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)
        pipeline.persist_closed_history(_series([BASE_START]))

        await pipeline.stop_history_flusher()

        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [BASE_START]


class TestLoopSurvival:
    async def test_iteration_failure_does_not_kill_the_loop(
        self, pipeline_factory, async_engine, monkeypatch
    ):
        pipeline = pipeline_factory(
            {("BTC-USD", "FIVE_MINUTE"): 5}, history_flush_interval_seconds=0.02
        )
        factory = _session_factory(async_engine)
        real_flush = pipeline.flush_history_buffer
        calls = []

        async def _fail_once():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return await real_flush()

        monkeypatch.setattr(pipeline, "flush_history_buffer", _fail_once)
        pipeline.persist_closed_history(_series([BASE_START]))
        assert pipeline.start_history_flusher() is True

        await _wait_until(lambda: len(calls) >= 2)
        await _wait_until(lambda: pipeline.history_last_flush_rows == 1)
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})

        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [BASE_START]
        assert pipeline.history_write_failures >= 1
        assert pipeline._history_flusher_task is not None
        assert not pipeline._history_flusher_task.done()


class TestLiveness:
    async def test_hung_db_shows_depth_and_age_then_drains(
        self, pipeline_factory, async_engine, monkeypatch
    ):
        from app.market_stream.health import pipeline_history_telemetry

        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)
        real_one = history_module.persist_one_series
        pipeline.persist_closed_history(_series([BASE_START]))
        assert await pipeline.flush_history_buffer() == 1

        pipeline.persist_closed_history(_series([BASE_START + 300, BASE_START + 600]))

        async def _explode(factory_arg, product_id, timeframe, series_candles, lookback):
            raise ConnectionError("db is gone")

        monkeypatch.setattr(history_module, "persist_one_series", _explode)
        assert await pipeline.flush_history_buffer() == 0

        await asyncio.sleep(0.05)
        telemetry = pipeline_history_telemetry(pipeline)

        assert telemetry["buffer_depth"] == 2
        assert telemetry["last_flush_age_seconds"] > 0.0
        assert telemetry["buffer_evicted"] == 0
        assert telemetry["flush_cycles"] == 2
        assert telemetry["last_flush_rows"] == 0

        monkeypatch.setattr(history_module, "persist_one_series", real_one)
        assert await pipeline.flush_history_buffer() == 2

        telemetry = pipeline_history_telemetry(pipeline)
        assert telemetry["buffer_depth"] == 0
        assert telemetry["last_flush_age_seconds"] < 5.0
        loaded = await load_history_windows(factory, {("BTC-USD", "FIVE_MINUTE"): 5})
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START, BASE_START + 300, BASE_START + 600,
        ]


class TestHistoryWritesKillSwitch:
    """C-048 item 5: CANDLE_HISTORY_WRITES=OFF disables the writer entirely
    (no enqueue, no drain task, flush is a no-op); default is ON. Boot-time
    restore reads are unchanged (covered by the restore tests)."""

    def test_off_disables_enqueue_and_task_start(self, pipeline_factory, monkeypatch):
        monkeypatch.setenv("CANDLE_HISTORY_WRITES", "OFF")
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 10})
        assert pipeline.persist_closed_history(_series([BASE_START])) == 0
        assert pipeline.history_buffer_depth() == 0
        assert pipeline.start_history_flusher() is False
        assert pipeline._history_flusher_task is None

    async def test_off_flush_is_noop_and_keeps_buffer(self, pipeline_factory, monkeypatch):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 10})
        assert pipeline.persist_closed_history(_series([BASE_START])) == 1
        monkeypatch.setenv("CANDLE_HISTORY_WRITES", "off")
        assert await pipeline.flush_history_buffer() == 0
        assert pipeline.history_buffer_depth() == 1

    @pytest.mark.parametrize("value", ["ON", "on", "1", "yes", "true", None])
    def test_on_values_enqueue(self, pipeline_factory, monkeypatch, value):
        if value is None:
            monkeypatch.delenv("CANDLE_HISTORY_WRITES", raising=False)
        else:
            monkeypatch.setenv("CANDLE_HISTORY_WRITES", value)
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 10})
        assert pipeline.persist_closed_history(_series([BASE_START])) == 1
        assert pipeline.history_buffer_depth() == 1


class TestBoundEvictionCost:
    """C-051 B1: bound eviction must be O(1). A full buffer during a DB
    outage must not block the event loop inside the close path — that stall
    is exactly what the flusher exists to prevent."""

    async def test_full_buffer_enqueue_stays_fast_and_evicts_oldest(self, pipeline_factory, gc_paused):
        products = [f"P{i:03}-USD" for i in range(30)]
        requirements = {(product, "FIVE_MINUTE"): 10 for product in products}
        pipeline = pipeline_factory(requirements)
        cap = history_module.HISTORY_BUFFER_CAPACITY

        def batch(offset, count):
            candles = []
            for n in range(offset, offset + count):
                product = products[n % len(products)]
                start = BASE_START + (n // len(products)) * 300
                candles.append(_candle(start, product_id=product))
            return candles

        assert pipeline.persist_closed_history(batch(0, cap)) == cap
        assert pipeline.history_buffer_depth() == cap
        oldest_key = ("P000-USD", "FIVE_MINUTE", BASE_START)

        # CPU time, not wall time: other processes loading the machine must not fail
        # this; a quadratic eviction would still blow far past the bound. The cyclic GC
        # is paused (gc_paused fixture): a full-suite heap makes one collection cost more
        # than the bound, which says nothing about the eviction algorithm under test.
        next_batch = batch(cap, 10_000)
        started = time.process_time()
        assert pipeline.persist_closed_history(next_batch) == 10_000
        elapsed = time.process_time() - started

        assert elapsed < 0.25, f"eviction blocked the loop for {elapsed:.2f}s CPU"
        assert pipeline.history_buffer_depth() == cap
        assert pipeline.history_buffer_evicted == 10_000
        assert oldest_key not in pipeline._history_buffer
        newest_key = (
            products[(cap + 9_999) % len(products)],
            "FIVE_MINUTE",
            BASE_START + ((cap + 9_999) // len(products)) * 300,
        )
        assert newest_key in pipeline._history_buffer


class TestFlushProgressGauges:
    """C-061: last_flush_age_seconds must track commit progress (not drained
    cycles), with a separate cycle-complete age and a deadline-hits counter."""

    async def test_partial_cycle_advances_commit_age_not_complete_age(
        self, pipeline_factory, monkeypatch
    ):
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)
        pipeline = pipeline_factory(
            {("BTC-USD", "FIVE_MINUTE"): 10, ("ETH-USD", "FIVE_MINUTE"): 10},
            history_call_deadline_seconds=0.1,
        )
        pipeline.persist_closed_history(_series([BASE_START]))
        pipeline.persist_closed_history(
            _series([BASE_START], product_id="ETH-USD")
        )
        calls = []

        async def slow_first_chunk(
            factory, product_id, timeframe, candles, lookback, *, writer_lock_held=False
        ):
            calls.append((product_id, timeframe))
            if len(calls) == 1:
                await asyncio.sleep(0.3)
            return len(candles)

        monkeypatch.setattr(pipeline, "_persist_one_chunk", slow_first_chunk)
        written = await pipeline.flush_history_buffer()
        assert written > 0
        assert pipeline.history_flush_deadline_hits == 1
        assert pipeline.history_last_flush_age_seconds() < 5.0
        assert pipeline.history_last_cycle_complete_age_seconds() == 0.0

    async def test_drained_cycle_advances_both_ages(self, pipeline_factory):
        pipeline = pipeline_factory({("BTC-USD", "FIVE_MINUTE"): 10})
        pipeline.persist_closed_history(_series([BASE_START]))
        assert await pipeline.flush_history_buffer() == 1
        assert pipeline.history_last_flush_age_seconds() < 5.0
        assert pipeline.history_last_cycle_complete_age_seconds() < 5.0
        assert pipeline.history_flush_deadline_hits == 0
