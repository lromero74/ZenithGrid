#!/usr/bin/env python3
"""Golden fixture for the Valkey candle checkpoint store
(market_stream/checkpoint.CandleCheckpointStore). Python is authoritative.

Replays a scripted op sequence against a throwaway redis-server and records the
full keyspace after every op, plus every load result. The Rust store replays
the same ops against its own throwaway server and must leave identical state.

    backend/venv/bin/python3 parity/stream/gen_checkpoint_golden.py
Writes parity/stream/checkpoint_golden.json.gz (needs redis-server on PATH).
"""

import asyncio
import gzip
import json
import random
import socket
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

import redis.asyncio as aioredis  # noqa: E402

from app.market_stream.checkpoint import CandleCheckpointStore, CheckpointError, _encode_candle  # noqa: E402
from app.market_stream.models import ClosedCandle  # noqa: E402
from app.utils.candle_utils import TIMEFRAME_MAP  # noqa: E402

PRICES = ["100.50", "100.5", "99.10", "101", "0.00012300", "0.0000001", "102.25", "98"]
SERIES = [("ETH-USD", "ONE_MINUTE"), ("BTC-USD", "FIVE_MINUTE"), ("SOL-USD", "ONE_HOUR"), ("DOGE-USD", "ONE_MINUTE")]
CAPACITIES = {("ETH-USD", "ONE_MINUTE"): 5, ("BTC-USD", "FIVE_MINUTE"): 3, ("SOL-USD", "ONE_HOUR"): 8}
TTL = 600
BASE = 1_790_006_400  # aligned to every timeframe used here

