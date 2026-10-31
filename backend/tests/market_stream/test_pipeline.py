import asyncio
import ast
import inspect
import textwrap
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.checkpoint import CheckpointBatchError
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ClosedCandle, ProductStreamState, TickerEvent, TradeEvent
from app.market_stream.pipeline import StreamCandlePipeline


BASE_TIME = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)


def make_redis_mock() -> AsyncMock:
    """Redis test double matching the real client API.

    Real ``redis.asyncio`` ``pipeline()`` is a SYNC factory returning a
    pipeline object with an ASYNC ``execute()``. A bare ``AsyncMock()``
    makes ``pipeline()`` return an unawaited coroutine (teardown
    RuntimeWarning under -W error) and swallows the adopt/heal path in
    ``except Exception``. Mirror the real shape instead.
    """
    redis = AsyncMock()
    pipe = MagicMock()
    pipe.execute = AsyncMock(return_value=[])
    redis.pipeline = MagicMock(return_value=pipe)
    return redis


@pytest.mark.asyncio
@pytest.mark.parametrize("count,target,requirements", [
    (6, "THREE_MINUTE", {"ONE_MINUTE": 6, "THREE_MINUTE": 2}),
    (20, "TEN_MINUTE", {"ONE_MINUTE": 20, "FIVE_MINUTE": 4, "TEN_MINUTE": 2}),
])
async def test_canonical_correction_rebuilds_already_published_rollup_without_rewinding_checkpoint(
    count, target, requirements,
):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", timeframe): lookback for timeframe, lookback in requirements.items()})
    first = _checkpoint()
    raw = tuple(ClosedCandle(**{**first.__dict__, "start": first.start + i * 60}) for i in range(count))
    observed = BASE_TIME + timedelta(minutes=count, seconds=5)
    await pipeline.apply_backfill({("BTC-USD", "ONE_MINUTE"): raw}, recorded_at=observed, repair_fences={})
    await pipeline.process_trades((), received_at=observed, product_ids=("BTC-USD",))
    await pipeline.flush_checkpoints()
    pipeline.checkpoints.save_checkpoints.reset_mock()
    before = pipeline.store.get_history("BTC-USD", target)
    assert len(before) == 2
    correction = ClosedCandle(**{**raw[1].__dict__, "volume": Decimal("3")})

    published = await pipeline.apply_canonical_backfill(
        {("BTC-USD", "ONE_MINUTE"): (correction,)}, recorded_at=observed,
    )

    after = pipeline.store.get_history("BTC-USD", target)
    assert after[0].volume == before[0].volume + 1
    assert after[1] == before[1]
    assert pipeline._last_published_rollup_start[("BTC-USD", target)] == before[1].start
    assert len({(candle.timeframe, candle.start) for candle in published}) == len(published)
    await pipeline.flush_checkpoints()
    checkpoints = tuple(
        candle
        for call in pipeline.checkpoints.save_checkpoints.await_args_list
        for candle in call.args[0]
        if candle.timeframe == target
    )
    assert checkpoints and all(candle.start == before[1].start for candle in checkpoints)


@pytest.mark.asyncio
async def test_canonical_backfill_updates_existing_raw_source_and_preserves_newer_history():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 3})
    first = _checkpoint()
    raw = ClosedCandle(**{**first.__dict__, "start": first.start + 60})
    newer = ClosedCandle(**{**first.__dict__, "start": first.start + 120})
    canonical = ClosedCandle(**{**raw.__dict__, "close": Decimal("100.5")})
    pipeline.store.replace_history((first, raw, newer), recorded_at=BASE_TIME)

    await pipeline.apply_canonical_backfill(
        {("BTC-USD", "ONE_MINUTE"): (canonical,)},
        recorded_at=BASE_TIME + timedelta(minutes=4),
    )

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (first, canonical, newer)


def test_latest_one_minute_closes_returns_latest_restored_seed_per_product():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("ETH-USD", "ONE_MINUTE"): 3,
        ("ETH-USD", "THREE_MINUTE"): 1,
    })
    btc_old = ClosedCandle(**{**_checkpoint(product_id="BTC-USD").__dict__, "start": 120})
    btc_new = ClosedCandle(**{**_checkpoint(product_id="BTC-USD").__dict__, "start": 180})
    eth_one = ClosedCandle(**{**_checkpoint(product_id="ETH-USD").__dict__, "start": 240})
    eth_three = ClosedCandle(**{**eth_one.__dict__, "timeframe": "THREE_MINUTE", "start": 180})
    pipeline.store.replace_history((btc_old, btc_new), recorded_at=BASE_TIME)
    pipeline.store.replace_history((eth_one,), recorded_at=BASE_TIME)
    pipeline.store.replace_history((eth_three,), recorded_at=BASE_TIME)

    seeds = pipeline.latest_one_minute_closes(("ETH-USD", "BTC-USD", "MISSING-USD"))

    assert seeds == (btc_new, eth_one)


def _trade(
    trade_id: str,
    seconds: int,
    product_id: str = "BTC-USD",
    *,
    snapshot: bool = False,
    price: Decimal = Decimal("100"),
) -> TradeEvent:
    return TradeEvent(
        product_id=product_id,
        trade_id=trade_id,
        price=price,
        size=Decimal("1"),
        side="BUY",
        event_time=BASE_TIME + timedelta(seconds=seconds),
        sequence_num=None,
        snapshot=snapshot,
    )


def _checkpoint(product_id: str = "BTC-USD") -> ClosedCandle:
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=int(BASE_TIME.timestamp()),
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
        volume=Decimal("2"),
        trade_count=2,
    )


def test_repair_gap_anchors_are_scoped_to_requested_series():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 2,
        ("ETH-USD", "ONE_MINUTE"): 2,
    }
    pipeline.configure_requirements(requirements)
    pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=60)
    pipeline.store.mark_gap("ETH-USD", "ONE_MINUTE", bucket_start=120)

    assert pipeline.get_repair_gap_anchors({("BTC-USD", "ONE_MINUTE"): 2}) == {
        ("BTC-USD", "ONE_MINUTE"): 60,
    }
    assert pipeline.get_repair_gap_windows({("BTC-USD", "ONE_MINUTE"): 2}) == {
        ("BTC-USD", "ONE_MINUTE"): (60, 120),
    }


@pytest.mark.asyncio
async def test_reconnect_repair_keeps_inherited_gap_diagnostic_after_current_bucket_clears():
    pipeline = StreamCandlePipeline(redis=make_redis_mock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    old_bucket = int(BASE_TIME.timestamp()) - 3_600
    current_bucket = int(BASE_TIME.timestamp())
    pipeline.store.mark_gap(*key, bucket_start=old_bucket)

    await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=10), reconnect_recovery=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )

    assert pipeline.store.get_gap_bucket_starts(*key) == frozenset({old_bucket, current_bucket})
    assert pipeline.get_repair_gap_windows({key: 1}) == {key: (current_bucket, current_bucket + 60)}
    assert (await pipeline.get_acceptance_state())[0] == {key}

    repaired = ClosedCandle(**{**_checkpoint().__dict__, "start": current_bucket})
    await pipeline.apply_backfill(
        {key: (repaired,)},
        recorded_at=BASE_TIME + timedelta(seconds=63),
        repair_fences={key: None},
        repair_windows={key: (current_bucket, current_bucket + 60)},
    )

    assert pipeline.store.get_gap_bucket_starts(*key) == frozenset({old_bucket})
    assert (await pipeline.get_acceptance_state())[0] == set()


@pytest.mark.asyncio
async def test_second_reconnect_keeps_prior_live_gap_under_acceptance_sla():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    first_bucket = int(BASE_TIME.timestamp())

    await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=10), reconnect_recovery=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )
    assert pipeline.store.get_gap_bucket_starts(*key) == frozenset({first_bucket})

    await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=70), reconnect_recovery=True,
    )

    assert pipeline.get_repair_gap_windows({key: 1}) == {key: (first_bucket, first_bucket + 60)}
    assert (await pipeline.get_acceptance_state())[0] == {key}


def test_restart_repair_prior_candle_requires_exact_restart_gap_and_authoritative_history():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 2})
    prior = _checkpoint()
    gap_start = prior.start + 60
    pipeline.store.append(prior)
    pipeline.store.mark_gap(*key, bucket_start=gap_start)
    pipeline._restart_gap_buckets[key] = {gap_start}

    assert pipeline.get_restart_repair_prior_candles({key}) == {key: prior}

    pipeline._restart_gap_buckets.clear()
    assert pipeline.get_restart_repair_prior_candles({key}) == {}

    pipeline._restart_gap_buckets[key] = {gap_start}
    pipeline.store.replace_history(
        (ClosedCandle(**{**prior.__dict__, "_synthetic": True}),),
        repaired_starts=set(),
    )
    assert pipeline.get_restart_repair_prior_candles({key}) == {}


@pytest.mark.asyncio
async def test_acceptance_state_uses_explicit_canonical_lookback_not_strategy_history_depth():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 200})
    first = _checkpoint()
    second = ClosedCandle(**{**first.__dict__, "start": first.start + 60})
    pipeline.store.append(first)
    pipeline.store.append(second)

    assert await pipeline.get_acceptance_state_for({key: 2}) == (set(), set(), ({}, False))
    assert await pipeline.get_acceptance_state() == (set(), {key}, ({}, False))


@pytest.mark.asyncio
async def test_initial_evidence_gap_baseline_returns_only_current_gap_series():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    gap_key = ("GNO-USD", "ONE_MINUTE")
    healthy_key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({gap_key: 1, healthy_key: 1})
    pipeline.store.mark_gap(*gap_key, bucket_start=int(BASE_TIME.timestamp()))

    assert await pipeline.get_initial_evidence_gap_baseline_for({gap_key: 1, healthy_key: 1}) == {gap_key}


@pytest.mark.asyncio
async def test_rest_confirmed_empty_backfill_settles_only_synthetic_gap_baseline():
    pipeline = StreamCandlePipeline(redis=make_redis_mock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    synthetic = ClosedCandle(**{
        **_checkpoint().__dict__,
        "_synthetic": True,
    })
    pipeline.store.append(synthetic)
    pipeline.store.mark_gap(*key, bucket_start=synthetic.start, require_change=True)

    degraded = await pipeline.apply_backfill(
        {key: (synthetic,)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences={},
        authoritative_empty_starts={key: frozenset({synthetic.start})},
    )

    assert degraded == {}
    assert pipeline.store.get_history(*key) == (synthetic,)
    assert pipeline.store.get_health(*key) is ProductStreamState.HEALTHY


@pytest.mark.asyncio
async def test_restore_seeds_store_and_builder_without_failing_other_products():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.side_effect = [_checkpoint(), ValueError("corrupt")]
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    restored = await pipeline.restore(("BTC-USD", "ETH-USD"), started_at=BASE_TIME)
    result = await pipeline.process_trades(
        (_trade("late", 30),),
        received_at=BASE_TIME + timedelta(seconds=90),
        product_ids=("BTC-USD",),
    )

    assert restored == 1
    assert pipeline.restore_failures == 1
    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (_checkpoint(),)
    assert result == ()
    assert pipeline.quarantined_trade_count == 1


@pytest.mark.asyncio
async def test_restore_loads_configured_target_timeframe_checkpoint():
    checkpoints = AsyncMock()
    one_minute = _checkpoint()
    three_minute = ClosedCandle(
        product_id="BTC-USD",
        timeframe="THREE_MINUTE",
        start=int(BASE_TIME.timestamp()),
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
        volume=Decimal("6"),
        trade_count=6,
    )
    checkpoints.load_checkpoint.side_effect = [one_minute, three_minute]
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})

    restored = await pipeline.restore(("BTC-USD",), started_at=BASE_TIME)

    assert restored == 2
    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (one_minute,)
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE") == (three_minute,)


@pytest.mark.asyncio
async def test_process_trades_closes_stores_and_checkpoints_ready_candle():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    await pipeline.process_trades(
        (_trade("one", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )
    await pipeline.flush_checkpoints()

    assert len(closed) == 1
    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == closed
    checkpoints.save_checkpoints.assert_awaited_once()
    assert checkpoints.save_checkpoints.await_args.args == (closed,)
    assert 0 < checkpoints.save_checkpoints.await_args.kwargs["timeout_seconds"] <= 1


@pytest.mark.asyncio
async def test_canonical_backfill_replaces_raw_rollup_before_publication():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 1,
    })
    first = _checkpoint()
    second = ClosedCandle(**{**first.__dict__, "start": first.start + 60, "close": Decimal("101")})
    canonical = ClosedCandle(**{
        **first.__dict__,
        "start": first.start + 120,
        "open": Decimal("101"),
        "high": Decimal("103"),
        "low": Decimal("100"),
        "close": Decimal("102"),
        "volume": Decimal("4"),
        "trade_count": 4,
    })
    raw_rollup = ClosedCandle(
        product_id="BTC-USD",
        timeframe="THREE_MINUTE",
        start=first.start,
        open=Decimal("99"),
        high=Decimal("101"),
        low=Decimal("98"),
        close=Decimal("100"),
        volume=Decimal("2"),
        trade_count=2,
    )
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (first, second)},
        recorded_at=BASE_TIME + timedelta(seconds=120), repair_fences={},
    )
    pipeline.store.replace_history(
        (raw_rollup,),
        recorded_at=BASE_TIME + timedelta(seconds=120),
        repaired_starts=set(),
    )

    published = await pipeline.apply_canonical_backfill(
        {("BTC-USD", "ONE_MINUTE"): (canonical,)},
        recorded_at=BASE_TIME + timedelta(minutes=3, seconds=30),
    )

    assert published == (canonical, ClosedCandle(**{
        **raw_rollup.__dict__,
        "high": Decimal("103"),
        "close": Decimal("102"),
        "volume": Decimal("8"),
        "trade_count": 8,
    }))
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE") == (published[1],)


@pytest.mark.asyncio
async def test_late_trade_repair_invalidates_pending_parity_candle():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})

    await pipeline.process_trades(
        (_trade("first", 1),),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (_trade("late", 30),),
        received_at=BASE_TIME + timedelta(seconds=63),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.drain_parity_invalidations() == (("BTC-USD", "ONE_MINUTE", int(BASE_TIME.timestamp())),)
    assert await pipeline.drain_parity_invalidations() == ()


@pytest.mark.asyncio
async def test_checkpoint_write_failure_keeps_closed_candle_available():
    persisted = []
    attempts = 0
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_retry_delay_seconds=0,
    )

    async def save(candles, *, timeout_seconds, histories):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("redis unavailable")
        persisted.extend(candles)

    checkpoints.save_checkpoints.side_effect = save

    await pipeline.process_trades(
        (_trade("btc", 1), _trade("eth", 1, "ETH-USD")),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD", "ETH-USD"),
    )
    closed = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD", "ETH-USD"),
    )
    await pipeline.flush_checkpoints()

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (closed[0],)
    assert pipeline.store.get_history("ETH-USD", "ONE_MINUTE") == (closed[1],)
    assert persisted == list(closed)
    assert pipeline.checkpoint_telemetry() == {
        "checkpoint_pending": 0,
        "checkpoint_retries": 1,
        "checkpoint_failures": 0,
    }


