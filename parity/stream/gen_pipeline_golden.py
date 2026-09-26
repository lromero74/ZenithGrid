#!/usr/bin/env python3
"""Golden fixture for the stream candle pipeline live path
(market_stream/pipeline.StreamCandlePipeline): trade ingestion, source close
watermarks, provisional previews, late-trade repair marks, quarantine, alias
transports, and the rollup cascade. Python is authoritative.

Each case simulates a multi-hour session: trades with realistic and late
latencies, quiet stretches, two sources on one shard, disconnects,
heartbeat sweeps and a mid-run requirement change.

    backend/venv/bin/python3 parity/stream/gen_pipeline_golden.py
Writes parity/stream/pipeline_golden.json.gz
"""

import asyncio
import gzip
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.checkpoint import _encode_candle  # noqa: E402
from app.market_stream.models import TradeEvent  # noqa: E402
from app.market_stream.pipeline import StreamCandlePipeline  # noqa: E402

LATENESS = 1.5
SETTLE = 3.5
TIMEFRAMES = ["ONE_MINUTE", "THREE_MINUTE", "FIVE_MINUTE", "TEN_MINUTE", "FIFTEEN_MINUTE", "THIRTY_MINUTE",
              "ONE_HOUR", "TWO_HOUR", "FOUR_HOUR"]
T0 = datetime(2026, 9, 26, 7, 58, 0, tzinfo=timezone.utc)  # just before a 4h boundary (08:00)


class NullCheckpoints:
    """Checkpoint persistence is out of scope here (golden-pinned separately)."""

    async def save_checkpoints(self, *_args, **_kwargs):
        return None


def iso(dt: datetime) -> str:
    return dt.isoformat()


def trade_json(t: TradeEvent) -> dict:
    return {"product_id": t.product_id, "trade_id": t.trade_id, "price": str(t.price), "size": str(t.size),
            "side": t.side, "event_time": iso(t.event_time), "sequence_num": t.sequence_num, "snapshot": t.snapshot}


def enc(c) -> dict:
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def random_requirements(rng, products):
    req = {}
    for p in products:
        for tf in rng.sample(TIMEFRAMES, rng.randint(1, 4)):
            req[(p, tf)] = rng.randint(1, 30)
    return req


def state(pipeline) -> list:
    out = []
    for (p, tf) in sorted(pipeline._requirements):
        store = pipeline.store
        out.append({
            "series": [p, tf],
            "history": [_encode_candle(c) for c in store.get_history(p, tf)],
            "health": store.get_health(p, tf).value,
            "gaps": sorted(store.get_gap_bucket_starts(p, tf) or []),
            "restart_gaps": sorted(pipeline._restart_gap_buckets.get((p, tf), ())),
            "reconnect_inherited": sorted(pipeline._reconnect_inherited_gap_buckets.get((p, tf), ())),
            "reconnect_live": sorted(pipeline._reconnect_live_gap_buckets.get((p, tf), ())),
        })
    out.append({"quarantined": sorted(list(b) for b in pipeline._quarantined_buckets),
                "restart_quarantined": sorted(list(b) for b in pipeline._restart_quarantined_buckets),
                "reconnect_quarantined": sorted(list(b) for b in pipeline._reconnect_quarantined_buckets)})
    return out


