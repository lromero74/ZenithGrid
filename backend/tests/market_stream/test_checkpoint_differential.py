"""Seeded differential: incremental fast path vs legacy full-send (P1c gate).

Drives the REAL CandleCheckpointStore twice over identical pseudo-random op
sequences — once with the kill switch OFF (pure legacy) snapshotting end
state per op, once with it ON — and requires identical end state after every
op: the history list AND the checkpoint key. The legacy store never adopts
(no heal pass with the switch off), so phase 1 is a clean reference.
Stored-side faults are covered separately (test_faults_converge_...): byte
corruption outside retained coverage is unhealable by design (the legacy
union preserves stored-only starts), an event prod cannot produce under the
single writer, so it stays out of the strict gate.

Skips with a message when redis-server is missing (same pattern as the Rust
try_start_redis).
"""

import random
import shutil
import socket
import subprocess
import time

import pytest

SERIES = [("DIFF-USD", "ONE_MINUTE"), ("DIFF2-USD", "ONE_MINUTE")]
CAPACITIES = {("DIFF-USD", "ONE_MINUTE"): 64, ("DIFF2-USD", "ONE_MINUTE"): 3}
BASE = 1_700_000_000 // 60 * 60
N_OPS = 3000


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def redis_server():
    binary = shutil.which("redis-server")
    if binary is None:
        pytest.skip("SKIP checkpoint differential: no redis-server on PATH")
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


def _candle(start, close="100.0", product="DIFF-USD"):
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


def _op_sequence(rng, n):
    """Append-heavy with resends, amendments, gaps, and thin retained
    windows. Stale redeliveries are deliberately absent: the builder raises
    PublishedCandleConflict on conflicting stale closes (ignores identical
    ones), so a stale candle never reaches the checkpoint layer and never
    pollutes the retained window."""
    ops = []
    starts = {product: BASE for product, _ in SERIES}
    closes = {}
    for _ in range(n):
        product = rng.choice([p for p, _ in SERIES])
        roll = rng.random()
        if roll < 0.68:
            starts[product] += 60
            ops.append(("append", product, starts[product], f"{100 + rng.random() * 5:.1f}"))
        elif roll < 0.75:
            ops.append(("resend", product, starts[product], closes.get(product, "100.0")))
        elif roll < 0.83:
            ops.append(("amend", product, starts[product], f"{200 + rng.random() * 5:.1f}"))
        elif roll < 0.88:
            starts[product] += 60 * rng.randint(2, 5)
            ops.append(("append", product, starts[product], "100.0"))
        elif roll < 0.91:
            starts[product] += 60
            ops.append(("thin", product, starts[product], f"{100 + rng.random() * 5:.1f}"))
        else:
            starts[product] += 60
            ops.append(("append", product, starts[product], f"{100 + rng.random() * 5:.1f}"))
        if ops[-1][0] in ("append", "amend", "thin"):
            closes[product] = ops[-1][3]
    return ops


def _retained(windows, series, capacity, candle_start, thin=False):
    """The contemporary window: starts at or before the flushed candle (a
    stale redelivery carries its contemporary window, never newer entries —
    the store rejects those, as it should)."""
    ordered = sorted((start, candle) for start, candle in windows[series[0]].items() if start <= candle_start)
    if thin:
        ordered = ordered[-2:]
    else:
        ordered = ordered[-capacity:]
    return tuple(candle for _, candle in ordered)


async def _phase(redis_port, ops, *, incremental, monkeypatch):
    """Run every op through a fresh real store; snapshot (list, checkpoint,
    max-hlen) per op. Returns the snapshots plus the store telemetry."""
    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1" if incremental else "0")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    client = redis_async.Redis(host="127.0.0.1", port=redis_port, decode_responses=True)
    try:
        await client.flushall()
        store = CandleCheckpointStore(redis=client)
        store.set_history_capacities(dict(CAPACITIES))
        windows: dict[str, dict[int, object]] = {product: {} for product, _ in SERIES}
        snapshots = []
        for op in ops:
            kind = op[0]
            _, product, start, close = op
            series = (product, "ONE_MINUTE")
            capacity = CAPACITIES[series]
            candle = _candle(start, close, product)
            windows[product][start] = candle
            while len(windows[product]) > capacity:
                del windows[product][min(windows[product])]
            history = _retained(windows, series, capacity, start, thin=(kind == "thin"))
            await store.save_checkpoints((candle,), histories={series: history})
            hkey = store.history_key(product, "ONE_MINUTE")
            ckey = store.checkpoint_key(product, "ONE_MINUTE")
            stored = await client.lrange(hkey, 0, -1)
            checkpoint = await client.get(ckey)
            desc = store._flush_desc.get(series)
            snapshots.append((stored, checkpoint, desc.hlen if desc else 0))
        return snapshots, store.incremental_telemetry()
    finally:
        await client.aclose()