@pytest.mark.asyncio
async def test_partial_checkpoint_batch_failure_counts_only_unpersisted_remainder():
    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = CheckpointBatchError(
        "checkpoint batch failed",
        failed_count=1,
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    failed = await pipeline._save_checkpoints((_checkpoint(), _checkpoint("ETH-USD")))

    assert failed == (_checkpoint("ETH-USD"),)
    checkpoints.save_checkpoints.assert_awaited_once()
    assert checkpoints.save_checkpoints.await_args.args == (
        (_checkpoint(), _checkpoint("ETH-USD")),
    )
    assert 0 < checkpoints.save_checkpoints.await_args.kwargs["timeout_seconds"] <= 1


@pytest.mark.asyncio
async def test_large_checkpoint_flush_retries_only_failed_writer_chunk():
    persisted = []
    calls = 0

    async def save(candles, *, timeout_seconds, histories):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CheckpointBatchError("checkpoint chunk failed", failed_count=len(candles))
        persisted.extend(candles)

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    candles = tuple(_checkpoint(f"ASSET-{index}-USD") for index in range(263))

    failed = await pipeline._save_checkpoints(candles)

    assert failed == candles[10:]
    assert persisted == list(candles[:10])
    assert checkpoints.save_checkpoints.await_count == 2
    assert all(0 < call.kwargs["timeout_seconds"] <= 1 for call in checkpoints.save_checkpoints.await_args_list)


@pytest.mark.asyncio
async def test_large_checkpoint_flush_splits_production_sized_backlog_into_small_chunks():
    persisted = []

    async def save(candles, *, timeout_seconds, histories):
        persisted.extend(candles)

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    candles = tuple(_checkpoint(f"ASSET-{index}-USD") for index in range(263))

    failed = await pipeline._save_checkpoints(candles)

    assert failed == ()
    assert persisted == list(candles)
    assert [len(call.args[0]) for call in checkpoints.save_checkpoints.await_args_list] == [10] * 26 + [3]
    assert all(0 < call.kwargs["timeout_seconds"] <= 1 for call in checkpoints.save_checkpoints.await_args_list)


@pytest.mark.asyncio
async def test_midminute_restart_quarantines_partial_first_bucket():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=30))

    await pipeline.process_trades(
        (_trade("partial", 40),), received_at=BASE_TIME + timedelta(seconds=40), product_ids=("BTC-USD",),
    )
    partial = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (_trade("complete", 65),), received_at=BASE_TIME + timedelta(seconds=65), product_ids=("BTC-USD",),
    )
    complete = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=122), product_ids=("BTC-USD",),
    )

    assert partial == ()
    assert [candle.start for candle in complete] == [int(BASE_TIME.timestamp()) + 60]
    assert pipeline.quarantined_trade_count == 1
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_hung_checkpoint_write_times_out_without_losing_candle():
    redis = MagicMock()
    redis_pipeline = MagicMock()
    redis_pipeline.execute = AsyncMock(side_effect=_wait_forever)
    redis.pipeline.return_value = redis_pipeline
    pipeline = StreamCandlePipeline(
        redis=redis,
        checkpoint_timeout_seconds=0.01,
        checkpoint_retry_delay_seconds=0,
        checkpoint_shutdown_timeout_seconds=0.03,
    )
    await pipeline.process_trades(
        (_trade("one", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )

    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )
    await pipeline.stop_checkpoint_writer()

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == closed
    assert pipeline.checkpoint_failures == 1


@pytest.mark.asyncio
async def test_hung_restore_does_not_block_other_product_checkpoint():
    checkpoints = AsyncMock()

    async def load(product_id, _timeframe):
        if product_id == "BTC-USD":
            await asyncio.Event().wait()
        return _checkpoint(product_id)

    checkpoints.load_checkpoint.side_effect = load
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.01,
        restore_concurrency=2,
    )

    restored = await pipeline.restore(("BTC-USD", "ETH-USD"), started_at=BASE_TIME)

    assert restored == 1
    assert pipeline.restore_failures == 1
    assert pipeline.store.get_history("ETH-USD", "ONE_MINUTE") == (_checkpoint("ETH-USD"),)


@pytest.mark.asyncio
async def test_disconnect_quarantine_prevents_incomplete_bucket_publication():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.process_trades(
        (_trade("before-disconnect", 1),),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD",),
    )

    dropped = await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=10),
    )
    await pipeline.process_trades(
        (_trade("after-reconnect", 20),),
        received_at=BASE_TIME + timedelta(seconds=20),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert dropped == 1
    assert closed == ()
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    checkpoints.save_checkpoints.assert_not_awaited()


@pytest.mark.asyncio
async def test_disconnect_after_boundary_quarantines_dropped_prior_minute_bucket():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.process_trades(
        (_trade("before-boundary", 50),),
        received_at=BASE_TIME + timedelta(seconds=50),
        product_ids=("BTC-USD",),
    )

    dropped = await pipeline.quarantine_products(
        ("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=60, milliseconds=500),
    )
    await pipeline.process_trades(
        (_trade("replayed-prior-minute", 55),),
        received_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )

    assert dropped == 1
    assert closed == ()
    checkpoints.save_checkpoints.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_bucket_quarantine_drops_only_the_snapshot_bucket():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    await pipeline.process_trades(
        (_trade("snapshot-minute", 1),),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (_trade("next-minute", 61),),
        received_at=BASE_TIME + timedelta(seconds=59),
        product_ids=("BTC-USD",),
    )

    dropped = await pipeline.quarantine_buckets({("BTC-USD", int(BASE_TIME.timestamp()))})
    first_closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )
    second_closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=123), product_ids=("BTC-USD",),
    )

    assert dropped == 1
    assert first_closed == ()
    assert [candle.start for candle in second_closed] == [int(BASE_TIME.timestamp()) + 60]
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_exact_boundary_startup_quarantines_until_first_full_minute():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME)
    assert await pipeline.get_acceptance_state() == (
        set(),
        {("BTC-USD", "ONE_MINUTE")},
        ({}, True),
    )

    await pipeline.process_trades(
        (_trade("startup", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert closed == ()
    assert await pipeline.get_acceptance_state() == (
        {("BTC-USD", "ONE_MINUTE")},
        set(),
        ({
            ("BTC-USD", "ONE_MINUTE"): frozenset({int(BASE_TIME.timestamp())}),
        }, False),
    )
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP

    pipeline.store.mark_gap(
        "BTC-USD",
        "ONE_MINUTE",
        bucket_start=int(BASE_TIME.timestamp()) + 60,
    )
    assert await pipeline.get_acceptance_state() == (
        {("BTC-USD", "ONE_MINUTE")},
        set(),
        ({}, False),
    )


@pytest.mark.asyncio
async def test_planned_subscription_boundary_extends_exact_restart_gap_window():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))
    await pipeline.begin_observation(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=65),
        planned_restart=True,
    )

    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=122), product_ids=("BTC-USD",),
    )

    key = ("BTC-USD", "ONE_MINUTE")
    assert pipeline.get_repair_gap_windows({key: 1}) == {
        key: (int(BASE_TIME.timestamp()), int(BASE_TIME.timestamp()) + 120),
    }
    assert await pipeline.get_acceptance_state() == ({
        key
    }, set(), ({
        key: frozenset({
            int(BASE_TIME.timestamp()),
            int(BASE_TIME.timestamp()) + 60,
        }),
    }, False))

    pipeline.store.mark_gap(
        "BTC-USD", "ONE_MINUTE", bucket_start=int(BASE_TIME.timestamp()) + 240,
    )

    assert await pipeline.get_acceptance_state() == ({key}, set(), ({}, False))


@pytest.mark.asyncio
async def test_delayed_initial_subscription_attributes_all_startup_buckets_to_restart():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))
    await pipeline.begin_observation(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=185),
        planned_restart=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=242), product_ids=("BTC-USD",),
    )

    key = ("BTC-USD", "ONE_MINUTE")
    assert await pipeline.get_acceptance_state() == ({
        key
    }, set(), ({
        key: frozenset({
            int(BASE_TIME.timestamp()),
            int(BASE_TIME.timestamp()) + 60,
            int(BASE_TIME.timestamp()) + 120,
            int(BASE_TIME.timestamp()) + 180,
        }),
    }, False))


@pytest.mark.asyncio
async def test_startup_restart_snapshot_retains_materialized_delayed_subscription_buckets():
    key = ("BTC-USD", "ONE_MINUTE")
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))
    await pipeline.begin_observation(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=185),
        planned_restart=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=242), product_ids=("BTC-USD",),
    )

    assert await pipeline.get_restart_quarantine_state_for({key: 1}) == (
        {
            key: frozenset({
                int(BASE_TIME.timestamp()),
                int(BASE_TIME.timestamp()) + 60,
                int(BASE_TIME.timestamp()) + 120,
                int(BASE_TIME.timestamp()) + 180,
            }),
        },
        False,
    )


@pytest.mark.asyncio
async def test_restart_quarantine_pending_is_scoped_to_requested_products():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    btc_key = ("BTC-USD", "ONE_MINUTE")
    eth_key = ("ETH-USD", "ONE_MINUTE")
    pipeline.configure_requirements({btc_key: 1, eth_key: 1})
    await pipeline.restore(("BTC-USD", "ETH-USD"), started_at=BASE_TIME)
    await pipeline.begin_observation(
        ("ETH-USD",),
        observed_at=BASE_TIME + timedelta(seconds=5),
        restart=True,
    )

    assert await pipeline.get_restart_quarantine_state_for({btc_key: 1}) == ({}, False)
    assert await pipeline.get_restart_quarantine_state_for({eth_key: 1}) == (
        {eth_key: frozenset({int(BASE_TIME.timestamp())})},
        True,
    )
    assert (await pipeline.get_acceptance_state_for({btc_key: 1}))[2] == ({}, False)
    assert (await pipeline.get_acceptance_state_for({eth_key: 1}))[2] == ({}, True)


@pytest.mark.asyncio
async def test_delayed_initial_subscription_keeps_restart_identity_after_close_sweep():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))

    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=122), product_ids=("BTC-USD",),
    )
    await pipeline.begin_observation(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=185),
        planned_restart=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=242), product_ids=("BTC-USD",),
    )

    key = ("BTC-USD", "ONE_MINUTE")
    assert await pipeline.get_acceptance_state() == ({
        key
    }, set(), ({
        key: frozenset({
            int(BASE_TIME.timestamp()),
            int(BASE_TIME.timestamp()) + 60,
            int(BASE_TIME.timestamp()) + 120,
            int(BASE_TIME.timestamp()) + 180,
        }),
    }, False))


@pytest.mark.asyncio
async def test_exact_startup_partial_bucket_is_reported_as_restart_recovery():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    bucket_start = int(BASE_TIME.timestamp())

    await pipeline.quarantine_buckets({("BTC-USD", bucket_start)}, restart=True)
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    key = ("BTC-USD", "ONE_MINUTE")
    assert await pipeline.get_acceptance_state() == ({
        key
    }, set(), ({key: frozenset({bucket_start})}, False))


@pytest.mark.asyncio
async def test_partially_repaired_planned_subscription_gaps_remain_exact_restart_state():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))
    await pipeline.begin_observation(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=125),
        planned_restart=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=182), product_ids=("BTC-USD",),
    )

    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.store.record_repair_window(
        *key,
        (int(BASE_TIME.timestamp()), int(BASE_TIME.timestamp()) + 60),
    )

    assert await pipeline.get_acceptance_state() == ({
        key
    }, set(), ({
        key: frozenset({
            int(BASE_TIME.timestamp()) + 60,
            int(BASE_TIME.timestamp()) + 120,
        }),
    }, False))


@pytest.mark.asyncio
async def test_planned_subscription_does_not_create_restart_state_for_later_product():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))

    await pipeline.begin_observation(
        ("ETH-USD",),
        observed_at=BASE_TIME + timedelta(seconds=65),
        planned_restart=True,
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=122), product_ids=("BTC-USD", "ETH-USD"),
    )

    assert await pipeline.get_acceptance_state() == (
        set(),
        set(),
        ({
            ("BTC-USD", "ONE_MINUTE"): frozenset({int(BASE_TIME.timestamp())}),
        }, False),
    )


@pytest.mark.asyncio
async def test_observation_rejects_reset_and_planned_restart_together():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())

    with pytest.raises(ValueError, match="cannot reset and extend"):
        await pipeline.begin_observation(
            ("BTC-USD",),
            observed_at=BASE_TIME,
            restart=True,
            planned_restart=True,
        )


@pytest.mark.asyncio
async def test_reconnect_quarantine_is_not_reported_as_restart_quarantine():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    await pipeline.process_trades(
        (_trade("before-disconnect", 1),),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD",),
    )

    await pipeline.quarantine_products(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=10),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, False))


@pytest.mark.asyncio
async def test_checkpoint_writes_use_one_store_batch_for_same_close_pass():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    await pipeline.process_trades(
        (_trade("btc", 1), _trade("eth", 1, "ETH-USD")),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD", "ETH-USD"),
    )

    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD", "ETH-USD"),
    )
    await pipeline.flush_checkpoints()

    saved = checkpoints.save_checkpoints.await_args.args[0]
    assert {candle.product_id for candle in saved} == {"BTC-USD", "ETH-USD"}
    checkpoints.save_checkpoints.assert_awaited_once()


@pytest.mark.asyncio
async def test_checkpoint_batches_use_bounded_concurrency_across_close_passes():
    active = 0
    peak = 0

    async def save(_candles, *, timeout_seconds, histories):
        nonlocal active, peak
        assert 0 < timeout_seconds <= 1
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    batches = tuple((_checkpoint(f"ASSET-{index}-USD"),) for index in range(8))
    await asyncio.gather(*(pipeline._save_checkpoints(batch) for batch in batches))

    assert peak == 4


@pytest.mark.asyncio
async def test_live_checkpoint_batches_coalesce_without_delaying_candle_publication():
    entered = asyncio.Queue()
    release = asyncio.Event()

    async def save(candles, *, timeout_seconds, histories):
        await entered.put(tuple(candle.product_id for candle in candles))
        await asyncio.wait_for(release.wait(), timeout=timeout_seconds)

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
    )
    products = tuple(f"ASSET-{index}-USD" for index in range(8))
    for index, product_id in enumerate(products):
        await pipeline.process_trades(
            (_trade(str(index), 1, product_id),),
            received_at=BASE_TIME + timedelta(seconds=1),
            product_ids=(product_id,),
        )

    published = await asyncio.wait_for(
        asyncio.gather(*(
            pipeline.process_trades(
                (),
                received_at=BASE_TIME + timedelta(seconds=62),
                product_ids=(product_id,),
            )
            for product_id in products
        )),
        timeout=0.05,
    )

    saved_products = await asyncio.wait_for(entered.get(), timeout=0.05)
    assert {candle.product_id for batch in published for candle in batch} == set(products)
    assert set(saved_products) == set(products)
    checkpoints.save_checkpoints.assert_awaited_once()

    release.set()
    await pipeline.flush_checkpoints()

    assert pipeline.checkpoint_failures == 0


@pytest.mark.asyncio
async def test_live_checkpoint_writer_flushes_newest_update_arriving_during_write():
    entered = asyncio.Queue()
    release = asyncio.Event()

    async def save(candles, *, timeout_seconds, histories):
        await entered.put(candles)
        if len(checkpoints.save_checkpoints.await_args_list) == 1:
            await asyncio.wait_for(release.wait(), timeout=timeout_seconds)

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
    )
    first = _checkpoint()
    second = ClosedCandle(**{
        **first.__dict__,
        "start": first.start + 60,
    })

    pipeline._queue_checkpoints((first,))
    assert await asyncio.wait_for(entered.get(), timeout=0.05) == (first,)
    pipeline._queue_checkpoints((second,))
    release.set()
    await pipeline.flush_checkpoints()

    assert checkpoints.save_checkpoints.await_count == 2
    assert checkpoints.save_checkpoints.await_args.args == ((second,),)
    assert pipeline.checkpoint_failures == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("start_offset", [0, 60])