async def run_case(rng, alias: bool, duration_s: int, noisy: bool, sparse: bool = False):
    pipeline = StreamCandlePipeline(redis=None, allowed_lateness_seconds=LATENESS, close_settle_delay_seconds=SETTLE,
                                    checkpoint_store=NullCheckpoints())
    transports = ["ETH-USD", "BTC-USD", "SOL-USD"][: rng.randint(1, 3)]
    # Half the alias cases add ETH-USDC mid-run, so it is seeded from ETH-USD's history.
    late_alias = alias and "ETH-USD" in transports and rng.random() < 0.5
    logical = list(transports) + (["ETH-USDC"] if alias and "ETH-USD" in transports and not late_alias else [])
    heartbeat_rate = 0.02 if sparse else rng.choice([0.3, 0.02])  # rare heartbeats: rollups come due between sweeps
    ops = []

    def op(record):
        ops.append(record)
        return record

    req = random_requirements(rng, logical)
    if sparse:
        req.update({(p, "FIVE_MINUTE"): 5 for p in logical})
    op({"op": "configure", "requirements": [[p, t, n] for (p, t), n in req.items()],
        "result": sorted([p, t, n] for (p, t), n in pipeline.configure_requirements(req).items())})
    if "ETH-USDC" in logical:
        mapping = {"ETH-USDC": "ETH-USD", **{t: t for t in transports}}
        pipeline.configure_product_transports(mapping)
        op({"op": "transports", "mapping": sorted([k, v] for k, v in mapping.items())})
    for key in ((0, 0), (0, 1)):
        await pipeline.set_close_source_active(key, active=True)
        op({"op": "source", "key": list(key), "active": True})

    if noisy and rng.random() < 0.7:  # a process restart: trades before now are not trusted into candles
        await pipeline.begin_observation(logical, observed_at=T0, restart=True)
        op({"op": "observe", "products": list(logical), "observed_at": iso(T0), "restart": True, "planned": False})
    active = {(0, 0): True, (0, 1): True}
    prices = {p: Decimal(rng.choice(["100.00", "2500.50", "0.1234"])) for p in transports}
    next_id = {p: rng.randint(1, 10_000) for p in transports}
    quiet_until = {p: T0 for p in transports}
    # Sparse products leave empty minutes.
    activity = {p: 0.03 if sparse else rng.choice([1.0, 0.5, 0.08, 0.03]) for p in transports}
    now = T0
    end = T0 + timedelta(seconds=duration_s)
    reconfigured = False
    while now < end:
        now += timedelta(seconds=rng.choice([0.3, 0.7, 1.1, 2.5, 4.0, 9.0, 17.0]))
        roll = rng.random()
        if noisy and roll < 0.002:  # disconnect a source: quarantine its open buckets
            key = rng.choice([k for k, a in active.items() if a] or [(0, 0)])
            if active[key]:
                active[key] = False
                await pipeline.set_close_source_active(key, active=False)
                op({"op": "source", "key": list(key), "active": False})
                reconnect = rng.random() < 0.5
                dropped = await pipeline.quarantine_products(logical, observed_at=now, reconnect_recovery=reconnect)
                op({"op": "quarantine", "products": list(logical), "observed_at": iso(now), "reconnect": reconnect,
                    "dropped": dropped})
            continue
        if noisy and roll < 0.012:  # planned restart extends restart quarantine; exact-bucket quarantine
            if rng.random() < 0.5:
                await pipeline.begin_observation(logical, observed_at=now, planned_restart=True)
                op({"op": "observe", "products": list(logical), "observed_at": iso(now), "restart": False,
                    "planned": True})
            else:
                bucket = int(now.timestamp() // 60) * 60
                buckets = [(p, bucket - 60 * rng.choice([0, 0, 1, 2])) for p in rng.sample(logical, 1)]
                restart = rng.random() < 0.5
                dropped = await pipeline.quarantine_buckets(buckets, restart=restart)
                op({"op": "quarantine_buckets", "buckets": [list(b) for b in buckets], "restart": restart,
                    "dropped": dropped})
            continue
        if roll < 0.02:
            for key, a in active.items():
                if not a:
                    active[key] = True
                    await pipeline.set_close_source_active(key, active=True)
                    op({"op": "source", "key": list(key), "active": True})
            continue
        if not reconfigured and now > T0 + timedelta(seconds=duration_s * 0.6) and (late_alias or rng.random() < 0.5):
            reconfigured = True
            if late_alias:
                logical.append("ETH-USDC")
            req = random_requirements(rng, logical)
            if late_alias:
                req[("ETH-USDC", "ONE_MINUTE")] = 30
            op({"op": "configure", "requirements": [[p, t, n] for (p, t), n in req.items()],
                "result": sorted([p, t, n] for (p, t), n in pipeline.configure_requirements(req).items())})
            if late_alias:
                mapping = {"ETH-USDC": "ETH-USD", **{t: t for t in transports}}
                pipeline.configure_product_transports(mapping)
                op({"op": "transports", "mapping": sorted([k, v] for k, v in mapping.items())})
            continue
        live = [k for k, a in active.items() if a]
        if not live:
            continue
        source = rng.choice(live)
        trades = []
        for p in transports:
            if now < quiet_until[p]:
                continue
            if rng.random() < 0.002:
                quiet_until[p] = now + timedelta(seconds=rng.choice([90, 300, 900, 2400]))
                continue
            if rng.random() > activity[p]:
                continue
            for _ in range(rng.choice([0, 0, 1, 1, 2, 3])):
                late = noisy and rng.random() < 0.004
                latency = rng.uniform(2, 120) if late else rng.uniform(0, 0.8)
                prices[p] = max(Decimal("0.0001"), prices[p] + Decimal(rng.randint(-5, 5)) / 100)
                event_time = now - timedelta(seconds=latency)
                event_time = event_time.replace(microsecond=event_time.microsecond // 1000 * 1000)
                next_id[p] += 1 if rng.random() > 0.05 else 0  # occasional duplicate delivery
                trade = TradeEvent(product_id=p, trade_id=str(next_id[p]), price=prices[p],
                                   size=Decimal(rng.choice(["0.1", "1", "0.00500", "12.5"])),
                                   side=rng.choice(["BUY", "SELL"]), event_time=event_time, sequence_num=None,
                                   snapshot=rng.random() < 0.01)
                trades.append(trade)
                if p == "ETH-USD" and "ETH-USDC" in logical:
                    trades.append(TradeEvent(**{**trade.__dict__, "product_id": "ETH-USDC"}))
        published_at = now - timedelta(seconds=rng.uniform(0, 0.3))
        if trades:
            published_at = max(published_at, max(t.event_time for t in trades))
        sweep = rng.random() < heartbeat_rate
        record = op({"op": "trades", "trades": [trade_json(t) for t in trades], "received_at": iso(now),
                     "published_at": iso(published_at), "source": list(source), "products": list(logical),
                     "sweep": sweep})
        published = await pipeline.process_trades(
            trades, received_at=now, source_published_at=published_at, source_key=source, product_ids=logical,
            sweep_rollups=sweep,
        )
        record["published"] = [enc(c) for c in published]
        record["provisional"] = [enc(c) for c in await pipeline.drain_provisional_closes()]
        record["invalidations"] = [list(i) for i in await pipeline.drain_parity_invalidations()]
        if rng.random() < 0.01:
            op({"op": "state", "state": state(pipeline)})
    op({"op": "state", "state": state(pipeline)})
    if pipeline._checkpoint_flush_task is not None:
        await pipeline._checkpoint_flush_task
    return {"lateness": LATENESS, "settle": SETTLE, "noisy": noisy, "ops": ops}


def main():
    rng = random.Random(20260926)
    cases = []
    for i in range(12):
        duration = rng.choice([3600, 7200, 5 * 3600])
        cases.append(asyncio.run(run_case(rng, alias=i % 2 == 0, duration_s=duration, noisy=i % 3 == 2)))
    for i in range(3):  # sparse trading + rare heartbeats: rollups come due only at a sweep
        cases.append(asyncio.run(run_case(rng, alias=i == 0, duration_s=7200, noisy=False, sparse=True)))
    with gzip.open(HERE / "pipeline_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    ops = [o for c in cases for o in c["ops"]]
    published = [c for o in ops for c in o.get("published", [])]
    by_tf = {}
    for c in published:
        by_tf[c["timeframe"]] = by_tf.get(c["timeframe"], 0) + 1
    synthetic = sum('"x":true' in c["encoded"] for c in published)
    print(f"cases={len(cases)} ops={len(ops)} published={len(published)} synthetic={synthetic} "
          f"invalidations={sum(len(o.get('invalidations', [])) for o in ops)} "
          f"quarantines={sum(o['op'] == 'quarantine' for o in ops)} by_tf={by_tf}")


if __name__ == "__main__":
    main()
