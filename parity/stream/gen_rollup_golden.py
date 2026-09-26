#!/usr/bin/env python3
"""Golden fixture for stream rollups (market_stream/rollups.rollup_closed_candles
+ utils/candle_utils fill_candle_gaps/aggregate_candles). Python is authoritative.

    backend/venv/bin/python3 parity/stream/gen_rollup_golden.py
Writes parity/stream/rollup_golden.json.gz
"""

import gzip
import json
import random
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.market_stream.checkpoint import _encode_candle  # noqa: E402
from app.market_stream.models import ClosedCandle  # noqa: E402
from app.market_stream.rollups import rollup_closed_candles  # noqa: E402
from app.utils.candle_utils import TIMEFRAME_MAP  # noqa: E402

PAIRS = [  # (source, target) as the stream uses them, plus direct multiples
    ("ONE_MINUTE", "THREE_MINUTE"), ("ONE_MINUTE", "FIVE_MINUTE"), ("FIVE_MINUTE", "TEN_MINUTE"),
    ("FIVE_MINUTE", "FIFTEEN_MINUTE"), ("FIFTEEN_MINUTE", "THIRTY_MINUTE"), ("ONE_HOUR", "FOUR_HOUR"),
    ("ONE_HOUR", "TWO_HOUR"), ("ONE_DAY", "ONE_WEEK"), ("ONE_MINUTE", "ONE_MINUTE"),
]
PRICES = ["100.50", "100.5", "99.10", "101", "0.00012300", "0.0000001", "102.25", "98"]


def candle_json(c: ClosedCandle) -> dict:
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def make_source(rng, tf, count, base):
    interval = TIMEFRAME_MAP[tf]
    out, t = [], base
    for _ in range(count):
        t += interval * rng.choice([1, 1, 1, 2, 4])
        o, h, lo, c = (Decimal(rng.choice(PRICES)) for _ in range(4))
        hi, low = max(o, h, lo, c), min(o, h, lo, c)
        synth = rng.random() < 0.15
        synth_count, synth_total = rng.choice([(0, 0), (1, 1), (1, 3)]) if synth else (0, 0)
        out.append(ClosedCandle(product_id="ETH-USD", timeframe=tf, start=t, open=o, high=hi, low=low, close=c,
                                volume=Decimal(rng.choice(["1", "0.5", "0", "3.30", "0.0000001"])),
                                trade_count=0 if synth else rng.randint(1, 9), _synthetic=synth,
                                _synthetic_count=synth_count, _synthetic_total=synth_total))
    return out


def src_json(c: ClosedCandle) -> dict:
    return {"start": c.start, "open": str(c.open), "high": str(c.high), "low": str(c.low), "close": str(c.close),
            "volume": str(c.volume), "trade_count": c.trade_count, "synthetic": c._synthetic,
            "synthetic_count": c._synthetic_count, "synthetic_total": c._synthetic_total}


def main():
    rng = random.Random(20260926)
    cases = []
    for i in range(700):
        source_tf, target_tf = rng.choice(PAIRS)
        target = TIMEFRAME_MAP[target_tf]
        base = (1_790_000_000 // target) * target
        src = make_source(rng, source_tf, rng.randint(0, 12), base - TIMEFRAME_MAP[source_tf])
        mode = rng.choice(["free", "window", "window", "quiet"])
        kwargs = {}
        if mode in ("window", "quiet"):
            windows = rng.randint(1, 3)
            start = base + target * rng.choice([0, 0, 1])
            kwargs = {"source_start": start, "source_end": start + target * windows}
            if rng.random() < 0.8:
                kwargs["prior_close"] = Decimal(rng.choice(PRICES))
            if mode == "quiet":
                src = []
                kwargs["product_id"] = "ETH-USD"
                kwargs["source_timeframe"] = source_tf
            else:
                src = [c for c in src if start <= c.start < kwargs["source_end"]] if rng.random() < 0.8 else src
        case = {"target": target_tf, "source_timeframe": source_tf, "source": [src_json(c) for c in src],
                "kwargs": {k: (str(v) if isinstance(v, Decimal) else v) for k, v in kwargs.items()}}
        try:
            case["result"] = [candle_json(c) for c in rollup_closed_candles(src, target_tf, **kwargs)]
        except ValueError as e:
            case["error"] = str(e)
        cases.append(case)
    with gzip.open(HERE / "rollup_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    print(f"cases={len(cases)} errors={sum('error' in c for c in cases)} "
          f"nonempty={sum(bool(c.get('result')) for c in cases)}")


if __name__ == "__main__":
    main()
