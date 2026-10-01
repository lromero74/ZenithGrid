"""Hotfix v3.57.28: persisted-candle writer must not deadlock, stall, or starve.

Prod evidence (2026-10-01, read-only): ~80 asyncpg DeadlockDetected in 12h on
``DELETE FROM trading.stream_candle_history ... WHERE start NOT IN (...)``
(the trim), aborting canonical-finalize and repair iterations. Two concurrent
writers (repair + live publish) interleave upserts + trim on the same series
in different row order; the failed iterations plausibly cause the choppy
warmup. These tests pin the fix:

- concurrent persists on one series never overlap (serialized writer);
- the same interleaving raises no DeadlockDetected on real PostgreSQL;
- a write storm through a tiny pool completes (writer holds one session);
- a dead/slow database never raises into the close path (counted, logged);
- a crash mid-batch leaves a consistent table (single transaction).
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
    persist_closed_candles,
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

        result = await pipeline.persist_closed_history(_series([BASE_START]))

        assert result == 0
        assert pipeline.history_write_failures == 1

    @pytest.mark.asyncio
    async def test_slow_database_times_out_and_counts(self, async_engine):
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 5})
        factory = _session_factory(async_engine)
        pipeline.configure_history_persistence(factory)
        pipeline.history_write_timeout_seconds = 0.2

        async def _slow(*args, **kwargs):
            await asyncio.sleep(5)
            return 99

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(history_mixin, "persist_closed_candles", _slow)
        try:
            started = time.monotonic()
            result = await pipeline.persist_closed_history(_series([BASE_START]))
            elapsed = time.monotonic() - started
        finally:
            monkeypatch.undo()

        assert result == 0
        assert pipeline.history_write_failures == 1
        assert elapsed < 2.0


class TestWriterSerialization:
    @pytest.mark.asyncio
    async def test_concurrent_persists_never_overlap(self, async_engine):
        """Two overlapping persists must serialize: proves one writer session."""
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        pipeline.configure_requirements(lookbacks)
        factory = _session_factory(async_engine)
        pipeline.configure_history_persistence(factory)

        entered = 0
        max_entered = 0
        overlap_seen = False

        real_persist = history_mixin.persist_closed_candles

        async def _tracking(factory_arg, candles, lookbacks_arg):
            nonlocal entered, max_entered, overlap_seen
            entered += 1
            max_entered = max(max_entered, entered)
            if entered > 1:
                overlap_seen = True
            try:
                await asyncio.sleep(0.05)
                return await real_persist(factory_arg, candles, lookbacks_arg)
            finally:
                entered -= 1

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(history_mixin, "persist_closed_candles", _tracking)
        try:
            batch_a = _series([BASE_START + 300 * i for i in range(8)])
            batch_b = _series([BASE_START + 300 * i for i in range(4, 12)])
            results = await asyncio.gather(
                pipeline.persist_closed_history(batch_a),
                pipeline.persist_closed_history(batch_b),
            )
        finally:
            monkeypatch.undo()

        assert overlap_seen is False
        assert sorted(results) == [8, 8]
        loaded = await load_history_windows(factory, lookbacks)
        assert [c.start for c in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START + 300 * i for i in range(6, 12)
        ]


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
                    persist_closed_candles(factory, forward, lookbacks),
                    persist_closed_candles(factory, backward, lookbacks),
                    persist_closed_candles(factory, forward, lookbacks),
                    persist_closed_candles(factory, backward, lookbacks),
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
        """Eight serialized writers through pool_size=1 must all finish."""
        from app.market_stream.pipeline import StreamCandlePipeline

        pipeline = StreamCandlePipeline(redis=_mock_redis())
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        pipeline.configure_requirements(lookbacks)
        pipeline.configure_history_persistence(_session_factory(pg_engine))

        batches = [
            _series([BASE_START + 300 * i for i in range(offset, offset + 8)])
            for offset in range(8)
        ]
        results = await asyncio.gather(
            *(pipeline.persist_closed_history(batch) for batch in batches)
        )

        assert all(count == 8 for count in results)
        assert pipeline.history_write_failures == 0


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


class TestBatchAtomicity:
    @pytest.mark.asyncio
    async def test_crash_mid_batch_leaves_consistent_table(self, async_engine, monkeypatch):
        """A failure halfway through must roll back the whole batch."""
        import app.market_stream.candle_history_store as store

        factory = _session_factory(async_engine)
        lookbacks = {
            ("BTC-USD", "FIVE_MINUTE"): 5,
            ("ETH-USD", "FIVE_MINUTE"): 5,
        }
        real_upsert = store._upsert_statement
        calls = 0

        def _fail_on_second(dialect_name, record):
            nonlocal calls
            calls += 1
            if calls >= 2:
                raise RuntimeError("crash mid-batch")
            return real_upsert(dialect_name, record)

        monkeypatch.setattr(store, "_upsert_statement", _fail_on_second)

        with pytest.raises(RuntimeError, match="crash mid-batch"):
            await persist_closed_candles(
                factory,
                _series([BASE_START, BASE_START + 300])
                + _series([BASE_START], product_id="ETH-USD"),
                lookbacks,
            )

        async with factory() as session:
            remaining = (
                (await session.execute(select(func.count()).select_from(StreamCandleHistory)))
                .scalar_one()
            )
        assert remaining == 0