async def test_repair_and_live_checkpoints_preserve_latest_writer_order(start_offset):
    repair_started = asyncio.Event()
    release_repair = asyncio.Event()
    persisted = {}

    async def save(candles, *, timeout_seconds, histories):
        candle = candles[0]
        if not repair_started.is_set():
            repair_started.set()
            await asyncio.wait_for(release_repair.wait(), timeout=timeout_seconds)
        persisted[(candle.product_id, candle.timeframe)] = candle

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
    )
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    repair = _checkpoint()
    live = ClosedCandle(**{
        **repair.__dict__,
        "start": repair.start + start_offset,
        "close": repair.close + 1,
    })

    repair_task = asyncio.create_task(pipeline.apply_backfill(
        {key: (repair,)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences={},
    ))
    await asyncio.wait_for(repair_started.wait(), timeout=0.05)
    pipeline.store.replace_history((live,), recorded_at=BASE_TIME + timedelta(seconds=120))
    pipeline._queue_checkpoints((live,))
    await asyncio.sleep(0)
    release_repair.set()
    await repair_task
    await pipeline.flush_checkpoints()

    assert checkpoints.save_checkpoints.await_count == 2
    assert persisted[key] == live
    assert pipeline.checkpoint_failures == 0


@pytest.mark.asyncio
async def test_repair_returns_without_waiting_for_shared_checkpoint_writer():
    write_started = asyncio.Event()
    release_write = asyncio.Event()
    persisted = []

    async def save(candles, *, timeout_seconds, histories):
        write_started.set()
        await asyncio.wait_for(release_write.wait(), timeout=timeout_seconds)
        persisted.extend(candles)

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
    )
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    candle = _checkpoint()
    repair_task = asyncio.create_task(pipeline.apply_backfill(
        {key: (candle,)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences={},
    ))
    await asyncio.wait_for(write_started.wait(), timeout=0.05)
    await asyncio.wait_for(repair_task, timeout=0.05)

    assert pipeline._checkpoint_flush_task is not None
    assert not pipeline._checkpoint_flush_task.cancelled()
    release_write.set()
    await pipeline.flush_checkpoints()

    assert persisted == [candle]
    assert pipeline._checkpoint_flush_task is None
    assert pipeline.checkpoint_failures == 0


@pytest.mark.asyncio
async def test_failed_checkpoint_wave_does_not_drop_newer_pending_wave():
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    persisted = []

    async def save(candles, *, timeout_seconds, histories):
        if not first_started.is_set():
            first_started.set()
            await asyncio.wait_for(release_first.wait(), timeout=timeout_seconds)
            raise CheckpointBatchError("first wave failed", failed_count=len(candles))
        persisted.extend(candles)

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = save
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
        checkpoint_retry_delay_seconds=0,
    )
    first = _checkpoint()
    second = ClosedCandle(**{
        **first.__dict__,
        "start": first.start + 60,
    })

    pipeline._queue_checkpoints((first,))
    await asyncio.wait_for(first_started.wait(), timeout=0.05)
    pipeline._queue_checkpoints((second,))
    release_first.set()
    await pipeline.flush_checkpoints()

    assert persisted == [second]
    assert checkpoints.save_checkpoints.await_count == 2
    assert pipeline.checkpoint_telemetry() == {
        "checkpoint_pending": 0,
        "checkpoint_retries": 1,
        "checkpoint_failures": 0,
    }


@pytest.mark.asyncio
async def test_checkpoint_batch_execution_failure_stops_later_chunks():
    candles = tuple(_checkpoint(f"ASSET-{index}-USD") for index in range(11))
    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = CheckpointBatchError(
        "redis pipeline failed",
        failed_count=10,
        failed_series=tuple((c.product_id, c.timeframe) for c in candles[:10]),
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    failed = await pipeline._save_checkpoints(candles)

    assert checkpoints.save_checkpoints.side_effect.budget_deferred is False
    assert failed == candles
    checkpoints.save_checkpoints.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_same_start_checkpoint_does_not_replace_newer_pending_correction():
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    persisted = []
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.2,
        checkpoint_retry_delay_seconds=0,
    )
    original = _checkpoint()
    correction = ClosedCandle(**{**original.__dict__, "close": Decimal("100.5")})

    async def save(candles, *, timeout_seconds, histories):
        if not first_started.is_set():
            first_started.set()
            await asyncio.wait_for(release_first.wait(), timeout=timeout_seconds)
            raise CheckpointBatchError("first wave failed", failed_count=len(candles))
        persisted.extend(candles)

    checkpoints.save_checkpoints.side_effect = save
    pipeline._queue_checkpoints((original,))
    await asyncio.wait_for(first_started.wait(), timeout=0.05)
    pipeline._queue_checkpoints((correction,))
    release_first.set()
    await pipeline.flush_checkpoints()

    assert persisted == [correction]
    assert checkpoints.save_checkpoints.await_count == 2


@pytest.mark.asyncio
async def test_checkpoint_writer_requeues_exact_deferred_series():
    first = _checkpoint("BTC-USD")
    deferred = _checkpoint("ETH-USD")
    third = _checkpoint("SOL-USD")
    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = CheckpointBatchError(
        "full-send byte budget reached",
        failed_count=1,
        failed_series=(("ETH-USD", "ONE_MINUTE"),),
        budget_deferred=True,
    )
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)

    failed = await pipeline._save_checkpoints((first, deferred, third))

    assert failed == (deferred,)


@pytest.mark.asyncio
async def test_checkpoint_shutdown_bounds_persistent_failure_and_counts_terminal_loss_once():
    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = ConnectionError("redis unavailable")
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.01,
        checkpoint_retry_delay_seconds=0.005,
        checkpoint_shutdown_timeout_seconds=0.03,
    )

    pipeline._queue_checkpoints((_checkpoint(),))
    await asyncio.sleep(0)
    await pipeline.stop_checkpoint_writer()

    telemetry = pipeline.checkpoint_telemetry()
    assert telemetry["checkpoint_pending"] == 0
    assert telemetry["checkpoint_retries"] >= 1
    assert telemetry["checkpoint_failures"] == 1
    assert pipeline._checkpoint_flush_task is None


@pytest.mark.asyncio
async def test_checkpoint_slot_waiters_share_one_deadline_without_failure_convoy():
    calls = 0

    async def timeout(candles, *, timeout_seconds, histories):
        nonlocal calls
        calls += 1
        await asyncio.sleep(timeout_seconds)
        raise CheckpointBatchError("checkpoint batch timed out", failed_count=len(candles))

    checkpoints = AsyncMock()
    checkpoints.save_checkpoints.side_effect = timeout
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=checkpoints,
        checkpoint_timeout_seconds=0.05,
    )
    batches = tuple((_checkpoint(f"ASSET-{index}-USD"),) for index in range(8))
    started_at = asyncio.get_running_loop().time()

    failed = await asyncio.gather(*(pipeline._save_checkpoints(batch) for batch in batches))

    elapsed = asyncio.get_running_loop().time() - started_at
    assert elapsed < 0.12
    assert calls == 4
    assert sum(len(batch) for batch in failed) == 8
    assert pipeline.checkpoint_failures == 0

    checkpoints.save_checkpoints.side_effect = None
    await pipeline._save_checkpoints((_checkpoint("RECOVERED-USD"),))

    assert checkpoints.save_checkpoints.await_count == 5
    assert pipeline.checkpoint_failures == 0


@pytest.mark.asyncio
async def test_configured_three_minute_rollup_emits_once_on_full_boundary():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 2,
        ("BTC-USD", "THREE_MINUTE"): 2,
    })

    publications = []
    for minute in range(3):
        event_at = BASE_TIME + timedelta(seconds=(minute * 60) + 1)
        await pipeline.process_trades(
            (_trade(str(minute), (minute * 60) + 1),),
            received_at=event_at,
            product_ids=("BTC-USD",),
        )
        publications.extend(await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=((minute + 1) * 60) + 2),
            product_ids=("BTC-USD",),
        ))
    await pipeline.flush_checkpoints()

    assert [candle.timeframe for candle in publications] == [
        "ONE_MINUTE", "ONE_MINUTE", "ONE_MINUTE", "THREE_MINUTE",
    ]
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE") == (publications[-1],)
    assert checkpoints.save_checkpoints.await_count == 2
    final_checkpoints = checkpoints.save_checkpoints.await_args.args[0]
    assert {candle.timeframe for candle in final_checkpoints} == {"ONE_MINUTE", "THREE_MINUTE"}
    assert next(
        candle.start for candle in final_checkpoints if candle.timeframe == "ONE_MINUTE"
    ) == publications[-2].start


def test_hierarchical_rollup_uses_causal_close_before_quiet_leading_bucket():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})
    starts = (-60, 60, 120)
    closes = (Decimal("99"), Decimal("101"), Decimal("102"))
    candles = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=int(BASE_TIME.timestamp()) + offset,
            open=close,
            high=close,
            low=close,
            close=close,
            volume=Decimal("1"),
            trade_count=1,
        )
        for offset, close in zip(starts, closes)
    )
    for candle in candles:
        pipeline.store.append(candle, recorded_at=BASE_TIME + timedelta(seconds=181))

    published = pipeline._rollup_ready_candles(
        (candles[-1],),
        recorded_at=BASE_TIME + timedelta(seconds=181),
    )

    assert len(published) == 1
    assert published[0].start == int(BASE_TIME.timestamp())
    assert published[0].open == Decimal("99")
    assert published[0]._synthetic_count == 1
    assert published[0]._synthetic_total == 3


@pytest.mark.asyncio
async def test_hierarchical_runtime_rollup_builds_ten_minute_from_five_minute_source():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    expanded = pipeline.configure_requirements({("BTC-USD", "TEN_MINUTE"): 1})
    publications = []

    for minute in range(10):
        await pipeline.process_trades(
            (_trade(str(minute), (minute * 60) + 1),),
            received_at=BASE_TIME + timedelta(seconds=(minute * 60) + 1),
            product_ids=("BTC-USD",),
        )
        publications.extend(await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=((minute + 1) * 60) + 2),
            product_ids=("BTC-USD",),
        ))

    assert expanded == {
        ("BTC-USD", "TEN_MINUTE"): 1,
        ("BTC-USD", "FIVE_MINUTE"): 2,
        ("BTC-USD", "ONE_MINUTE"): 5,
    }
    assert [candle.timeframe for candle in publications].count("FIVE_MINUTE") == 2
    assert [candle.timeframe for candle in publications].count("TEN_MINUTE") == 1


@pytest.mark.asyncio
async def test_gap_health_blocks_rollup_publication_until_repaired():
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 2})
    pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE")

    publications = []
    for minute in range(3):
        await pipeline.process_trades(
            (_trade(str(minute), (minute * 60) + 1),),
            received_at=BASE_TIME + timedelta(seconds=(minute * 60) + 1),
            product_ids=("BTC-USD",),
        )
        publications.extend(await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=((minute + 1) * 60) + 2),
            product_ids=("BTC-USD",),
        ))

    assert all(candle.timeframe == "ONE_MINUTE" for candle in publications)
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE") == ()


def test_long_rollup_retention_does_not_inflate_one_minute_health_requirement():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 2,
        ("BTC-USD", "ONE_DAY"): 100,
    })

    pipeline.store.append(_checkpoint())
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING
    pipeline.store.append(ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=_checkpoint().start + 60,
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    ))

    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


def test_long_synthetic_timeframe_uses_hierarchical_bounded_sources():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())

    expanded = pipeline.configure_requirements({("BTC-USD", "ONE_MONTH"): 100})

    assert expanded == {
        ("BTC-USD", "ONE_MONTH"): 100,
        ("BTC-USD", "ONE_DAY"): 30,
        ("BTC-USD", "ONE_MINUTE"): 1440,
    }


@pytest.mark.asyncio
async def test_late_trade_does_not_gap_an_enclosing_bucket_that_is_still_open():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", timeframe): 1
        for timeframe in (
            "ONE_MINUTE", "THREE_MINUTE", "FIVE_MINUTE", "FIFTEEN_MINUTE",
            "ONE_HOUR", "FOUR_HOUR", "ONE_DAY",
        )
    })
    await pipeline.process_trades(
        (_trade("original", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    await pipeline.process_trades(
        (_trade("late", 30),), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )

    assert pipeline.repair_event_count == 1
    assert pipeline.get_gap_requirements() == {("BTC-USD", "ONE_MINUTE"): 1440}


@pytest.mark.asyncio
async def test_late_trade_gaps_an_enclosing_bucket_after_it_has_closed():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 1,
    })
    for minute in range(3):
        await pipeline.process_trades(
            (_trade(f"original-{minute}", (minute * 60) + 1),),
            received_at=BASE_TIME + timedelta(seconds=(minute * 60) + 6),
            product_ids=("BTC-USD",),
        )
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=182), product_ids=("BTC-USD",),
    )

    await pipeline.process_trades(
        (_trade("late", 30),), received_at=BASE_TIME + timedelta(seconds=183), product_ids=("BTC-USD",),
    )

    assert pipeline.get_gap_requirements() == {
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 1,
    }


@pytest.mark.asyncio
async def test_open_enclosing_bucket_publishes_after_late_source_repairs():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 1,
    }
    pipeline.configure_requirements(requirements)
    for minute in range(3):
        await pipeline.process_trades(
            (_trade(f"original-{minute}", (minute * 60) + 1),),
            received_at=BASE_TIME + timedelta(seconds=(minute * 60) + 6),
            product_ids=("BTC-USD",),
        )
        await pipeline.process_trades(
            (), received_at=BASE_TIME + timedelta(seconds=((minute + 1) * 60) + 2),
            product_ids=("BTC-USD",),
        )
        if minute == 0:
            await pipeline.process_trades(
                (_trade("late", 30),),
                received_at=BASE_TIME + timedelta(seconds=63),
                product_ids=("BTC-USD",),
            )

    original = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")[0]
    corrected = ClosedCandle(
        product_id=original.product_id, timeframe=original.timeframe, start=original.start,
        open=original.open, high=original.high, low=original.low, close=original.close,
        volume=original.volume + 1, trade_count=original.trade_count,
    )
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (corrected,)},
        recorded_at=BASE_TIME + timedelta(seconds=183),
        repair_fences=pipeline.get_repair_fences(requirements),
    )
    published = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=184), product_ids=("BTC-USD",),
    )

    assert pipeline.get_gap_requirements() == {}
    assert [(candle.timeframe, candle.start) for candle in published] == [
        ("THREE_MINUTE", int(BASE_TIME.timestamp())),
    ]


@pytest.mark.asyncio
async def test_historical_snapshot_trade_does_not_gap_restored_history_but_late_update_does():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences={},
    )

    await pipeline.process_trades(
        (_trade("snapshot", 30, snapshot=True),),
        received_at=BASE_TIME + timedelta(seconds=120),
        product_ids=("BTC-USD",),
    )

    assert pipeline.get_gap_requirements() == {}

    await pipeline.process_trades(
        (_trade("late-update", 30),),
        received_at=BASE_TIME + timedelta(seconds=121),
        product_ids=("BTC-USD",),
    )

    assert pipeline.get_gap_requirements() == requirement


@pytest.mark.asyncio
async def test_process_trades_filters_stale_snapshots_before_builder_lock():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    ingest_trade = MagicMock(wraps=pipeline.builder.ingest_trade)
    pipeline.builder.ingest_trade = ingest_trade
    stale_snapshots = tuple(_trade(f"snapshot-{index}", 1, snapshot=True) for index in range(100))
    live_trade = _trade("live", 119)

    await pipeline.process_trades(
        (*stale_snapshots, live_trade),
        received_at=BASE_TIME + timedelta(seconds=120),
        product_ids=("BTC-USD",),
    )

    assert ingest_trade.call_count == 1
    assert ingest_trade.call_args.args[0] == live_trade


