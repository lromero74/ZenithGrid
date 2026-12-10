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
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession, create_async_engine

from app.market_stream import pipeline_history as history_mixin
from app.market_stream.candle_history_store import (
    HISTORY_UPSERT_BATCH_SIZE,
    load_history_windows,
    persist_one_series,
)
from app.market_stream.models import ClosedCandle
from app.models import Base
from app.models.trading_activity import StreamCandleHistory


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
    async def test_requirement_replacement_waits_for_captured_flush_lookback(
        self, async_engine, monkeypatch
    ):
        from app.market_stream import pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("AAA-USD", "FIVE_MINUTE"): 5})
        pipeline.configure_history_persistence(_session_factory(async_engine))
        entered = asyncio.Event()
        release = asyncio.Event()
        used_lookbacks = []

        async def _gate_write(factory, product_id, timeframe, candles, lookback):
            used_lookbacks.append(lookback)
            entered.set()
            await release.wait()
            return len(candles)

        monkeypatch.setattr(history_module, "persist_one_series", _gate_write)
        assert pipeline.persist_closed_history(
            _series([BASE_START], product_id="AAA-USD")
        ) == 1
        flush = asyncio.create_task(pipeline.flush_history_buffer())
        await entered.wait()
        replacement = asyncio.create_task(
            pipeline.replace_requirements({("AAA-USD", "FIVE_MINUTE"): 10})
        )
        await asyncio.sleep(0)
        assert not replacement.done()
        # A requirements refresh waiting for persistence must not hold up
        # candle processing, which uses the pipeline mutation lock.
        assert await asyncio.wait_for(
            pipeline.process_trades((), received_at=NOW, product_ids=("AAA-USD",)),
            timeout=0.1,
        ) == ()

        release.set()
        assert await flush == 1
        await replacement
        assert used_lookbacks == [5]
        assert pipeline._requirements[("AAA-USD", "FIVE_MINUTE")] == 10
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_overlapping_flush_cycle_is_shed_without_duplicate_writes(
        self, async_engine, monkeypatch
    ):
        from app.market_stream import pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("AAA-USD", "FIVE_MINUTE"): 5})
        pipeline.configure_history_persistence(_session_factory(async_engine))
        entered = asyncio.Event()
        release = asyncio.Event()
        writes = 0

        async def _gate_write(factory_arg, product_id, timeframe, series_candles, lookback):
            nonlocal writes
            writes += 1
            entered.set()
            await release.wait()
            return len(series_candles)

        monkeypatch.setattr(history_module, "persist_one_series", _gate_write)
        assert pipeline.persist_closed_history(
            _series([BASE_START], product_id="AAA-USD")
        ) == 1
        first = asyncio.create_task(pipeline.flush_history_buffer())
        await entered.wait()
        assert await pipeline.flush_history_buffer() == 0
        assert writes == 1
        assert len(pipeline._history_buffer) == 1
        release.set()

        assert await first == 1
        assert writes == 1
        assert pipeline.history_write_dropped == 1
        assert pipeline._history_buffer == {}
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_cancelling_flush_cleans_up_bounded_child_writes(
        self, async_engine, monkeypatch
    ):
        from app.market_stream import pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({
            ("AAA-USD", "FIVE_MINUTE"): 5,
            ("BBB-USD", "FIVE_MINUTE"): 5,
            ("CCC-USD", "FIVE_MINUTE"): 5,
        })
        pipeline.configure_history_persistence(_session_factory(async_engine))
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)
        two_started = asyncio.Event()
        active = 0

        async def _wait_for_cancel(factory_arg, product_id, timeframe, series_candles, lookback):
            nonlocal active
            active += 1
            if active == 2:
                two_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                active -= 1

        monkeypatch.setattr(history_module, "persist_one_series", _wait_for_cancel)
        assert pipeline.persist_closed_history(
            _series([BASE_START], product_id="AAA-USD")
            + _series([BASE_START], product_id="BBB-USD")
            + _series([BASE_START], product_id="CCC-USD")
        ) == 3
        flush = asyncio.create_task(pipeline.flush_history_buffer())
        await two_started.wait()
        flush.cancel()
        with pytest.raises(asyncio.CancelledError):
            await flush

        assert active == 0
        assert not pipeline._history_write_lock.locked()
        assert len(pipeline._history_buffer) == 3
        monkeypatch.undo()
        pipeline.history_call_deadline_seconds = 15.0
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_unexpected_child_error_cancels_and_joins_siblings(
        self, async_engine, monkeypatch
    ):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({
            ("AAA-USD", "FIVE_MINUTE"): 5,
            ("BBB-USD", "FIVE_MINUTE"): 5,
        })
        pipeline.configure_history_persistence(_session_factory(async_engine))
        monkeypatch.setattr(history_mixin, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)
        both_started = asyncio.Event()
        active = 0

        async def _fail_one_and_block_other(
            factory, product_id, timeframe, candles, lookback, *, writer_lock_held=False
        ):
            nonlocal active
            active += 1
            if active == 2:
                both_started.set()
            try:
                await both_started.wait()
                if product_id == "AAA-USD":
                    raise RuntimeError("unexpected persistence task error")
                await asyncio.Event().wait()
            finally:
                active -= 1

        monkeypatch.setattr(pipeline, "_persist_one_chunk", _fail_one_and_block_other)
        assert pipeline.persist_closed_history(
            _series([BASE_START], product_id="AAA-USD")
            + _series([BASE_START], product_id="BBB-USD")
        ) == 2

        with pytest.raises(RuntimeError, match="unexpected persistence task error"):
            await pipeline.flush_history_buffer()
        assert active == 0
        assert not pipeline._history_write_lock.locked()
        assert len(pipeline._history_buffer) == 2
        monkeypatch.undo()
        await pipeline.stop_history_flusher()

    @_NEEDS_PG
    @pytest.mark.asyncio
    async def test_cancelling_postgres_write_rolls_back_inflight_series(self, pg_engine):
        """Cancelling a bounded child rolls back its open series transaction."""
        from sqlalchemy import text
        from app.market_stream.pipeline import StreamCandlePipeline

        product_id = "CANCEL-ROLLBACK-USD"
        factory = _session_factory(pg_engine)
        async with pg_engine.begin() as connection:
            await connection.execute(text(
                "CREATE OR REPLACE FUNCTION test_candle_history_sleep() "
                "RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                "PERFORM pg_sleep(10); RETURN NEW; END $$"
            ))
            await connection.execute(text(
                "CREATE TRIGGER test_candle_history_sleep BEFORE INSERT "
                "ON trading.stream_candle_history FOR EACH ROW "
                "EXECUTE FUNCTION test_candle_history_sleep()"
            ))

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({(product_id, "FIVE_MINUTE"): 5})
        pipeline.configure_history_persistence(factory)
        pipeline.persist_closed_history(_series([BASE_START], product_id=product_id))
        flush = asyncio.create_task(pipeline.flush_history_buffer())
        observer = create_async_engine(_TEST_PG_URL, pool_size=1, max_overflow=0)
        try:
            async with observer.connect() as connection:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    sleeping = await connection.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND wait_event = 'PgSleep' "
                        "AND pid <> pg_backend_pid()"
                    ))
                    if sleeping:
                        break
                    await asyncio.sleep(0.05)
                else:
                    pytest.fail("PostgreSQL trigger did not enter pg_sleep")

            flush.cancel()
            with pytest.raises(asyncio.CancelledError):
                await flush
            async with factory() as session:
                rows = await session.scalar(
                    select(func.count())
                    .select_from(StreamCandleHistory)
                    .where(StreamCandleHistory.product_id == product_id)
                )
            assert rows == 0
        finally:
            await observer.dispose()
            if not flush.done():
                flush.cancel()
                await asyncio.gather(flush, return_exceptions=True)
            async with pg_engine.begin() as connection:
                await connection.execute(text(
                    "DROP TRIGGER IF EXISTS test_candle_history_sleep "
                    "ON trading.stream_candle_history"
                ))
                await connection.execute(text("DROP FUNCTION IF EXISTS test_candle_history_sleep()"))
            await pipeline.stop_history_flusher()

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
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)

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
        active = 0
        max_active = 0
        batch_calls = 0

        async def _five_ms(factory_arg, candles_by_series, lookbacks):
            nonlocal active, max_active, batch_calls
            batch_calls += 1
            active += 1
            max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.005)
                return {series: len(candles) for series, candles in candles_by_series.items()}
            finally:
                active -= 1

        monkeypatch.setattr(history_module, "persist_series_batch", _five_ms)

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
        assert 1 < max_active <= 2
        assert batch_calls == 38
        assert elapsed < pipeline.history_call_deadline_seconds
        assert pipeline.history_last_call_seconds > 0.0
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_history_flush_deadline_rotates_series(self, async_engine, monkeypatch):
        import app.market_stream.pipeline_history as history_module
        from app.market_stream.pipeline import StreamCandlePipeline

        products = ("AAA-USD", "BBB-USD", "CCC-USD", "DDD-USD")
        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({(product, "FIVE_MINUTE"): 5 for product in products})
        pipeline.configure_history_persistence(_session_factory(async_engine))
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)
        pipeline.history_call_deadline_seconds = 0.02
        pipeline.history_flush_chunk_timeout_seconds = 0.1
        calls = []

        async def _slow_early_series(factory_arg, product_id, timeframe, series_candles, lookback):
            calls.append(product_id)
            if product_id in products[:2]:
                await asyncio.Event().wait()
            return len(series_candles)

        monkeypatch.setattr(history_module, "persist_one_series", _slow_early_series)
        assert pipeline.persist_closed_history([
            candle for product in products for candle in _series([BASE_START], product_id=product)
        ]) == len(products)

        assert await pipeline.flush_history_buffer() == 0
        assert await pipeline.flush_history_buffer() == 2

        assert calls == ["AAA-USD", "BBB-USD", "CCC-USD", "DDD-USD"]
        assert set(key[0] for key in pipeline._history_buffer) == {"AAA-USD", "BBB-USD"}
        assert pipeline.history_flush_deadline_hits == 1
        assert pipeline.history_write_failures == 0
        pipeline.history_call_deadline_seconds = 15.0
        monkeypatch.undo()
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
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)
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
        monkeypatch.setattr(history_module, "HISTORY_FLUSH_MAX_SERIES_PER_CHUNK", 1)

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
        real_trim = store._trim_series
        trimmed: list[tuple[str, str]] = []

        def _recording(dialect_name, records):
            seen.extend(record["product_id"] for record in records)
            return real_upsert(dialect_name, records)

        async def _recording_trim(session, product_id, timeframe, lookback, exchange):
            trimmed.append((product_id, timeframe))
            await real_trim(session, product_id, timeframe, lookback, exchange)

        monkeypatch.setattr(store, "_upsert_statement", _recording)
        monkeypatch.setattr(store, "_trim_series", _recording_trim)

        assert pipeline.persist_closed_history(
            _series([BASE_START + 300, BASE_START], product_id="ZZZ-USD")
            + _series([BASE_START], product_id="AAA-USD"),
        ) == 3
        assert await pipeline.flush_history_buffer() == 3

        assert seen == ["AAA-USD", "ZZZ-USD", "ZZZ-USD"]
        assert trimmed == [
            ("AAA-USD", "FIVE_MINUTE"),
            ("ZZZ-USD", "FIVE_MINUTE"),
        ]
        await pipeline.stop_history_flusher()