# Stored values a restore must survive: each either decodes or fails closed.
RAW_CASES = [
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":1,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4}',
    '{"v":3,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4}',
    '{"v":true,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4}',
    '{"v":2,"s":%d,"o":1,"h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":1,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":true,"xn":-1,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":true,"xn":1}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":"4","x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"abc","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"NaN","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1E-7","h":"2","l":"0.5","c":"1.5","q":"3.30","n":4,"x":true,"xn":1,"xt":3}',
    '{"v":2,"s":"%d","o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"-3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"0.9","l":"0.5","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"0","h":"2","l":"0","c":"1.5","q":"3","n":4,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":-1,"x":false,"xn":0,"xt":0}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":0,"x":true,"xn":4,"xt":3}',
    '{"v":2,"s":%d,"o":" 1.0 ","h":"2.00","l":"0.50","c":"1.5","q":"0E-8","n":0,"x":true,"xn":3,"xt":3}',
    '{"v":2,"s":%d,"o":"1","h":"2","l":"0.5","c":"1.5","q":"3","n":4.0,"x":false,"xn":0,"xt":0}',
    "not json %d",
    "[%d]",
]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_redis(tmp: str):
    port = free_port()
    proc = subprocess.Popen(
        ["redis-server", "--port", str(port), "--bind", "127.0.0.1", "--save", "", "--appendonly", "no",
         "--dir", tmp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
            return proc, port
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("redis-server did not start")


def candle(rng, product, tf, start, **over):
    o, h, lo, c = (Decimal(rng.choice(PRICES)) for _ in range(4))
    synth = rng.random() < 0.2
    return ClosedCandle(product_id=product, timeframe=tf, start=start, open=o, high=max(o, h, lo, c),
                        low=min(o, h, lo, c), close=c, volume=Decimal(rng.choice(["1", "0.5", "3.30", "0"])),
                        trade_count=0 if synth else rng.randint(1, 9), _synthetic=synth,
                        _synthetic_count=1 if synth else 0, _synthetic_total=3 if synth else 0, **over)


def candle_json(c: ClosedCandle) -> dict:
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def build_ops(rng):
    ops = [{"op": "capacities", "capacities": [[p, t, n] for (p, t), n in CAPACITIES.items()]}]
    latest = {s: BASE for s in SERIES}
    for _ in range(60):
        product, tf = rng.choice(SERIES)
        interval = TIMEFRAME_MAP[tf]
        roll = rng.random()
        if roll < 0.15:  # stale write: older than the stored latest
            start = latest[(product, tf)] - interval * rng.randint(1, 3)
        elif roll < 0.25:  # same-start rewrite (retry / replacement)
            start = latest[(product, tf)]
        else:
            start = latest[(product, tf)] + interval * rng.choice([1, 1, 1, 2])
            latest[(product, tf)] = start
        cap = CAPACITIES.get((product, tf))
        history = []
        if cap and rng.random() < 0.7:
            n = rng.randint(1, cap)
            history = [start - interval * k for k in sorted(rng.sample(range(0, cap + 2), n), reverse=True)]
        ops.append({"op": "save", "candles": [[product, tf, start]], "history": {f"{product}|{tf}": history}})
        if rng.random() < 0.1:  # multi-series batch
            other_p, other_tf = rng.choice(SERIES)
            ops[-1]["candles"].append([other_p, other_tf, latest[(other_p, other_tf)]])
        if rng.random() < 0.08:  # corrupt a stored history entry / checkpoint out of band
            p, t = rng.choice(SERIES)
            ops.append({"op": "raw_rpush", "key": f"zenith:market-stream:candle-history:{p}:{t}",
                        "value": rng.choice(RAW_CASES) % latest[(p, t)]})
    for p, t in SERIES:
        ops.append({"op": "load_checkpoint", "product_id": p, "timeframe": t})
        for cap in (1, 2, 5, 50):
            ops.append({"op": "load_history", "product_id": p, "timeframe": t, "capacity": cap})
    # Decode matrix: each raw value as a checkpoint and as a one-entry history.
    for i, raw in enumerate(RAW_CASES):
        product = f"RAW{i}-USD"
        value = raw % BASE
        ops.append({"op": "raw_set", "key": f"zenith:market-stream:candle:{product}:ONE_MINUTE", "value": value})
        ops.append({"op": "load_checkpoint", "product_id": product, "timeframe": "ONE_MINUTE"})
        ops.append({"op": "raw_rpush", "key": f"zenith:market-stream:candle-history:{product}:ONE_MINUTE",
                    "value": value})
        ops.append({"op": "load_history", "product_id": product, "timeframe": "ONE_MINUTE", "capacity": 3})
    # Misaligned start fails closed.
    ops.append({"op": "raw_set", "key": "zenith:market-stream:candle:ODD-USD:ONE_HOUR",
                "value": RAW_CASES[0] % (BASE + 60)})
    ops.append({"op": "load_checkpoint", "product_id": "ODD-USD", "timeframe": "ONE_HOUR"})
    return ops


async def dump(r) -> dict:
    out = {}
    for key in sorted(await r.keys("*")):
        # Suffix-token side keys (":h") hold per-language digests (blake2b here, FNV in
        # Rust) that can never match by design; the Rust dump filters them the same way.
        if key.endswith(":h"):
            continue
        kind = await r.type(key)
        ttl = await r.ttl(key)
        if kind == "string":
            out[key] = {"type": "string", "value": await r.get(key), "ttl": ttl}
        else:
            out[key] = {"type": kind, "value": await r.lrange(key, 0, -1), "ttl": ttl}
    return out


async def replay(port, ops, rng_seed):
    rng = random.Random(rng_seed)
    r = aioredis.Redis(host="127.0.0.1", port=port, decode_responses=True)
    store = CandleCheckpointStore(r, ttl_seconds=TTL)
    for op in ops:
        kind = op["op"]
        if kind == "capacities":
            store.set_history_capacities({(p, t): n for p, t, n in op["capacities"]})
        elif kind == "save":
            candles = [candle(rng, p, t, s) for p, t, s in op["candles"]]
            histories = {}
            for series, starts in op["history"].items():
                p, t = series.split("|")
                histories[(p, t)] = tuple(candle(rng, p, t, s) for s in starts)
            # The generator's own random candles are recorded so Rust saves the identical encodings.
            op["candles_encoded"] = [candle_json(c) for c in candles]
            op["history_encoded"] = {k: [_encode_candle(c) for c in v] for k, v in
                                     ((f"{p}|{t}", v) for (p, t), v in histories.items())}
            await store.save_checkpoints(candles, histories=histories)
            op["state"] = await dump(r)
        elif kind == "raw_set":
            await r.set(op["key"], op["value"])
        elif kind == "raw_rpush":
            await r.rpush(op["key"], op["value"])
        elif kind == "load_checkpoint":
            try:
                c = await store.load_checkpoint(op["product_id"], op["timeframe"])
                op["result"] = candle_json(c) if c else None
            except CheckpointError:
                op["error"] = True
        elif kind == "load_history":
            h = await store.load_history(op["product_id"], op["timeframe"], capacity=op["capacity"])
            op["result"] = [candle_json(c) for c in h]
    op_final = await dump(r)
    await r.aclose()
    return op_final


def main():
    ops = build_ops(random.Random(20260926))
    with tempfile.TemporaryDirectory() as tmp:
        proc, port = start_redis(tmp)
        try:
            final = asyncio.run(replay(port, ops, 7))
        finally:
            proc.terminate()
            proc.wait(timeout=10)
    golden = {"ttl_seconds": TTL, "ops": ops, "final": final}
    with gzip.open(HERE / "checkpoint_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(golden, separators=(",", ":")) + "\n")
    saves = [o for o in ops if o["op"] == "save"]
    loads = [o for o in ops if o["op"].startswith("load")]
    print(f"ops={len(ops)} saves={len(saves)} loads={len(loads)} "
          f"load_errors={sum('error' in o for o in loads)} keys={len(final)}")


if __name__ == "__main__":
    main()