@pytest.mark.asyncio
async def test_current_snapshot_does_not_replace_continuous_live_candle_or_force_repair():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2)
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)

    await pipeline.process_trades(
        (_trade("counterpart-open", 1, price=Decimal("100")),),
        received_at=BASE_TIME + timedelta(seconds=1),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (_trade("shared", 30, snapshot=True, price=Decimal("101")),),
        received_at=BASE_TIME + timedelta(seconds=61),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (_trade("shared", 30, price=Decimal("102")),),
        received_at=BASE_TIME + timedelta(seconds=61, milliseconds=500),
        source_published_at=BASE_TIME + timedelta(seconds=61, milliseconds=500),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD",),
    )

    assert len(closed) == 1
    assert closed[0].open == Decimal("100")
    assert closed[0].close == Decimal("102")
    assert closed[0].volume == Decimal("2")
    assert closed[0].trade_count == 2
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_pre_restart_late_update_is_ignored_after_observation():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))

    await pipeline.process_trades(
        (_trade("startup-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=191),
        source_published_at=BASE_TIME + timedelta(seconds=191),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_repaired_pre_restart_bucket_replay_remains_ignored():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))

    await pipeline.process_trades(
        (_trade("startup-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=191),
        source_published_at=BASE_TIME + timedelta(seconds=191),
        product_ids=("BTC-USD",),
    )
    corrected = ClosedCandle(**{
        **_checkpoint().__dict__,
        "volume": _checkpoint().volume + 1,
    })
    await pipeline.apply_backfill(
        {key: (corrected,)},
        recorded_at=BASE_TIME + timedelta(seconds=192),
        repair_fences=pipeline.get_repair_fences({key: 1}),
        repair_windows={key: (corrected.start, corrected.start + 60)},
    )
    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))

    await pipeline.process_trades(
        (_trade("replayed-after-repair", 30),),
        received_at=BASE_TIME + timedelta(seconds=193),
        source_published_at=BASE_TIME + timedelta(seconds=193),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_distinct_pre_restart_bucket_remains_ignored_after_backfill():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))

    await pipeline.process_trades(
        (_trade("first-startup-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=191),
        source_published_at=BASE_TIME + timedelta(seconds=191),
        product_ids=("BTC-USD",),
    )
    corrected = ClosedCandle(**{
        **_checkpoint().__dict__,
        "volume": _checkpoint().volume + 1,
    })
    await pipeline.apply_backfill(
        {key: (corrected,)},
        recorded_at=BASE_TIME + timedelta(seconds=192),
        repair_fences=pipeline.get_repair_fences({key: 1}),
        repair_windows={key: (corrected.start, corrected.start + 60)},
    )
    distinct_bucket = ClosedCandle(**{
        **_checkpoint().__dict__,
        "start": int((BASE_TIME + timedelta(seconds=60)).timestamp()),
    })
    pipeline.store.append(distinct_bucket, recorded_at=BASE_TIME + timedelta(seconds=193))
    pipeline.builder.restore_closed(distinct_bucket)

    await pipeline.process_trades(
        (_trade("distinct-startup-replay", 90),),
        received_at=BASE_TIME + timedelta(seconds=194),
        source_published_at=BASE_TIME + timedelta(seconds=194),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_new_restart_generation_ignores_pre_observation_replay():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))

    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=112),
        product_ids=("BTC-USD",),
    )
    corrected = ClosedCandle(**{
        **_checkpoint().__dict__,
        "volume": _checkpoint().volume + 1,
    })
    await pipeline.apply_backfill(
        {key: (corrected,)},
        recorded_at=BASE_TIME + timedelta(seconds=113),
        repair_fences=pipeline.get_repair_fences({key: 1}),
        repair_windows={key: (corrected.start, corrected.start + 60)},
    )
    await pipeline.begin_observation(
        ("BTC-USD",),
        observed_at=BASE_TIME + timedelta(seconds=400),
        restart=True,
    )

    await pipeline.process_trades(
        (_trade("new-generation-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=401),
        source_published_at=BASE_TIME + timedelta(seconds=401),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_pre_restart_replays_do_not_exhaust_restart_gap_capacity(monkeypatch):
    monkeypatch.setattr("app.market_stream.pipeline.MAX_SETTLED_RESTART_GAP_BUCKETS", 1)
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))

    for sequence, seconds in enumerate((30, 90), start=1):
        if seconds > 30:
            candle = ClosedCandle(**{
                **_checkpoint().__dict__,
                "start": int((BASE_TIME + timedelta(seconds=60)).timestamp()),
            })
            pipeline.store.append(candle, recorded_at=BASE_TIME + timedelta(seconds=192))
            pipeline.builder.restore_closed(candle)
        await pipeline.process_trades(
            (_trade(f"startup-replay-{sequence}", seconds),),
            received_at=BASE_TIME + timedelta(seconds=190 + sequence),
            source_published_at=BASE_TIME + timedelta(seconds=190 + sequence),
            product_ids=("BTC-USD",),
        )
        repaired = ClosedCandle(**{
            **_checkpoint().__dict__,
            "start": int((BASE_TIME + timedelta(seconds=seconds - 30)).timestamp()),
            "volume": _checkpoint().volume + sequence,
        })
        await pipeline.apply_backfill(
            {key: (repaired,)},
            recorded_at=BASE_TIME + timedelta(seconds=192 + sequence),
            repair_fences=pipeline.get_repair_fences({key: 1}),
            repair_windows={key: (repaired.start, repaired.start + 60)},
        )

    await pipeline.process_trades(
        (_trade("post-overflow-prestart-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=195),
        source_published_at=BASE_TIME + timedelta(seconds=195),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_partial_restart_repair_keeps_pre_observation_replays_ignored():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))
    second = ClosedCandle(**{
        **_checkpoint().__dict__,
        "start": int((BASE_TIME + timedelta(seconds=60)).timestamp()),
    })
    pipeline.store.append(second, recorded_at=BASE_TIME + timedelta(seconds=191))
    pipeline.builder.restore_closed(second)

    await pipeline.process_trades(
        (
            _trade("first-startup-replay", 30),
            _trade("second-startup-replay", 90),
        ),
        received_at=BASE_TIME + timedelta(seconds=192),
        source_published_at=BASE_TIME + timedelta(seconds=192),
        product_ids=("BTC-USD",),
    )
    first_repair = ClosedCandle(**{
        **_checkpoint().__dict__,
        "volume": _checkpoint().volume + 1,
    })
    await pipeline.apply_backfill(
        {key: (first_repair,)},
        recorded_at=BASE_TIME + timedelta(seconds=193),
        repair_fences=pipeline.get_repair_fences({key: 1}),
        repair_windows={key: (first_repair.start, first_repair.start + 60)},
    )
    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))

    await pipeline.process_trades(
        (_trade("first-replayed-after-repair", 30),),
        received_at=BASE_TIME + timedelta(seconds=194),
        source_published_at=BASE_TIME + timedelta(seconds=194),
        product_ids=("BTC-USD",),
    )
    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))

    second_first_repair = ClosedCandle(**{
        **first_repair.__dict__,
        "volume": first_repair.volume + 1,
    })
    await pipeline.apply_backfill(
        {key: (second_first_repair,)},
        recorded_at=BASE_TIME + timedelta(seconds=195),
        repair_fences=pipeline.get_repair_fences({key: 1}),
        repair_windows={key: (second_first_repair.start, second_first_repair.start + 60)},
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_restart_boundary_pre_observation_update_is_ignored():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=checkpoints, allowed_lateness_seconds=2,
    )
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=62))

    await pipeline.process_trades(
        (_trade("deadline-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, True))


@pytest.mark.asyncio
async def test_prestart_trade_before_restart_with_future_deadline_is_restart_gap():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=checkpoints, allowed_lateness_seconds=2,
    )
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=40))

    await pipeline.process_trades(
        (_trade("prestart-replay", 30),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == ({
        key
    }, set(), ({
        key: frozenset({int(BASE_TIME.timestamp())}),
    }, False))


@pytest.mark.asyncio
async def test_prestart_late_update_discovered_after_quarantine_capture_is_ignored():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))
    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=243), product_ids=("BTC-USD",),
    )
    restart_bucket = ClosedCandle(**{
        **_checkpoint().__dict__,
        "start": int((BASE_TIME + timedelta(seconds=180)).timestamp()),
    })
    await pipeline.apply_backfill(
        {key: (restart_bucket,)},
        recorded_at=BASE_TIME + timedelta(seconds=243),
        repair_fences=pipeline.get_repair_fences({key: 1}),
        repair_windows={key: (restart_bucket.start, restart_bucket.start + 60)},
    )
    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, False))

    await pipeline.process_trades(
        (_trade("late-discovery", 30),),
        received_at=BASE_TIME + timedelta(seconds=244),
        source_published_at=BASE_TIME + timedelta(seconds=244),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == (set(), set(), ({}, False))


@pytest.mark.asyncio
async def test_post_restart_bucket_late_update_remains_live_repair_gap():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 2})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=50))
    post_start = ClosedCandle(**{
        **_checkpoint().__dict__,
        "start": int((BASE_TIME + timedelta(seconds=60)).timestamp()),
    })
    pipeline.store.append(post_start, recorded_at=BASE_TIME + timedelta(seconds=122))
    pipeline.builder.restore_closed(post_start)

    await pipeline.process_trades(
        (_trade("live-late", 90),),
        received_at=BASE_TIME + timedelta(seconds=130),
        source_published_at=BASE_TIME + timedelta(seconds=130),
        product_ids=("BTC-USD",),
    )

    assert await pipeline.get_acceptance_state() == ({key}, set(), ({}, False))


@pytest.mark.asyncio
async def test_product_added_after_restart_does_not_inherit_restart_cutoff():
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = _checkpoint()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.restore(("BTC-USD",), started_at=BASE_TIME + timedelta(seconds=190))
    key = ("ETH-USD", "ONE_MINUTE")
    await pipeline.replace_requirements({key: 1})

    await pipeline.process_trades(
        (_trade("new-product-old-trade", 30, product_id="ETH-USD"),),
        received_at=BASE_TIME + timedelta(seconds=191),
        source_published_at=BASE_TIME + timedelta(seconds=191),
        product_ids=("ETH-USD",),
    )

    degraded, warming, restart_recovery = await pipeline.get_acceptance_state()
    assert degraded == {key}
    assert warming == set()
    assert restart_recovery == ({}, False)


@pytest.mark.asyncio
async def test_source_timely_update_is_not_repaired_only_because_local_processing_crossed_deadline():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)

    published = await pipeline.process_trades(
        (_trade("queued", 59),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD",),
    )

    assert published == ()
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_queued_source_timely_updates_are_combined_before_source_deadline_closes_bucket():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})

    first = await pipeline.process_trades(
        (_trade("queued-first", 58),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=60.5),
        product_ids=("BTC-USD",),
    )
    second = await pipeline.process_trades(
        (_trade("queued-second", 59),),
        received_at=BASE_TIME + timedelta(seconds=63.1),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63.2),
        source_published_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD",),
    )

    assert first == second == ()
    assert [candle.trade_count for candle in closed if candle.timeframe == "ONE_MINUTE"] == [2]
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_queued_predeadline_heartbeat_does_not_close_before_following_timely_update():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.process_trades(
        (_trade("open", 58),),
        received_at=BASE_TIME + timedelta(seconds=61),
        source_published_at=BASE_TIME + timedelta(seconds=60),
        product_ids=("BTC-USD",),
    )

    heartbeat = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=60.5),
        product_ids=("BTC-USD",),
    )
    update = await pipeline.process_trades(
        (_trade("queued", 59),),
        received_at=BASE_TIME + timedelta(seconds=63.1),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD",),
    )
    closed = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63.2),
        source_published_at=BASE_TIME + timedelta(seconds=62),
        product_ids=("BTC-USD",),
    )

    assert heartbeat == update == ()
    assert [candle.trade_count for candle in closed if candle.timeframe == "ONE_MINUTE"] == [2]
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_redundant_source_watermark_waits_for_both_queued_timely_updates_before_close():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)

    first = await pipeline.process_trades(
        (_trade("queued-primary", 58),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=60.5),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    second = await pipeline.process_trades(
        (_trade("queued-secondary", 59),),
        received_at=BASE_TIME + timedelta(seconds=63.1),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )
    primary_heartbeat = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64.1),
        source_published_at=BASE_TIME + timedelta(seconds=63.1),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )

    assert first == second == primary_heartbeat == ()
    assert [candle.trade_count for candle in published if candle.timeframe == "ONE_MINUTE"] == [2]
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_disconnected_lagging_source_is_removed_from_close_watermark():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)
    await pipeline.process_trades(
        (_trade("primary", 59),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63.1),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )

    await pipeline.set_close_source_active((0, 1), active=False)
    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert [candle.trade_count for candle in published if candle.timeframe == "ONE_MINUTE"] == [1]
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_reactivated_source_resets_old_close_watermark_until_new_envelope_arrives():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=124),
        source_published_at=BASE_TIME + timedelta(seconds=123),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )

    await pipeline.set_close_source_active((0, 1), active=False)
    await pipeline.set_close_source_active((0, 1), active=True)
    opened = await pipeline.process_trades(
        (_trade("after-reconnect", 119),),
        received_at=BASE_TIME + timedelta(seconds=123),
        source_published_at=BASE_TIME + timedelta(seconds=121),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    peer_advanced = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=124),
        source_published_at=BASE_TIME + timedelta(seconds=123),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=124.1),
        source_published_at=BASE_TIME + timedelta(seconds=123),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )

    assert opened == peer_advanced == ()
    assert [candle.trade_count for candle in published if candle.timeframe == "ONE_MINUTE"] == [1]


