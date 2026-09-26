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


def ticker_json(t) -> list:
    return [t.product_id, str(t.price), str(t.best_bid) if t.best_bid is not None else None,
            str(t.best_ask) if t.best_ask is not None else None]


def frame_json(raw: str) -> dict:
    """Every ParsedProtocolMessage field. Exchange-feed frames other than
    match/heartbeat are stamped with the wall clock, so their time is omitted."""
    try:
        p = parse_coinbase_message(raw)
    except ProtocolParseError as e:
        return {"raw": raw, "error": str(e)[:80]}
    envelope = json.loads(raw)
    wall_clock = "channel" not in envelope and envelope.get("type") not in ("match", "last_match", "heartbeat")
    return {
        "raw": raw, "channel": p.channel, "sequence_num": p.sequence_num,
        "published_at": None if wall_clock else iso(p.published_at),
        "trades": [trade_json(t) for t in p.trades],
        "tickers": [ticker_json(t) for t in p.tickers],
        "ticker_times": [None if wall_clock else iso(t.event_time) for t in p.tickers],
        "statuses": [[s.product_id, s.status, s.trading_disabled, None if wall_clock else iso(s.event_time)]
                     for s in p.statuses],
        "subscriptions": [[c, list(ps)] for c, ps in p.subscriptions],
        "heartbeat_trade_ids": [list(h) for h in p.heartbeat_trade_ids],
        "continuity": p.trade_id_continuity_proven,
        "heartbeat": p.heartbeat, "unknown": p.unknown,
    }


def recorded():
    frames, steps = [], []
    last = None
    for line in gzip.open(HERE / "recording.jsonl.gz", "rt").read().splitlines():
        rec = json.loads(line)
        received_at = datetime.fromisoformat(rec["received_at"])
        last = received_at
        frame = frame_json(rec["raw"])
        frames.append(frame)
        if "error" in frame:
            continue
        p = parse_coinbase_message(rec["raw"])
        for t in p.trades:
            steps.append(("trade", t, received_at, p.published_at))
        steps.append(("close", received_at))
    steps.append(("close", last + timedelta(seconds=120)))
    return frames, steps


TS = "2026-09-25T12:00:00.123456789Z"


def envelope(channel, events, **extra):
    return json.dumps({"channel": channel, "timestamp": TS, "sequence_num": 7, "events": events, **extra})


def trade(**over):
    t = {"product_id": "ETH-USD", "trade_id": "11", "price": "100.5", "size": "0.1", "side": "BUY",
         "time": "2026-09-25T12:00:00.5Z"}
    t.update(over)
    return t


