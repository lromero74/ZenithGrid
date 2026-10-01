#!/usr/bin/env python3
"""Golden fixture for stream connection planning (market_stream/connection.py):
alias subscription plans, sharding, shard reassignment, subscription messages,
and logical expansion of parsed frames. Python is authoritative.

    backend/venv/bin/python3 parity/stream/gen_connection_golden.py
Writes parity/stream/connection_golden.json.gz
"""

import gzip
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.coinbase_protocol import parse_coinbase_message  # noqa: E402
from app.market_stream.connection import (  # noqa: E402
    assign_logical_products_to_shards, build_product_subscription_plan, build_subscription_messages,
    channels_for_source, shard_logical_products, shard_products,
)

BASES = ["BTC", "ETH", "SOL", "DOGE", "ADA", "XRP", "LINK", "AVAX"]
QUOTES = ["USD", "USDC", "USDT", "EUR"]
TS = "2026-09-25T12:00:00Z"


def products(rng):
    out = []
    for base in rng.sample(BASES, rng.randint(1, len(BASES))):
        for quote in rng.sample(QUOTES, rng.randint(1, 3)):
            p = {"product_id": f"{base}-{quote}", "status": rng.choice(["online"] * 6 + ["ONLINE", "offline", 1]),
                 "trading_disabled": rng.choice([False] * 8 + [True, None, "false"])}
            roll = rng.random()
            if roll < 0.35 and quote != "USD":
                p["alias"] = f"{base}-USD"  # the common USDC -> USD transport alias
            elif roll < 0.4:
                p["alias"] = f"{base}-{rng.choice(QUOTES)}"  # chains, self-alias, cycles
            elif roll < 0.45:
                p["alias"] = rng.choice(["", None, 5])
            out.append(p)
    for dup in rng.sample(out, min(len(out), rng.choice([0, 0, 1, 2]))):  # duplicate rows, first wins position
        out.append({**dup, "alias": rng.choice(["", f"{dup['product_id'].split('-')[0]}-USD"]),
                    "trading_disabled": rng.choice([False, True])})
    if rng.random() < 0.2:
        out.append({"product_id": "", "status": "online", "trading_disabled": False})
    if rng.random() < 0.2:
        out.append({"status": "online", "trading_disabled": False})
    return out


def frames(plan_products):
    ids = sorted(set(plan_products)) + ["ZZZ-USD"]  # ZZZ-USD: outside the plan
    trades = [{"product_id": p, "trade_id": str(i + 1), "price": "10", "size": "1", "side": "BUY", "time": TS}
              for i, p in enumerate(ids)]
    return [
        json.dumps({"channel": "market_trades", "timestamp": TS, "sequence_num": 1,
                    "events": [{"type": "update", "trades": trades}]}),
        json.dumps({"channel": "ticker", "timestamp": TS, "sequence_num": 2,
                    "events": [{"type": "update", "tickers": [{"product_id": p, "price": "10"} for p in ids]}]}),
        json.dumps({"channel": "status", "timestamp": TS, "sequence_num": 3,
                    "events": [{"type": "update", "products": [{"id": p, "status": "online"} for p in ids]}]}),
        json.dumps({"channel": "subscriptions", "timestamp": TS, "sequence_num": 4,
                    "events": [{"subscriptions": {"market_trades": ids, "ticker": ids[:1]}}]}),
        json.dumps({"type": "heartbeat", "time": TS, "product_id": ids[0], "last_trade_id": 9}),
    ]


def expanded_json(m) -> dict:
    return {
        "trades": [[t.product_id, t.trade_id] for t in m.trades],
        "tickers": [t.product_id for t in m.tickers],
        "statuses": [s.product_id for s in m.statuses],
        "subscriptions": [[c, list(p)] for c, p in m.subscriptions],
        "heartbeat_trade_ids": [list(h) for h in m.heartbeat_trade_ids],
    }


def attempt(fn, *args, **kwargs):
    try:
        return {"ok": fn(*args, **kwargs)}
    except ValueError as e:
        return {"error": str(e)}


