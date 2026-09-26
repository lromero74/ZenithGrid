#!/usr/bin/env python3
"""Golden fixture for the Rust stream port: Python protocol parsing, one-minute
candle building, and Valkey candle encoding, driven by recorded live Coinbase
frames plus crafted edge cases.

    backend/venv/bin/python3 parity/stream/gen_candle_golden.py
Reads recording.jsonl.gz; writes parity/stream/candle_golden.json.gz (Python is authoritative).
"""

import gzip
import json
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.market_stream.candle_builder import OneMinuteCandleBuilder  # noqa: E402
from app.market_stream.checkpoint import _encode_candle  # noqa: E402
from app.market_stream.coinbase_protocol import ProtocolParseError, parse_coinbase_message  # noqa: E402
from app.market_stream.models import TradeEvent  # noqa: E402

ALLOWED_LATENESS = 1.5


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def trade_json(t: TradeEvent) -> dict:
    return {
        "product_id": t.product_id, "trade_id": t.trade_id, "price": str(t.price), "size": str(t.size),
        "side": t.side, "event_time": iso(t.event_time), "sequence_num": t.sequence_num, "snapshot": t.snapshot,
    }


def candle_json(c) -> dict:
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def run_builder(steps):
    """steps: list of ("trade", TradeEvent, received_at, published_at) | ("close", now)."""
    b = OneMinuteCandleBuilder(allowed_lateness_seconds=ALLOWED_LATENESS)
    out = []
    for step in steps:
        if step[0] == "trade":
            _, trade, received_at, published_at = step
            r = b.ingest_trade(trade, received_at=received_at, source_published_at=published_at)
            out.append({"op": "ingest", "trade": trade_json(trade), "received_at": iso(received_at),
                        "published_at": iso(published_at) if published_at else None,
                        "result": [r.accepted, r.duplicate, r.late_after_close, r.future_skew, r.bucket_start]})
        else:
            _, now = step
            closed = b.close_ready(now=now)
            out.append({"op": "close", "now": iso(now), "closed": [candle_json(c) for c in closed]})
    telemetry = b.dedup_telemetry()
    repairs = [[e.product_id, e.trade_id, e.bucket_start, e.reason] for e in b.drain_repair_events()]
    return out, telemetry, repairs


def recorded():
    frames, steps = [], []
    last = None
    for line in gzip.open(HERE / "recording.jsonl.gz", "rt").read().splitlines():
        rec = json.loads(line)
        received_at = datetime.fromisoformat(rec["received_at"])
        last = received_at
        try:
            p = parse_coinbase_message(rec["raw"])
        except ProtocolParseError as e:
            frames.append({"raw": rec["raw"], "error": str(e)[:80]})
            continue
        frames.append({
            "raw": rec["raw"], "channel": p.channel, "sequence_num": p.sequence_num,
            "published_at": iso(p.published_at) if p.channel not in ("subscriptions", "status", "unknown") else None,
            "trades": [trade_json(t) for t in p.trades],
            "tickers": [[t.product_id, str(t.price), str(t.best_bid) if t.best_bid is not None else None,
                         str(t.best_ask) if t.best_ask is not None else None] for t in p.tickers],
            "heartbeat": p.heartbeat, "unknown": p.unknown,
        })
        for t in p.trades:
            steps.append(("trade", t, received_at, p.published_at))
        steps.append(("close", received_at))
    steps.append(("close", last + timedelta(seconds=120)))
    return frames, steps


def crafted():
    base = datetime(2026, 9, 25, 12, 0, 0, tzinfo=timezone.utc)

    def t(tid, sec, price, size="1", snapshot=False, product="ETH-USD"):
        return TradeEvent(product_id=product, trade_id=str(tid), price=Decimal(price), size=Decimal(size),
                          side="BUY", event_time=base + timedelta(seconds=sec), sequence_num=None, snapshot=snapshot)

    r = lambda sec: base + timedelta(seconds=sec)  # noqa: E731
    return [
        ("trade", t(10, 1, "100.50"), r(1.2), r(1.1)),
        ("trade", t(9, 1, "99.10", "0.00012300"), r(1.3), r(1.2)),     # same time, lower id sorts first
        ("trade", t("a1", 1, "101"), r(1.3), None),                    # non-numeric id sorts after numerics
        ("trade", t(10, 1, "100.50"), r(2), r(2)),                     # duplicate
        ("trade", t(11, 30, "102.25", "3.3"), r(30.5), r(30.4)),
        ("trade", t(12, 59, "98", "0.0000001"), r(59.9), r(59.8)),     # tiny size -> 1E-7 style sums
        ("trade", t(13, 5, "1", snapshot=True), r(5), r(5)),           # snapshot ignored
        ("trade", t(14, 90, "105"), r(10), r(10)),                     # future skew (> 5s ahead)
        ("close", r(61)),                                              # before deadline: nothing
        ("close", r(61.6)),                                            # after 60 + 1.5: closes bucket 0
        ("trade", t(15, 20, "97"), r(62), r(61.9)),                    # late: bucket already published
        ("trade", t(16, 70, "106"), r(72), r(72)),                     # source late (deadline 61.5 < 70? no) new bucket
        ("trade", t(17, 115, "107", product="BTC-USD"), r(118), r(117)),
        ("trade", t(18, 119, "106.5", product="BTC-USD"), r(121.6), r(121.55)),  # observed after deadline -> late
        ("close", r(200)),
        ("trade", t(10, 1, "100.50"), r(300), r(300)),                 # old duplicate still remembered
    ]


def main():
    frames, steps = recorded()
    rec_out, rec_tel, rec_rep = run_builder(steps)
    crafted_out, crafted_tel, crafted_rep = run_builder(crafted())
    golden = {
        "allowed_lateness_seconds": ALLOWED_LATENESS,
        "frames": frames,
        "recorded": {"steps": rec_out, "telemetry": rec_tel, "repairs": rec_rep},
        "crafted": {"steps": crafted_out, "telemetry": crafted_tel, "repairs": crafted_rep},
    }
    with gzip.open(HERE / "candle_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(golden, separators=(",", ":")) + "\n")
    closed = sum(len(s["closed"]) for s in rec_out if s["op"] == "close")
    print(f"frames={len(frames)} recorded_steps={len(rec_out)} closed_candles={closed} "
          f"crafted_steps={len(crafted_out)}")


if __name__ == "__main__":
    main()