@pytest.mark.asyncio
async def test_live_backfill_cannot_publish_ahead_of_source_watermark():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)
    for source_id in (0, 1):
        await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=123),
            source_published_at=BASE_TIME + timedelta(seconds=61),
            source_key=(0, source_id),
            product_ids=("BTC-USD",),
        )

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME + timedelta(seconds=120),
        repair_fences={("BTC-USD", "ONE_MINUTE"): None},
    )
    queued = await pipeline.process_trades(
        (_trade("queued-after-backfill", 59),),
        received_at=BASE_TIME + timedelta(seconds=123.1),
        source_published_at=BASE_TIME + timedelta(seconds=61.5),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=124),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )
    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=124.1),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert queued == ()
    assert tuple(candle for candle in published if candle.timeframe == "ONE_MINUTE") == (_checkpoint(),)
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_backfill_treats_product_as_pending_before_first_active_source_envelope():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME + timedelta(seconds=120),
        repair_fences={("BTC-USD", "ONE_MINUTE"): None},
    )

    await pipeline.process_trades(
        (_trade("first-queued-envelope", 59),),
        received_at=BASE_TIME + timedelta(seconds=123),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert pipeline.builder.late_after_close_count == 0
    assert pipeline.repair_event_count == 0
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_real_stream_candle_replaces_same_bucket_synthetic_backfill():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=61),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    synthetic = ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=int(BASE_TIME.timestamp()),
        open=Decimal("99"), high=Decimal("99"), low=Decimal("99"), close=Decimal("99"),
        volume=Decimal("0"), trade_count=0, _synthetic=True,
    )
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (synthetic,)},
        recorded_at=BASE_TIME + timedelta(seconds=61),
        repair_fences={("BTC-USD", "ONE_MINUTE"): None},
    )
    pipeline.store.mark_gap(
        "BTC-USD", "ONE_MINUTE", bucket_start=int(BASE_TIME.timestamp()), require_change=True,
    )

    await pipeline.process_trades(
        (_trade("real", 59),),
        received_at=BASE_TIME + timedelta(seconds=61.5),
        source_published_at=BASE_TIME + timedelta(seconds=61.5),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    one_minute = tuple(candle for candle in published if candle.timeframe == "ONE_MINUTE")
    assert len(one_minute) == 1
    assert one_minute[0]._synthetic is False
    assert one_minute[0].trade_count == 1
    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == one_minute
    assert pipeline.get_gap_requirements() == {("BTC-USD", "ONE_MINUTE"): 1}


@pytest.mark.asyncio
async def test_existing_authoritative_rollup_is_published_when_source_reaches_close_boundary():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (_trade("queued-zero", 59),),
        received_at=BASE_TIME + timedelta(seconds=183),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    base_start = int(BASE_TIME.timestamp())
    one_minute = tuple(
        ClosedCandle(
            product_id="BTC-USD", timeframe="ONE_MINUTE", start=base_start + offset,
            open=Decimal("99"), high=Decimal("99"), low=Decimal("99"), close=Decimal("99"),
            volume=Decimal("1"), trade_count=0,
        )
        for offset in (0, 60, 120)
    )
    three_minute = ClosedCandle(
        product_id="BTC-USD", timeframe="THREE_MINUTE", start=base_start,
        open=Decimal("99"), high=Decimal("99"), low=Decimal("99"), close=Decimal("99"),
        volume=Decimal("3"), trade_count=0,
    )
    await pipeline.apply_backfill(
        {
            ("BTC-USD", "ONE_MINUTE"): one_minute,
            ("BTC-USD", "THREE_MINUTE"): (three_minute,),
        },
        recorded_at=BASE_TIME + timedelta(seconds=183),
        repair_fences={
            ("BTC-USD", "ONE_MINUTE"): None,
            ("BTC-USD", "THREE_MINUTE"): None,
        },
    )

    published = []
    for trade_id, trade_second, close_second in (("one", 119, 123), ("two", 179, 183)):
        published.extend(await pipeline.process_trades(
            (_trade(trade_id, trade_second),),
            received_at=BASE_TIME + timedelta(seconds=184),
            source_published_at=BASE_TIME + timedelta(seconds=close_second - 2),
            source_key=(0, 0),
            product_ids=("BTC-USD",),
        ))
        published.extend(await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=184.1),
            source_published_at=BASE_TIME + timedelta(seconds=close_second),
            source_key=(0, 0),
            product_ids=("BTC-USD",),
        ))
    duplicate_heartbeat = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=185),
        source_published_at=BASE_TIME + timedelta(seconds=183),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert tuple(candle for candle in published if candle.timeframe == "THREE_MINUTE") == (three_minute,)
    assert tuple(candle for candle in duplicate_heartbeat if candle.timeframe == "THREE_MINUTE") == ()


@pytest.mark.asyncio
async def test_real_rollup_replaces_same_bucket_synthetic_backfill():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    synthetic = ClosedCandle(
        product_id="BTC-USD", timeframe="THREE_MINUTE", start=int(BASE_TIME.timestamp()),
        open=Decimal("99"), high=Decimal("99"), low=Decimal("99"), close=Decimal("99"),
        volume=Decimal("0"), trade_count=0, _synthetic=True,
    )
    await pipeline.apply_backfill(
        {("BTC-USD", "THREE_MINUTE"): (synthetic,)},
        recorded_at=BASE_TIME + timedelta(seconds=183),
        repair_fences={("BTC-USD", "THREE_MINUTE"): None},
    )
    pipeline.store.mark_gap(
        "BTC-USD", "THREE_MINUTE", bucket_start=int(BASE_TIME.timestamp()), require_change=True,
    )

    published = []
    for trade_id, trade_second, close_second in (("zero", 59, 63), ("one", 119, 123), ("two", 179, 183)):
        await pipeline.process_trades(
            (_trade(trade_id, trade_second),),
            received_at=BASE_TIME + timedelta(seconds=184),
            source_published_at=BASE_TIME + timedelta(seconds=close_second - 2),
            source_key=(0, 0),
            product_ids=("BTC-USD",),
        )
        published.extend(await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=184.1),
            source_published_at=BASE_TIME + timedelta(seconds=close_second),
            source_key=(0, 0),
            product_ids=("BTC-USD",),
        ))

    rollups = tuple(candle for candle in published if candle.timeframe == "THREE_MINUTE")
    assert len(rollups) == 1
    assert rollups[0]._synthetic is False
    assert rollups[0].volume == Decimal("3")
    assert rollups[0].trade_count == 3
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE") == rollups
    assert pipeline.get_gap_requirements() == {("BTC-USD", "THREE_MINUTE"): 1}


@pytest.mark.asyncio
async def test_backfill_advances_builder_only_through_source_safe_candle():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 2})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    first = _checkpoint()
    second = ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=first.start + 60,
        open=Decimal("101"), high=Decimal("101"), low=Decimal("101"), close=Decimal("101"),
        volume=Decimal("1"), trade_count=1,
    )
    restore_closed = MagicMock(wraps=pipeline.builder.restore_closed)
    pipeline.builder.restore_closed = restore_closed

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (first, second)},
        recorded_at=BASE_TIME + timedelta(seconds=123),
        repair_fences={("BTC-USD", "ONE_MINUTE"): None},
    )

    restore_closed.assert_called_once_with(first)


@pytest.mark.asyncio
async def test_activating_pending_source_invalidates_product_backfill_watermark():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    await pipeline.set_close_source_active((0, 1), active=True)
    restore_closed = MagicMock(wraps=pipeline.builder.restore_closed)
    pipeline.builder.restore_closed = restore_closed

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME + timedelta(seconds=123),
        repair_fences={("BTC-USD", "ONE_MINUTE"): None},
    )

    restore_closed.assert_not_called()


@pytest.mark.asyncio
async def test_pending_source_on_another_shard_does_not_block_close_watermark():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((1, 0), active=True)

    opened = await pipeline.process_trades(
        (_trade("shard-zero", 59),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert opened == ()
    assert [candle.trade_count for candle in published if candle.timeframe == "ONE_MINUTE"] == [1]


@pytest.mark.asyncio
async def test_pipeline_emits_sla_preview_before_finalizing_the_settled_raw_close():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=AsyncMock(),
        allowed_lateness_seconds=1.5,
        close_settle_delay_seconds=3.5,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (_trade("boundary", 59, price=Decimal("100")),),
        received_at=BASE_TIME + timedelta(seconds=59),
        source_published_at=BASE_TIME + timedelta(seconds=59),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    before_settlement = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=61.5),
        source_published_at=BASE_TIME + timedelta(seconds=61.5),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    provisional = await pipeline.drain_provisional_closes()
    await pipeline.process_trades(
        (_trade("settled", 59.5, price=Decimal("101")),),
        received_at=BASE_TIME + timedelta(seconds=62),
        source_published_at=BASE_TIME + timedelta(seconds=62),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    finalized = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=65),
        source_published_at=BASE_TIME + timedelta(seconds=65),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert before_settlement == ()
    assert [candle.trade_count for candle in provisional] == [1]
    assert [candle.trade_count for candle in finalized if candle.timeframe == "ONE_MINUTE"] == [2]
    assert [candle.close for candle in finalized if candle.timeframe == "ONE_MINUTE"] == [Decimal("101")]


@pytest.mark.asyncio
async def test_backfill_does_not_restore_a_close_before_its_settle_window_ends():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=AsyncMock(),
        allowed_lateness_seconds=1.5,
        close_settle_delay_seconds=3.5,
    )
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=61.5),
        source_published_at=BASE_TIME + timedelta(seconds=61.5),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME + timedelta(seconds=61.5),
        repair_fences=pipeline.get_repair_fences(requirement),
    )
    accepted = await pipeline.process_trades(
        (_trade("settling-raw", 59, price=Decimal("101")),),
        received_at=BASE_TIME + timedelta(seconds=62),
        source_published_at=BASE_TIME + timedelta(seconds=62),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    assert accepted == ()
    assert pipeline.builder.late_after_close_count == 0


def test_rollup_waits_for_the_one_minute_settle_window():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(),
        checkpoint_store=AsyncMock(),
        allowed_lateness_seconds=1.5,
        close_settle_delay_seconds=3.5,
    )
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})
    candles = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=int(BASE_TIME.timestamp()) + offset,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=1,
        )
        for offset in (0, 60, 120)
    )
    for candle in candles:
        pipeline.store.append(candle, recorded_at=BASE_TIME + timedelta(seconds=181.5))

    before_settlement = pipeline._rollup_ready_candles(
        (candles[-1],),
        recorded_at=BASE_TIME + timedelta(seconds=181.5),
        close_observed_at=BASE_TIME + timedelta(seconds=181.5),
    )
    after_settlement = pipeline._rollup_ready_candles(
        (candles[-1],),
        recorded_at=BASE_TIME + timedelta(seconds=185),
        close_observed_at=BASE_TIME + timedelta(seconds=185),
    )

    assert before_settlement == ()
    assert [candle.start for candle in after_settlement] == [int(BASE_TIME.timestamp())]


@pytest.mark.asyncio
async def test_older_source_timestamp_cannot_move_close_watermark_backward():
    pipeline = StreamCandlePipeline(
        redis=AsyncMock(), checkpoint_store=AsyncMock(), allowed_lateness_seconds=2,
    )
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)
    await pipeline.process_trades(
        (_trade("open", 59),),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=63),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64.1),
        source_published_at=BASE_TIME + timedelta(seconds=60),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )

    published = await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=64.2),
        source_published_at=BASE_TIME + timedelta(seconds=63),
        source_key=(0, 1),
        product_ids=("BTC-USD",),
    )

    assert [candle.trade_count for candle in published if candle.timeframe == "ONE_MINUTE"] == [1]


@pytest.mark.asyncio
async def test_close_source_identity_must_be_valid_and_active():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())

    with pytest.raises(ValueError, match="non-negative shard and source"):
        await pipeline.set_close_source_active((0, -1), active=True)
    with pytest.raises(ValueError, match="not active"):
        await pipeline.process_trades(
            (),
            received_at=BASE_TIME,
            source_published_at=BASE_TIME,
            source_key=(0, 0),
            product_ids=("BTC-USD",),
        )


@pytest.mark.asyncio
async def test_backfill_discards_series_removed_while_rest_request_was_in_flight():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.process_trades(
        (),
        received_at=BASE_TIME + timedelta(seconds=61),
        source_published_at=BASE_TIME + timedelta(seconds=61),
        source_key=(0, 0),
        product_ids=("BTC-USD",),
    )
    assert "BTC-USD" in pipeline._product_close_watermarks
    stale = _checkpoint()
    await pipeline.replace_requirements({("ETH-USD", "ONE_MINUTE"): 1})

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (stale,)},
        recorded_at=BASE_TIME,
        repair_fences={("BTC-USD", "ONE_MINUTE"): None},
    )

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == ()
    assert "BTC-USD" not in pipeline._product_close_watermarks
    pipeline.checkpoints.save.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_trade_gap_is_not_cleared_by_backfill_missing_affected_bucket():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    await pipeline.process_trades(
        (_trade("original", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    await pipeline.process_trades((), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",))
    await pipeline.process_trades(
        (_trade("late", 30),), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (ClosedCandle(
            product_id="BTC-USD", timeframe="ONE_MINUTE", start=int(BASE_TIME.timestamp()) - 60,
            open=Decimal("100"), high=Decimal("100"), low=Decimal("100"), close=Decimal("100"),
            volume=Decimal("1"), trade_count=0,
        ),)},
        recorded_at=BASE_TIME + timedelta(seconds=63),
        repair_fences=pipeline.get_repair_fences(requirement),
        repair_windows={
            ("BTC-USD", "ONE_MINUTE"): (
                int(BASE_TIME.timestamp()) - 60,
                int(BASE_TIME.timestamp()) + 60,
            ),
        },
    )

    assert pipeline.get_gap_requirements() == requirement


@pytest.mark.asyncio
async def test_preobservation_trade_backlog_does_not_create_live_gap():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    observed_at = BASE_TIME + timedelta(seconds=120)
    await pipeline.begin_observation(("BTC-USD",), observed_at=observed_at, restart=True)

    await pipeline.process_trades(
        (_trade("startup-backlog", 30),),
        received_at=BASE_TIME + timedelta(seconds=180),
        product_ids=("BTC-USD",),
    )

    assert pipeline.repair_event_count == 0
    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_no_trade_rest_window_clears_ordinary_quarantine_gap():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    start = int(BASE_TIME.timestamp())
    pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=start)
    prior = ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=start - 60,
        open=Decimal("100"), high=Decimal("100"), low=Decimal("100"), close=Decimal("100"),
        volume=Decimal("1"), trade_count=0,
    )

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (prior,)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences=pipeline.get_repair_fences(requirement),
        repair_windows={("BTC-USD", "ONE_MINUTE"): (start - 60, start + 60)},
    )

    assert pipeline.get_gap_requirements() == {}


@pytest.mark.asyncio
async def test_empty_rest_window_clears_quarantine_but_keeps_history_warming():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("QUIET-USD", "ONE_MINUTE"): 2}
    pipeline.configure_requirements(requirement)
    start = int(BASE_TIME.timestamp())
    pipeline.store.mark_gap("QUIET-USD", "ONE_MINUTE", bucket_start=start)

    await pipeline.apply_backfill(
        {},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences=pipeline.get_repair_fences(requirement),
        repair_windows={("QUIET-USD", "ONE_MINUTE"): (start - 60, start + 60)},
    )

    assert pipeline.get_gap_requirements() == {}
    assert pipeline.get_warming_requirements() == requirement


@pytest.mark.asyncio
async def test_sparse_normalization_failure_clears_gap_but_keeps_evaluation_fail_closed():
    start = int(BASE_TIME.timestamp())
    fetch = AsyncMock(return_value=[
        {
            "start": str(start + 60),
            "open": "100",
            "high": "101",
            "low": "99",
            "close": "100.5",
            "volume": "2.5",
        },
    ])
    backfill = BoundedCandleBackfill(fetch_candles=fetch, max_requests_per_run=1)
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    requirement = {("THIN-USD", "ONE_MINUTE"): 5}
    pipeline.configure_requirements(requirement)
    pipeline.store.mark_gap("THIN-USD", "ONE_MINUTE", bucket_start=start + 120)

    result = await backfill.backfill_requirements(requirement, end=start + 300)
    await pipeline.apply_backfill(
        result.completed,
        recorded_at=BASE_TIME + timedelta(seconds=300),
        repair_fences=pipeline.get_repair_fences(requirement),
        repair_windows=result.coverage_windows,
    )
    await pipeline.flush_checkpoints()
    snapshot = await pipeline.snapshot_as_of(
        "THIN-USD",
        {"ONE_MINUTE": 5},
        as_of_end=start + 300,
    )

    assert result.completed == {}
    assert result.coverage_windows == {("THIN-USD", "ONE_MINUTE"): (start, start + 300)}
    assert pipeline.get_gap_requirements() == {}
    assert pipeline.get_warming_requirements() == requirement
    assert pipeline.store.get_history("THIN-USD", "ONE_MINUTE") == ()
    assert "ONE_MINUTE:warming" in snapshot.blocked_reasons
    assert "ONE_MINUTE:insufficient_history" in snapshot.blocked_reasons
    checkpoints.save.assert_not_awaited()


