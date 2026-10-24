"""Hotfix v3.57.28 + flusher v3.57.30: persisted-candle writes never stall the close path.

Prod evidence (2026-10-01, read-only): ~80 asyncpg DeadlockDetected in 12h on
``DELETE FROM trading.stream_candle_history ... WHERE start NOT IN (...)``
(the trim), aborting canonical-finalize and repair iterations.

v3.57.30 moved every history write off the close path into ONE background
flusher task per trader process: ``persist_closed_history`` is enqueue-only
(returns ENQUEUED rows, never awaits the DB, never raises) and the flusher
owns all writes. These tests pin the enqueue contract:

- the same trim interleaving raises no DeadlockDetected on real PostgreSQL;
- a write storm through a tiny pool completes (one writer, one session);
- a dead/slow database never raises into the close path (buffered; failures
  surface at flush time, counted, logged one-line without tracebacks);
- a crash mid-series rolls that series back (one transaction per chunk) while
  the failed chunk stays buffered for the next flush.
"""

import asyncio
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession, create_async_engine

from app.market_stream import pipeline_history as history_mixin
from app.market_stream.candle_history_store import (
    load_history_windows,
    persist_one_series,
)
from app.market_stream.models import ClosedCandle
from app.models import Base
from app.models.trading import StreamCandleHistory


BASE_START = 1783857600  # aligned to every supported timeframe
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)

_TEST_PG_URL = os.environ.get("TEST_DATABASE_URL", "")
_NEEDS_PG = pytest.mark.skipif(
    "postgresql" not in _TEST_PG_URL,
    reason="needs TEST_DATABASE_URL pointing at scratch PostgreSQL",
)


def _candle(
    start: int,
    *,
    product_id: str = "BTC-USD",
    timeframe: str = "FIVE_MINUTE",
    close: str = "100.5",
    synthetic: bool = False,
) -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe=timeframe,
        start=start,
        open=Decimal("100.1"),
        high=Decimal("101.2"),
        low=Decimal("99.9"),
        close=Decimal(close),
        volume=Decimal("1.25"),
        trade_count=12,
        _synthetic=synthetic,
        _synthetic_count=3 if synthetic else 0,
        _synthetic_total=5 if synthetic else 0,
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


@pytest.fixture
async def pg_engine():
    """Scratch PostgreSQL engine with a tiny pool (never production)."""
    engine = create_async_engine(
        _TEST_PG_URL,
        echo=False,
        pool_size=1,
        max_overflow=0,
        pool_timeout=2,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


class TestWriterFailureIsolation:
    @pytest.mark.asyncio
    async def test_dead_database_never_raises_into_close_path(self, async_engine):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})

        def _exploding_factory():
            raise ConnectionError("db is gone")

        pipeline.configure_history_persistence(_exploding_factory)

        # Enqueue-only: accepted, never raises, nothing counted yet.
        assert pipeline.persist_closed_history(_series([BASE_START])) == 1
        assert pipeline.history_write_failures == 0

        # The failure surfaces at flush time; the chunk stays buffered.
        assert await pipeline.flush_history_buffer() == 0
        assert pipeline.history_write_failures == 1
        assert len(pipeline._history_buffer) == 1
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_slow_database_times_out_and_counts(self, async_engine, caplog):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)
        pipeline.configure_history_persistence(factory)
        pipeline.history_flush_chunk_timeout_seconds = 0.2

        async def _slow(factory_arg, product_id, timeframe, series_candles, lookback):
            await asyncio.sleep(5)
            return 99

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(history_mixin, "persist_one_series", _slow)
        try:
            started = time.monotonic()
            accepted = pipeline.persist_closed_history(_series([BASE_START]))
            enqueue_elapsed = time.monotonic() - started
            started = time.monotonic()
            written = await pipeline.flush_history_buffer()
            elapsed = time.monotonic() - started
        finally:
            monkeypatch.undo()

        assert accepted == 1
        assert enqueue_elapsed < 1.0
        assert written == 0
        assert pipeline.history_write_failures == 1
        assert len(pipeline._history_buffer) == 1
        assert elapsed < 2.0
        timeout_lines = [
            record for record in caplog.records
            if "candle history chunk timed out" in record.message
        ]
        assert len(timeout_lines) == 1
        assert "product=BTC-USD timeframe=FIVE_MINUTE" in timeout_lines[0].message
        assert timeout_lines[0].exc_info is None
        await pipeline.stop_history_flusher()


