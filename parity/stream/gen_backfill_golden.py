#!/usr/bin/env python3
"""Golden fixture for the stream's REST candle backfill
(market_stream/gap_repair.BoundedCandleBackfill.backfill_requirements):
paged request planning, tiered fair selection with persistent cursors,
learned coarse seeds, prior-candle continuity, coverage proofs, and REST
response validation. Python is authoritative.

Each case is a sequence of runs against one backfill instance (selection
cursors and the coarse-seed cache carry across runs) with a deterministic
fake Coinbase: every request window yields the same candles every time.

    backend/venv/bin/python3 parity/stream/gen_backfill_golden.py
Writes parity/stream/backfill_golden.json.gz
"""

import asyncio
import gzip
import hashlib
import json
import random
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from app.coinbase_api.public_market_data import PublicRateLimitError  # noqa: E402
from app.market_stream.checkpoint import _encode_candle  # noqa: E402
from app.market_stream.gap_repair import BoundedCandleBackfill  # noqa: E402
from app.market_stream.models import ClosedCandle  # noqa: E402
from app.utils.candle_utils import TIMEFRAME_MAP  # noqa: E402

END = 1_790_006_400 + 7 * 3600  # 4h-aligned + 7h: exercises misaligned target ends
TIMEFRAMES = ["ONE_MINUTE", "THREE_MINUTE", "FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_HOUR", "FOUR_HOUR",
              "ONE_DAY", "TWO_DAY", "ONE_WEEK", "TEN_MINUTE"]
# Product behaviour in the fake exchange: trade density, or a failure mode.
PRODUCTS = {"ETH-USD": 0.95, "BTC-USD": 1.0, "SOL-USD": 0.6, "THIN-USD": 0.05, "EMPTY-USD": 0.0,
            "ERR-USD": "error", "RATE-USD": "rate", "BAD-USD": "malformed", "OUT-USD": "outside",
            "DUP-USD": "duplicate", "MIS-USD": "misaligned"}