@pytest.mark.asyncio
async def test_exact_gap_candle_preserves_history_and_restores_healthy_snapshot():
    start = int(BASE_TIME.timestamp())
    prior = ClosedCandle(
        product_id="THIN-USD", timeframe="ONE_MINUTE", start=start - 60,
        open=Decimal("90"), high=Decimal("90"), low=Decimal("90"), close=Decimal("90"),
        volume=Decimal("1"), trade_count=1,
    )
    stale = ClosedCandle(
        product_id="THIN-USD", timeframe="ONE_MINUTE", start=start,
        open=Decimal("95"), high=Decimal("95"), low=Decimal("95"), close=Decimal("95"),
        volume=Decimal("1"), trade_count=1,
    )
    repaired = {
        "start": str(start),
        "open": "100",
        "high": "101",
        "low": "99",
        "close": "100.5",
        "volume": "2.5",
    }
    backfill = BoundedCandleBackfill(fetch_candles=AsyncMock(return_value=[repaired]), max_requests_per_run=1)
    checkpoints = AsyncMock()
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    requirement = {("THIN-USD", "ONE_MINUTE"): 2}
    pipeline.configure_requirements(requirement)
    pipeline.store.replace_history((prior, stale), recorded_at=BASE_TIME + timedelta(seconds=60))
    pipeline.store.mark_gap("THIN-USD", "ONE_MINUTE", bucket_start=start)

    result = await backfill.backfill_requirements(
        requirement,
        end=start + 300,
        gap_anchors={("THIN-USD", "ONE_MINUTE"): start},
    )
    await pipeline.apply_backfill(
        result.completed,
        recorded_at=BASE_TIME + timedelta(seconds=300),
        repair_fences=pipeline.get_repair_fences(requirement),
        repair_windows=result.coverage_windows,
    )
    await pipeline.flush_checkpoints()
    snapshot = await pipeline.snapshot_as_of(
        "THIN-USD",
        {"ONE_MINUTE": 2},
        as_of_end=start + 60,
    )

    history = pipeline.store.get_history("THIN-USD", "ONE_MINUTE")
    assert [candle.start for candle in history] == [start - 60, start]
    assert history[-1].close == Decimal("100.5")
    assert pipeline.get_gap_requirements() == {}
    assert pipeline.get_warming_requirements() == {}
    assert snapshot.blocked_reasons == ()
    checkpoints.save_checkpoints.assert_awaited_once()
    assert checkpoints.save_checkpoints.await_args.args[0][0].close == Decimal("100.5")


@pytest.mark.asyncio
async def test_late_trade_gap_is_not_cleared_by_unchanged_rest_bucket():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    await pipeline.process_trades(
        (_trade("original", 1),), received_at=BASE_TIME + timedelta(seconds=1), product_ids=("BTC-USD",),
    )
    await pipeline.process_trades((), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",))
    original = pipeline.store.get_history("BTC-USD", "ONE_MINUTE")[-1]
    await pipeline.process_trades(
        (_trade("late", 30),), received_at=BASE_TIME + timedelta(seconds=63), product_ids=("BTC-USD",),
    )

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (original,)},
        recorded_at=BASE_TIME + timedelta(seconds=120),
        repair_fences=pipeline.get_repair_fences(requirement),
    )

    assert pipeline.get_gap_requirements() == requirement


@pytest.mark.asyncio
async def test_sparse_trade_minutes_still_publish_complete_higher_timeframe_rollup():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})
    pipeline.store.append(_checkpoint(), recorded_at=BASE_TIME)
    sparse_close = ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=int(BASE_TIME.timestamp()) + 120,
        open=Decimal("102"), high=Decimal("103"), low=Decimal("101"), close=Decimal("102"),
        volume=Decimal("2"), trade_count=1,
    )
    pipeline.store.append(sparse_close, recorded_at=BASE_TIME + timedelta(seconds=182))

    rolled = pipeline._rollup_ready_candles(
        (sparse_close,),
        recorded_at=BASE_TIME + timedelta(seconds=182),
    )

    assert len(rolled) == 1
    assert rolled[0].timeframe == "THREE_MINUTE"
    assert rolled[0].start == int(BASE_TIME.timestamp())
    assert rolled[0].volume == Decimal("4")


@pytest.mark.asyncio
async def test_quiet_final_minute_rollup_publishes_when_heartbeat_crosses_boundary():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): 1})
    first = _checkpoint()
    second = ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=int(BASE_TIME.timestamp()) + 60,
        open=Decimal("100"), high=Decimal("102"), low=Decimal("99"), close=Decimal("101"),
        volume=Decimal("2"), trade_count=1,
    )
    pipeline.store.append(first, recorded_at=BASE_TIME)
    pipeline.store.append(second, recorded_at=BASE_TIME + timedelta(seconds=62))

    published = await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=182), product_ids=("BTC-USD",),
    )

    assert len(published) == 1
    assert published[0].timeframe == "THREE_MINUTE"
    assert published[0].start == int(BASE_TIME.timestamp())
    assert published[0].volume == Decimal("4")


@pytest.mark.asyncio
async def test_late_first_minute_invalidates_already_published_target_candle():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USD", "THREE_MINUTE"): 1,
    })
    for minute in range(3):
        await pipeline.process_trades(
            (_trade(str(minute), (minute * 60) + 1),),
            received_at=BASE_TIME + timedelta(seconds=(minute * 60) + 1),
            product_ids=("BTC-USD",),
        )
        await pipeline.process_trades(
            (),
            received_at=BASE_TIME + timedelta(seconds=((minute + 1) * 60) + 2),
            product_ids=("BTC-USD",),
        )
    assert pipeline.store.get_health("BTC-USD", "THREE_MINUTE") is ProductStreamState.HEALTHY

    await pipeline.process_trades(
        (_trade("late-first", 30),),
        received_at=BASE_TIME + timedelta(seconds=183),
        product_ids=("BTC-USD",),
    )

    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    assert pipeline.store.get_health("BTC-USD", "THREE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_backfill_application_clears_only_completed_required_series():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    expanded = pipeline.configure_requirements({("BTC-USD", "ONE_DAY"): 2})
    await pipeline.begin_observation(("BTC-USD",), observed_at=BASE_TIME)
    one_minute = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=int(BASE_TIME.timestamp()) - ((1439 - index) * 60),
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=0,
        )
        for index in range(1440)
    )
    daily = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_DAY",
            start=index * 86_400,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=0,
        )
        for index in range(2)
    )

    assert expanded == {
        ("BTC-USD", "ONE_DAY"): 2,
        ("BTC-USD", "ONE_MINUTE"): 1440,
    }
    assert pipeline.get_repair_requirements(now=BASE_TIME) == expanded

    await pipeline.apply_backfill(
        {
            ("BTC-USD", "ONE_DAY"): daily,
            ("BTC-USD", "ONE_MINUTE"): one_minute,
        },
        recorded_at=BASE_TIME,
        repair_fences={},
    )

    assert pipeline.get_repair_requirements(now=BASE_TIME) == {}
    assert pipeline.store.get_health("BTC-USD", "ONE_DAY") is ProductStreamState.HEALTHY
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.HEALTHY


@pytest.mark.asyncio
async def test_backfill_application_preserves_live_candles_at_or_after_repair_fence():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    repaired = _checkpoint()
    live = ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=repaired.start + 60,
        open=Decimal("101"),
        high=Decimal("102"),
        low=Decimal("100"),
        close=Decimal("102"),
        volume=Decimal("3"),
        trade_count=2,
    )
    pipeline.store.append(live, recorded_at=BASE_TIME + timedelta(seconds=122))

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (repaired,)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences={},
    )

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (repaired, live)


@pytest.mark.asyncio
async def test_backfill_fence_preserves_same_start_candle_published_during_fetch():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(requirement)
    repair_fences = pipeline.get_repair_fences(requirement)
    rest = _checkpoint()
    live = ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=rest.start,
        open=Decimal("101"), high=Decimal("102"), low=Decimal("100"), close=Decimal("102"),
        volume=Decimal("3"), trade_count=2,
    )
    pipeline.store.append(live, recorded_at=BASE_TIME + timedelta(seconds=62))

    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (rest,)},
        recorded_at=BASE_TIME + timedelta(seconds=60),
        repair_fences=repair_fences,
    )

    assert pipeline.store.get_history("BTC-USD", "ONE_MINUTE") == (live,)


@pytest.mark.asyncio
async def test_fresh_repair_is_not_invalidated_until_quarantined_bucket_expires():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("BTC-USD", "THREE_MINUTE"): 1,
    })
    await pipeline.begin_observation(("BTC-USD",), observed_at=BASE_TIME)
    one_minute = tuple(
        ClosedCandle(
            product_id="BTC-USD", timeframe="ONE_MINUTE",
            start=int(BASE_TIME.timestamp()) - ((2 - index) * 60),
            open=Decimal("100"), high=Decimal("100"), low=Decimal("100"), close=Decimal("100"),
            volume=Decimal("1"), trade_count=0,
        )
        for index in range(3)
    )
    await pipeline.apply_backfill(
        {
            ("BTC-USD", "ONE_MINUTE"): one_minute,
            ("BTC-USD", "THREE_MINUTE"): (ClosedCandle(
                product_id="BTC-USD", timeframe="THREE_MINUTE", start=int(BASE_TIME.timestamp()),
                open=Decimal("100"), high=Decimal("100"), low=Decimal("100"), close=Decimal("100"),
                volume=Decimal("1"), trade_count=0,
            ),),
        },
        recorded_at=BASE_TIME,
        repair_fences={},
    )

    await pipeline.begin_observation(("BTC-USD",), observed_at=BASE_TIME + timedelta(seconds=5))

    assert pipeline.get_repair_requirements(now=BASE_TIME + timedelta(seconds=5)) == {}

    await pipeline.process_trades(
        (), received_at=BASE_TIME + timedelta(seconds=62), product_ids=("BTC-USD",),
    )

    assert pipeline.get_repair_requirements(now=BASE_TIME + timedelta(seconds=62)) == {
        ("BTC-USD", "ONE_MINUTE"): 3,
    }


@pytest.mark.asyncio
async def test_aged_required_series_becomes_repairable_on_candle_scale_not_socket_scale():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME,
        repair_fences={},
    )

    assert pipeline.get_repair_requirements(now=BASE_TIME + timedelta(seconds=299)) == {}
    assert pipeline.get_repair_requirements(now=BASE_TIME + timedelta(seconds=301)) == {}


@pytest.mark.asyncio
async def test_sparse_rest_history_is_not_misclassified_as_a_transport_gap():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirement = {("THIN-USD", "ONE_MINUTE"): 2}
    pipeline.configure_requirements(requirement)
    first = _checkpoint(product_id="THIN-USD")
    second = ClosedCandle(
        product_id="THIN-USD",
        timeframe="ONE_MINUTE",
        start=first.start + 180,
        open=Decimal("100"),
        high=Decimal("100"),
        low=Decimal("100"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=0,
    )

    await pipeline.apply_backfill(
        {("THIN-USD", "ONE_MINUTE"): (first, second)},
        recorded_at=BASE_TIME,
        repair_fences={},
    )

    assert pipeline.store.get_health("THIN-USD", "ONE_MINUTE") is ProductStreamState.WARMING
    assert pipeline.get_gap_requirements() == {}
    assert pipeline.get_repair_requirements(now=BASE_TIME + timedelta(hours=1)) == requirement


@pytest.mark.asyncio
async def test_delayed_snapshot_keeps_required_lookback_when_slack_is_retained():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    lookback = 5
    delay_minutes = 7
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): lookback})
    start = int(BASE_TIME.timestamp())
    total = lookback + delay_minutes
    for index in range(total):
        pipeline.store.append(ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=start + index * 60,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=1,
        ), recorded_at=BASE_TIME)
    as_of_end = start + (total - delay_minutes) * 60

    snapshot = await pipeline.snapshot_as_of(
        "BTC-USD",
        {"ONE_MINUTE": lookback},
        as_of_end=as_of_end,
    )

    assert snapshot.ready
    assert snapshot.series[0].candles[-1].start == as_of_end - 60


def test_warming_and_explicit_gap_requirements_are_reported_separately():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 2,
        ("ETH-USD", "ONE_MINUTE"): 2,
    }
    pipeline.configure_requirements(requirements)
    pipeline.store.append(_checkpoint(), recorded_at=BASE_TIME)
    pipeline.store.mark_gap("ETH-USD", "ONE_MINUTE")

    assert pipeline.get_warming_requirements() == {("BTC-USD", "ONE_MINUTE"): 2}
    assert pipeline.get_gap_requirements() == {("ETH-USD", "ONE_MINUTE"): 2}
    assert pipeline.get_repair_requirements(now=BASE_TIME) == requirements


@pytest.mark.asyncio
async def test_parity_quarantine_blocks_health_and_recovery_preserves_phase_two_gap():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.apply_backfill(
        {("BTC-USD", "ONE_MINUTE"): (_checkpoint(),)},
        recorded_at=BASE_TIME,
        repair_fences={},
    )

    await pipeline.apply_parity_quarantine((("BTC-USD", "ONE_MINUTE", True),))
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    assert pipeline.get_repair_requirements(now=BASE_TIME) == {}

    pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE")
    assert pipeline.get_repair_requirements(now=BASE_TIME) == {
        ("BTC-USD", "ONE_MINUTE"): 1,
    }
    await pipeline.apply_parity_quarantine((("BTC-USD", "ONE_MINUTE", False),))
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP


@pytest.mark.asyncio
async def test_sequence_gap_marks_every_required_product_timeframe_for_repair():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("BTC-USD", "FIVE_MINUTE"): 1,
        ("ETH-USD", "ONE_MINUTE"): 1,
    })

    marked = await pipeline.mark_products_gap(("BTC-USD",))

    assert marked == 2
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.GAP
    assert pipeline.store.get_health("BTC-USD", "FIVE_MINUTE") is ProductStreamState.GAP
    assert pipeline.store.get_health("ETH-USD", "ONE_MINUTE") is ProductStreamState.WARMING


@pytest.mark.asyncio
async def test_runtime_requirement_replacement_prunes_removed_product_state_and_ignores_its_trades():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("ETH-USD", "ONE_MINUTE"): 1,
    })
    pipeline.store.append(_checkpoint("BTC-USD"), recorded_at=BASE_TIME)
    pipeline.store.append(_checkpoint("ETH-USD"), recorded_at=BASE_TIME)
    await pipeline.process_trades(
        (_trade("eth-open", 61, "ETH-USD"),),
        received_at=BASE_TIME + timedelta(seconds=61),
        product_ids=("BTC-USD", "ETH-USD"),
    )

    replaced = await pipeline.replace_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    published = await pipeline.process_trades(
        (_trade("eth-ignored", 121, "ETH-USD"),),
        received_at=BASE_TIME + timedelta(seconds=182),
        product_ids=("BTC-USD", "ETH-USD"),
    )

    assert replaced == {("BTC-USD", "ONE_MINUTE"): 1}
    assert pipeline.store.get_history("ETH-USD", "ONE_MINUTE") == ()
    assert all(candle.product_id != "ETH-USD" for candle in published)
    assert all(key[0] != "ETH-USD" for key in pipeline.builder._buckets)
    assert "ETH-USD" not in pipeline.builder._recent_ids


def test_requirement_replacement_rejects_global_series_capacity_before_mutation():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    original = {("BTC-USD", "ONE_MINUTE"): 1}
    pipeline.configure_requirements(original)
    excessive = {
        (f"COIN{index}-USD", "ONE_MINUTE"): 1
        for index in range(5_001)
    }

    with pytest.raises(ValueError, match="series capacity"):
        pipeline.configure_requirements(excessive)

    assert pipeline._requirements == original