class TestBoundedClosePath:
    @pytest.mark.asyncio
    async def test_hanging_database_storm_stays_bounded(self, async_engine):
        """25 enqueues against a hung database: aggregate wall time is flat.

        The close path never touches the database, so every enqueue is
        accepted instantly and failures surface only at flush time, where the
        failed chunks stay buffered. After recovery one flush drains all.
        """
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        pipeline.configure_requirements(lookbacks)
        factory = _session_factory(async_engine)
        pipeline.configure_history_persistence(factory)

        async def _hang_forever(factory_arg, product_id, timeframe, series_candles, lookback):
            await asyncio.Event().wait()

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(history_mixin, "persist_one_series", _hang_forever)
        try:
            started = time.monotonic()
            results = [
                pipeline.persist_closed_history(_series([BASE_START + 300 * i]))
                for i in range(25)
            ]
            elapsed = time.monotonic() - started
        finally:
            monkeypatch.undo()

        assert results == [1] * 25
        assert elapsed < 2.0
        assert pipeline.history_write_failures == 0
        assert pipeline.history_write_dropped == 0
        assert len(pipeline._history_buffer) == 25

        assert await pipeline.flush_history_buffer() == 25
        loaded = await load_history_windows(factory, lookbacks)
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START + 300 * i for i in range(19, 25)
        ]
        await pipeline.stop_history_flusher()

    def test_flusher_chunk_bound_is_ten_seconds(self):
        from app.market_stream import pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        assert history_module.HISTORY_FLUSH_CHUNK_TIMEOUT_SECONDS == 10.0
        pipeline = StreamCandlePipeline(redis=_mock_redis())
        assert pipeline.history_flush_chunk_timeout_seconds == 10.0

    @pytest.mark.asyncio
    async def test_busy_writer_drops_are_counted_not_failed(self, async_engine):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})
        pipeline.configure_history_persistence(_session_factory(async_engine))

        # The close path takes no lock: enqueues are accepted even mid-write
        # and coalesce to one buffered key.
        async with pipeline._history_write_lock:
            accepted = [
                pipeline.persist_closed_history(_series([BASE_START]))
                for _ in range(3)
            ]

        assert accepted == [1, 1, 1]
        assert pipeline.history_write_dropped == 0
        assert pipeline.history_write_failures == 0

        # A flush shed on the held lock counts the drop and keeps the data
        # buffered; once released the same data drains with no failure.
        async with pipeline._history_write_lock:
            assert await pipeline.flush_history_buffer() == 0
        assert pipeline.history_write_dropped == 1
        assert len(pipeline._history_buffer) == 1

        assert await pipeline.flush_history_buffer() == 1
        assert pipeline.history_write_failures == 0
        await pipeline.stop_history_flusher()


