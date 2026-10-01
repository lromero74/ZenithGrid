#!/usr/bin/env python3
"""Golden fixture for the stream supervisor's per-source coverage guards:
subscription confirmation and sequence gaps (health.StreamHealthTracker), first
observation of uncovered products (source_subscriptions.begin_uncovered_observation),
snapshot and startup first-live minute quarantine and alternate-source
confirmation (supervisor_trade_gaps.StreamTradeGapMixin). Python is authoritative.

The harness replays supervisor_runtime._run_shard's call order against a
recording pipeline; the golden is the exact sequence of pipeline quarantine
calls (products/buckets and flags), which the Rust SourceGuard must reproduce.

    backend/venv/bin/python3 parity/stream/gen_source_guard_golden.py
Writes parity/stream/source_guard_golden.json.gz
"""

import asyncio
import gzip
import json
import random
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.coinbase_protocol import parse_coinbase_message  # noqa: E402
from app.market_stream.health import StreamHealthTracker  # noqa: E402
from app.market_stream.source_subscriptions import begin_uncovered_observation  # noqa: E402
from app.market_stream.supervisor_trade_gaps import StreamTradeGapMixin  # noqa: E402

T0 = datetime(2026, 9, 26, 12, 0, 5, tzinfo=timezone.utc)
PRODUCTS = ["ETH-USD", "BTC-USD", "SOL-USD", "ADA-USD"]


class RecordingPipeline:
    def __init__(self):
        self.calls = []

    async def begin_observation(self, products, *, observed_at, restart=False, planned_restart=False):
        self.calls.append(["begin_observation", sorted(products), bool(restart), bool(planned_restart)])

    async def quarantine_buckets(self, buckets, *, restart=False):
        self.calls.append(["quarantine_buckets", sorted(list(b) for b in buckets), bool(restart)])
        return 0

    async def quarantine_products(self, products, *, observed_at, reconnect_recovery=False):
        self.calls.append(["quarantine_products", sorted(products), bool(reconnect_recovery)])
        return 0


class Harness(StreamTradeGapMixin):
    """The supervisor state StreamTradeGapMixin and _run_shard use."""

    def __init__(self):
        self.health = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True, market_trade_sources=2)
        self.candle_pipeline = RecordingPipeline()
        self.acceptance_tracker = None
        self._source_first_live_trade_buckets = defaultdict(dict)
        self._source_live_trade_products = defaultdict(set)
        self._startup_first_live_products = set()
        self._startup_quarantined_acceptance_buckets = set()
        self._source_logical_products = {}
        self._active_websockets = {}
        self._snapshot_quarantine_buckets = set()
        self._transport_observed_products = set()
        self._ever_observed_products = set()

    def startup(self, products):
        self.health.register_products(products)
        self._startup_first_live_products = set(products)

    async def connect(self, key, products):
        shard, source = key
        self._source_live_trade_products[key].clear()
        self._source_first_live_trade_buckets[key].clear()
        self.health.record_connected(shard, len(products), source_id=source)
        self.health.record_subscription_requested(shard, tuple(products), source_id=source)
        await begin_uncovered_observation(
            connected_products=tuple(products), health=self.health, candle_pipeline=self.candle_pipeline,
            observed_products=self._transport_observed_products, ever_observed_products=self._ever_observed_products,
        )
        self._active_websockets[key] = object()
        self._source_logical_products[key] = set(products)

    async def message(self, key, raw, received_at) -> bool:
        """False when the source must reconnect (sequence gap)."""
        shard, source = key
        message = parse_coinbase_message(raw)
        await self.quarantine_uncovered_snapshot_buckets(message, source_key=key, observed_at=received_at)
        await self.quarantine_startup_first_live_buckets(message, source_key=key, observed_at=received_at)
        self.record_live_trade_observations(message, key)
        gaps = self.health.record_message(message, received_at=received_at, shard_id=shard, source_id=source)
        if gaps:
            uncovered = self.health.products_without_confirmation(gaps)
            if uncovered:
                self._transport_observed_products.difference_update(uncovered)
                await self.candle_pipeline.quarantine_products(uncovered, observed_at=received_at)
            return False
        return True

    async def disconnect(self, key, now):
        shard, source = key
        lost = self.health.record_disconnected(shard, source_id=source)
        self._active_websockets.pop(key, None)
        self._source_logical_products[key] = set()
        self._source_live_trade_products[key].clear()
        self._snapshot_quarantine_buckets = {b for b in self._snapshot_quarantine_buckets if b[0] != key}
        if lost:
            self._transport_observed_products.difference_update(lost)
            await self.candle_pipeline.quarantine_products(lost, observed_at=now, reconnect_recovery=True)