@pytest.mark.asyncio
async def test_latest_ticker_quotes_are_exposed_on_as_of_snapshot():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 1})
    await pipeline.process_tickers((
        TickerEvent(
            product_id="BTC-USD",
            price=Decimal("100"),
            best_bid=Decimal("99.5"),
            best_ask=Decimal("100.5"),
            event_time=BASE_TIME + timedelta(seconds=50),
        ),
    ))

    snapshot = await pipeline.snapshot_as_of(
        "BTC-USD", {"ONE_MINUTE": 1}, as_of_end=int(BASE_TIME.timestamp()) + 60,
    )

    assert snapshot.best_bid == Decimal("99.5")
    assert snapshot.best_ask == Decimal("100.5")


@pytest.mark.asyncio
async def test_alias_snapshot_reuses_transport_one_minute_history():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USDC", "ONE_MINUTE"): 3,
    })
    as_of_end = int(BASE_TIME.timestamp())
    for offset in (180, 120, 60):
        start = as_of_end - offset
        pipeline.store.append(
            ClosedCandle(
                product_id="BTC-USD",
                timeframe="ONE_MINUTE",
                start=start,
                open=Decimal("100"),
                high=Decimal("100"),
                low=Decimal("100"),
                close=Decimal("100"),
                volume=Decimal("1"),
                trade_count=1,
            ),
            recorded_at=BASE_TIME,
        )

    unseeded = await pipeline.snapshot_as_of("BTC-USDC", {"ONE_MINUTE": 3}, as_of_end=as_of_end)
    assert unseeded.ready is False

    pipeline.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    snapshot = await pipeline.snapshot_as_of("BTC-USDC", {"ONE_MINUTE": 3}, as_of_end=as_of_end)

    assert snapshot.ready is True
    assert snapshot.product_id == "BTC-USDC"
    assert [candle.product_id for candle in snapshot.series[0].candles] == ["BTC-USDC"] * 3
    assert [candle.start for candle in snapshot.series[0].candles] == [
        as_of_end - 180,
        as_of_end - 120,
        as_of_end - 60,
    ]


@pytest.mark.asyncio
async def test_restore_seeds_alias_history_from_transport_product():
    as_of_end = int(BASE_TIME.timestamp())
    usd_history = tuple(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=as_of_end - offset,
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=1,
        )
        for offset in (180, 120, 60)
    )
    checkpoints = AsyncMock()
    checkpoints.load_checkpoint.return_value = None

    async def load_history(product_id, timeframe, *, capacity):
        return usd_history if product_id == "BTC-USD" else ()

    checkpoints.load_history.side_effect = load_history
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=checkpoints)
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 3,
        ("BTC-USDC", "ONE_MINUTE"): 3,
    })
    pipeline.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})

    await pipeline.restore(("BTC-USD", "BTC-USDC"), started_at=BASE_TIME)
    snapshot = await pipeline.snapshot_as_of("BTC-USDC", {"ONE_MINUTE": 3}, as_of_end=as_of_end)

    assert snapshot.ready is True
    assert [candle.product_id for candle in snapshot.series[0].candles] == ["BTC-USDC"] * 3


@pytest.mark.asyncio
async def test_alias_snapshot_reuses_transport_ticker_quotes():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("BTC-USDC", "ONE_MINUTE"): 1,
    })
    as_of_end = int(BASE_TIME.timestamp()) + 60
    pipeline.store.append(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=int(BASE_TIME.timestamp()),
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=1,
        ),
        recorded_at=BASE_TIME,
    )
    pipeline.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    pipeline._latest_tickers["BTC-USD"] = TickerEvent(
        product_id="BTC-USD",
        price=Decimal("100"),
        best_bid=Decimal("99.5"),
        best_ask=Decimal("100.5"),
        event_time=BASE_TIME,
    )
    snapshot = await pipeline.snapshot_as_of("BTC-USDC", {"ONE_MINUTE": 1}, as_of_end=as_of_end)
    assert snapshot.ready is True
    assert snapshot.best_bid == Decimal("99.5")
    assert snapshot.best_ask == Decimal("100.5")


@pytest.mark.asyncio
async def test_alias_snapshot_replaces_quoteless_logical_ticker_with_transport_quotes():
    pipeline = StreamCandlePipeline(redis=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 1,
        ("BTC-USDC", "ONE_MINUTE"): 1,
    })
    as_of_end = int(BASE_TIME.timestamp()) + 60
    pipeline.store.append(
        ClosedCandle(
            product_id="BTC-USD",
            timeframe="ONE_MINUTE",
            start=int(BASE_TIME.timestamp()),
            open=Decimal("100"),
            high=Decimal("100"),
            low=Decimal("100"),
            close=Decimal("100"),
            volume=Decimal("1"),
            trade_count=1,
        ),
        recorded_at=BASE_TIME,
    )
    pipeline.configure_product_transports({"BTC-USD": "BTC-USD", "BTC-USDC": "BTC-USD"})
    pipeline._latest_tickers["BTC-USDC"] = TickerEvent(
        product_id="BTC-USDC",
        price=Decimal("100"),
        best_bid=None,
        best_ask=None,
        event_time=BASE_TIME,
    )
    pipeline._latest_tickers["BTC-USD"] = TickerEvent(
        product_id="BTC-USD",
        price=Decimal("100"),
        best_bid=Decimal("99.5"),
        best_ask=Decimal("100.5"),
        event_time=BASE_TIME,
    )

    snapshot = await pipeline.snapshot_as_of("BTC-USDC", {"ONE_MINUTE": 1}, as_of_end=as_of_end)

    assert snapshot.best_bid == Decimal("99.5")
    assert snapshot.best_ask == Decimal("100.5")


def _minute_candle(start: int, timeframe: str = "ONE_MINUTE") -> ClosedCandle:
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe=timeframe,
        start=start,
        open=Decimal("100"),
        high=Decimal("101"),
        low=Decimal("99"),
        close=Decimal("100"),
        volume=Decimal("1"),
        trade_count=1,
    )


@pytest.mark.asyncio
async def test_stale_three_and_five_minute_rollups_catch_up_from_live_one_minute_history():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    requirements = {
        ("BTC-USD", "ONE_MINUTE"): 18,
        ("BTC-USD", "THREE_MINUTE"): 3,
        ("BTC-USD", "FIVE_MINUTE"): 2,
    }
    pipeline.configure_requirements(requirements)
    base = int(BASE_TIME.timestamp())
    for minute in range(18):
        pipeline.store.append(
            _minute_candle(base + minute * 60),
            recorded_at=BASE_TIME + timedelta(minutes=minute + 1),
        )
    pipeline.store.append(_minute_candle(base, "THREE_MINUTE"), recorded_at=BASE_TIME + timedelta(minutes=3))
    pipeline.store.append(_minute_candle(base, "FIVE_MINUTE"), recorded_at=BASE_TIME + timedelta(minutes=5))

    latest_one_minute = base + 17 * 60
    as_of_end = latest_one_minute + 60
    blocked = await pipeline.snapshot_as_of(
        "BTC-USD",
        {"ONE_MINUTE": 18, "THREE_MINUTE": 3, "FIVE_MINUTE": 2},
        as_of_end=as_of_end,
    )
    assert blocked.ready is False
    assert any("THREE_MINUTE:latest_closed_bucket_missing" in reason for reason in blocked.blocked_reasons)
    assert any("FIVE_MINUTE:latest_closed_bucket_missing" in reason for reason in blocked.blocked_reasons)

    await pipeline.process_trades(
        (),
        received_at=datetime.fromtimestamp(as_of_end + 2, tz=timezone.utc),
        product_ids=("BTC-USD",),
    )

    snapshot = await pipeline.snapshot_as_of(
        "BTC-USD",
        {"ONE_MINUTE": 18, "THREE_MINUTE": 3, "FIVE_MINUTE": 2},
        as_of_end=as_of_end,
    )
    expected_three = ((as_of_end // 180) * 180) - 180
    expected_five = ((as_of_end // 300) * 300) - 300
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE")[-1].start == expected_three
    assert pipeline.store.get_history("BTC-USD", "FIVE_MINUTE")[-1].start == expected_five
    assert snapshot.ready is True


@pytest.mark.parametrize("existing_minutes", [(9,), (0, 9)])
def test_rollup_catchup_preserves_partial_target_history(existing_minutes):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 18, ("BTC-USD", "THREE_MINUTE"): 6})
    base = int(BASE_TIME.timestamp())
    for minute in range(18):
        pipeline.store.append(_minute_candle(base + minute * 60), recorded_at=BASE_TIME)
    existing = tuple(_minute_candle(base + minute * 60, "THREE_MINUTE") for minute in existing_minutes)
    pipeline.store.replace_history(existing, recorded_at=BASE_TIME)

    published = pipeline._rollup_ready_candles(
        (), recorded_at=BASE_TIME + timedelta(minutes=18, seconds=2), product_ids=("BTC-USD",),
    )

    history = pipeline.store.get_history("BTC-USD", "THREE_MINUTE")
    assert history[:len(existing)] == existing
    assert [candle.start for candle in history[len(existing):]] == [base + 12 * 60, base + 15 * 60]
    assert published[-1] == history[-1]
    assert pipeline._rollup_ready_candles(
        (), recorded_at=BASE_TIME + timedelta(minutes=18, seconds=2), product_ids=("BTC-USD",),
    ) == ()


@pytest.mark.parametrize("quarantined", [False, True])
def test_rollup_catchup_blocks_quarantined_source(quarantined):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 30, ("BTC-USD", "THREE_MINUTE"): 3})
    base = int(BASE_TIME.timestamp())
    for minute in range(9):
        pipeline.store.append(_minute_candle(base + minute * 60), recorded_at=BASE_TIME)
    if quarantined:
        pipeline.store.set_parity_quarantine("BTC-USD", "ONE_MINUTE", True)
    else:
        pipeline.store.mark_gap("BTC-USD", "ONE_MINUTE", bucket_start=base)

    assert pipeline._rollup_ready_candles(
        (), recorded_at=BASE_TIME + timedelta(minutes=9, seconds=2), product_ids=("BTC-USD",),
    ) == ()
    assert pipeline.store.get_history("BTC-USD", "THREE_MINUTE") == ()


def test_rollup_catchup_uses_warming_source():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 30, ("BTC-USD", "THREE_MINUTE"): 3})
    base = int(BASE_TIME.timestamp())
    for minute in range(9):
        pipeline.store.append(_minute_candle(base + minute * 60), recorded_at=BASE_TIME)
    assert pipeline.store.get_health("BTC-USD", "ONE_MINUTE") is ProductStreamState.WARMING

    published = pipeline._rollup_ready_candles(
        (), recorded_at=BASE_TIME + timedelta(minutes=9, seconds=2), product_ids=("BTC-USD",),
    )

    assert [candle.start for candle in published] == [base, base + 180, base + 360]
    assert all(candle.volume == Decimal("3") and candle.trade_count == 3 for candle in published)
    assert pipeline.store.get_health("BTC-USD", "THREE_MINUTE") is ProductStreamState.HEALTHY


def test_rollup_catchup_cascades_to_ten_minute():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({("BTC-USD", "ONE_MINUTE"): 30, ("BTC-USD", "TEN_MINUTE"): 2})
    base = int(BASE_TIME.timestamp())
    for minute in range(30):
        pipeline.store.append(_minute_candle(base + minute * 60), recorded_at=BASE_TIME)

    published = pipeline._rollup_ready_candles(
        (), recorded_at=BASE_TIME + timedelta(minutes=30, seconds=2), product_ids=("BTC-USD",),
    )

    ten_minute = tuple(candle for candle in published if candle.timeframe == "TEN_MINUTE")
    assert [candle.start for candle in ten_minute] == [base + 20 * 60]
    assert ten_minute[0].volume == Decimal("10")
    assert ten_minute[0].trade_count == 10
    assert len({(candle.timeframe, candle.start) for candle in published}) == len(published)


def test_rollup_ready_queue_cascades_in_fifo_order_with_constant_time_removal():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): 30,
        ("BTC-USD", "FIVE_MINUTE"): 6,
        ("BTC-USD", "TEN_MINUTE"): 3,
    })
    base = int(BASE_TIME.timestamp())
    for minute in range(30):
        pipeline.store.append(_minute_candle(base + minute * 60), recorded_at=BASE_TIME)

    published = pipeline._rollup_ready_candles(
        (), recorded_at=BASE_TIME + timedelta(minutes=30, seconds=2), product_ids=("BTC-USD",),
    )

    assert [(candle.timeframe, candle.start) for candle in published] == [
        *(('FIVE_MINUTE', base + minute * 300) for minute in range(6)),
        *(('TEN_MINUTE', base + minute * 600) for minute in range(3)),
    ]

    method_tree = ast.parse(textwrap.dedent(inspect.getsource(StreamCandlePipeline._rollup_ready_candles)))
    pending_assignments = [
        node for node in ast.walk(method_tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "pending" for target in node.targets)
    ]
    assert len(pending_assignments) == 1
    pending_value = pending_assignments[0].value
    assert isinstance(pending_value, ast.Call)
    assert isinstance(pending_value.func, ast.Name) and pending_value.func.id == "deque"

    queue_calls = [node for node in ast.walk(method_tree) if isinstance(node, ast.Call)]
    assert any(
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name) and call.func.value.id == "pending"
        and call.func.attr == "popleft" and not call.args
        for call in queue_calls
    )
    assert not any(
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name) and call.func.value.id == "pending"
        and call.func.attr == "pop" and len(call.args) == 1
        and isinstance(call.args[0], ast.Constant) and call.args[0].value == 0
        for call in queue_calls
    )


async def _wait_forever():
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_trade_free_heartbeat_exposes_quiet_close_watermarks_only_for_required_products():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    await pipeline.set_close_source_active((0, 0), active=True)
    await pipeline.set_close_source_active((0, 1), active=True)
    published_at = BASE_TIME + timedelta(minutes=4)
    assert pipeline.get_close_watermarks() == {'BTC-USD': None}
    for source_id in (0, 1):
        published = await pipeline.process_trades(
            (), received_at=published_at, source_published_at=published_at,
            source_key=(0, source_id), product_ids=('BTC-USD', 'UNREQUESTED-USD'),
        )
        assert published == ()
    assert pipeline.get_close_watermarks() == {'BTC-USD': published_at}
    await pipeline.replace_requirements({})
    assert pipeline.get_close_watermarks() == {}


@pytest.mark.asyncio
async def test_fragmented_history_at_required_count_waits_and_requests_authoritative_repair():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = ('BTC-USD', 'THREE_MINUTE')
    pipeline.configure_requirements({key: 3})
    for start in (180, 540, 720):
        pipeline.store.append(ClosedCandle(**{**_checkpoint().__dict__, 'timeframe': key[1], 'start': start}))
    snapshot = await pipeline.snapshot_as_of('BTC-USD', {'THREE_MINUTE': 3}, as_of_end=900)
    assert not snapshot.ready
    assert [c.start for c in snapshot.series[0].candles] == [540, 720]
    assert 'THREE_MINUTE:insufficient_history' in snapshot.blocked_reasons
    assert key in pipeline.get_repair_requirements()
    assert key in pipeline.get_warming_requirements()
    _, warming, _ = await pipeline.get_acceptance_state_for({key: 3})
    assert key in warming
    repaired = tuple(ClosedCandle(**{
        **_checkpoint().__dict__, 'timeframe': key[1], 'start': start,
        '_synthetic': start == 360,
    }) for start in (180, 360, 540, 720))
    pipeline._queue_checkpoints = MagicMock()
    await pipeline.apply_backfill(
        {key: repaired}, recorded_at=datetime.fromtimestamp(900, timezone.utc), repair_fences={key: 720},
    )
    snapshot = await pipeline.snapshot_as_of('BTC-USD', {'THREE_MINUTE': 3}, as_of_end=900)
    assert snapshot.ready
    assert key not in pipeline.get_repair_requirements()