class TestTrimDeadlock:
    @_NEEDS_PG
    @pytest.mark.asyncio
    async def test_reverse_order_writers_never_deadlock(self, pg_engine):
        """Same rows, opposite order, repeated: the prod deadlock shape."""
        from sqlalchemy.exc import DBAPIError

        factory = _session_factory(pg_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        forward = _series([BASE_START + 300 * i for i in range(12)])
        backward = list(reversed(forward))

        for _ in range(20):
            try:
                await asyncio.gather(
                    persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", forward, 5),
                    persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", backward, 5),
                    persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", forward, 5),
                    persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", backward, 5),
                )
            except DBAPIError as exc:
                pytest.fail(f"concurrent trim/upsert deadlocked: {exc}")

        loaded = await load_history_windows(factory, lookbacks)
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START + 300 * i for i in range(6, 12)
        ]

    @_NEEDS_PG
    @pytest.mark.asyncio
    async def test_write_storm_through_tiny_pool_completes(self, pg_engine):
        """Overlapping batches through pool_size=1 all land via one writer."""
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        pipeline.configure_requirements(lookbacks)
        pipeline.configure_history_persistence(_session_factory(pg_engine))

        batches = [
            _series([BASE_START + 300 * i for i in range(offset, offset + 8)])
            for offset in range(8)
        ]
        # The close path only enqueues: every batch is accepted instantly and
        # the single flusher drains the coalesced buffer serially through the
        # tiny pool (no queued writers, no pool exhaustion).
        accepted = [pipeline.persist_closed_history(batch) for batch in batches]

        assert accepted == [8] * 8
        assert pipeline.history_write_failures == 0
        assert pipeline.history_write_dropped == 0
        assert await pipeline.flush_history_buffer() == 15
        loaded = await load_history_windows(
            _session_factory(pg_engine), lookbacks
        )
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START + 300 * i for i in range(9, 15)
        ]
        await pipeline.stop_history_flusher()


