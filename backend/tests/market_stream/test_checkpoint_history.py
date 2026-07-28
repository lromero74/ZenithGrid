"""History-list checkpoint persistence and restart restore.

The single-candle checkpoint only preserves close-boundary continuity, so a
restart used to discard every series' warmed lookback history and re-fetch it
through the bounded REST budget (30+ hour warm-ups on the production cohort).
These tests cover the bounded per-series Redis history list that lets restore
re-install pre-restart history, leaving the restart-gap/repair proof machinery
unchanged.
"""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.checkpoint import CandleCheckpointStore
from app.market_stream.models import ClosedCandle, ProductStreamState
from app.market_stream.pipeline import StreamCandlePipeline


ONE_MINUTE = 60
BASE_START = 1783857600  # aligned to every supported timeframe


def _candle(start: int, *, product_id: str = "BTC-USD", close: str = "100.5") -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100.1"),
        high=Decimal("101.2"),
        low=Decimal("99.9"),
        close=Decimal(close),
        volume=Decimal("1.25"),
        trade_count=12,
    )


def _encoded(start: int, *, close: str = "100.5") -> str:
    return json.dumps({
        "v": 2,
        "s": start,
        "o": "100.1",
        "h": "101.2",
        "l": "99.9",
        "c": close,
        "q": "1.25",
        "n": 12,
        "x": False,
        "xn": 0,
        "xt": 0,
    }, separators=(",", ":"))


def _mock_redis():
    redis = MagicMock()
    redis.get = AsyncMock(return_value=None)
    redis.lrange = AsyncMock(return_value=[])
    pipeline = MagicMock()
    pipeline.execute = AsyncMock()
    redis.pipeline.return_value = pipeline
    return redis, pipeline


class TestHistoryWrites:
    @pytest.mark.asyncio
    async def test_save_appends_history_with_trim_and_expiry_when_capacity_known(self):
        redis, pipeline = _mock_redis()
        store = CandleCheckpointStore(redis, ttl_seconds=3600)
        store.set_history_capacities({("BTC-USD", "ONE_MINUTE"): 5})

        await store.save_checkpoint(_candle(BASE_START))

        key = store.history_key("BTC-USD", "ONE_MINUTE")
        rpush_args = pipeline.rpush.call_args.args
        assert rpush_args[0] == key
        assert json.loads(rpush_args[1])["s"] == BASE_START
        assert pipeline.ltrim.call_args.args == (key, -5, -1)
        expire_args = pipeline.expire.call_args.args
        assert expire_args[0] == key
        assert expire_args[1] >= 3600

    @pytest.mark.asyncio
    async def test_save_skips_history_without_registered_capacity(self):
        redis, pipeline = _mock_redis()
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        await store.save_checkpoint(_candle(BASE_START))

        pipeline.rpush.assert_not_called()
        pipeline.set.assert_called_once()

    def test_history_capacities_reject_invalid_values(self):
        store = CandleCheckpointStore(MagicMock(), ttl_seconds=3600)
        with pytest.raises(ValueError):
            store.set_history_capacities({("BTC-USD", "ONE_MINUTE"): 0})
        with pytest.raises(ValueError):
            store.set_history_capacities({("BTC-USD", "BOGUS"): 5})


