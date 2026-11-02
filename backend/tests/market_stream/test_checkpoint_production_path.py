"""Production-path reproduction (C-107): steady closes through the REAL
pipeline chunk path must engage the incremental fast path.

Unlike the differential (which builds (candle, histories) pairs by hand),
this drives StreamCandlePipeline._queue_checkpoints all the way down to
CandleCheckpointStore.save_checkpoints with a real CandleStore, exactly how
the supervisor flushes: closes appended to the store, then the pending
latest flushed with the store's own window. At steady state the fast path
must prove (incremental > 0) instead of diverting every flush.
"""

import json
from pathlib import Path
import shutil
import socket
import subprocess
import time

import pytest

BASE = 1_750_000_000 // 60 * 60


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def redis_server():
    binary = shutil.which("redis-server")
    if binary is None:
        pytest.skip("SKIP production-path repro: no redis-server on PATH")
    port = _free_port()
    proc = subprocess.Popen(
        [binary, "--port", str(port), "--save", "", "--appendonly", "no"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        import redis as redis_lib

        client = redis_lib.Redis(host="127.0.0.1", port=port, decode_responses=True)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if client.ping():
                    break
            except Exception:
                time.sleep(0.05)
        else:
            raise RuntimeError("redis-server did not answer PING")
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _candle(start, close="100.0", product="PROD-USD"):
    from decimal import Decimal

    from app.market_stream.models import ClosedCandle

    close_d = Decimal(close)
    return ClosedCandle(
        product_id=product,
        timeframe="ONE_MINUTE",
        start=start,
        open=close_d,
        high=close_d * Decimal("1.01"),
        low=close_d * Decimal("0.99"),
        close=close_d,
        volume=Decimal("7.0"),
        trade_count=3,
    )


async def test_steady_closes_engage_incremental_through_pipeline(redis_server, monkeypatch):
    """Prod publication pattern: a 1m close per tick, queued and flushed
    through the real chunk path. After warmup the fast path must take the
    steady appends (incremental > 0, zero heals)."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore
    from app.market_stream.pipeline import StreamCandlePipeline

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        pipeline = StreamCandlePipeline(redis=client, checkpoint_store=store)
        series = ("PROD-USD", "ONE_MINUTE")
        pipeline.store.set_requirement(*series, 1460)
        capacity = pipeline.store.capacity(*series)
        assert capacity >= 1460
        store.set_history_capacities({series: capacity})
        for tick in range(30):
            candle = _candle(BASE + tick * 60, f"{100 + (tick % 5)}.0")
            assert pipeline.store.append(candle) is not None
            pipeline._queue_checkpoints([candle])
            await pipeline.flush_checkpoints()
        telemetry = store.incremental_telemetry()
        assert telemetry["incremental"] > 0, f"steady closes never engaged: {telemetry}"
        assert telemetry["healed"] == 0, f"steady closes healed: {telemetry}"
    finally:
        await client.aclose()


async def test_batched_closes_catch_up_incremental_through_pipeline(redis_server, monkeypatch):
    """Prod supervisor pattern (C-107): several closes land in the store per
    checkpoint flush, so each flush jumps lag>=2 past the last attested tail.
    The catch-up path must engage (incremental > 0, zero heals, zero new
    diverts) and the stored end state must equal the legacy full-send
    (contiguous retained run + checkpoint key on the last payload)."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore
    from app.market_stream.pipeline import StreamCandlePipeline

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        pipeline = StreamCandlePipeline(redis=client, checkpoint_store=store)
        series = ("LAG-USD", "ONE_MINUTE")
        pipeline.store.set_requirement(*series, 1460)
        capacity = pipeline.store.capacity(*series)
        assert capacity >= 1460
        store.set_history_capacities({series: capacity})
        # Warmup: lockstep flushes prime the descriptor + side key.
        tick = 0
        for _ in range(5):
            candle = _candle(BASE + tick * 60, f"{100 + (tick % 5)}.0", "LAG-USD")
            assert pipeline.store.append(candle) is not None
            pipeline._queue_checkpoints([candle])
            await pipeline.flush_checkpoints()
            tick += 1
        before = store.incremental_telemetry()
        assert before["incremental"] > 0, f"warmup never engaged: {before}"
        # Lag phase: 3 closes per single flush (only the latest is queued,
        # exactly like the supervisor batching that diverted in prod).
        rounds = 6
        per_round = 3
        for _ in range(rounds):
            batch = []
            for _ in range(per_round):
                candle = _candle(BASE + tick * 60, f"{100 + (tick % 5)}.0", "LAG-USD")
                assert pipeline.store.append(candle) is not None
                batch.append(candle)
                tick += 1
            pipeline._queue_checkpoints(batch)
            await pipeline.flush_checkpoints()
        telemetry = store.incremental_telemetry()
        assert telemetry["incremental"] - before["incremental"] > 0, (
            f"batched closes never engaged catch-up: {telemetry}"
        )
        assert telemetry["healed"] == before["healed"], f"batched closes healed: {telemetry}"
        assert telemetry["diverted"] == before["diverted"], (
            f"batched closes diverted: {telemetry}"
        )
        # Legacy end state: the stored list is the contiguous retained run
        # and the checkpoint key holds the last payload.
        history_key = store.history_key(*series)
        stored = await client.lrange(history_key, 0, -1)
        retained = pipeline.store.get_history(*series)
        assert len(stored) == len(retained) == 5 + rounds * per_round
        from app.market_stream.checkpoint import _encode_candle

        assert stored == [_encode_candle(c) for c in retained]
        checkpoint_raw = await client.get(store.checkpoint_key(*series))
        assert checkpoint_raw == _encode_candle(retained[-1])
    finally:
        await client.aclose()


async def test_mixed_lag_at_capacity_engages_incremental(redis_server, monkeypatch):
    """C-115 regression: the supervisor pattern AT CAPACITY (steady-state
    prod: every series full). Mixed lag 1-4 flushes must engage (shapes 1/3
    for lag 1, catch-up 5 above) with zero heals and zero new diverts, and
    the stored end state must equal the legacy full-send. Fails pre-fix: the
    full-window token needed hlen + lag - 2 mirror entries, unretainable at
    cap, so every lag>=2 flush diverted shape_none."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore
    from app.market_stream.pipeline import StreamCandlePipeline

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        pipeline = StreamCandlePipeline(redis=client, checkpoint_store=store)
        series = ("CAP-USD", "ONE_MINUTE")
        pipeline.store.set_requirement(*series, 12)
        capacity = pipeline.store.capacity(*series)
        store.set_history_capacities({series: capacity})
        # Catch-up needs K token entries retained past the lag.
        assert capacity - checkpoint_module._TOKEN_SUFFIX_LEN >= 4
        tick = 0

        async def flush_closes(count):
            nonlocal tick
            batch = []
            for _ in range(count):
                candle = _candle(BASE + tick * 60, f"{100 + (tick % 5)}.0", "CAP-USD")
                assert pipeline.store.append(candle) is not None
                batch.append(candle)
                tick += 1
            pipeline._queue_checkpoints(batch)
            await pipeline.flush_checkpoints()

        # Prime past capacity with lockstep flushes (cold divert, then incr).
        await flush_closes(1)
        primed = store.incremental_telemetry()
        for _ in range(capacity):
            await flush_closes(1)
        steady = store.incremental_telemetry()
        assert steady["incremental"] - primed["incremental"] == capacity, steady
        assert steady["diverted"] == primed["diverted"], steady
        # Mixed lag 1-4 at capacity: every flush must engage.
        rounds = 4 * capacity
        for round in range(rounds):
            await flush_closes(round % 4 + 1)
        telemetry = store.incremental_telemetry()
        assert telemetry["incremental"] - steady["incremental"] == rounds, telemetry
        assert telemetry["diverted"] == steady["diverted"], telemetry
        assert telemetry["healed"] == steady["healed"], telemetry
        assert telemetry["forced"] == steady["forced"], telemetry
        history_key = store.history_key(*series)
        stored = await client.lrange(history_key, 0, -1)
        retained = pipeline.store.get_history(*series)
        assert len(stored) == len(retained) == capacity
        from app.market_stream.checkpoint import _encode_candle

        assert stored == [_encode_candle(c) for c in retained]
        checkpoint_raw = await client.get(store.checkpoint_key(*series))
        assert checkpoint_raw == _encode_candle(retained[-1])
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("shape", "capacity", "retained_pre"),
    ((1, 101, 16), (3, 100, 98), (4, 100, 15)),
    ids=("append-suffix", "slide-retains-geometry", "amend-suffix"),
)
async def test_partial_restored_history_uses_minimum_safe_shape_window(
    redis_server, monkeypatch, shape, capacity, retained_pre,
):
    """A restored mirror may retain only a suffix, while Redis still has the
    attested full list. Each descriptor shape should use only the caller data
    needed for its token and next geometry; Lua validates Redis before write.
    Shape 3 retains hlen-2 entries so its old third candle remains available.
    """
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        series = (f"PARTIAL-{shape}-USD", "ONE_MINUTE")
        store.set_history_capacities({series: capacity})
        prior = [
            _candle(BASE + i * 60, f"{100 + i % 7}.0", series[0])
            for i in range(100)
        ]
        await store.save_checkpoints((prior[-1],), histories={series: tuple(prior[:-1])})
        assert len(await store.load_history(*series, capacity=capacity)) == len(prior)
        before = store.incremental_telemetry()

        if shape == 4:
            latest = _candle(prior[-1].start, "107.5", series[0])
            expected = [*prior[:-1], latest]
            pre = prior[-16:-1]
        else:
            latest = _candle(prior[-1].start + 60, "108.0", series[0])
            expected = [*prior, latest] if shape == 1 else [*prior[1:], latest]
            pre = prior[-retained_pre:]
        supplied_history = (*pre, latest)
        assert len(supplied_history) - 1 == retained_pre

        await store.save_checkpoints((latest,), histories={series: supplied_history})

        after = store.incremental_telemetry()
        assert after["incremental"] == before["incremental"] + 1, after
        assert after["diverted"] == before["diverted"], after
        assert after["divert_reasons"]["prior_none"] == before["divert_reasons"]["prior_none"], after
        stored = await client.lrange(store.history_key(*series), 0, -1)
        assert stored == [_encode_candle(candle) for candle in expected]
        assert await client.get(store.checkpoint_key(*series)) == _encode_candle(latest)
    finally:
        await client.aclose()


async def test_sparse_shape4_amendment_stays_incremental(redis_server, monkeypatch):
    """A missing interval before the tail does not invalidate the suffix
    token: shape 4 attests the stored bytes in Lua, not timestamp adjacency."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        series = ("SPARSE-AMEND-USD", "ONE_MINUTE")
        capacity = 100
        store.set_history_capacities({series: capacity})
        starts = [BASE + i * 60 for i in range(capacity)]
        starts[-2:] = [starts[-3] + 60, starts[-3] + 180]
        prior = [_candle(start, f"{100 + i % 7}.0", series[0]) for i, start in enumerate(starts)]
        await store.save_checkpoints((prior[-1],), histories={series: tuple(prior[:-1])})
        before = store.incremental_telemetry()

        amended = _candle(prior[-1].start, "107.5", series[0])
        supplied = (*prior[-16:-1], amended)
        await store.save_checkpoints((amended,), histories={series: supplied})

        after = store.incremental_telemetry()
        assert after["incremental"] == before["incremental"] + 1, after
        assert after["divert_reasons"]["prior_none"] == before["divert_reasons"]["prior_none"], after
        stored = await client.lrange(store.history_key(*series), 0, -1)
        expected = [*prior[:-1], amended]
        assert stored == [_encode_candle(candle) for candle in expected]
    finally:
        await client.aclose()


async def test_sparse_shape5_catch_up_stays_incremental(redis_server, monkeypatch):
    """Shape 5 counts retained closes after the attested tail, not elapsed
    minute buckets. Sparse but ordered missed closes must preserve the Redis
    list and advance the descriptor without a full-history heal."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        series = ("SPARSE-CATCHUP-USD", "ONE_MINUTE")
        capacity = 24
        store.set_history_capacities({series: capacity})

        initial = tuple(_candle(BASE + i * 60, f"{100 + i % 7}.0", series[0]) for i in range(capacity))
        await store.save_checkpoints((initial[-1],), histories={series: initial})
        before = store.incremental_telemetry()

        # Five time buckets elapse, but only two candles closed and were
        # retained before this flush. Shape 5 must append those two plus the
        # incoming close (three actual rows), preserving the sparse timeline.
        missed = (
            _candle(initial[-1].start + 120, "111.0", series[0]),
            _candle(initial[-1].start + 240, "112.0", series[0]),
        )
        latest = _candle(initial[-1].start + 300, "113.0", series[0])
        # The in-memory ring has already evicted the three oldest entries to
        # stay at capacity while Redis still holds the previous full window.
        supplied = (*initial[3:], *missed, latest)
        await store.save_checkpoints((latest,), histories={series: supplied})

        after = store.incremental_telemetry()
        assert after["prior_none_by_shape"]["5"] == before["prior_none_by_shape"]["5"], after
        assert after["incremental"] == before["incremental"] + 1, after
        assert after["divert_reasons"]["prior_none"] == before["divert_reasons"]["prior_none"], after
        expected = (*initial[3:], *missed, latest)
        assert len(expected) == capacity
        stored = await client.lrange(store.history_key(*series), 0, -1)
        assert stored == [_encode_candle(candle) for candle in expected]
        assert await client.get(store.checkpoint_key(*series)) == _encode_candle(latest)

        desc = store._flush_desc[series]
        assert (desc.hlen, desc.head, desc.second, desc.tail) == (
            len(expected), expected[0].start, expected[1].start, latest.start,
        )

        elapsed_series = ("ELAPSED-SPARSE-CATCHUP-USD", "ONE_MINUTE")
        store.set_history_capacities({elapsed_series: capacity})
        elapsed_initial = tuple(
            _candle(BASE + i * 60, f"{100 + i % 7}.0", elapsed_series[0])
            for i in range(capacity)
        )
        await store.save_checkpoints(
            (elapsed_initial[-1],), histories={elapsed_series: elapsed_initial},
        )
        elapsed_before = store.incremental_telemetry()
        # Nine buckets elapsed, but only one candle was retained. The
        # actual append size is two, within cap - token suffix (8).
        elapsed_missed = _candle(elapsed_initial[-1].start + 8 * 60, "111.0", elapsed_series[0])
        elapsed_latest = _candle(elapsed_initial[-1].start + 9 * 60, "112.0", elapsed_series[0])
        elapsed_expected = (*elapsed_initial[2:], elapsed_missed, elapsed_latest)
        await store.save_checkpoints(
            (elapsed_latest,), histories={elapsed_series: elapsed_expected},
        )
        elapsed_after = store.incremental_telemetry()
        assert elapsed_after["prior_none_by_shape"]["5"] == elapsed_before["prior_none_by_shape"]["5"], elapsed_after
        assert elapsed_after["incremental"] == elapsed_before["incremental"] + 1, elapsed_after
        assert await client.lrange(store.history_key(*elapsed_series), 0, -1) == [
            _encode_candle(candle) for candle in elapsed_expected
        ]
        elapsed_desc = store._flush_desc[elapsed_series]
        assert (elapsed_desc.hlen, elapsed_desc.head, elapsed_desc.second, elapsed_desc.tail) == (
            capacity, elapsed_expected[0].start, elapsed_expected[1].start, elapsed_latest.start,
        )

        unordered_series = ("UNORDERED-CATCHUP-USD", "ONE_MINUTE")
        store.set_history_capacities({series: capacity, unordered_series: 100})
        unordered_initial = tuple(
            _candle(BASE + i * 60, f"{100 + i % 5}.0", unordered_series[0]) for i in range(20)
        )
        await store.save_checkpoints(
            (unordered_initial[-1],), histories={unordered_series: unordered_initial},
        )
        unordered_before = store.incremental_telemetry()
        unordered_missed = (
            _candle(unordered_initial[-1].start + 120, "111.0", unordered_series[0]),
            _candle(unordered_initial[-1].start + 60, "112.0", unordered_series[0]),
        )
        unordered_latest = _candle(unordered_initial[-1].start + 180, "113.0", unordered_series[0])
        unordered_history = (*unordered_initial, *unordered_missed, unordered_latest)
        await store.save_checkpoints(
            (unordered_latest,), histories={unordered_series: unordered_history},
        )
        unordered_after = store.incremental_telemetry()
        assert unordered_after["prior_none_by_shape"]["5"] == (
            unordered_before["prior_none_by_shape"]["5"] + 1
        ), unordered_after
        assert unordered_after["incremental"] == unordered_before["incremental"], unordered_after
        assert await client.lrange(store.history_key(*unordered_series), 0, -1) == [
            _encode_candle(candle) for candle in sorted(unordered_history, key=lambda item: item.start)
        ]

        with pytest.raises(ValueError, match="checkpoint history does not match its latest candle"):
            future = _candle(unordered_latest.start + 60, "114.0", unordered_series[0])
            await store.save_checkpoints(
                (unordered_latest,), histories={unordered_series: (*unordered_history, future)},
            )
    finally:
        await client.aclose()


async def test_shape5_heals_corrupt_row_that_becomes_new_head(redis_server, monkeypatch):
    """Shape 5 must decline before mutation when a row outside the old
    suffix hash becomes the new retained head and its bytes differ from the
    trusted CandleStore snapshot."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.candle_store import CandleStore
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        series = ("SHAPE5-CORRUPT-EDGE-USD", "ONE_MINUTE")
        capacity = 24
        candle_store = CandleStore(safety_margin=0, max_history_candles=capacity)
        candle_store.set_requirement(*series, lookback=capacity)
        checkpoint_store = CandleCheckpointStore(redis=client)
        checkpoint_store.set_history_capacities({series: capacity})
        initial = tuple(
            _candle(BASE + index * 60, f"{100 + index % 7}.0", series[0])
            for index in range(capacity)
        )
        candle_store.replace_history(initial)
        await checkpoint_store.save_checkpoints(
            (initial[-1],), histories={series: initial},
        )

        history_key = checkpoint_store.history_key(*series)
        # Index 2 is outside the previous 16-candle suffix hash. A two-close
        # catch-up trims indices 0 and 1, making this corrupted row the new
        # retained head. Keep its aligned start so a start-only probe misses it.
        corrupt = _candle(initial[2].start, "999.0", series[0])
        await client.lset(history_key, 2, _encode_candle(corrupt))
        assert await client.get(checkpoint_store._side_key(history_key)) is not None

        missed = _candle(initial[-1].start + 120, "111.0", series[0])
        latest = _candle(initial[-1].start + 180, "112.0", series[0])
        assert candle_store.append(missed)
        assert candle_store.append(latest)
        before = checkpoint_store.incremental_telemetry()

        await checkpoint_store._save_checkpoints_from_store((latest,), candle_store)

        after = checkpoint_store.incremental_telemetry()
        assert after["incremental"] == before["incremental"], after
        assert after["healed"] == before["healed"] + 1, after
        expected = candle_store.get_history(*series)
        assert await client.lrange(history_key, 0, -1) == [
            _encode_candle(candle) for candle in expected
        ]
        descriptor = checkpoint_store._flush_desc[series]
        assert (descriptor.head, descriptor.second, descriptor.tail) == (
            expected[0].start, expected[1].start, expected[-1].start,
        )
    finally:
        await client.aclose()


async def test_shape5_without_descriptor_tail_diverts(redis_server, monkeypatch):
    """A singleton descriptor whose tail is absent from the supplied
    preimage cannot attest a shape-5 append, even when the token is empty."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        series = ("MISSING-TAIL-CATCHUP-USD", "ONE_MINUTE")
        store.set_history_capacities({series: 100})
        previous = _candle(BASE, "100.0", series[0])
        await store.save_checkpoints((previous,), histories={series: (previous,)})
        before = store.incremental_telemetry()
        assert store._flush_desc[series].hlen == 1

        unanchored = _candle(previous.start + 60, "100.5", series[0])
        latest = _candle(previous.start + 120, "101.0", series[0])
        await store.save_checkpoints((latest,), histories={series: (unanchored, latest)})

        after = store.incremental_telemetry()
        assert after["prior_none_by_shape"]["5"] == before["prior_none_by_shape"]["5"] + 1, after
        assert after["incremental"] == before["incremental"], after
        assert await client.lrange(store.history_key(*series), 0, -1) == [
            _encode_candle(previous), _encode_candle(unanchored), _encode_candle(latest),
        ]
        assert store._flush_desc[series].tail == latest.start
    finally:
        await client.aclose()


async def test_shape5_unordered_pre_anchor_window_diverts(redis_server, monkeypatch):
    """Shape 5 must not accept a matching tail suffix if an unordered row
    before that tail would corrupt the advanced head/second descriptor."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        series = ("UNORDERED-PRE-ANCHOR-USD", "ONE_MINUTE")
        capacity = 100
        store.set_history_capacities({series: capacity})
        initial = tuple(_candle(BASE + i * 60, f"{100 + i % 5}.0", series[0]) for i in range(20))
        await store.save_checkpoints((initial[-1],), histories={series: initial})
        before = store.incremental_telemetry()

        # The 16 rows at and before the attested tail are unchanged, so the
        # old suffix token still matches. The first two pre-anchor rows swap,
        # however, and the resulting full retained window is not ordered.
        reordered = (initial[1], initial[0], *initial[2:])
        missed = _candle(initial[-1].start + 120, "111.0", series[0])
        latest = _candle(initial[-1].start + 180, "112.0", series[0])
        supplied = (*reordered, missed, latest)
        await store.save_checkpoints((latest,), histories={series: supplied})

        after = store.incremental_telemetry()
        assert after["prior_none_by_shape"]["5"] == before["prior_none_by_shape"]["5"] + 1, after
        assert after["incremental"] == before["incremental"], after
        expected = sorted(supplied, key=lambda item: item.start)
        assert await client.lrange(store.history_key(*series), 0, -1) == [
            _encode_candle(candle) for candle in expected
        ]
        desc = store._flush_desc[series]
        assert (desc.head, desc.second, desc.tail) == (
            expected[0].start, expected[1].start, expected[-1].start,
        )
    finally:
        await client.aclose()


@pytest.mark.parametrize("vector", json.loads(
    (Path(__file__).resolve().parents[3] / "parity/stream/shape5_interior_order_vectors.json").read_text()
), ids=lambda vector: vector["name"])
async def test_shape5_shared_interior_order_vectors_divert_and_heal(redis_server, monkeypatch, vector):
    """Python and Rust exercise the same unordered retained-window vectors."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore, _encode_candle

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        series = ("SHARED-SHAPE5-USD", "ONE_MINUTE")
        store.set_history_capacities({series: vector["capacity"]})
        initial = [_candle(BASE + i * 60, "100.0", series[0]) for i in range(vector["initial_count"])]
        await store.save_checkpoints((initial[-1],), histories={series: tuple(initial)})
        before = store.incremental_telemetry()
        tail = initial[-1].start
        reordered = initial.copy()
        left, right = vector["swap"]
        reordered[left], reordered[right] = reordered[right], reordered[left]
        supplied = reordered[vector["trim"]:] + [
            _candle(tail + offset * 60, "100.0", series[0]) for offset in vector["missed_offsets"]
        ]
        latest = _candle(tail + vector["latest_offset"] * 60, "100.0", series[0])
        supplied.append(latest)
        await store.save_checkpoints((latest,), histories={series: tuple(supplied)})
        after = store.incremental_telemetry()
        assert after["incremental"] - before["incremental"] == vector["incremental"]
        assert after["prior_none_by_shape"]["5"] - before["prior_none_by_shape"]["5"] == vector["fallback"]
        expected = sorted(supplied, key=lambda item: item.start)
        assert await client.lrange(store.history_key(*series), 0, -1) == [
            _encode_candle(candle) for candle in expected
        ]
        desc = store._flush_desc[series]
        assert (desc.head, desc.second, desc.tail) == (
            expected[0].start, expected[1].start, expected[-1].start,
        )
    finally:
        await client.aclose()


async def test_per_path_timers_split_incremental_and_full(redis_server, monkeypatch):
    """Labeled per-path timers (T-checkpoint-instrumentation): steady
    incremental closes record only incr time; a cold full-send records
    only full time. Additive keys; legacy eval_usec_total untouched."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore
    from app.market_stream.pipeline import StreamCandlePipeline

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        pipeline = StreamCandlePipeline(redis=client, checkpoint_store=store)
        series = ("PROD-USD", "ONE_MINUTE")
        pipeline.store.set_requirement(*series, 1460)
        capacity = pipeline.store.capacity(*series)
        store.set_history_capacities({series: capacity})
        seed = tuple(_candle(BASE + tick * 60, "100.0") for tick in range(5))
        await store.save_checkpoints((seed[-1],), histories={series: seed})
        cold = store.incremental_telemetry()
        assert cold["eval_usec_full_count"] > 0, cold
        assert cold["eval_usec_incr_count"] == 0, cold
        for tick in range(5, 35):
            candle = _candle(BASE + tick * 60, "100.0")
            assert pipeline.store.append(candle) is not None
            pipeline._queue_checkpoints([candle])
            await pipeline.flush_checkpoints()
        steady = store.incremental_telemetry()
        assert steady["eval_usec_incr_count"] > cold["eval_usec_incr_count"], steady
        assert steady["eval_usec_incr_total"] >= steady["eval_usec_incr_count"], steady
        # Steady closes may divert (fallback path) without healing; both
        # paths must stay self-consistent and sum within the legacy total.
        assert steady["eval_usec_full_total"] >= steady["eval_usec_full_count"], steady
        assert (
            steady["eval_usec_incr_total"] + steady["eval_usec_full_total"]
            <= steady["eval_usec_total"]
        ), steady
    finally:
        await client.aclose()


def test_record_path_usec_attributes_and_skips_sets():
    """Pure unit test for the attribution helper: per-op amortized split,
    SET ops excluded, empty batch safe."""
    from app.market_stream.checkpoint import CandleCheckpointStore

    store = CandleCheckpointStore.__new__(CandleCheckpointStore)
    store._incr = {
        "eval_usec_incr_total": 0, "eval_usec_incr_count": 0,
        "eval_usec_full_total": 0, "eval_usec_full_count": 0,
    }
    store._record_path_usec(["incr", "incr", "full", "set"], 100)
    assert store._incr["eval_usec_incr_total"] == 50
    assert store._incr["eval_usec_incr_count"] == 2
    assert store._incr["eval_usec_full_total"] == 25
    assert store._incr["eval_usec_full_count"] == 1
    store._record_path_usec([], 100)
    assert store._incr["eval_usec_incr_count"] == 2
    assert store._incr["eval_usec_full_count"] == 1
