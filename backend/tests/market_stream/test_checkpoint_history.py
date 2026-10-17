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
    # The store validates pipeline result arity (one result per queued op),
    # so the mock must answer with a right-sized list.
    pipeline.execute = AsyncMock(return_value=[1])
    redis.pipeline.return_value = pipeline
    return redis, pipeline


class TestHistoryWrites:
    @pytest.mark.asyncio
    async def test_save_appends_history_with_trim_and_expiry_when_capacity_known(self):
        redis, pipeline = _mock_redis()
        # Batch EVAL answers the merged total; the adopt pass then reads an
        # empty list (nothing to attest in this mock) and writes nothing.
        pipeline.execute.side_effect = [[5], [[]], []]
        store = CandleCheckpointStore(redis, ttl_seconds=3600)
        store.set_history_capacities({("BTC-USD", "ONE_MINUTE"): 5})

        await store.save_checkpoint(_candle(BASE_START))

        key = store.history_key("BTC-USD", "ONE_MINUTE")
        args = pipeline.eval.call_args.args
        assert args[1:6] == (2, store.checkpoint_key("BTC-USD", "ONE_MINUTE"), key, 5, 3600)
        assert json.loads(args[6])["s"] == BASE_START
        # One batch pipeline plus the adopt read/write pipelines.
        assert pipeline.execute.await_count == 3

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

    @pytest.mark.asyncio
    async def test_restore_window_overlap_keeps_verified_and_counts_key(self):
        """A Postgres window row revised after the checkpoint history was
        persisted must not drop the whole series: the verified window wins
        ties, newer checkpoint/history still append, the key counts.
        RED pre-fix: append raises PublishedCandleConflict -> whole key
        skipped (restored misses it, builder cold, restore_failures+1)."""
        overlap = BASE_START + 2 * ONE_MINUTE
        window = [
            _candle(BASE_START),
            _candle(BASE_START + ONE_MINUTE),
            _candle(overlap, close="100.7"),  # revised close, verified window wins
        ]
        history = [
            _candle(BASE_START),
            _candle(BASE_START + ONE_MINUTE),
            _candle(overlap, close="100.5"),  # stale persisted content
        ]
        newest = overlap + ONE_MINUTE
        pipeline = self._pipeline_with_history(history, checkpoint_start=newest)
        pipeline.store.replace_history(tuple(window))

        restored = await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            newest + ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        assert pipeline.restore_failures == 0
        assert restored >= 1
        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [
            BASE_START, BASE_START + ONE_MINUTE, overlap, newest,
        ]
        assert stored[-2].close == Decimal("100.7")  # verified window wins the tie
        assert pipeline.builder._last_closed_start.get("BTC-USD") == newest

    @pytest.mark.asyncio
    async def test_restore_checkpoint_older_than_window_still_seeds_builder(self):
        """A checkpoint older than the already-restored window must be skipped
        (not conflict-drop the key); the builder seeds from the window newest.
        RED pre-fix: checkpoint append raises -> key skipped, builder cold."""
        window_newest = BASE_START + 2 * ONE_MINUTE
        window = [_candle(BASE_START + offset * ONE_MINUTE) for offset in range(3)]
        pipeline = self._pipeline_with_history([], checkpoint_start=BASE_START)
        pipeline.store.replace_history(tuple(window))

        restored = await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            window_newest + ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        assert pipeline.restore_failures == 0
        assert restored >= 1
        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [
            BASE_START, BASE_START + ONE_MINUTE, window_newest,
        ]
        assert pipeline.builder._last_closed_start.get("BTC-USD") == window_newest

    @pytest.mark.asyncio
    async def test_restore_history_newer_than_checkpoint_still_appends(self):
        """History rows newer than BOTH the checkpoint and the covered store
        (partial checkpoint save) must append, not be dropped by the
        checkpoint-authority filter. RED pre-fix: newer rows skipped."""
        history = [_candle(BASE_START + offset * ONE_MINUTE) for offset in range(3)]
        pipeline = self._pipeline_with_history(history, checkpoint_start=BASE_START)

        restored = await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            BASE_START + 3 * ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        assert pipeline.restore_failures == 0
        assert restored >= 1
        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [
            BASE_START, BASE_START + ONE_MINUTE, BASE_START + 2 * ONE_MINUTE,
        ]

    @pytest.mark.asyncio
    async def test_restore_unexpected_append_error_skips_row_not_key(self):
        """A non-conflict append failure (corrupt row) must skip that row and
        still restore the key, not abort the whole restore. RED pre-fix:
        unexpected error propagates out of restore()."""
        history = [_candle(BASE_START + offset * ONE_MINUTE) for offset in range(3)]
        newest = BASE_START + 3 * ONE_MINUTE
        pipeline = self._pipeline_with_history(history, checkpoint_start=newest)
        real_append = pipeline.store.append
        calls = {"n": 0}

        def flaky_append(candle, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return real_append(candle, **kwargs)

        pipeline.store.append = flaky_append

        restored = await pipeline.restore(["BTC-USD"], started_at=__import__("datetime").datetime.fromtimestamp(
            newest + ONE_MINUTE, tz=__import__("datetime").timezone.utc,
        ))

        assert restored >= 1
        assert pipeline.restore_failures >= 1
        stored = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")
        assert [candle.start for candle in stored] == [
            BASE_START + ONE_MINUTE, BASE_START + 2 * ONE_MINUTE, newest,
        ]

    def test_configure_requirements_registers_history_capacities(self):
        redis = AsyncMock()
        checkpoints = CandleCheckpointStore(MagicMock(), ttl_seconds=3600)
        pipeline = StreamCandlePipeline(redis=redis, checkpoint_store=checkpoints)

        pipeline.configure_requirements({("BTC-USD", "FIVE_MINUTE"): 10})

        capacities = checkpoints.history_capacities()
        # The 5m requirement plus the derived 1m rollup source both persist.
        assert capacities[("BTC-USD", "FIVE_MINUTE")] >= 10
        assert ("BTC-USD", "ONE_MINUTE") in capacities


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy_duplicates', [False, True])
async def test_repeated_checkpoint_retains_unique_bounded_history(real_market_stream_redis, legacy_duplicates):
    store = CandleCheckpointStore(real_market_stream_redis)
    store.set_history_capacities({('BTC-USD', 'ONE_MINUTE'): 5})
    candles = [_candle(BASE_START + i * ONE_MINUTE) for i in range(5)]
    await store.save_checkpoints(candles)
    if legacy_duplicates:
        await real_market_stream_redis.rpush(
            store.history_key('BTC-USD', 'ONE_MINUTE'), *[_encoded(candles[-1].start)] * 10,
        )
    for _ in range(10):
        await store.save_checkpoint(candles[-1])
    assert await store.load_history('BTC-USD', 'ONE_MINUTE', capacity=5) == tuple(candles)
    assert await real_market_stream_redis.llen(store.history_key('BTC-USD', 'ONE_MINUTE')) == 5


@pytest.mark.asyncio
async def test_out_of_order_checkpoint_keeps_newest_and_sorted_history(real_market_stream_redis):
    store = CandleCheckpointStore(real_market_stream_redis)
    store.set_history_capacities({('BTC-USD', 'ONE_MINUTE'): 3})
    candles = [_candle(BASE_START + i * ONE_MINUTE) for i in range(5)]
    for i in [4, 2, 3, 0, 1]:
        await store.save_checkpoint(candles[i])
    assert await store.load_checkpoint('BTC-USD', 'ONE_MINUTE') == candles[4]
    assert await store.load_history('BTC-USD', 'ONE_MINUTE', capacity=3) == tuple(candles[-3:])
    raw = await real_market_stream_redis.lrange(store.history_key('BTC-USD', 'ONE_MINUTE'), 0, -1)
    assert [json.loads(item)['s'] for item in raw] == [c.start for c in candles[-3:]]


@pytest.mark.asyncio
async def test_full_repair_history_survives_pipeline_restart(real_market_stream_redis):
    from datetime import datetime, timezone
    candles = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(30))
    now = datetime.fromtimestamp(candles[-1].start + ONE_MINUTE, timezone.utc)
    pipeline = StreamCandlePipeline(redis=real_market_stream_redis)
    pipeline.configure_requirements({('BTC-USD', 'ONE_MINUTE'): 30})
    await pipeline.apply_backfill(
        {('BTC-USD', 'ONE_MINUTE'): candles}, recorded_at=now,
        repair_fences={('BTC-USD', 'ONE_MINUTE'): None},
    )
    await pipeline.flush_checkpoints()
    restarted = StreamCandlePipeline(redis=real_market_stream_redis)
    restarted.configure_requirements({('BTC-USD', 'ONE_MINUTE'): 30})
    await restarted.restore(['BTC-USD'], started_at=now)
    assert restarted.store.get_history('BTC-USD', 'ONE_MINUTE') == candles