def crafted_frames() -> list[str]:
    """Edge and malformed frames the live recording never shows."""
    mt = lambda *trades, kind="update": envelope("market_trades", [{"type": kind, "trades": list(trades)}])  # noqa
    tk = lambda **over: envelope("ticker", [{"type": "update", "tickers": [{"product_id": "ETH-USD", "price": "10", **over}]}])  # noqa
    st = lambda *products: envelope("status", [{"type": "snapshot", "products": list(products)}])  # noqa
    frames = [
        mt(trade()), mt(trade(), kind="snapshot"), mt(trade(), kind="other"), mt(),
        mt(trade(product_id="")), mt(trade(product_id=5)), mt(trade(trade_id=11)), mt(trade(trade_id="")),
        mt(trade(price="0")), mt(trade(price="-1")), mt(trade(size="NaN")), mt(trade(price=100.5)),
        mt(trade(price=True)), mt(trade(price=None)), mt(trade(side="buy")), mt(trade(time="2026-09-25T12:00:00")),
        mt(trade(time="2026-09-25 12:00:00+00:00")), mt(trade(time="2026-09-25T12:00:00.1+02:00")),
        mt(trade(time="")), mt({"product_id": "ETH-USD"}), mt("x"),
        envelope("market_trades", [{"type": "update"}]), envelope("market_trades", ["x"]),
        envelope("market_trades", []), envelope("market_trades", [{"type": "update", "trades": []}], sequence_num=-1),
        envelope("market_trades", [{"type": "update", "trades": []}], sequence_num=True),
        envelope("market_trades", [{"type": "update", "trades": []}], sequence_num=None),
        json.dumps({"channel": "market_trades", "events": [{"type": "update", "trades": []}]}),
        tk(), tk(best_bid="9", best_ask="11"), tk(best_bid="12", best_ask="11"), tk(best_bid=None),
        tk(price="0"), tk(best_ask="0"), tk(product_id=""), tk(price="1E+2"),
        envelope("ticker", [{"type": "update"}]),
        st({"id": "ETH-USD", "status": "online"}), st({"id": "ETH-USD", "status": "offline", "trading_disabled": True}),
        st({"id": "ETH-USD", "status": "online", "trading_disabled": "no"}), st({"id": "", "status": "online"}),
        st({"id": "ETH-USD", "status": ""}), st({"status": "online"}), st("x"),
        envelope("status", [{"type": "snapshot"}]),
        envelope("heartbeats", [{"current_time": "2026-09-25 12:00:00.123456789 +0000 UTC m=+1.5",
                                 "heartbeat_counter": 3}]),
        envelope("heartbeats", [{"current_time": "2026-09-25T12:00:00Z"}]),
        envelope("heartbeats", [{"current_time": "2026-13-25 12:00:00 +0000 UTC"}]),
        envelope("heartbeats", [{"current_time": "yesterday"}]), envelope("heartbeats", [{}]),
        envelope("subscriptions", [{"subscriptions": {"market_trades": ["ETH-USD", "BTC-USD"], "ticker": []}},
                                   {"subscriptions": {"market_trades": ["ETH-USD", "SOL-USD"]}}]),
        envelope("subscriptions", [{"subscriptions": {"ticker": [""]}}]),
        envelope("subscriptions", [{"subscriptions": {"": ["ETH-USD"]}}]),
        envelope("subscriptions", [{"subscriptions": ["ETH-USD"]}]),
        envelope("l2_data", [{"type": "update"}]), envelope("", [{}]),
        json.dumps({"type": "error", "message": "rate limited"}),
        json.dumps({"type": "match", "trade_id": 42, "sequence": 9, "product_id": "ETH-USD", "price": "1.5",
                    "size": "2", "side": "sell", "time": "2026-09-25T12:00:01.25Z"}),
        json.dumps({"type": "last_match", "trade_id": "43", "sequence": 9, "product_id": "ETH-USD",
                    "price": "1.5", "size": "2", "side": "BUY", "time": "2026-09-25T12:00:01Z"}),
        json.dumps({"type": "match", "trade_id": True, "sequence": 9, "product_id": "ETH-USD", "price": "1.5",
                    "size": "2", "side": "BUY", "time": "2026-09-25T12:00:01Z"}),
        json.dumps({"type": "match", "trade_id": 1, "sequence": -1, "product_id": "ETH-USD", "price": "1.5",
                    "size": "2", "side": "BUY", "time": "2026-09-25T12:00:01Z"}),
        json.dumps({"type": "match", "trade_id": 1, "sequence": 1, "product_id": "ETH-USD", "price": "1.5",
                    "size": "2", "side": "hold", "time": "2026-09-25T12:00:01Z"}),
        json.dumps({"type": "heartbeat", "time": "2026-09-25T12:00:02Z", "sequence": 3, "product_id": "ETH-USD",
                    "last_trade_id": 42}),
        json.dumps({"type": "heartbeat", "time": "2026-09-25T12:00:02Z", "product_id": "ETH-USD",
                    "last_trade_id": -1}),
        json.dumps({"type": "subscriptions", "channels": [{"name": "matches", "product_ids": ["ETH-USD", "ETH-USD"]},
                                                          {"name": "heartbeat", "product_ids": ["ETH-USD"]}]}),
        json.dumps({"type": "subscriptions", "channels": [{"name": "matches", "product_ids": [""]}]}),
        json.dumps({"type": "status", "products": [{"id": "ETH-USD", "status": "online"},
                                                   {"id": "BTC-USD", "status": "delisted"}]}),
        json.dumps({"type": "status", "products": [{"id": "ETH-USD", "status": ""}]}),
        json.dumps({"type": ""}), json.dumps({"type": 5}), json.dumps([1]), "not json", json.dumps({"channel": 5}),
    ]
    return frames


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
        "crafted_frames": [frame_json(raw) for raw in crafted_frames()],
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
