#!/usr/bin/env python3
"""Golden fixture for the stream CandleStore (market_stream/candle_store.py).
Python is authoritative.

Random op sequences (configure, append, replace_history with repair proofs,
mark_gap, parity quarantine, repair windows) with the full observable state
recorded after every op.

    backend/venv/bin/python3 parity/stream/gen_store_golden.py
Writes parity/stream/store_golden.json.gz
"""

import gzip
import json
import random
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.candle_store import CandleStore, PublishedCandleConflict  # noqa: E402
from app.market_stream.checkpoint import _encode_candle  # noqa: E402
from app.market_stream.models import ClosedCandle  # noqa: E402
from app.utils.candle_utils import TIMEFRAME_MAP  # noqa: E402

SERIES = [("ETH-USD", "ONE_MINUTE"), ("ETH-USD", "FIVE_MINUTE"), ("BTC-USD", "ONE_MINUTE")]
PRICES = ["1", "2", "3", "1.5", "2.50"]
BASE = 1_790_006_400


def candle(rng, product, tf, start, synthetic=None):
    synth = rng.random() < 0.3 if synthetic is None else synthetic
    o, c = Decimal(rng.choice(PRICES)), Decimal(rng.choice(PRICES))
    return ClosedCandle(product_id=product, timeframe=tf, start=start, open=o, high=max(o, c) + 1, low=min(o, c),
                        close=c, volume=Decimal("0") if synth else Decimal(rng.choice(["1", "2"])),
                        trade_count=0 if synth else rng.randint(1, 3), _synthetic=synth,
                        _synthetic_count=1 if synth else 0, _synthetic_total=1 if synth else 0)


def enc(c):
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def state(store):
    out = {}
    for p, t in SERIES:
        key = f"{p}|{t}"
        out[key] = {
            "history": [_encode_candle(c) for c in store.get_history(p, t)],
            "health": store.get_health(p, t).value,
            "health_no_parity": store.get_health(p, t, include_parity_quarantine=False).value,
            "gap_starts": sorted(store.get_gap_bucket_starts(p, t) or []),
            "gap_start": store.get_gap_bucket_start(p, t),
            "gap_window": list(store.get_gap_bucket_window(p, t) or []) or None,
            "contiguous": store.contiguous_count(p, t),
            "contiguous_3": store.contiguous_count(p, t, 3),
            "capacity": store.capacity(p, t),
            "bounds": [c.start for c in store.bounds(p, t) or ()],
            "last_before": [getattr(store.last_before(p, t, BASE + k * TIMEFRAME_MAP[t]), "start", None)
                            for k in (0, 3, 8)],
        }
    return out


def run_case(rng):
    store = CandleStore(safety_margin=rng.choice([0, 2, 5]), max_history_candles=40)
    ops = []
    for _ in range(rng.randint(10, 40)):
        p, t = rng.choice(SERIES)
        interval = TIMEFRAME_MAP[t]
        history = store.get_history(p, t)
        next_start = history[-1].start + interval if history else BASE
        roll = rng.random()
        op: dict = {"series": [p, t]}
        try:
            if roll < 0.08:
                req = {(sp, st): rng.randint(1, 6) for sp, st in SERIES if rng.random() < 0.8}
                ret = {(sp, st): rng.randint(1, 8) for sp, st in SERIES if rng.random() < 0.3}
                if rng.random() < 0.05:
                    req[(p, t)] = 50  # exceeds max history
                op.update(op="configure", requirements=[[k[0], k[1], v] for k, v in req.items()],
                          retention=[[k[0], k[1], v] for k, v in ret.items()])
                store.replace_configuration(req, ret)
            elif roll < 0.45:
                start = next_start + interval * rng.choice([0, 0, 0, 1, 2])
                if history and rng.random() < 0.15:
                    start = rng.choice(history).start  # duplicate (same or conflicting content)
                c = rng.choice(history) if history and rng.random() < 0.08 else candle(rng, p, t, start)
                op.update(op="append", candle=enc(c))
                op["result"] = store.append(c)
            elif roll < 0.65:
                span = rng.randint(1, 6)
                anchor = history[0].start if history and rng.random() < 0.7 else next_start
                first = anchor - interval * rng.randint(0, 2)
                starts = sorted({first + interval * k for k in range(span) if rng.random() < 0.85}) or [first]
                cands = [candle(rng, p, t, s) for s in starts]
                if rng.random() < 0.05:
                    cands.append(cands[0])  # duplicate start
                kwargs = {}
                if rng.random() < 0.5:
                    kwargs["repaired_starts"] = set(rng.sample(starts, rng.randint(0, len(starts))))
                if rng.random() < 0.4:
                    lo = starts[0] - interval * rng.randint(0, 1)
                    kwargs["repaired_window"] = (lo, starts[-1] + interval * rng.randint(1, 2))
                if rng.random() < 0.3:
                    synth = [c.start for c in cands if c._synthetic]
                    kwargs["authoritative_empty_starts"] = set(rng.sample(synth, rng.randint(0, len(synth))))
                    if rng.random() < 0.1:
                        kwargs["authoritative_empty_starts"].add(starts[0])
                op.update(op="replace", candles=[enc(c) for c in cands],
                          **{k: sorted(v) if isinstance(v, set) else list(v) for k, v in kwargs.items()})
                store.replace_history(cands, **kwargs)
            elif roll < 0.85:
                bucket = None
                if rng.random() < 0.8:
                    pool = [c.start for c in history] + [next_start, next_start + 1]
                    bucket = rng.choice(pool)
                require_change = rng.random() < 0.5 and bucket is not None
                if rng.random() < 0.03:
                    require_change = True
                op.update(op="mark_gap", bucket_start=bucket, require_change=require_change)
                store.mark_gap(p, t, bucket_start=bucket, require_change=require_change)
            elif roll < 0.92:
                q = rng.random() < 0.6
                op.update(op="parity_quarantine", quarantined=q)
                store.set_parity_quarantine(p, t, q)
            else:
                lo = (history[0].start if history else BASE) + interval * rng.randint(-1, 2)
                window = (lo, lo + interval * rng.randint(0, 4))
                op.update(op="repair_window", window=list(window))
                store.record_repair_window(p, t, window)
        except PublishedCandleConflict:
            op["error"] = "conflict"
        except ValueError:
            op["error"] = "invalid"
        op["state"] = state(store)
        ops.append(op)
    return {"safety_margin": store.safety_margin, "max_history": store.max_history_candles, "ops": ops}