@pytest.mark.asyncio
async def test_checkpoint_snapshot_retry_preserves_authoritative_corrections(real_market_stream_redis):
    store = CandleCheckpointStore(real_market_stream_redis)
    key = ('BTC-USD', 'ONE_MINUTE')
    store.set_history_capacities({key: 5})
    original = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(5))
    await store.save_checkpoints(original)
    corrected = tuple(_candle(c.start, close='100.9') for c in original)
    for _ in range(10):
        await store.save_checkpoints([corrected[-1]], histories={key: corrected})
    assert await store.load_history(*key, capacity=5) == corrected
    assert await store.load_checkpoint(*key) == corrected[-1]
    assert await real_market_stream_redis.llen(store.history_key(*key)) == 5


@pytest.mark.asyncio
async def test_delayed_checkpoint_snapshot_cannot_rewind_newer_history(real_market_stream_redis):
    store = CandleCheckpointStore(real_market_stream_redis)
    key = ('BTC-USD', 'ONE_MINUTE')
    store.set_history_capacities({key: 5})
    newer = tuple(_candle(BASE_START + i * ONE_MINUTE, close='100.9') for i in range(3, 5))
    await store.save_checkpoints([newer[-1]], histories={key: newer})
    older = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(4))
    await store.save_checkpoints([older[-1]], histories={key: older})
    assert await store.load_checkpoint(*key) == newer[-1]
    assert await store.load_history(*key, capacity=5) == (*older[:3], *newer)


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['capacity', 'product', 'future', 'alignment'])
async def test_checkpoint_history_validation_precedes_all_writes(invalid):
    redis, _ = _mock_redis()
    store = CandleCheckpointStore(redis)
    key = ('BTC-USD', 'ONE_MINUTE')
    store.set_history_capacities({key: 2})
    marker = _candle(BASE_START + ONE_MINUTE)
    if invalid == 'capacity':
        history = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(3))
    elif invalid == 'product':
        history = (_candle(BASE_START, product_id='ETH-USD'),)
    elif invalid == 'future':
        history = (_candle(BASE_START + 2 * ONE_MINUTE),)
    else:
        candle = _candle(BASE_START)
        object.__setattr__(candle, 'start', BASE_START + 1)
        history = (candle,)
    with pytest.raises(ValueError):
        await store.save_checkpoints([marker], histories={key: history})
    redis.pipeline.assert_not_called()