class TestChunkedWrites:
    @pytest.mark.asyncio
    async def test_slow_chunk_aborts_batch_keeps_earlier_chunks(
        self, async_engine, monkeypatch
    ):
        """A stuck series costs one chunk timeout, not the batch.

        Series are committed one at a time; when the second chunk hangs past
        the bound, the flush stops (failure counted) with the first chunk's
        rows already durable and the failed chunk still buffered.
        """
        import app.market_stream.pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {
            ("AAA-USD", "FIVE_MINUTE"): 5,
            ("ZZZ-USD", "FIVE_MINUTE"): 5,
        }
        pipeline.configure_requirements(lookbacks)
        pipeline.configure_history_persistence(_session_factory(async_engine))
        pipeline.history_flush_chunk_timeout_seconds = 0.2

        real_one = history_module.persist_one_series
        calls = 0

        async def _hang_second(factory_arg, product_id, timeframe, series_candles, lookback):
            nonlocal calls
            calls += 1
            if calls >= 2:
                await asyncio.Event().wait()
            return await real_one(
                factory_arg, product_id, timeframe, series_candles, lookback
            )

        monkeypatch.setattr(history_module, "persist_one_series", _hang_second)

        try:
            accepted = pipeline.persist_closed_history(
                _series([BASE_START], product_id="AAA-USD")
                + _series([BASE_START], product_id="ZZZ-USD")
            )
            assert accepted == 2
            written = await pipeline.flush_history_buffer()
        finally:
            monkeypatch.undo()

        assert written == 1
        assert pipeline.history_write_failures == 1
        assert pipeline.history_write_dropped == 0
        assert ("AAA-USD", "FIVE_MINUTE", BASE_START) not in pipeline._history_buffer
        assert ("ZZZ-USD", "FIVE_MINUTE", BASE_START) in pipeline._history_buffer
        async with _session_factory(async_engine)() as session:
            remaining = (
                (await session.execute(select(func.count()).select_from(StreamCandleHistory)))
                .scalar_one()
            )
        assert remaining == 1
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_boundary_sized_call_finishes_all_chunks(self, async_engine, monkeypatch):
        """1200 stubbed-5ms chunks complete inside one flush cycle.

        A prod-scale boundary must drain every chunk inside the call deadline
        (per-chunk bound only bites the stuck one); enqueue itself is instant.
        """
        import app.market_stream.pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {
            (f"P{p:04d}-USD", "FIVE_MINUTE"): 5 for p in range(1200)
        }
        pipeline.configure_requirements(lookbacks)
        pipeline.configure_history_persistence(_session_factory(async_engine))

        async def _five_ms(factory_arg, product_id, timeframe, series_candles, lookback):
            await asyncio.sleep(0.005)
            return len(series_candles)

        monkeypatch.setattr(history_module, "persist_one_series", _five_ms)

        batch = [
            candle
            for p in range(1200)
            for candle in _series([BASE_START], product_id=f"P{p:04d}-USD")
        ]
        started = time.monotonic()
        accepted = pipeline.persist_closed_history(batch)
        enqueue_elapsed = time.monotonic() - started
        started = time.monotonic()
        written = await pipeline.flush_history_buffer()
        elapsed = time.monotonic() - started

        assert accepted == 1200
        assert enqueue_elapsed < 2.0
        assert written == 1200
        assert pipeline.history_chunks_written == 1200
        assert pipeline.history_write_failures == 0
        assert pipeline.history_write_dropped == 0
        assert elapsed < pipeline.history_call_deadline_seconds
        assert pipeline.history_last_call_seconds > 0.0
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_call_deadline_aborts_huge_batch(self, async_engine, monkeypatch):
        import app.market_stream.pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {
            (f"P{p:04d}-USD", "FIVE_MINUTE"): 5 for p in range(200)
        }
        pipeline.configure_requirements(lookbacks)
        pipeline.configure_history_persistence(_session_factory(async_engine))
        pipeline.history_call_deadline_seconds = 0.5

        async def _five_ms(factory_arg, product_id, timeframe, series_candles, lookback):
            await asyncio.sleep(0.005)
            return len(series_candles)

        monkeypatch.setattr(history_module, "persist_one_series", _five_ms)

        batch = [
            candle
            for p in range(200)
            for candle in _series([BASE_START], product_id=f"P{p:04d}-USD")
        ]
        accepted = pipeline.persist_closed_history(batch)
        written = await pipeline.flush_history_buffer()

        assert accepted == 200
        assert 0 < written < 200
        # C-061: a hit deadline is a normal burst signal, not an error — it
        # counts on its own counter, not on write_failures.
        assert pipeline.history_write_failures == 0
        assert pipeline.history_flush_deadline_hits == 1
        assert pipeline.history_last_call_seconds >= 0.5
        assert len(pipeline._history_buffer) == 200 - written
        pipeline.history_call_deadline_seconds = 15.0
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_small_batch_enqueues_around_boundary_flush(
        self, async_engine, monkeypatch
    ):
        """A flush in flight never blocks the close path.

        While a boundary chunk is gated mid-write, the close path still
        enqueues instantly; the new arrival lands on the next flush.
        Deterministic via gate events, no timing.
        """
        import app.market_stream.pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {
            (product, "FIVE_MINUTE"): 5
            for product in ("AAA-USD", "MMM-USD", "ZZZ-USD", "QQQ-USD")
        }
        pipeline.configure_requirements(lookbacks)
        pipeline.configure_history_persistence(_session_factory(async_engine))

        entered = asyncio.Event()
        release = asyncio.Event()
        real_one = history_module.persist_one_series

        async def _gate_first(factory_arg, product_id, timeframe, series_candles, lookback):
            if product_id == "AAA-USD":
                entered.set()
                await release.wait()
            return await real_one(
                factory_arg, product_id, timeframe, series_candles, lookback
            )

        monkeypatch.setattr(history_module, "persist_one_series", _gate_first)

        assert pipeline.persist_closed_history(
            _series([BASE_START], product_id="AAA-USD")
            + _series([BASE_START], product_id="MMM-USD")
            + _series([BASE_START], product_id="ZZZ-USD")
        ) == 3
        boundary = asyncio.ensure_future(pipeline.flush_history_buffer())
        await entered.wait()
        started = time.monotonic()
        accepted = pipeline.persist_closed_history(
            _series([BASE_START], product_id="QQQ-USD")
        )
        enqueue_elapsed = time.monotonic() - started
        release.set()
        assert await boundary == 3

        assert accepted == 1
        assert enqueue_elapsed < 1.0
        # QQQ arrived after the flush snapshot: still buffered, drains next.
        assert len(pipeline._history_buffer) == 1
        assert await pipeline.flush_history_buffer() == 1

        assert pipeline.history_write_dropped == 0
        assert pipeline.history_write_failures == 0
        assert pipeline.history_chunks_written == 4
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_chunk_durations_recorded(self, async_engine):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})
        pipeline.configure_history_persistence(_session_factory(async_engine))

        assert pipeline.history_last_chunk_seconds == 0.0
        assert pipeline.history_max_chunk_seconds == 0.0

        assert pipeline.persist_closed_history(_series([BASE_START])) == 1
        assert pipeline.history_last_chunk_seconds == 0.0

        assert await pipeline.flush_history_buffer() == 1
        assert pipeline.history_last_chunk_seconds > 0.0
        assert pipeline.history_max_chunk_seconds >= pipeline.history_last_chunk_seconds
        await pipeline.stop_history_flusher()