def main():
    rng = random.Random(20260926)
    cases = []
    for _ in range(400):
        meta = products(rng)
        plan = build_product_subscription_plan(meta)
        universe = sorted({p.get("product_id") or "" for p in meta} | {"ZZZ-USD"})
        requested = rng.sample(universe, rng.randint(0, len(universe)))
        allowed = rng.sample(universe, rng.randint(0, len(universe))) if rng.random() < 0.5 else None
        shard_count = rng.choice([0, 1, 2, 3, 5])
        current = {sid: set(rng.sample(universe, rng.randint(0, min(3, len(universe)))))
                   for sid in rng.sample(range(6), rng.randint(0, 4))}
        case = {
            "products": meta,
            "requested": requested,
            "allowed": allowed,
            "shard_count": shard_count,
            "current_shards": [[sid, sorted(ps)] for sid, ps in current.items()],
            "plan": {"logical": list(plan.logical_products), "map": [list(m) for m in plan.logical_to_transport]},
            "transport_products": list(plan.transport_products(requested)),
            "logical_products_for": list(plan.logical_products_for(
                plan.transport_products(requested), allowed_products=allowed)),
            "shard_products": attempt(lambda: [list(s) for s in shard_products(requested, shard_count)]),
            "shard_logical": attempt(lambda: [list(s) for s in shard_logical_products(plan, requested, shard_count)]),
            "assign": attempt(lambda: sorted([sid, sorted(ps)] for sid, ps in
                                             assign_logical_products_to_shards(plan, requested, current).items())),
            "expanded": [],
        }
        # Transports plus some logical aliases, so direct-vs-fanned-out statuses collide.
        aliases = [lg for lg, tr in plan.logical_to_transport if lg != tr]
        ids = [t for _, t in plan.logical_to_transport] + rng.sample(aliases, rng.randint(0, len(aliases)))
        for raw in frames(ids):
            m = plan.expand_message(parse_coinbase_message(raw), allowed_products=allowed)
            case["expanded"].append({"raw": raw, "result": expanded_json(m)})
        cases.append(case)

    messages = []
    for _ in range(300):
        pool = ["BTC-USD", "ETH-USD", "SOL-USD", "", "ADA-USD", "ETH-USD"]
        ids = rng.sample(pool, rng.randint(0 if rng.random() < 0.1 else 1, 6))
        chunk = rng.choice([0, 1, 1, 2, 2, 3, 3, 10, 10])
        valid = [("market_trades", "ticker", "status", "heartbeats"), ("market_trades",), ("market_trades", "ticker"),
                 ("status", "heartbeats"), ("ticker", "market_trades", "status")]
        channels = rng.choice(valid * 4 + [(), ("level2",), ("ticker", "ticker")])
        heartbeats = rng.random() < 0.8
        jwt = rng.choice([None, None, None, "tok", "tok", ""])
        result = attempt(build_subscription_messages, ids, chunk, channels=channels,
                         include_heartbeats=heartbeats, jwt=jwt)
        if "ok" in result:
            result = {"ok": [json.dumps(m, separators=(",", ":")) for m in result["ok"]]}
        messages.append({"ids": ids, "chunk": chunk, "channels": list(channels), "heartbeats": heartbeats,
                         "jwt": jwt, **result})

    channels = [{"shard": s, "source": src, **attempt(lambda: list(channels_for_source(s, src)))}
                for s in (-1, 0, 1, 4) for src in (-1, 0, 1, 2)]
    golden = {"cases": cases, "messages": messages, "channels": channels}
    with gzip.open(HERE / "connection_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(golden, separators=(",", ":")) + "\n")
    aliased = sum(any(lg != tr for lg, tr in c["plan"]["map"]) for c in cases)
    print(f"cases={len(cases)} aliased_plans={aliased} messages={len(messages)} "
          f"message_errors={sum('error' in m for m in messages)}")


if __name__ == "__main__":
    main()