async def test_incremental_matches_full_send_on_seeded_sequences(redis_server, monkeypatch):
    """Every op: identical list + checkpoint key in both phases, zero heals
    in the proving phase (faithful operation never declines)."""
    ops = _op_sequence(random.Random(20261002), N_OPS)
    assert len(ops) >= 3000
    legacy, _ = await _phase(redis_server, ops, incremental=False, monkeypatch=monkeypatch)
    proving, telemetry = await _phase(redis_server, ops, incremental=True, monkeypatch=monkeypatch)
    divergences = 0
    max_hlen: dict[str, int] = {}
    for index, (op, ref, got) in enumerate(zip(ops, legacy, proving)):
        ref_list, ref_checkpoint, _ = ref
        got_list, got_checkpoint, hlen = got
        max_hlen[op[1]] = max(max_hlen.get(op[1], 0), hlen)
        if list(got_list) != list(ref_list):
            divergences += 1
        assert got_checkpoint == ref_checkpoint, f"op {index} ({op[0]}): checkpoint"
        assert list(got_list) == list(ref_list), f"op {index} ({op[0]}): list"
    assert divergences == 0
    # Both capacities were reached (cap-crossing chains proved, not just
    # diverted past): the M-104 missing-test class.
    assert max_hlen.get("DIFF-USD", 0) >= CAPACITIES[("DIFF-USD", "ONE_MINUTE")]
    assert max_hlen.get("DIFF2-USD", 0) >= CAPACITIES[("DIFF2-USD", "ONE_MINUTE")]
    # Hit-rate gate: faithful operation proves every attempt — any decline
    # means the fast path collapsed (e.g. the old suffix-token bug: one
    # accept, then -1 forever).
    assert telemetry["healed"] == 0, f"healed={telemetry['healed']}"
    assert telemetry["incremental"] > 2000, f"incremental={telemetry['incremental']}"


async def test_faults_converge_through_decline_and_heal(redis_server, monkeypatch):
    """Probe-visible faults (missing/corrupt side key, trimmed list) cost
    exactly one full-send: the next flush declines, heals through the
    legacy merge, and lands the fault-free end state with a live
    descriptor. Descriptor amnesia diverts instead (never proves fiction).
    Interior byte-only faults are probe-invisible by design (C-103: the
    side key is an opaque token, not a content attestation) — the next
    forced heal's union restores the covered bytes, bounding the staleness."""
    import time

    import redis.asyncio as redis_async

    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import CandleCheckpointStore

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    series = ("DIFF-USD", "ONE_MINUTE")
    for fault in ("wipe", "del_side", "corrupt_side", "trim", "corrupt_mid", "corrupt_head"):
        client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
        try:
            await client.flushall()
            store = CandleCheckpointStore(redis=client)
            store.set_history_capacities({series: 11})
            candles = [_candle(BASE + i * 60, f"{100 + i}.0") for i in range(10)]
            for end in range(1, 10):
                await store.save_checkpoints((candles[end - 1],), histories={series: tuple(candles[:end])})
            hkey = store.history_key(*series)
            await _apply_fault(client, store, hkey, fault)
            before = store.incremental_telemetry()
            nxt = candles[9]
            await store.save_checkpoints((nxt,), histories={series: tuple(candles)})
            after = store.incremental_telemetry()
            if fault == "wipe":
                assert after["healed"] == before["healed"]
                assert after["diverted"] == before["diverted"] + 1
            elif fault in ("corrupt_mid", "corrupt_head"):
                # Probe-invisible: the flush accepts (side key and probes
                # agree); expire the forced cadence and the next flush's
                # union restores the covered bytes.
                assert after["healed"] == before["healed"], fault
                store._forced_next[series] = time.monotonic() - 1
                nxt2 = _candle(BASE + 10 * 60, "200.0")
                await store.save_checkpoints((nxt2,), histories={series: tuple(candles + [nxt2])})
                after = store.incremental_telemetry()
                assert after["forced"] == before["forced"] + 1, fault
            else:
                assert after["healed"] == before["healed"] + 1, fault
            desc = store._flush_desc.get(series)
            assert desc is not None, fault
            assert (await client.get(hkey + ":h")) == desc.digest, fault
            stored = await client.lrange(hkey, 0, -1)
            assert all('"c":"999.0"' not in raw for raw in stored), fault
        finally:
            await client.aclose()