class TestTrimStatementShape:
    def test_trim_is_a_single_range_delete_without_not_in(self):
        """Pin the prod-hurting statement shape: no NOT IN list trim.

        The 2026-10-01 incident (~80 DeadlockDetected/12h) was the
        ``DELETE ... WHERE start NOT IN (...)`` trim locking rows in
        conflicting order across two writers. The trim must be one
        range predicate (``start < cutoff``) over an ordered subquery.
        """
        from sqlalchemy.dialects import postgresql

        from app.market_stream.candle_history_store import _trim_statement

        compiled = str(
            _trim_statement("BTC-USD", "FIVE_MINUTE", 6).compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        assert "NOT IN" not in compiled.upper()
        assert "START <" in compiled.upper()
        assert "EXCHANGE" in compiled.upper()


class TestDeterministicSeriesOrder:
    @pytest.mark.asyncio
    async def test_series_persist_in_sorted_key_order(self, async_engine, monkeypatch):
        """Series within one flush persist alphabetically (S1).

        Same lock-order argument as the per-candle sort: every writer must
        touch series in the same order.
        """
        import app.market_stream.candle_history_store as store
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({
            ("ZZZ-USD", "FIVE_MINUTE"): 5,
            ("AAA-USD", "FIVE_MINUTE"): 5,
        })
        pipeline.configure_history_persistence(_session_factory(async_engine))
        real_upsert = store._upsert_statement
        seen: list[str] = []

        def _recording(dialect_name, records):
            seen.extend(record.product_id for record in records)
            return real_upsert(dialect_name, records)

        monkeypatch.setattr(store, "_upsert_statement", _recording)

        assert pipeline.persist_closed_history(
            _series([BASE_START + 300, BASE_START], product_id="ZZZ-USD")
            + _series([BASE_START], product_id="AAA-USD"),
        ) == 3
        assert await pipeline.flush_history_buffer() == 3

        assert seen == ["AAA-USD", "ZZZ-USD", "ZZZ-USD"]
        await pipeline.stop_history_flusher()


class TestBatchAtomicity:
    @pytest.mark.asyncio
    async def test_crash_in_later_upsert_batch_rolls_back_the_series(
        self, async_engine, monkeypatch
    ):
        """A later upsert-batch failure rolls back earlier writes in its transaction.

        One transaction per chunk: the store stays strict (the failed series
        raises) while the flusher keeps the failed chunk buffered for the
        next flush (covered in the flusher suite).
        """
        import app.market_stream.candle_history_store as store

        factory = _session_factory(async_engine)
        real_upsert = store._upsert_statement
        calls = 0

        def _fail_on_second_batch(dialect_name, records):
            nonlocal calls
            calls += 1
            if calls >= 2:
                raise RuntimeError("crash in later upsert batch")
            return real_upsert(dialect_name, records)

        monkeypatch.setattr(store, "_upsert_statement", _fail_on_second_batch)

        with pytest.raises(RuntimeError, match="crash in later upsert batch"):
            await persist_one_series(
                factory,
                "BTC-USD",
                "FIVE_MINUTE",
                _series([BASE_START + 300 * index for index in range(61)]),
                61,
            )

        async with factory() as session:
            remaining = (
                (await session.execute(select(func.count()).select_from(StreamCandleHistory)))
                .scalar_one()
            )
        assert remaining == 0