def settle_case(rng, change_on: int | None, synthetic_baseline: bool):
    """Scripted: a content-change gap re-proven by identical repairs settles only
    after UNCHANGED_CONTENT_CONFIRMATIONS_REQUIRED confirmations; changed content
    proves it at once."""
    store = CandleStore(safety_margin=2, max_history_candles=40)
    p, t = "ETH-USD", "ONE_MINUTE"
    ops = []

    def record(op, fn):
        try:
            fn()
        except (PublishedCandleConflict, ValueError) as e:
            op["error"] = "conflict" if isinstance(e, PublishedCandleConflict) else "invalid"
        op["state"] = state(store)
        ops.append(op)

    record({"series": [p, t], "op": "configure", "requirements": [[p, t, 4]], "retention": []},
           lambda: store.replace_configuration({(p, t): 4}, {}))
    history = [candle(rng, p, t, BASE + 60 * k, synthetic=(k == 2 and synthetic_baseline)) for k in range(5)]
    for c in history:
        record({"series": [p, t], "op": "append", "candle": enc(c)}, lambda c=c: store.append(c))
    record({"series": [p, t], "op": "mark_gap", "bucket_start": BASE + 120, "require_change": True},
           lambda: store.mark_gap(p, t, bucket_start=BASE + 120, require_change=True))
    for attempt in range(4):
        repaired = list(history)
        if change_on is not None and attempt >= change_on:
            repaired[2] = candle(rng, p, t, BASE + 120, synthetic=False)
        elif synthetic_baseline and attempt % 2:
            repaired[2] = candle(rng, p, t, BASE + 120, synthetic=False)
        empty = {BASE + 120} if repaired[2]._synthetic and attempt == 3 else set()
        op = {"series": [p, t], "op": "replace", "candles": [enc(c) for c in repaired],
              "authoritative_empty_starts": sorted(empty)}
        record(op, lambda r=repaired, e=empty: store.replace_history(r, authoritative_empty_starts=e))
    return {"safety_margin": store.safety_margin, "max_history": store.max_history_candles, "ops": ops}


def main():
    rng = random.Random(20260926)
    cases = [run_case(rng) for _ in range(300)]
    cases += [settle_case(rng, change_on, synth) for change_on in (None, 0, 1, 2) for synth in (False, True)]
    with gzip.open(HERE / "store_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    ops = [o for c in cases for o in c["ops"]]
    kinds = {}
    for o in ops:
        kinds.setdefault(o["op"], [0, 0])[0 if "error" not in o else 1] += 1
    gaps = sum(bool(s["gap_starts"]) for o in ops for s in o["state"].values())
    print(f"cases={len(cases)} ops={len(ops)} ok/err={kinds} gap_states={gaps}")


if __name__ == "__main__":
    main()
