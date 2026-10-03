"""External market-stream source: restore-then-follow, gaps, staleness, no ingest."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.external_source import (
    DEFAULT_NAMESPACE,
    ExternalSourceConfig,
    ExternalSourceConsumer,
)
from app.market_stream.models import ClosedCandle
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.subscriptions import BotStreamSubscription, StreamSubscriptionIndex
from app.market_stream.supervisor import CoinbaseStreamSupervisor

NS = "test:ext"
BASE = 1_700_000_040  # multiple of 60
PRODUCT = "BTC-USD"
TF = "ONE_MINUTE"
KEY = (PRODUCT, TF)


def _candle(index, close="100", product=PRODUCT):
    price = Decimal(close)
    return ClosedCandle(
        product_id=product, timeframe=TF, start=BASE + index * 60,
        open=price, high=price, low=price, close=price, volume=Decimal("1"), trade_count=1,
    )


def _fields(source, *, seq, gen="g1", kind="close", **overrides):
    fields = {
        "v": "1", "kind": kind, "product": source.product_id, "timeframe": source.timeframe,
        "candle": _encode_candle(source), "gen": gen, "seq": str(seq),
    }
    fields.update(overrides)
    return fields


async def _seed_history(redis, candles):
    key = f"{NS}:candle-history:{PRODUCT}:{TF}"
    await redis.delete(key)
    if candles:
        await redis.rpush(key, *[_encode_candle(candle) for candle in candles])


def _build(redis, now_box=None, lookback=5):
    pipeline = StreamCandlePipeline(
        redis=redis, checkpoint_store=CandleCheckpointStore(redis, namespace=NS, read_only=True),
    )
    pipeline.configure_requirements({KEY: lookback})
    seen = []
    clock = now_box if now_box is not None else {"now": datetime.now(timezone.utc)}
    consumer = ExternalSourceConsumer(
        ExternalSourceConfig(namespace=NS, stale_after_seconds=180),
        redis=redis, pipeline=pipeline, on_candles=seen.append, now=lambda: clock["now"],
        block_ms=50,
    )
    return pipeline, consumer, seen


def _starts(pipeline):
    return [candle.start for candle in pipeline.store.get_history(*KEY)]


def test_default_source_is_internal():
    assert ExternalSourceConfig.from_settings(SimpleNamespace()) is None
    assert ExternalSourceConfig.from_settings(SimpleNamespace(stream_market_source="internal")) is None


def test_external_settings_map_and_validate():
    config = ExternalSourceConfig.from_settings(SimpleNamespace(
        stream_market_source="external", stream_external_namespace="x:y", stream_external_stale_seconds=30,
    ))
    assert (config.namespace, config.stale_after_seconds, config.stream_key) == ("x:y", 30.0, "x:y:closes")
    assert ExternalSourceConfig.from_settings(SimpleNamespace(stream_market_source="external")).namespace == (
        DEFAULT_NAMESPACE
    )
    with pytest.raises(ValueError):
        ExternalSourceConfig.from_settings(SimpleNamespace(stream_market_source="bogus"))


def test_settings_reads_zenith_env_names(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("ZENITH_MARKET_STREAM_SOURCE", "external")
    monkeypatch.setenv("ZENITH_MARKET_STREAM_EXTERNAL_NAMESPACE", "ns:z")
    settings = Settings(_env_file=None)
    assert settings.stream_market_source == "external"
    assert settings.stream_external_namespace == "ns:z"
    monkeypatch.delenv("ZENITH_MARKET_STREAM_SOURCE")
    assert Settings(_env_file=None).stream_market_source == "internal"


def test_read_only_checkpoint_store_uses_namespace_and_refuses_writes():
    store = CandleCheckpointStore(AsyncMock(), namespace=NS, read_only=True)
    assert store.history_key(PRODUCT, TF) == f"{NS}:candle-history:{PRODUCT}:{TF}"
    assert CandleCheckpointStore(AsyncMock()).history_key(PRODUCT, TF).startswith("zenith:market-stream:candle-history")
    with pytest.raises(RuntimeError):
        asyncio.run(store.save_checkpoints([_candle(0)]))


@pytest.mark.asyncio
async def test_restore_then_follow_loses_nothing_written_between(real_market_stream_redis):
    redis = real_market_stream_redis
    stream = f"{NS}:closes"
    await _seed_history(redis, [_candle(0), _candle(1)])
    await redis.xadd(stream, _fields(_candle(1), seq=1))
    pipeline, consumer, seen = _build(redis)
    original_restore = pipeline.restore

    async def restore_then_publish(*args, **kwargs):
        restored = await original_restore(*args, **kwargs)
        # A close lands after the restore read the histories but before the first XREAD.
        await redis.xadd(stream, _fields(_candle(2), seq=2))
        return restored

    pipeline.restore = restore_then_publish
    await consumer.start([PRODUCT], started_at=datetime.now(timezone.utc))
    assert _starts(pipeline) == [BASE, BASE + 60]
    task = asyncio.create_task(consumer.run())
    try:
        for _ in range(100):
            if BASE + 120 in _starts(pipeline):
                break
            await asyncio.sleep(0.02)
    finally:
        task.cancel()
    assert _starts(pipeline) == [BASE, BASE + 60, BASE + 120]
    assert consumer.telemetry()["applied"] == 1 and consumer.telemetry()["gaps"] == 0
    assert seen == [(_candle(2),)]


@pytest.mark.asyncio
async def test_close_and_amend_match_internal_pipeline_store_state(real_market_stream_redis):
    redis = real_market_stream_redis
    sequence = [_candle(0), _candle(1), _candle(2)]
    amended = _candle(1, close="105")
    # Internal path: restored closes appended, then canonical replacement of start 1.
    internal = StreamCandlePipeline(redis=AsyncMock(), checkpoint_store=AsyncMock())
    internal.configure_requirements({KEY: 5})
    for candle in sequence:
        internal.store.append(candle, recorded_at=datetime.now(timezone.utc))
    history = tuple(amended if c.start == amended.start else c for c in internal.store.get_history(*KEY))
    internal.store.replace_history(history, recorded_at=datetime.now(timezone.utc), repaired_starts={amended.start})
    # Feed path.
    await _seed_history(redis, [])
    pipeline, consumer, seen = _build(redis)
    for seq, (candle, kind) in enumerate([(c, "close") for c in sequence] + [(amended, "amend")], start=1):
        await consumer.handle_entry(f"{seq}-0", _fields(candle, seq=seq, kind=kind))
    assert pipeline.store.get_history(*KEY) == internal.store.get_history(*KEY)
    assert pipeline.store.get_health(*KEY) == internal.store.get_health(*KEY)
    assert consumer.telemetry()["applied"] == 3 and consumer.telemetry()["replaced"] == 1
    assert len(seen) == 4  # every applied close and amend triggers the evaluation hook


@pytest.mark.asyncio
async def test_seq_gap_triggers_re_restore_once(real_market_stream_redis):
    redis = real_market_stream_redis
    await _seed_history(redis, [_candle(0), _candle(1), _candle(2), _candle(3)])
    pipeline, consumer, _seen = _build(redis)
    await consumer.start([PRODUCT], started_at=datetime.now(timezone.utc))
    await consumer.handle_entry("1-0", _fields(_candle(4), seq=1))
    # seq 2 and 3 missed; history (producer truth) already holds start 4 and 5.
    await _seed_history(redis, [_candle(i) for i in range(6)])
    await consumer.handle_entry("2-0", _fields(_candle(6), seq=4))
    telemetry = consumer.telemetry()
    assert (telemetry["gaps"], telemetry["re_restores"]) == (1, 1)
    assert _starts(pipeline) == [BASE + i * 60 for i in (0, 1, 2, 3, 4, 5, 6)]


@pytest.mark.asyncio
async def test_gen_change_triggers_re_restore(real_market_stream_redis):
    redis = real_market_stream_redis
    await _seed_history(redis, [_candle(0), _candle(1)])
    pipeline, consumer, _seen = _build(redis)
    await consumer.handle_entry("1-0", _fields(_candle(1), seq=7, gen="a"))
    await _seed_history(redis, [_candle(0), _candle(1), _candle(2)])
    await consumer.handle_entry("2-0", _fields(_candle(3), seq=1, gen="b"))
    telemetry = consumer.telemetry()
    assert (telemetry["gen_changes"], telemetry["re_restores"], telemetry["gaps"]) == (1, 1, 0)
    assert _starts(pipeline) == [BASE + i * 60 for i in range(4)]


@pytest.mark.asyncio
async def test_duplicate_seq_is_skipped(real_market_stream_redis):
    redis = real_market_stream_redis
    await _seed_history(redis, [])
    pipeline, consumer, seen = _build(redis)
    await consumer.handle_entry("1-0", _fields(_candle(0), seq=1))
    await consumer.handle_entry("2-0", _fields(_candle(0), seq=1))
    assert consumer.telemetry()["duplicates"] == 1 and len(seen) == 1


@pytest.mark.asyncio
async def test_malformed_entries_are_counted_and_skipped(real_market_stream_redis):
    redis = real_market_stream_redis
    await _seed_history(redis, [])
    pipeline, consumer, seen = _build(redis)
    good = _candle(0)
    bad_entries = [
        _fields(good, seq=1, v="2"),
        _fields(good, seq=2, kind="bogus"),
        _fields(good, seq=3, candle="{not json"),
        _fields(good, seq=4, timeframe="NOPE"),
        {"gen": "g1"},
        _fields(good, seq="abc"),
    ]
    for index, fields in enumerate(bad_entries):
        await consumer.handle_entry(f"{index}-0", fields)
    assert consumer.telemetry()["malformed"] == len(bad_entries)
    assert pipeline.store.get_history(*KEY) == () or not pipeline.store.get_history(*KEY)
    assert seen == [] and consumer.telemetry()["gaps"] == 0
    await consumer.handle_entry("9-0", _fields(good, seq=5))  # seq tracking survived the bad entries
    assert consumer.telemetry()["applied"] == 1 and consumer.telemetry()["gaps"] == 0


@pytest.mark.asyncio
async def test_stale_feed_blocks_evaluation_and_recovers(real_market_stream_redis):
    redis = real_market_stream_redis
    await _seed_history(redis, [_candle(i) for i in range(5)])
    clock = {"now": datetime.now(timezone.utc)}
    pipeline, consumer, _seen = _build(redis, clock)
    await consumer.start([PRODUCT], started_at=clock["now"])
    as_of = BASE + 5 * 60
    snapshot = await pipeline.snapshot_as_of(PRODUCT, {TF: 5}, as_of_end=as_of)
    assert snapshot.blocked_reasons == ()
    clock["now"] += timedelta(seconds=60)
    await consumer.check_stale()
    assert not consumer.blocked  # inside the threshold
    clock["now"] += timedelta(seconds=300)
    await redis.set(f"{NS}:health", '{"checked_at": "%s"}' % (clock["now"] - timedelta(seconds=999)).isoformat())
    await consumer.check_stale()
    assert consumer.blocked and consumer.telemetry()["blocks"] == 1
    blocked = await pipeline.snapshot_as_of(PRODUCT, {TF: 5}, as_of_end=as_of)
    assert any(reason.endswith(":gap") for reason in blocked.blocked_reasons)
    # Feed resumes: next applied entry rebuilds from histories and unblocks.
    await _seed_history(redis, [_candle(i) for i in range(6)])
    await consumer.handle_entry("1-0", _fields(_candle(6), seq=1))
    assert not consumer.blocked
    assert (await pipeline.snapshot_as_of(PRODUCT, {TF: 5}, as_of_end=BASE + 7 * 60)).blocked_reasons == ()


@pytest.mark.asyncio
async def test_quiet_feed_with_fresh_producer_health_is_not_blocked(real_market_stream_redis):
    redis = real_market_stream_redis
    await _seed_history(redis, [_candle(0)])
    clock = {"now": datetime.now(timezone.utc)}
    _pipeline, consumer, _seen = _build(redis, clock)
    clock["now"] += timedelta(seconds=500)
    await redis.set(f"{NS}:health", '{"checked_at": "%s"}' % clock["now"].isoformat())
    await consumer.check_stale()
    assert not consumer.blocked and consumer.telemetry()["producer_health_fresh"] is True


@pytest.mark.asyncio
async def test_external_supervisor_starts_no_ingest_and_publishes_health(real_market_stream_redis, monkeypatch):
    redis = real_market_stream_redis
    await _seed_history(redis, [_candle(0), _candle(1)])
    subscription = BotStreamSubscription(
        bot_id=1, category_user_id=1, account_id=1, strategy_type="x",
        requirements=((PRODUCT, TF, 2),), open_position_product_ids=(),
    )
    loader = AsyncMock()
    loader.load_subscription_index.return_value = StreamSubscriptionIndex([subscription])
    plan = SimpleNamespace(logical_products=(PRODUCT,), logical_to_transport={})
    monkeypatch.setattr("app.market_stream.supervisor.build_product_subscription_plan", lambda _p: plan)
    supervisor = CoinbaseStreamSupervisor(
        StreamMarketDataConfig(enabled=True), redis=redis,
        product_loader=AsyncMock(return_value=[]),
        requirement_loader=loader, backfill=AsyncMock(), parity_service=AsyncMock(),
        external_source=ExternalSourceConfig(namespace=NS),
    )
    supervisor._configure_product_transports = lambda: None
    supervisor._restore_product_status_checkpoint = AsyncMock()
    ingest = AsyncMock()
    for name in ("_run_shard", "_repair_candles", "_run_canonical_close_finalizer", "_run_parity",
                 "_reconcile_subscriptions", "_run_close_sweep"):
        monkeypatch.setattr(supervisor, name, ingest)
    flushers = AsyncMock()
    monkeypatch.setattr(supervisor.candle_pipeline, "start_history_flusher", flushers)
    assert supervisor.canonical_close_finalizer is None
    assert await supervisor.start() is True
    await asyncio.sleep(0.2)
    try:
        ingest.assert_not_called()
        flushers.assert_not_called()
        supervisor.backfill.backfill_requirements.assert_not_called()
        assert [c.start for c in supervisor.candle_pipeline.store.get_history(*KEY)] == [BASE, BASE + 60]
        await supervisor.health.publish(redis, ttl_seconds=30)
        supervisor.health.record_external_source(supervisor._external.telemetry())
        assert supervisor.health.snapshot()["external_source"]["namespace"] == NS
    finally:
        supervisor._task.cancel()
        await asyncio.gather(supervisor._task, return_exceptions=True)


def test_internal_health_snapshot_has_no_external_section():
    from app.market_stream.health import StreamHealthTracker

    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    assert "external_source" not in tracker.snapshot()
    tracker.record_external_source({"blocked": True})
    snapshot = tracker.snapshot()
    assert snapshot["external_source"] == {"blocked": True}
    assert "stream_external_feed_stale" in snapshot["alerts"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "doc, age_s, fresh",
    [
        ('{"updated_at": "%s"}', 10, True),        # the Rust producer's field (RFC3339, nanoseconds)
        ('{"updated_at": "%s"}', 999, False),
        ('{"service": "zenith-stream"}', 0, False),  # no timestamp at all -> cannot prove liveness -> stale
    ],
)
async def test_producer_liveness_reads_rust_updated_at(real_market_stream_redis, doc, age_s, fresh):
    redis = real_market_stream_redis
    await _seed_history(redis, [_candle(0)])
    clock = {"now": datetime.now(timezone.utc)}
    _pipeline, consumer, _seen = _build(redis, clock)
    stamp = (clock["now"] - timedelta(seconds=age_s)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123+00:00"
    await redis.set(f"{NS}:health", doc % stamp if "%s" in doc else doc)
    assert await consumer._producer_health_fresh(clock["now"]) is fresh