class TestCrossSeriesWriteBatching:
    @pytest.mark.asyncio
    async def test_invalid_series_lookback_does_not_block_healthy_batch_mates(self, async_engine):
        """An unvalidated requirement keeps only its own rows buffered."""
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        requirements = {
            ("AAA-USD", "FIVE_MINUTE"): 5,
            ("BBB-USD", "FIVE_MINUTE"): 5,
        }
        pipeline.configure_requirements(requirements)
        factory = _session_factory(async_engine)
        pipeline.configure_history_persistence(factory)
        rows = (
            _series([BASE_START], product_id="AAA-USD")
            + _series([BASE_START], product_id="BBB-USD")
        )
        assert pipeline.persist_closed_history(rows) == 2

        # Simulate a corrupt/unvalidated requirement surviving in the config
        # snapshot. Its series must not abort healthy siblings in the batch.
        pipeline._requirements[("AAA-USD", "FIVE_MINUTE")] = True

        assert await pipeline.flush_history_buffer() == 1
        assert set(pipeline._history_buffer) == {
            ("AAA-USD", "FIVE_MINUTE", BASE_START),
        }
        loaded = await load_history_windows(factory, {("BBB-USD", "FIVE_MINUTE"): 5})
        assert [c.start for c in loaded[("BBB-USD", "FIVE_MINUTE")]] == [BASE_START]
        pipeline._history_session_factory = None
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_bad_series_batch_failure_falls_back_per_series(self, async_engine, monkeypatch):
        """A persistent row error must not roll back healthy series forever."""
        from sqlalchemy.exc import IntegrityError

        import app.market_stream.candle_history_store as history_store
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {
            ("AAA-BAD", "FIVE_MINUTE"): 5,
            ("BBB-GOOD", "FIVE_MINUTE"): 5,
        }
        pipeline.configure_requirements(lookbacks)
        factory = _session_factory(async_engine)
        pipeline.configure_history_persistence(factory)
        rows = (
            _series([BASE_START], product_id="AAA-BAD")
            + _series([BASE_START], product_id="BBB-GOOD")
        )
        assert pipeline.persist_closed_history(rows) == 2

        original_batch = history_store.persist_series_batch
        attempts: list[tuple[str, ...]] = []

        async def fail_bad_series(factory_arg, series_candles, series_lookbacks, exchange="coinbase"):
            products = tuple(product for product, _ in sorted(series_candles))
            attempts.append(products)
            if "AAA-BAD" in products:
                raise IntegrityError("bad candle", {}, ValueError("invalid fixture row"))
            return await original_batch(factory_arg, series_candles, series_lookbacks, exchange)

        monkeypatch.setattr(history_store, "persist_series_batch", fail_bad_series)
        monkeypatch.setattr(history_mixin, "persist_series_batch", fail_bad_series)

        assert await pipeline.flush_history_buffer() == 1
        assert ("AAA-BAD", "FIVE_MINUTE", BASE_START) in pipeline._history_buffer
        assert ("BBB-GOOD", "FIVE_MINUTE", BASE_START) not in pipeline._history_buffer
        assert attempts == [("AAA-BAD", "BBB-GOOD"), ("AAA-BAD",), ("BBB-GOOD",)]
        loaded = await load_history_windows(factory, {("BBB-GOOD", "FIVE_MINUTE"): 5})
        assert [c.start for c in loaded[("BBB-GOOD", "FIVE_MINUTE")]] == [BASE_START]
        pipeline._history_session_factory = None
        await pipeline.stop_history_flusher()

    @pytest.mark.asyncio
    async def test_batch_data_error_isolates_failed_series_and_retries_it(
        self, async_engine, monkeypatch
    ):
        """A failed batch rolls back, then only the bad series remains buffered."""
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        requirements = {
            ("AAA-USD", "FIVE_MINUTE"): 2,
            ("ZZZ-USD", "FIVE_MINUTE"): 2,
        }
        pipeline.configure_requirements(requirements)
        real_factory = _session_factory(async_engine)
        opened_sessions = 0

        def counting_factory():
            nonlocal opened_sessions
            opened_sessions += 1
            return real_factory()

        pipeline.configure_history_persistence(counting_factory)
        monkeypatch.setattr(history_mixin, "HISTORY_FLUSH_MAX_CONCURRENCY", 1)
        pipeline._history_last_sweep_at = time.monotonic()

        async with async_engine.begin() as connection:
            if async_engine.dialect.name == "postgresql":
                # PostgreSQL has no SQLite trigger grammar: the plpgsql function
                # raises the same simulated series failure. ERRCODE 23514
                # (check_violation) is the SQLSTATE class SQLAlchemy translates
                # to IntegrityError — the branch pipeline_history uses to
                # isolate a poisoned series and retry the healthy ones. A plain
                # RAISE would surface SQLSTATE P0001 (DBAPIError) and take the
                # generic batch-failure branch instead.
                await connection.execute(text(
                    "DROP TRIGGER IF EXISTS fail_zzz_history "
                    "ON trading.stream_candle_history"
                ))
                await connection.execute(text("DROP FUNCTION IF EXISTS fail_zzz_history_fn()"))
                await connection.execute(text(
                    "CREATE FUNCTION fail_zzz_history_fn() RETURNS trigger "
                    "LANGUAGE plpgsql AS $$ BEGIN "
                    "IF NEW.product_id = 'ZZZ-USD' THEN "
                    "RAISE EXCEPTION 'simulated series failure' USING ERRCODE = '23514'; "
                    "END IF; RETURN NEW; END $$"
                ))
                await connection.execute(text(
                    "CREATE TRIGGER fail_zzz_history BEFORE INSERT "
                    "ON trading.stream_candle_history "
                    "FOR EACH ROW EXECUTE FUNCTION fail_zzz_history_fn()"
                ))
            else:
                await connection.execute(text(
                    "CREATE TRIGGER fail_zzz_history BEFORE INSERT ON stream_candle_history "
                    "WHEN NEW.product_id = 'ZZZ-USD' BEGIN "
                    "SELECT RAISE(ABORT, 'simulated series failure'); END"
                ))

        candles = [
            candle
            for product in ("AAA-USD", "ZZZ-USD")
            for candle in _series(
                [BASE_START + 300 * index for index in range(5)], product_id=product
            )
        ]
        assert pipeline.persist_closed_history(candles) == 10

        assert await pipeline.flush_history_buffer() == 5
        assert pipeline.history_buffer_depth() == 5
        assert opened_sessions == 3
        async with real_factory() as session:
            assert (await session.execute(
                select(func.count()).select_from(StreamCandleHistory)
            )).scalar_one() == 3
        first_pass = await load_history_windows(real_factory, requirements)
        expected_starts = [BASE_START + 300 * index for index in range(2, 5)]
        assert [c.start for c in first_pass[("AAA-USD", "FIVE_MINUTE")]] == expected_starts
        assert first_pass[("ZZZ-USD", "FIVE_MINUTE")] == ()

        async with async_engine.begin() as connection:
            if async_engine.dialect.name == "postgresql":
                await connection.execute(text(
                    "DROP TRIGGER IF EXISTS fail_zzz_history "
                    "ON trading.stream_candle_history"
                ))
                await connection.execute(text("DROP FUNCTION IF EXISTS fail_zzz_history_fn()"))
            else:
                await connection.execute(text("DROP TRIGGER fail_zzz_history"))
        before_retry = opened_sessions

        assert await pipeline.flush_history_buffer() == 5
        assert opened_sessions - before_retry == 1
        assert pipeline.history_buffer_depth() == 0
        loaded = await load_history_windows(real_factory, requirements)
        assert [c.start for c in loaded[("AAA-USD", "FIVE_MINUTE")]] == expected_starts
        assert [c.start for c in loaded[("ZZZ-USD", "FIVE_MINUTE")]] == expected_starts
        await pipeline.stop_history_flusher()

    @_NEEDS_PG
    @pytest.mark.asyncio
    async def test_overlapping_reverse_order_batches_are_deadlock_safe_and_trimmed(self, pg_engine):
        """Repair and close batches with opposite series order share one PK order."""
        import app.market_stream.candle_history_store as store
        from sqlalchemy.exc import DBAPIError

        persist_batch = getattr(store, "persist_series_batch", None)
        assert callable(persist_batch), "cross-series persistence batch helper is missing"
        factory = _session_factory(pg_engine)
        starts = [BASE_START + 300 * index for index in range(6)]
        lookbacks = {
            ("AAA-USD", "FIVE_MINUTE"): 3,
            ("BBB-USD", "FIVE_MINUTE"): 3,
        }
        forward = {
            key: _series(starts, product_id=key[0], close="101")
            for key in lookbacks
        }
        reverse = dict(reversed(list(forward.items())))
        corrected = {
            key: _series(starts, product_id=key[0], close="100.2")
            for key in reversed(tuple(lookbacks))
        }

        try:
            for _ in range(10):
                await asyncio.gather(
                    persist_batch(factory, forward, lookbacks),
                    persist_batch(factory, corrected if _ % 2 else reverse, lookbacks),
                )
        except DBAPIError as exc:
            pytest.fail(f"overlapping repair/close batch deadlocked: {exc}")

        loaded = await load_history_windows(factory, lookbacks)
        expected_starts = starts[-4:]
        for key in lookbacks:
            assert [c.start for c in loaded[key]] == expected_starts
            assert all(c.close in {Decimal("100.2"), Decimal("101")} for c in loaded[key])

    @_NEEDS_PG
    @pytest.mark.asyncio
    async def test_cancelled_multiseries_transaction_rolls_back_and_retains_all(self, pg_engine):
        """Cancellation during a later series' insert rolls back the whole batch."""
        from sqlalchemy import text
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        requirements = {
            ("AAA-USD", "FIVE_MINUTE"): 2,
            ("ZZZ-USD", "FIVE_MINUTE"): 2,
        }
        pipeline.configure_requirements(requirements)
        factory = _session_factory(pg_engine)
        pipeline.configure_history_persistence(factory)
        trigger_name = "test_candle_history_batch_sleep_trigger"
        function_name = "test_candle_history_batch_sleep"

        async def _drop_trigger_and_function():
            async with pg_engine.begin() as connection:
                await connection.execute(text(
                    f"DROP TRIGGER IF EXISTS {trigger_name} ON trading.stream_candle_history"
                ))
                await connection.execute(text(f"DROP FUNCTION IF EXISTS {function_name}()"))

        await _drop_trigger_and_function()
        async with pg_engine.begin() as connection:
            await connection.execute(text(
                f"CREATE FUNCTION {function_name}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN IF NEW.product_id = 'ZZZ-USD' THEN PERFORM pg_sleep(10); END IF; "
                "RETURN NEW; END $$"
            ))
            await connection.execute(text(
                f"CREATE TRIGGER {trigger_name} BEFORE INSERT ON trading.stream_candle_history "
                f"FOR EACH ROW EXECUTE FUNCTION {function_name}()"
            ))

        pipeline.persist_closed_history([
            candle
            for product in ("AAA-USD", "ZZZ-USD")
            for candle in _series(
                [BASE_START + 300 * index for index in range(5)], product_id=product
            )
        ])
        flush = asyncio.create_task(pipeline.flush_history_buffer())
        observer = create_async_engine(_TEST_PG_URL, pool_size=1, max_overflow=0)
        try:
            async with observer.connect() as connection:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    sleeping = await connection.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND wait_event = 'PgSleep' "
                        "AND pid <> pg_backend_pid()"
                    ))
                    if sleeping:
                        break
                    await asyncio.sleep(0.05)
                else:
                    pytest.fail("multi-series insert did not reach the delayed trigger")

            flush.cancel()
            with pytest.raises(asyncio.CancelledError):
                await flush
            async with factory() as session:
                remaining = (await session.execute(
                    select(func.count()).select_from(StreamCandleHistory).where(
                        StreamCandleHistory.product_id.in_(("AAA-USD", "ZZZ-USD"))
                    )
                )).scalar_one()
            assert remaining == 0
            assert pipeline.history_buffer_depth() == 10
            assert pipeline.history_write_failures == 0

            await _drop_trigger_and_function()
            assert await pipeline.flush_history_buffer() == 10
            assert pipeline.history_buffer_depth() == 0
            loaded = await load_history_windows(factory, requirements)
            expected_starts = [BASE_START + 300 * index for index in range(2, 5)]
            for series in requirements:
                assert [c.start for c in loaded[series]] == expected_starts
        finally:
            if not flush.done():
                flush.cancel()
                await asyncio.gather(flush, return_exceptions=True)
            await observer.dispose()
            await _drop_trigger_and_function()
            await pipeline.stop_history_flusher()


class TestBatchAtomicity:
    @pytest.mark.asyncio
    async def test_crash_in_later_upsert_batch_rolls_back_the_series(
        self, async_engine, monkeypatch
    ):
        """A later upsert-batch failure rolls back earlier writes in its transaction.

        One transaction per series batch: the store stays strict (the failed series
        raises) while the flusher keeps the failed chunk buffered for the
        next flush (covered in the flusher suite).
        """
        import app.market_stream.candle_history_store as store

        factory = _session_factory(async_engine)
        # Mirror the store's own batching so a "later batch" really exists on
        # this dialect: 60+1 rows split on SQLite, 500+1 on PostgreSQL.
        rows_to_write = HISTORY_UPSERT_BATCH_SIZE.get(async_engine.dialect.name, 60) + 1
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
                _series([BASE_START + 300 * index for index in range(rows_to_write)]),
                rows_to_write,
            )

        async with factory() as session:
            remaining = (
                (await session.execute(select(func.count()).select_from(StreamCandleHistory)))
                .scalar_one()
            )
        assert remaining == 0