def _rng(*parts) -> random.Random:
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def fake_page(product: str, start: int, end: int, timeframe: str) -> list[dict]:
    behaviour = PRODUCTS.get(product, 0.8)
    if behaviour == "error":
        raise RuntimeError(f"transport failure for {product}")
    if behaviour == "rate":
        raise PublicRateLimitError(f"429 for {product}")
    interval = TIMEFRAME_MAP[timeframe]
    rng = _rng(product, start, end, timeframe)
    density = behaviour if isinstance(behaviour, float) else 0.9
    first = -(-start // interval) * interval
    rows = []
    for s in range(first, end + (2 * interval if behaviour == "outside" else 0), interval):
        if rng.random() >= density:
            continue
        # Few distinct values: logic is value-independent and the fixture stays small.
        o, c = (Decimal(rng.choice(["99.5", "100", "100.25", "101"])) for _ in range(2))
        rows.append({"start": str(s), "open": str(o), "high": str(max(o, c) + 1), "low": str(min(o, c) - 1),
                     "close": str(c), "volume": rng.choice(["0.5", "1", "12.25"])})
    if behaviour == "malformed" and rows:
        del rows[0]["close"]
    if behaviour == "duplicate" and rows:
        rows.append(dict(rows[0]))
    if behaviour == "misaligned" and rows:
        rows[0]["start"] = str(int(rows[0]["start"]) + 7)
    rng.shuffle(rows)  # Coinbase returns newest first; order must not matter
    return rows


ROW_KEYS = ("start", "open", "high", "low", "close", "volume")


def compact(row: dict):
    """Well-formed rows as arrays (fixture size); malformed ones stay dicts."""
    return [row[k] for k in ROW_KEYS] if set(row) == set(ROW_KEYS) else row


def enc(c: ClosedCandle) -> dict:
    return {"product_id": c.product_id, "timeframe": c.timeframe, "encoded": _encode_candle(c)}


def prior_for(rng, product, timeframe, plan_source_start, interval, source_timeframe):
    """A local prior candle: usually the immediately preceding source candle."""
    start = plan_source_start - interval
    if rng.random() < 0.25:
        start -= interval  # does not immediately precede
    synthetic = rng.random() < 0.2
    return ClosedCandle(product_id=product, timeframe=source_timeframe, start=start, open=Decimal("100"),
                        high=Decimal("101"), low=Decimal("99"), close=Decimal("100.5"),
                        volume=Decimal("0") if synthetic else Decimal("1"), trade_count=0 if synthetic else 1,
                        _synthetic=synthetic, _synthetic_count=1 if synthetic else 0,
                        _synthetic_total=1 if synthetic else 0)


async def run_case(rng):
    requested = []

    async def fetch(product, start, end, timeframe):
        # Record each window with its response so the Rust replay serves the same bytes.
        entry = [product, start, end, timeframe]
        requested.append(entry)
        await asyncio.sleep(0)
        try:
            rows = fake_page(product, start, end, timeframe)
        except PublicRateLimitError:
            entry.append({"error": "rate_limited"})
            raise
        except RuntimeError as exc:
            entry.append({"error": str(exc)})
            raise
        entry.append({"rows": [compact(r) for r in rows]})
        return rows

    owner = rng.choice(["repair", "repair", "canonical", "parity"])
    kwargs = {"max_concurrency": rng.choice([1, 2, 4]), "max_requests_per_run": rng.choice([3, 8, 20, 60]),
              "request_owner": owner}
    if rng.random() < 0.5:
        kwargs["max_requests_per_batch"] = rng.choice([1, 2, 5])
    backfill = BoundedCandleBackfill(fetch_candles=fetch, **kwargs)
    products = rng.sample(sorted(PRODUCTS), rng.randint(2, 6))
    transports = {}
    alias = rng.random() < 0.4
    if alias:  # ETH-USDC rides ETH-USD's pages: shared pages cost no extra requests
        transports = {"ETH-USDC": "ETH-USD"}
        products = sorted(set(products) | {"ETH-USD"})
        backfill.configure_product_transports(transports)
    runs = []
    end = END + 60 * rng.randint(0, 59)
    for _ in range(rng.randint(2, 5)):
        end += 60 * rng.choice([1, 5, 60])
        requirements = {}
        for p in products:
            for tf in rng.sample(TIMEFRAMES, rng.randint(1, 3)):
                requirements[(p, tf)] = rng.choice([1, 2, 5, 12, 30, 60] * 4 + [301, 700])
        if alias:
            for (p, tf), n in list(requirements.items()):
                if p == "ETH-USD":
                    requirements[("ETH-USDC", tf)] = n
        gap_anchors, gap_windows, priors = {}, {}, {}
        for (p, tf) in requirements:
            interval = TIMEFRAME_MAP[tf]
            aligned = (end // interval) * interval
            roll = rng.random()
            if roll < 0.2:
                gap_anchors[(p, tf)] = aligned - interval * rng.randint(1, 400)
            elif roll < 0.35:
                lo = aligned - interval * rng.randint(2, 400)
                gap_windows[(p, tf)] = (lo, lo + interval * rng.randint(1, 3))
            elif roll < 0.352:
                gap_windows[(p, tf)] = (aligned - interval, aligned - interval + 7)  # invalid window
        for key in requirements:
            if rng.random() < 0.3:
                plan = backfill._plan_source(key[0], key[1], requirements[key], end,
                                             gap_anchor=gap_anchors.get(key), gap_window=gap_windows.get(key)) \
                    if key not in gap_windows or gap_windows[key][1] % TIMEFRAME_MAP[key[1]] == 0 else None
                if plan is not None:
                    priors[key] = prior_for(rng, key[0], key[1], plan.source_start,
                                            TIMEFRAME_MAP[plan.source_timeframe], plan.source_timeframe)
        keys = sorted(requirements)
        priority = set(rng.sample(keys, rng.randint(0, min(3, len(keys)))))
        secondary = set(rng.sample(keys, rng.randint(0, min(3, len(keys)))))
        request_limit = rng.choice([None, None, 1, 2, kwargs["max_requests_per_run"]])
        batch_limit = rng.choice([None, None, 1, 3])
        run = {
            "end": end,
            "requirements": [[p, tf, n] for (p, tf), n in sorted(requirements.items())],
            "gap_anchors": [[p, tf, a] for (p, tf), a in sorted(gap_anchors.items())],
            "gap_windows": [[p, tf, w[0], w[1]] for (p, tf), w in sorted(gap_windows.items())],
            "priors": [[p, tf, enc(c)] for (p, tf), c in sorted(priors.items())],
            "priority": sorted(list(k) for k in priority),
            "secondary": sorted(list(k) for k in secondary),
            "request_limit": request_limit,
            "batch_limit": batch_limit,
        }
        requested.clear()
        try:
            result = await backfill.backfill_requirements(
                requirements, end=end, gap_anchors=gap_anchors, gap_windows=gap_windows, prior_candles=priors,
                priority_keys=priority, secondary_priority_keys=secondary, request_limit=request_limit,
                batch_request_limit=batch_limit)
        except ValueError as exc:
            run["raised"] = str(exc)[:60]
        else:
            run["result"] = {
                "completed": [[p, tf, [enc(c) for c in cs]] for (p, tf), cs in sorted(result.completed.items())],
                "deferred": [list(k) for k in result.deferred],
                "errors": sorted([p, tf] for (p, tf) in result.errors),
                "request_count": result.request_count,
                "coverage_windows": [[p, tf, w[0], w[1]] for (p, tf), w in sorted(result.coverage_windows.items())],
                "empty_starts": [[p, tf, sorted(s)]
                                 for (p, tf), s in sorted(result.authoritative_empty_starts.items())],
                "quiet_windows": [[p, tf, w[0], w[1]] for (p, tf), w in sorted(result.quiet_windows.items())],
            }
        run["requests"] = sorted(requested, key=lambda r: r[:4])
        runs.append(run)
    return {"constructor": kwargs, "transports": sorted([k, v] for k, v in transports.items()), "runs": runs}


def main():
    rng = random.Random(20260926)
    cases = [asyncio.run(run_case(rng)) for _ in range(180)]
    # Deterministic bytes: mtime=0 and no embedded filename, so the tracked
    # fixture only changes when the content changes (gzip.open stamps the
    # current time and the filename into the header on every run).
    with open(HERE / "backfill_golden.json.gz", "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", compresslevel=9,
                           fileobj=raw, mtime=0) as fh:
            fh.write((json.dumps(cases, separators=(",", ":")) + "\n").encode())
    runs = [r for c in cases for r in c["runs"]]
    ok = [r for r in runs if "result" in r]
    print(f"cases={len(cases)} runs={len(runs)} raised={len(runs) - len(ok)} "
          f"completed={sum(len(r['result']['completed']) for r in ok)} "
          f"errors={sum(len(r['result']['errors']) for r in ok)} "
          f"deferred={sum(len(r['result']['deferred']) for r in ok)} "
          f"quiet={sum(len(r['result']['quiet_windows']) for r in ok)} "
          f"requests={sum(len(r['requests']) for r in runs)}")


if __name__ == "__main__":
    main()