class TestLoadHistory:
    @pytest.mark.asyncio
    async def test_round_trips_contiguous_history_in_order(self):
        redis, _ = _mock_redis()
        starts = [BASE_START + offset * ONE_MINUTE for offset in range(4)]
        redis.lrange.return_value = [_encoded(start) for start in starts]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        history = await store.load_history("BTC-USD", "ONE_MINUTE", capacity=10)

        assert [candle.start for candle in history] == starts
        assert history[0].close == Decimal("100.5")

    @pytest.mark.asyncio
    async def test_keeps_only_longest_contiguous_suffix_after_a_hole(self):
        redis, _ = _mock_redis()
        redis.lrange.return_value = [
            _encoded(BASE_START),
            # hole: BASE_START + 60 missing (e.g. coalesced away or Redis retry loss)
            _encoded(BASE_START + 2 * ONE_MINUTE),
            _encoded(BASE_START + 3 * ONE_MINUTE),
        ]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        history = await store.load_history("BTC-USD", "ONE_MINUTE", capacity=10)

        assert [candle.start for candle in history] == [
            BASE_START + 2 * ONE_MINUTE,
            BASE_START + 3 * ONE_MINUTE,
        ]

    @pytest.mark.asyncio
    async def test_duplicate_start_keeps_last_occurrence(self):
        redis, _ = _mock_redis()
        redis.lrange.return_value = [
            _encoded(BASE_START),
            _encoded(BASE_START + ONE_MINUTE, close="100.5"),
            # retried/replaced write for the same bucket: later entry is authoritative
            _encoded(BASE_START + ONE_MINUTE, close="100.9"),
        ]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        history = await store.load_history("BTC-USD", "ONE_MINUTE", capacity=10)

        assert [candle.start for candle in history] == [BASE_START, BASE_START + ONE_MINUTE]
        assert history[-1].close == Decimal("100.9")

    @pytest.mark.asyncio
    async def test_any_malformed_entry_fails_closed_to_empty(self):
        redis, _ = _mock_redis()
        redis.lrange.return_value = [_encoded(BASE_START), "{not json"]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        assert await store.load_history("BTC-USD", "ONE_MINUTE", capacity=10) == ()

    @pytest.mark.asyncio
    async def test_result_is_capped_to_newest_capacity_entries(self):
        redis, _ = _mock_redis()
        starts = [BASE_START + offset * ONE_MINUTE for offset in range(6)]
        redis.lrange.return_value = [_encoded(start) for start in starts]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        history = await store.load_history("BTC-USD", "ONE_MINUTE", capacity=3)

        assert [candle.start for candle in history] == starts[-3:]

    @pytest.mark.asyncio
    async def test_misaligned_entry_fails_closed_to_empty(self):
        redis, _ = _mock_redis()
        redis.lrange.return_value = [_encoded(BASE_START + 30)]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)

        assert await store.load_history("BTC-USD", "ONE_MINUTE", capacity=10) == ()


class TestRestoreWithHistory:
    def _pipeline_with_history(self, entries, *, checkpoint_start):
        redis = AsyncMock()
        checkpoints = CandleCheckpointStore(MagicMock(), ttl_seconds=3600)
        checkpoints.load_checkpoint = AsyncMock(return_value=_candle(checkpoint_start))
        checkpoints.load_history = AsyncMock(return_value=tuple(entries))
        pipeline = StreamCandlePipeline(redis=redis, checkpoint_store=checkpoints)
        pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 3})
        return pipeline

    @pytest.mark.asyncio
    async def test_restore_installs_history_and_checkpoint_reaching_healthy(self):
        newest = BASE_START + 3 * ONE_MINUTE
        history = [_candle(BASE_START + offset * ONE_MINUTE) for offset in range(3)]
        pipeline = self._pipeline_with_history(history, checkpoint_start=newest)

        restored = await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            newest + ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        assert restored >= 1
        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [
            BASE_START, BASE_START + ONE_MINUTE, BASE_START + 2 * ONE_MINUTE, newest,
        ]
        health = pipeline.store.get_health("BTC-USD", "ONE_MINUTE")
        assert health is not ProductStreamState.WARMING

    @pytest.mark.asyncio
    async def test_restore_history_overlapping_checkpoint_start_defers_to_checkpoint(self):
        newest = BASE_START + 2 * ONE_MINUTE
        history = [
            _candle(BASE_START + offset * ONE_MINUTE, close="100.9") for offset in range(3)
        ]  # tail has the same start as the checkpoint but different content
        pipeline = self._pipeline_with_history(history, checkpoint_start=newest)

        await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            newest + ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [
            BASE_START, BASE_START + ONE_MINUTE, newest,
        ]
        assert stored[-1].close == Decimal("100.5")  # checkpoint content wins at its start

    @pytest.mark.asyncio
    async def test_restore_history_load_failure_falls_back_to_checkpoint_only(self):
        newest = BASE_START + 3 * ONE_MINUTE
        pipeline = self._pipeline_with_history([], checkpoint_start=newest)
        pipeline.checkpoints.load_history = AsyncMock(side_effect=RuntimeError("redis down"))

        await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            newest + ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [newest]
        assert pipeline.restore_failures >= 1
        assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING

    def test_configure_requirements_registers_history_capacities(self):
        redis = AsyncMock()
        checkpoints = CandleCheckpointStore(MagicMock(), ttl_seconds=3600)
        pipeline = StreamCandlePipeline(redis=redis, checkpoint_store=checkpoints)

        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 10})

        capacities = checkpoints.history_capacities()
        # The 5m requirement plus the derived 1m rollup source both persist.
        assert capacities[("BTC-USD", "FIVE_MINUTE")] >= 10
        assert ("BTC-USD", "ONE_MINUTE") in capacities
