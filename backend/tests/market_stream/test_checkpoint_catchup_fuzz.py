"""Seeded catch-up fuzz at and below capacity (C-115/C-116).

Randomized supervisor pattern — mixed lag 1-4 flushes across 10
seed/capacity configs, each driven through the real pipeline chunk path.
Every flush must land the legacy end state (stored list == retained run,
checkpoint key == last payload) with zero heals and at most a cold-start
divert. Fails pre-suffix-token at cap (every lag>=2 flush diverted
shape_none); the suffix token keeps every config green.
"""

import random

import pytest

from tests.market_stream.test_checkpoint_production_path import BASE, _candle, redis_server  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("req", [6, 12])
async def test_fuzz_catchup_at_and_below_cap(redis_server, monkeypatch, seed, req):  # noqa: F811
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle
    from app.market_stream.pipeline import StreamCandlePipeline

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        pipeline = StreamCandlePipeline(redis=client, checkpoint_store=store)
        series = ("FZ-USD", "ONE_MINUTE")
        pipeline.store.set_requirement(*series, req)
        capacity = pipeline.store.capacity(*series)
        store.set_history_capacities({series: capacity})
        rng = random.Random(seed)
        tick = 0
        for _ in range(capacity * 4):
            count = rng.choice([1, 1, 2, 3, 4])
            batch = []
            for _ in range(count):
                candle = _candle(BASE + tick * 60, f"{100 + (tick % 7)}.0", "FZ-USD")
                assert pipeline.store.append(candle) is not None
                batch.append(candle)
                tick += 1
            pipeline._queue_checkpoints(batch)
            await pipeline.flush_checkpoints()
            stored = await client.lrange(store.history_key(*series), 0, -1)
            retained = pipeline.store.get_history(*series)
            assert stored == [_encode_candle(c) for c in retained], (seed, req, tick)
            assert await client.get(store.checkpoint_key(*series)) == _encode_candle(batch[-1])
        telemetry = store.incremental_telemetry()
        assert telemetry["healed"] == 0, telemetry
        assert telemetry["diverted"] <= 2, telemetry
    finally:
        await client.aclose()