async def _apply_fault(client, store, hkey, fault):
    import json

    if fault == "wipe":
        store._flush_desc.clear()
    elif fault == "del_side":
        await client.delete(hkey + ":h")
    elif fault == "corrupt_side":
        await client.set(hkey + ":h", "0" * 16)
    elif fault == "corrupt_mid":
        raw = await client.lindex(hkey, 1)
        payload = json.loads(raw)
        payload["c"] = "999.0"
        await client.lset(hkey, 1, json.dumps(payload, separators=(",", ":")))
    elif fault == "corrupt_head":
        raw = await client.lindex(hkey, 0)
        payload = json.loads(raw)
        payload["c"] = "999.0"
        await client.lset(hkey, 0, json.dumps(payload, separators=(",", ":")))
    elif fault == "trim":
        await client.ltrim(hkey, 1, -1)
    else:
        raise AssertionError(f"unknown fault {fault}")


async def _drain(client):
    await _maybe_await(client.flushall())


async def _maybe_await(value):
    import inspect

    if inspect.isawaitable(value):
        return await value
    return value


async def _as_list(value):
    value = await _maybe_await(value)
    return [v if isinstance(v, str) else v.decode("utf-8", "replace") for v in value]


async def _as_str(value):
    value = await _maybe_await(value)
    if value is None or isinstance(value, str):
        return value
    return value.decode("utf-8", "replace")


def test_side_key_never_valid_history_key():
    """C-101: no ':h' side key can be mistaken for a series. Neither product
    ids nor timeframes may contain ':', so a side key (three tail parts) never
    equals any history key (two tail parts) — and this fails loudly if the
    charset ever widens."""
    from app.market_stream.checkpoint import CandleCheckpointStore
    from app.market_stream.models import is_valid_product_id
    from app.utils.candle_utils import TIMEFRAME_MAP

    for timeframe in TIMEFRAME_MAP:
        assert ":" not in timeframe
    store = CandleCheckpointStore(redis=object())
    products = ["BTC-USD", "OMNI-USD", "A-1-B-2", "XMR-USD"]
    timeframes = list(TIMEFRAME_MAP)
    for product in products:
        assert is_valid_product_id(product)
        assert ":" not in product
    history_keys = {
        store.history_key(product, timeframe)
        for product in products
        for timeframe in timeframes
    }
    for product in products:
        for timeframe in timeframes:
            side = store.history_key(product, timeframe) + ":h"
            assert side not in history_keys


async def test_incremental_shape3_accepts_at_width_1460(redis_server):
    """Server-side O(1) smoke at realistic width: 10 consecutive at-cap
    appends accept with the legacy return contract (len + 1)."""
    import redis.asyncio as redis_async

    from app.market_stream.checkpoint import (
        _SAVE_INCREMENTAL_LUA,
        _encode_candle,
        window_digest,
    )

    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        from app.market_stream.checkpoint import _SAVE_HISTORY_LUA

        await client.flushall()
        capacity, ttl = 1460, 86_400
        key, hkey = "cpu:k", "cpu:h"
        history = [_encode_candle(_candle(BASE + i * 60, f"{100 + (i % 7)}.0")) for i in range(capacity)]
        await client.eval(_SAVE_HISTORY_LUA, 2, key, hkey, capacity, ttl, history[-1], *history)
        await client.set(hkey + ":h", window_digest(history[1:]), ex=ttl)
        for i in range(capacity, capacity + 10):
            payload = _encode_candle(_candle(BASE + i * 60, f"{100 + (i % 7)}.0"))
            pre = history
            args = [
                "3", window_digest(pre[1:]), str(len(pre)), str(BASE + (i - capacity) * 60),
                str(BASE + (i - capacity) * 60 + 60), str(BASE + (i - 1) * 60),
                payload, window_digest(pre[2:] + [payload]), str(capacity), str(ttl),
            ]
            ret = await client.eval(_SAVE_INCREMENTAL_LUA, 2, key, hkey, *args)
            assert ret == len(pre) + 1
            history = (history + [payload])[-capacity:]
    finally:
        await client.aclose()


