"""Persisted candle history: Postgres window per series, trim-on-write, restart resume.

A restart currently discards every warmed lookback and re-fetches it through
the bounded REST budget. These tests cover the durable per-series window that
lets a restart reload stored closes, leaving the live edge and in-window holes
to the existing repair path (warming/repair requirements -> backfill ->
apply_backfill).
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from app.market_stream.candle_history_store import (
    history_window_limit,
    load_history_windows,
    persist_one_series,
)
from app.market_stream.models import ClosedCandle
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.warmup import WarmupProgressTracker
from app.utils.candle_utils import TIMEFRAME_MAP


BASE_START = 1783857600  # aligned to every supported timeframe
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)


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


def _progress_pct(product_id, timeframe, required, held):
    tracker = WarmupProgressTracker()
    report = tracker.observe(
        [(product_id, timeframe, required, held, "healthy")], now=NOW
    )
    return report["progress_pct"], report["candles_have"]


class TestHistoryWindow:
    def test_window_is_lookback_plus_forming_candle_for_every_timeframe(self):
        for timeframe in TIMEFRAME_MAP:
            for lookback in (1, 5, 100, 200):
                assert history_window_limit(lookback) == lookback + 1, timeframe

    def test_window_rejects_non_positive_lookback(self):
        with pytest.raises(ValueError):
            history_window_limit(0)


class TestPersistAndLoad:
    @pytest.mark.asyncio
    async def test_roundtrip_preserves_ohlcv_and_synthetic_flags(self, async_engine):
        factory = _session_factory(async_engine)
        candles = _series(
            [BASE_START + 300 * index for index in range(6)],
            close="101.0",
        ) + [_candle(BASE_START + 300 * 6, synthetic=True)]
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 6}

        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", candles, lookbacks[("BTC-USD", "FIVE_MINUTE")])
        loaded = await load_history_windows(factory, lookbacks)

        assert loaded[("BTC-USD", "FIVE_MINUTE")] == tuple(candles)

    @pytest.mark.asyncio
    async def test_trim_on_write_bounds_series_to_window(self, async_engine):
        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        first_batch = _series([BASE_START + 300 * index for index in range(10)])
        second_batch = _series(
            [BASE_START + 300 * index for index in range(10, 15)],
            close="101.0",
        )

        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", first_batch, lookbacks[("BTC-USD", "FIVE_MINUTE")])
        await persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", second_batch, lookbacks[("BTC-USD", "FIVE_MINUTE")])
        loaded = await load_history_windows(factory, lookbacks)

        assert [candle.start for candle in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START + 300 * index for index in range(9, 15)
        ]

    @pytest.mark.asyncio
    async def test_republished_candle_overwrites_stored_row(self, async_engine):
        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE",
            _series([BASE_START]), lookbacks[("BTC-USD", "FIVE_MINUTE")],
        )

        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE",
            [_candle(BASE_START, close="99.95")],
            lookbacks[("BTC-USD", "FIVE_MINUTE")],
        )
        loaded = await load_history_windows(factory, lookbacks)

        assert len(loaded[("BTC-USD", "FIVE_MINUTE")]) == 1
        assert loaded[("BTC-USD", "FIVE_MINUTE")][0].close == Decimal("99.95")


class TestRestartResume:
    @pytest.mark.asyncio
    async def test_restart_from_store_starts_warmup_near_full(self, async_engine):
        factory = _session_factory(async_engine)
        requirements = {("BTC-USD", "FIVE_MINUTE"): 10}
        candles = _series([BASE_START + 300 * index for index in range(11)])

        original = StreamCandlePipeline(redis=_mock_redis())
        original.configure_requirements(requirements)
        for candle in candles:
            original.store.append(candle, recorded_at=NOW)
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE",
            candles, original.history_lookbacks[("BTC-USD", "FIVE_MINUTE")],
        )

        restarted = StreamCandlePipeline(redis=_mock_redis())
        restarted.configure_requirements(requirements)
        fresh_pct, _ = _progress_pct(
            "BTC-USD", "FIVE_MINUTE", 10,
            restarted.store.contiguous_count("BTC-USD", "FIVE_MINUTE", 10),
        )
        assert fresh_pct == 0.0

        restored = await restarted.restore_history_windows(
            factory, now=datetime.fromtimestamp(BASE_START + 300 * 11, tz=timezone.utc)
        )
        assert restored[("BTC-USD", "FIVE_MINUTE")] == 11
        assert restarted.store.get_history("BTC-USD", "FIVE_MINUTE") == tuple(candles)

        resumed_pct, resumed_have = _progress_pct(
            "BTC-USD", "FIVE_MINUTE", 10,
            restarted.store.contiguous_count("BTC-USD", "FIVE_MINUTE", 10),
        )
        assert resumed_pct == 100.0
        assert resumed_have == 10

    @pytest.mark.asyncio
    async def test_partial_window_leaves_only_holes_for_repair_path(self, async_engine):
        factory = _session_factory(async_engine)
        requirements = {("BTC-USD", "FIVE_MINUTE"): 10}
        stored = [
            candle for index, candle in enumerate(
                _series([BASE_START + 300 * index for index in range(11)])
            ) if index != 5
        ]
        await persist_one_series(
            factory, "BTC-USD", "FIVE_MINUTE", stored, 11
        )

        restarted = StreamCandlePipeline(redis=_mock_redis())
        restarted.configure_requirements(requirements)
        await restarted.restore_history_windows(
            factory, now=datetime.fromtimestamp(BASE_START + 300 * 11, tz=timezone.utc)
        )

        assert ("BTC-USD", "FIVE_MINUTE") in restarted.get_warming_requirements()

    @pytest.mark.asyncio
    async def test_pipeline_close_path_enqueues_and_flush_persists_and_trims(self, async_engine):
        factory = _session_factory(async_engine)
        requirements = {("BTC-USD", "FIVE_MINUTE"): 5}
        pipeline = StreamCandlePipeline(redis=_mock_redis())
        pipeline.configure_requirements(requirements)
        pipeline.configure_history_persistence(factory)
        candles = _series([BASE_START + 300 * index for index in range(12)])

        assert pipeline.persist_closed_history(candles) == 12
        assert await pipeline.flush_history_buffer() == 12
        loaded = await load_history_windows(factory, pipeline.history_lookbacks)

        assert [candle.start for candle in loaded[("BTC-USD", "FIVE_MINUTE")]] == [
            BASE_START + 300 * index for index in range(6, 12)
        ]
        await pipeline.stop_history_flusher()


class TestConcurrentPersist:
    @pytest.mark.asyncio
    async def test_concurrent_duplicate_persist_writes_one_row(self, async_engine):
        import asyncio
        factory = _session_factory(async_engine)
        lookbacks = {("BTC-USD", "FIVE_MINUTE"): 5}
        candle = _candle(BASE_START)
        await asyncio.gather(
            persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", [candle], 5),
            persist_one_series(factory, "BTC-USD", "FIVE_MINUTE", [candle], 5),
        )
        loaded = await load_history_windows(factory, lookbacks)
        assert len(loaded[("BTC-USD", "FIVE_MINUTE")]) == 1