@pytest.mark.asyncio
async def test_snapshot_contiguity_uses_requested_lookback_and_asof_boundary():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = ('BTC-USD', 'THREE_MINUTE')
    pipeline.configure_requirements({key: 4})
    for start in (180, 540, 720, 1260):
        pipeline.store.append(ClosedCandle(**{**_checkpoint().__dict__, 'timeframe': key[1], 'start': start}))
    snapshot = await pipeline.snapshot_as_of('BTC-USD', {'THREE_MINUTE': 2}, as_of_end=900)
    assert snapshot.ready
    assert [c.start for c in snapshot.series[0].candles] == [540, 720]
    pipeline.store.set_parity_quarantine(*key, True)
    snapshot = await pipeline.snapshot_as_of('BTC-USD', {'THREE_MINUTE': 2}, as_of_end=900)
    assert not snapshot.ready
    assert 'THREE_MINUTE:gap' in snapshot.blocked_reasons


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_minute_present", [False, True])
async def test_canonical_rollup_waits_for_every_source_minute_instead_of_padding_trailing_absence(raw_minute_present):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    references = tuple(ClosedCandle(**{**_checkpoint().__dict__, 'start': start}) for start in (180, 240))
    if raw_minute_present:
        pipeline.store.append(ClosedCandle(**{**_checkpoint().__dict__, "start": 300}))
    published = await pipeline.apply_canonical_backfill(
        {('BTC-USD', 'ONE_MINUTE'): references}, recorded_at=datetime.fromtimestamp(480, timezone.utc),
    )
    assert not [c for c in published if c.timeframe == 'THREE_MINUTE']
    final_minute = ClosedCandle(**{**_checkpoint().__dict__, 'start': 300, '_synthetic': True})
    published = await pipeline.apply_canonical_backfill(
        {('BTC-USD', 'ONE_MINUTE'): (final_minute,)}, recorded_at=datetime.fromtimestamp(480, timezone.utc),
    )
    assert [c.start for c in published if c.timeframe == 'THREE_MINUTE'] == [180]


@pytest.mark.asyncio
async def test_canonical_proof_rejects_same_start_raw_mutation_until_rest_reconfirms():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    key = ('BTC-USD', 'ONE_MINUTE')
    refs = tuple(ClosedCandle(**{**_checkpoint().__dict__, 'start': start}) for start in (180, 240, 300))
    now = datetime.fromtimestamp(480, timezone.utc)
    await pipeline.apply_backfill({key: refs[:2]}, recorded_at=now, repair_fences={key: None})
    mutation = ClosedCandle(**{**refs[1].__dict__, 'close': Decimal(101)})
    pipeline.store.replace_history((refs[0], mutation), recorded_at=now)
    published = await pipeline.apply_canonical_backfill({key: refs[2:]}, recorded_at=now)
    assert not [c for c in published if c.timeframe == 'THREE_MINUTE']
    assert 240 not in pipeline._authoritative_candles[key]
    published = await pipeline.apply_canonical_backfill({key: refs}, recorded_at=now)
    assert [c.start for c in published if c.timeframe == 'THREE_MINUTE'] == [180]


@pytest.mark.asyncio
async def test_verified_empty_rollup_replaces_unverified_raw_target():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    pipeline.store.append(ClosedCandle(**{**_checkpoint().__dict__, 'timeframe': 'THREE_MINUTE', 'start': 180}))
    references = tuple(ClosedCandle(
        product_id='BTC-USD', timeframe='ONE_MINUTE', start=start,
        open=Decimal(1), high=Decimal(1), low=Decimal(1), close=Decimal(1),
        volume=Decimal(0), trade_count=0, _synthetic=True,
    ) for start in (180, 240, 300))
    published = await pipeline.apply_canonical_backfill(
        {('BTC-USD', 'ONE_MINUTE'): references}, recorded_at=datetime.fromtimestamp(480, timezone.utc),
    )
    target = next(c for c in published if c.timeframe == 'THREE_MINUTE')
    assert target._synthetic and target.close == 1 and target.volume == 0
    assert pipeline._authoritative_candles[('BTC-USD', 'THREE_MINUTE')][180] == target


@pytest.mark.asyncio
async def test_authoritative_history_proof_is_bounded_and_does_not_survive_product_readdition():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    key = ('BTC-USD', 'ONE_MINUTE')
    pipeline.configure_requirements({key: 1})
    references = tuple(ClosedCandle(**{**_checkpoint().__dict__, 'start': index * 60}) for index in range(100))
    await pipeline.apply_backfill(
        {key: references}, recorded_at=BASE_TIME, repair_fences={key: None},
    )
    assert len(pipeline._authoritative_candles[key]) == len(pipeline.store.get_history(*key))
    assert len(pipeline._authoritative_candles[key]) <= pipeline.store.capacity(*key)
    pipeline.configure_requirements({})
    pipeline.configure_requirements({key: 1})
    pipeline.store.append(references[-1])
    assert pipeline._authoritative_candles == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked_timeframe', ['ONE_MINUTE', 'THREE_MINUTE'])
async def test_authoritative_rollup_proof_does_not_bypass_parity_quarantine(blocked_timeframe):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    pipeline.configure_requirements({('BTC-USD', 'THREE_MINUTE'): 1})
    pipeline.store.set_parity_quarantine('BTC-USD', blocked_timeframe, True)
    refs = tuple(ClosedCandle(**{**_checkpoint().__dict__, 'start': start}) for start in (180, 240, 300))
    published = await pipeline.apply_canonical_backfill(
        {('BTC-USD', 'ONE_MINUTE'): refs}, recorded_at=datetime.fromtimestamp(480, timezone.utc),
    )
    assert pipeline.store.get_health('BTC-USD', blocked_timeframe) is ProductStreamState.GAP
    snapshot = await pipeline.snapshot_as_of('BTC-USD', {'THREE_MINUTE': 1}, as_of_end=360)
    assert not snapshot.ready
    if blocked_timeframe == 'ONE_MINUTE':
        assert not [c for c in published if c.timeframe == 'THREE_MINUTE']


@pytest.mark.asyncio
@pytest.mark.parametrize('timeframe,interval', [('THREE_MINUTE', 180), ('ONE_HOUR', 3600), ('ONE_DAY', 86400)])
async def test_complete_history_repairs_only_mature_source_confirmed_missing_tail(timeframe, interval):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline._queue_checkpoints = MagicMock()
    key = ('BTC-USD', timeframe)
    pipeline.configure_requirements({key: 3})
    end = 20 * interval
    references = tuple(ClosedCandle(**{
        **_checkpoint().__dict__, 'timeframe': timeframe, 'start': end - index * interval,
    }) for index in (5, 4, 3))
    pipeline.store.replace_history(references, recorded_at=datetime.fromtimestamp(end, timezone.utc))
    before = datetime.fromtimestamp(end + 119, timezone.utc)
    now = datetime.fromtimestamp(end + 121, timezone.utc)
    pipeline._product_close_watermarks['BTC-USD'] = datetime.fromtimestamp(end, timezone.utc)
    # The older missed close remains repairable during the newest close's grace.
    assert pipeline.get_repair_gap_windows({key: 3}, now=before)[key] == (end - 2 * interval, end - interval)
    assert key in pipeline.get_repair_requirements(now=now)
    assert pipeline.get_repair_gap_windows({key: 3}, now=now)[key] == (end - 2 * interval, end)
    assert key not in pipeline.get_repair_requirements()
    pipeline._product_close_watermarks['BTC-USD'] = None
    assert key not in pipeline.get_repair_requirements(now=now)
    pipeline._product_close_watermarks['BTC-USD'] = datetime.fromtimestamp(end - interval, timezone.utc)
    assert pipeline.get_repair_gap_windows({key: 3}, now=now)[key] == (end - 2 * interval, end - interval)
    pipeline._product_close_watermarks['BTC-USD'] = datetime.fromtimestamp(end, timezone.utc)

    async def fetch(_product, start, request_end, source_timeframe):
        from app.utils.candle_utils import TIMEFRAME_MAP
        assert request_end <= end
        return [dict(start=stamp, open='1', high='1', low='1', close='1', volume='1')
                for stamp in range(start, request_end, TIMEFRAME_MAP[source_timeframe])]

    result = await BoundedCandleBackfill(fetch_candles=fetch).backfill_requirements(
        {key: 3}, end=end + 120, gap_windows=pipeline.get_repair_gap_windows({key: 3}, now=now),
    )
    assert not result.errors and result.request_count == 1
    await pipeline.apply_backfill(
        result.completed, recorded_at=now, repair_fences=pipeline.get_repair_fences({key: 3}),
        repair_windows=result.coverage_windows, authoritative_empty_starts=result.authoritative_empty_starts,
    )
    assert key not in pipeline.get_repair_requirements(now=now)
    assert pipeline.store.get_history(*key)[-1].start == end - interval
    assert (await pipeline.snapshot_as_of(key[0], {timeframe: 3}, as_of_end=end)).ready
    pipeline.store.mark_gap(*key, bucket_start=end - 3 * interval)
    assert pipeline.get_repair_gap_windows({key: 3}, now=now)[key] == (end - 3 * interval, end - 2 * interval)


@pytest.mark.parametrize('offset,expected', [(119, False), (121, True)])
def test_latest_missing_hour_waits_for_publication_grace(offset, expected):
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = ('BTC-USD', 'ONE_HOUR')
    pipeline.configure_requirements({key: 1})
    pipeline.store.append(ClosedCandle(**{**_checkpoint().__dict__, 'timeframe': key[1], 'start': 4 * 3600}))
    pipeline._product_close_watermarks['BTC-USD'] = datetime.fromtimestamp(6 * 3600, timezone.utc)
    now = datetime.fromtimestamp(6 * 3600 + offset, timezone.utc)
    assert (key in pipeline.get_repair_requirements(now=now)) is expected


def _minute_candles(count: int, product_id: str = "BTC-USD"):
    base = int(BASE_TIME.timestamp()) - count * 60
    return tuple(
        ClosedCandle(
            product_id=product_id, timeframe="ONE_MINUTE", start=base + i * 60,
            open=Decimal("100"), high=Decimal("101"), low=Decimal("99"), close=Decimal("100"),
            volume=Decimal("1"), trade_count=1,
        )
        for i in range(count)
    )


def _canonical_backfill_rollup_seconds(history_minutes: int) -> float:
    """Warmup backfills OLD minutes; each canonical close re-rolls every
    window from that minute up to now. Time one such re-roll."""
    import time

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    pipeline.configure_requirements({
        ("BTC-USD", "ONE_MINUTE"): history_minutes,
        ("BTC-USD", "THREE_MINUTE"): history_minutes // 3,
    })
    candles = _minute_candles(history_minutes)
    for candle in candles:
        pipeline.store.append(candle, recorded_at=BASE_TIME)
    recorded_at = BASE_TIME + timedelta(seconds=5)
    pipeline._rollup_ready_candles((candles[-1],), recorded_at=recorded_at)
    started = time.perf_counter()
    pipeline._rollup_ready_candles((candles[3],), recorded_at=recorded_at, canonical_source=True)
    return time.perf_counter() - started


def test_canonical_backfill_rollup_is_not_quadratic_in_history(gc_paused):
    """Prod (2026-09-25, after v3.54.4): as warmup finalized older minutes,
    every canonical close re-rolled all later windows and each window copied
    and linearly scanned the whole history -- O(n^2) per product, climbing the
    trader's event loop back to ~95% CPU. 4x the history must cost well under
    the 16x a quadratic pass would."""
    small = min(_canonical_backfill_rollup_seconds(300) for _ in range(3))
    large = min(_canonical_backfill_rollup_seconds(1200) for _ in range(3))
    assert large < small * 8, f"canonical re-roll is quadratic: 300->{small:.4f}s 1200->{large:.4f}s"


def _incremental_rollup_seconds(history_minutes: int, repeats: int = 30) -> float:
    """Steady state: histories already rolled up; time one new minute close."""
    import time

    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    # Short-window target: its boundary comes every 3 minutes, so each pass
    # really rolls a window over the (long) one-minute history.
    pipeline.configure_requirements({("BTC-USD", "THREE_MINUTE"): history_minutes // 3})
    candles = _minute_candles(history_minutes)
    for candle in candles:
        pipeline.store.append(candle, recorded_at=BASE_TIME)
    pipeline._rollup_ready_candles((candles[-1],), recorded_at=BASE_TIME + timedelta(seconds=5))
    elapsed = 0.0
    last = candles[-1]
    for i in range(repeats):
        nxt = ClosedCandle(**{**last.__dict__, "start": last.start + 60})
        pipeline.store.append(nxt, recorded_at=BASE_TIME)
        started = time.perf_counter()
        pipeline._rollup_ready_candles(
            (nxt,), recorded_at=BASE_TIME + timedelta(seconds=65 + 60 * i),
        )
        # Canonical finalization re-rolls the window holding a recent close.
        pipeline._rollup_ready_candles(
            (nxt,), recorded_at=BASE_TIME + timedelta(seconds=65 + 60 * i), canonical_source=True,
        )
        elapsed += time.perf_counter() - started
        last = nxt
    return elapsed


def test_incremental_rollup_cost_does_not_grow_with_history_length(gc_paused):
    """Prod (2026-09-25, after v3.54.4): as warmup filled 1-minute histories,
    every rollup pass copied whole histories and scanned them linearly per
    target window, climbing the trader's event loop back to ~95% CPU.
    One new close must cost about the same whatever the history length."""
    short = min(_incremental_rollup_seconds(600) for _ in range(3))
    long = min(_incremental_rollup_seconds(12_000) for _ in range(3))
    assert long < short * 4, f"rollup cost scales with history: 600->{short:.4f}s 12000->{long:.4f}s"


def _minute(start: int, *, close: str = "100", synthetic: bool = False) -> ClosedCandle:
    price = Decimal(close)
    return ClosedCandle(
        product_id="BTC-USD", timeframe="ONE_MINUTE", start=start, open=price, high=price, low=price,
        close=price, volume=Decimal(0 if synthetic else 1), trade_count=0 if synthetic else 1,
        _synthetic=synthetic,
    )


@pytest.mark.asyncio
async def test_backfill_keeps_live_close_that_lands_during_fetch_over_rest_empty_minute():
    """A live close past the repair fence wins over a REST-synthesized empty
    minute; the empty proof must not claim a bucket the repair did not write."""
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 3})
    start = int(BASE_TIME.timestamp())
    recorded_at = BASE_TIME + timedelta(minutes=5)
    pipeline.store.append(_minute(start), recorded_at=recorded_at)
    fences = pipeline.get_repair_fences({key: 3})
    live = _minute(start + 60, close="101")
    pipeline.store.append(live, recorded_at=recorded_at)  # closed while REST was in flight
    rest = (_minute(start - 60), _minute(start), _minute(start + 60, synthetic=True))

    await pipeline.apply_backfill(
        {key: rest}, recorded_at=recorded_at, repair_fences=fences,
        authoritative_empty_starts={key: frozenset({start + 60})},
    )

    assert pipeline.store.get_history(*key) == (rest[0], rest[1], live)


@pytest.mark.asyncio
async def test_backfill_still_rejects_empty_proof_for_a_non_synthetic_repair():
    pipeline = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    key = ("BTC-USD", "ONE_MINUTE")
    pipeline.configure_requirements({key: 3})
    start = int(BASE_TIME.timestamp())

    with pytest.raises(ValueError, match="authoritative empty starts"):
        await pipeline.apply_backfill(
            {key: (_minute(start),)}, recorded_at=BASE_TIME + timedelta(minutes=5), repair_fences={key: None},
            authoritative_empty_starts={key: frozenset({start})},
        )