async def test_incremental_caller_cpu_within_budget(gc_paused):
    """C-102(3/4): caller-side per-flush CPU (shape decision + prior AND new
    token digests, exactly the store's at-cap shape-3 work, measured without
    I/O) stays under 1 ms/series at every width, with p50 under 200 usec
    across a mixed-width sample and the worst case under 25% of a full-send
    caller's encode cost.

    Timed with time.thread_time(): this thread's CPU time, so contention from
    other processes (which only delays the thread) cannot inflate a sample.
    The budgets are unchanged."""
    import time

    from app.market_stream.checkpoint import (
        FlushDescriptor,
        _encode_candle,
        decide_incremental_shape,
        window_digest,
    )

    entry = (
        '{"v":2,"s":1700000000,"o":"100.0","h":"101.000","l":"99.990",'
        '"c":"100.0","q":"7.0","n":3,"x":false,"xn":0,"xt":0}'
    )
    samples = []
    for width in (3, 64, 500, 1460):
        section = [entry] * width
        desc = FlushDescriptor(
            digest="d" * 16, hlen=width, head=0, second=60, tail=(width - 1) * 60, tail_raw="t",
        )
        for _ in range(20):
            tick = time.thread_time()
            shape = decide_incremental_shape(
                candle_start=width * 60, desc=desc, capacity=width, interval=60,
            )
            assert shape == 3
            window_digest(section[1:])
            window_digest(section[2:] + [entry])
            samples.append(time.thread_time() - tick)
    samples.sort()
    p50_usec = samples[len(samples) // 2] * 1_000_000
    max_usec = samples[-1] * 1_000_000
    assert max_usec <= 1000, f"caller {max_usec:.0f}usec over 1ms at width 1460"
    assert p50_usec <= 200, f"caller p50 {p50_usec:.0f}usec over 200"
    # Full-send caller cost at width 1460: encode every retained candle and
    # build the argument vector (warmed once: steady state is cache-hot for
    # retained candles, exactly like prod).
    _encode_candle(_candle(BASE, "100.0"))
    tick = time.thread_time()
    for _ in range(5):
        encoded = [_encode_candle(_candle(BASE + i * 60, f"{100 + (i % 7)}.0")) for i in range(1460)]
        tuple(encoded)
    full_usec = (time.thread_time() - tick) / 5 * 1_000_000
    assert max_usec <= 0.25 * full_usec, f"caller {max_usec:.0f}usec over 25% of full-send {full_usec:.0f}usec"


async def test_incremental_decline_heals_to_legacy_state(redis_server):
    """Missing/mismatched side key declines (-1, zero writes); the legacy
    heal lands the exact legacy end state (Rust collision-test equivalent:
    no ':h' confusion, divergence costs one full-send)."""
    import redis.asyncio as redis_async

    from app.market_stream.checkpoint import _encode_candle

    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        from app.market_stream.checkpoint import _SAVE_HISTORY_LUA, _SAVE_INCREMENTAL_LUA

        candle = _candle(BASE + 60)
        payload = _encode_candle(candle)
        prior = _encode_candle(_candle(BASE))
        key, hkey = "decl:k", "decl:h"
        await client.eval(_SAVE_HISTORY_LUA, 2, key, hkey, 10, 86_400, prior, prior)
        args = ["1", "deadbeefdeadbeef", "1", str(BASE), "", str(BASE), payload, "deadbeefdeadbeef", "10", "86_400"]
        ret = await client.eval(_SAVE_INCREMENTAL_LUA, 2, key, hkey, *args)
        assert ret == -1
        assert await _as_list(client.lrange(hkey, 0, -1)) == [prior]
        healed = await client.eval(_SAVE_HISTORY_LUA, 2, key, hkey, 10, 86_400, payload, prior, payload)
        assert await _as_list(client.lrange(hkey, 0, -1)) == [prior, payload]
        assert healed == 2
    finally:
        await client.aclose()


async def test_incremental_stale_checkpoint_declines(redis_server):
    """A stored checkpoint newer than the incoming candle declines (-1, zero
    writes): the incremental path never lets a lagging flush clobber a newer
    close, same stale guard as the legacy merge."""
    import redis.asyncio as redis_async

    from app.market_stream.checkpoint import _SAVE_HISTORY_LUA, _SAVE_INCREMENTAL_LUA, _encode_candle, window_digest

    client = redis_async.Redis(host="127.0.0.1", port=redis_server, decode_responses=True)
    try:
        await client.flushall()
        older = _encode_candle(_candle(BASE))
        tail = _encode_candle(_candle(BASE + 60))
        key, hkey = "stale:k", "stale:h"
        await client.eval(_SAVE_HISTORY_LUA, 2, key, hkey, 10, 86_400, tail, older, tail)
        # Simulate a newer close landing in the checkpoint key ahead of the
        # list; the side key attests the list as-is so only the stale guard
        # can decline the amendment below.
        await client.set(key, _encode_candle(_candle(BASE + 120)), ex=86_400)
        await client.set(hkey + ":h", window_digest([tail]), ex=86_400)
        amended = _encode_candle(_candle(BASE + 60, close="200.0"))
        args = [
            "4", window_digest([tail]), "2", str(BASE), "",
            str(BASE + 60), amended, window_digest([amended]), "10", "86_400",
        ]
        assert await client.eval(_SAVE_INCREMENTAL_LUA, 2, key, hkey, *args) == -1
        assert await _as_list(client.lrange(hkey, 0, -1)) == [older, tail]
    finally:
        await client.aclose()
