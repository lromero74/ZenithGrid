#!/usr/bin/env python3
"""Golden fixture for canonical REST finalization of stream closes
(market_stream/close_finalizer.CanonicalCloseFinalizer over a real
BoundedCandleBackfill). Python is authoritative.

Each case runs minute by minute: live 1m closes are queued, quiet minutes are
queued with close watermarks, finalize passes run under per-minute request
caps and optional pass limits, and prior closes may be seeded. The fake
Coinbase is deterministic per request window and every response is recorded
for the Rust replay.

    backend/venv/bin/python3 parity/stream/gen_finalizer_golden.py
Writes parity/stream/finalizer_golden.json.gz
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
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from gen_backfill_golden import PRODUCTS as _FAILURE_PRODUCTS, compact, enc, fake_page  # noqa: E402

from app.coinbase_api.public_market_data import PublicRateLimitError  # noqa: E402
from app.market_stream.close_finalizer import CanonicalCloseFinalizer  # noqa: E402
from app.market_stream.gap_repair import BoundedCandleBackfill  # noqa: E402
from app.market_stream.models import ClosedCandle  # noqa: E402


# Shared counters only. The pass-cost fields (passes, plan_calls_total, requirements_max,
# pass_seconds_*, plan_seconds_total; v3.64.6+) are Python-only observability: wall-clock seconds
# are not deterministic and the Rust finalizer does not mirror them, so they are not golden.
GOLDEN_TELEMETRY_KEYS = frozenset((
    "pending", "ready", "attempted", "finalized", "deferred",
    "capacity_deferred", "rest_errors", "exact_candle_missing", "requests",
))

T0 = datetime(2026, 9, 26, 12, 0, 0, tzinfo=timezone.utc)
POOL = ["ETH-USD", "BTC-USD", "SOL-USD", "THIN-USD", "EMPTY-USD", "RATE-USD", "ERR-USD"]
assert all(p in _FAILURE_PRODUCTS for p in POOL)


def raw_close(rng, product, start):
    o = Decimal(rng.choice(["99.5", "100", "100.25"]))
    c = Decimal(rng.choice(["99.5", "100", "100.25"]))
    return ClosedCandle(product_id=product, timeframe="ONE_MINUTE", start=start, open=o, high=max(o, c) + 1,
                        low=min(o, c) - 1, close=c, volume=Decimal("1"), trade_count=rng.randint(1, 5))


async def run_case(rng, wide: bool = False):
    requested = []

    async def fetch(product, start, end, timeframe):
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

    backfill_kwargs = {"max_concurrency": 1, "max_requests_per_run": 60 if wide else rng.choice([4, 12, 60])}
    backfill = BoundedCandleBackfill(fetch_candles=fetch, request_owner="canonical", **backfill_kwargs)
    finalizer_kwargs = {"settle_delay_seconds": rng.choice([0.0, 5.0]), "retry_delay_seconds": rng.choice([5.0, 30.0]),
                        "max_requests_per_minute": 60 if wide else rng.choice([2, 6, 20]),
                        "max_reference_attempts": rng.choice([1, 3])}
    finalizer = CanonicalCloseFinalizer(backfill, **finalizer_kwargs)
    # Wide: more ready series than one pass may request (24-request pass cap).
    products = [f"P{i}-USD" for i in range(30)] if wide else rng.sample(POOL, rng.randint(1, 4))
    ops = []
    now = T0
    if rng.random() < 0.6:
        # Some priors are older than one REST page (>300 min): no continuity proof.
        seeds = [raw_close(rng, p, int((T0 - timedelta(minutes=rng.choice([1, 3, 8, 400]))).timestamp()) // 60 * 60)
                 for p in products if rng.random() < 0.8]
        n = finalizer.seed_canonical_priors(seeds)
        ops.append({"op": "seed", "candles": [enc(c) for c in seeds], "result": n})
    for _ in range(rng.randint(10, 40)):
        now += timedelta(seconds=rng.choice([5, 15, 30, 60, 60, 90]))
        minute_start = int(now.timestamp()) // 60 * 60
        roll = rng.random()
        if roll < 0.45:
            closes = tuple(raw_close(rng, p, minute_start - 60 * rng.choice([1, 1, 2, 5]))
                           for p in products if rng.random() < 0.7)
            finalizer.queue_canonical_closes(closes, queued_at=now)
            ops.append({"op": "queue", "at": now.isoformat(), "candles": [enc(c) for c in closes]})
        elif roll < 0.6:
            quiet = [p for p in products if rng.random() < 0.6]
            marks = {p: (now - timedelta(seconds=rng.choice([0, 10, 90]))) if rng.random() < 0.85 else None
                     for p in quiet}
            finalizer.queue_quiet_closes(quiet, queued_at=now, close_watermarks=marks)
            ops.append({"op": "quiet", "at": now.isoformat(), "products": sorted(quiet),
                        "watermarks": [[p, m.isoformat() if m else None] for p, m in sorted(marks.items())]})
        else:
            limit = rng.choice([None, None, 0, 1, 3])
            requested.clear()
            result = await finalizer.finalize_ready_candles(now=now, request_limit=limit)
            ops.append({
                "op": "finalize", "at": now.isoformat(), "request_limit": limit,
                "requests": sorted(requested, key=lambda r: r[:4]),
                "finalized": [enc(c) for c in result.finalized],
                "comparisons": [[enc(a), enc(b)] for a, b in result.comparisons],
                "deferred": [list(k) for k in result.deferred],
                "skipped": [list(k) for k in result.skipped],
                "telemetry": {
                    k: v for k, v in finalizer.finalization_telemetry(now=now).items()
                    if k in GOLDEN_TELEMETRY_KEYS
                },
                "pending_series": sorted(list(k) for k in finalizer.pending_series),
                "ready_at": finalizer.ready_at.isoformat() if finalizer.ready_at else None,
            })
            if rng.random() < 0.4:  # quiet check right after priors advanced
                marks = {p: now for p in products}
                finalizer.queue_quiet_closes(products, queued_at=now, close_watermarks=marks)
                ops.append({"op": "quiet", "at": now.isoformat(), "products": sorted(products),
                            "watermarks": [[p, m.isoformat()] for p, m in sorted(marks.items())]})
    return {"backfill": backfill_kwargs, "finalizer": finalizer_kwargs, "ops": ops}


def main():
    rng = random.Random(20260926)
    cases = [asyncio.run(run_case(rng)) for _ in range(160)]
    cases += [asyncio.run(run_case(rng, wide=True)) for _ in range(4)]
    with gzip.open(HERE / "finalizer_golden.json.gz", "wt", compresslevel=9) as fh:
        fh.write(json.dumps(cases, separators=(",", ":")) + "\n")
    passes = [o for c in cases for o in c["ops"] if o["op"] == "finalize"]
    print(f"cases={len(cases)} passes={len(passes)} finalized={sum(len(o['finalized']) for o in passes)} "
          f"comparisons={sum(len(o['comparisons']) for o in passes)} "
          f"deferred={sum(len(o['deferred']) for o in passes)} "
          f"skipped={sum(len(o['skipped']) for o in passes)} requests={sum(len(o['requests']) for o in passes)}")


if __name__ == "__main__":
    main()