def frame(rng, channel, products, now, seq, snapshot=False):
    ts = now.isoformat()
    if channel == "market_trades":
        trades = []
        for p in products:
            for _ in range(rng.randint(1, 2)):
                back = rng.uniform(0, 70) if snapshot else rng.uniform(0, 1.5)
                trades.append({"product_id": p, "trade_id": str(rng.randint(1, 10**9)), "price": "10",
                               "size": "1", "side": "BUY", "time": (now - timedelta(seconds=back)).isoformat()})
        events = [{"type": "snapshot" if snapshot else "update", "trades": trades}]
    elif channel == "subscriptions":
        events = [{"subscriptions": {"market_trades": products, "heartbeats": ["heartbeats"]}}]
    else:
        events = [{"current_time": ts, "heartbeat_counter": seq}]
    return json.dumps({"channel": channel, "timestamp": ts, "sequence_num": seq, "events": events})


async def run_case(rng):
    h = Harness()
    shards = rng.choice([1, 2])
    sources = rng.choice([1, 2])
    products = rng.sample(PRODUCTS, rng.randint(2, 4))
    plan = {s: products[s::shards] for s in range(shards)}
    ops = []

    def op(record):
        record["calls"] = list(h.candle_pipeline.calls)
        h.candle_pipeline.calls.clear()
        ops.append(record)

    h.startup(products)
    op({"op": "startup", "products": sorted(products)})
    now = T0
    seq = {}
    live = {}
    for shard in range(shards):
        for source in range(sources):
            key = (shard, source)
            await h.connect(key, plan[shard])
            op({"op": "connect", "key": list(key), "products": plan[shard]})
            seq[key], live[key] = 0, True
    for _ in range(rng.randint(40, 160)):
        now += timedelta(seconds=rng.choice([0.2, 0.5, 1.0, 3.0, 11.0]))
        key = rng.choice(sorted(seq))
        if not live[key]:
            await h.connect(key, plan[key[0]])
            op({"op": "connect", "key": list(key), "products": plan[key[0]]})
            seq[key], live[key] = 0, True
            continue
        roll = rng.random()
        if roll < 0.04:
            await h.disconnect(key, now)
            op({"op": "disconnect", "key": list(key), "now": now.isoformat()})
            live[key] = False
            continue
        seq[key] += 1
        if roll < 0.08:
            seq[key] += rng.randint(1, 3)  # sequence gap
        elif roll < 0.1 and seq[key] > 2:
            seq[key] -= 2  # out of order
        subset = rng.sample(plan[key[0]], rng.randint(1, len(plan[key[0]])))
        channel = rng.choice(["market_trades"] * 5 + ["heartbeats", "subscriptions"])
        raw = frame(rng, channel, subset if channel != "subscriptions" else plan[key[0]], now, seq[key],
                    snapshot=channel == "market_trades" and rng.random() < 0.15)
        ok = await h.message(key, raw, now)
        op({"op": "message", "key": list(key), "raw": raw, "received_at": now.isoformat(), "ok": ok})
        if not ok:
            await h.disconnect(key, now)
            op({"op": "disconnect", "key": list(key), "now": now.isoformat()})
            live[key] = False
    return {"ops": ops}


def main():
    rng = random.Random(20260926)
    cases = [asyncio.run(run_case(rng)) for _ in range(200)]
    with gzip.open(HERE / "source_guard_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    calls = [c for case in cases for o in case["ops"] for c in o["calls"]]
    kinds = {}
    for c in calls:
        name = c[0] + ("/flag" if c[-1] else "")
        kinds[name] = kinds.get(name, 0) + 1
    print(f"cases={len(cases)} ops={sum(len(c['ops']) for c in cases)} calls={kinds}")


if __name__ == "__main__":
    main()
