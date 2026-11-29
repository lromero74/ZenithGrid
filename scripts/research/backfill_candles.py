#!/usr/bin/env python3
"""Permanent, resumable candle archive for research (stdlib only; nothing in the live path).

Pages BACKWARDS from now, 300 candles per request, per (timeframe, product), and writes a
gzip CSV per pair (start,open,high,low,close,volume), deduped by start and sorted. Re-running
fetches only the gap after the newest archived candle plus any missing older depth.

Rate safety (prod shares the IP): token bucket (--rpm, default 30) with +/-10% jitter, honors
Retry-After, sequential, and ABORTS the run (exit 3) on the first HTTP 429 unless
--continue-on-429. --dry-run prints the request plan with no network.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import os
import random
import sys
import time
from pathlib import Path

TIMEFRAMES = {"ONE_DAY": 86400, "ONE_HOUR": 3600, "FIFTEEN_MINUTE": 900, "FIVE_MINUTE": 300}
DEFAULT_DEPTH_DAYS = {"ONE_DAY": None, "ONE_HOUR": 365, "FIFTEEN_MINUTE": 180, "FIVE_MINUTE": 60}
MAX_CANDLES = 300
# Hard floor for "all history" (depth None): Coinbase's earliest candles are 2015-01-01 UTC.
# Without it a depth of "all" never terminates (NO-GO #14895).
FLOOR_EPOCH = 1420070400  # 2015-01-01T00:00:00Z
FIELDS = ["start", "open", "high", "low", "close", "volume"]
EXIT_RATE_LIMITED = 3


class RateLimited(Exception):
    """HTTP 429 from the public API (fetchers raise this; status 429)."""
    status = 429

    def __init__(self, retry_after=None):
        super().__init__(f"HTTP 429 (Retry-After={retry_after})")
        self.retry_after = retry_after


def _effective_floor(now, depth_seconds, floor):
    candidates = []
    if depth_seconds is not None:
        candidates.append(now - depth_seconds)
    if floor is not None:
        candidates.append(floor)
    return max(candidates) if candidates else None


def page_windows(now, granularity_seconds, depth_seconds=None, floor=None):
    """(start, end) windows paging backwards from now, MAX_CANDLES per window.

    Stops once a window reaches the effective floor (depth and/or explicit floor).
    """
    span = MAX_CANDLES * granularity_seconds
    stop_at = _effective_floor(now, depth_seconds, floor)
    if stop_at is None:
        stop_at = FLOOR_EPOCH
    cursor = now
    while True:
        start = cursor - span
        yield (start, cursor)
        if stop_at is not None and start <= stop_at:
            return
        cursor = start


def resume_windows(existing, now, granularity_seconds, depth_seconds=None, floor=None):
    """Windows still needed: the gap after the newest archived candle, plus older depth."""
    if not existing:
        return list(page_windows(now, granularity_seconds, depth_seconds, floor))
    newest = max(c["start"] for c in existing)
    oldest = min(c["start"] for c in existing)
    plan = []
    if now - newest > granularity_seconds:
        plan.extend(page_windows(now, granularity_seconds, None, floor=newest))
    stop_at = _effective_floor(now, depth_seconds, floor)
    if stop_at is not None and oldest > stop_at:
        plan.extend(page_windows(oldest, granularity_seconds, None, floor=stop_at))
    return plan


def merge_candles(old, new):
    by_start = {}
    for row in list(old) + list(new):
        by_start[int(row["start"])] = row
    return [by_start[k] for k in sorted(by_start)]


def read_candles(path: Path):
    if not path.exists():
        return []
    with gzip.open(path, "rt", newline="") as fh:
        reader = csv.DictReader(fh)
        return [
            {"start": int(r["start"]), "open": float(r["open"]), "high": float(r["high"]),
             "low": float(r["low"]), "close": float(r["close"]), "volume": float(r["volume"])}
            for r in reader
        ]


def write_candles_atomic(path: Path, candles) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(FIELDS)
    for c in sorted(candles, key=lambda c: c["start"]):
        writer.writerow([c["start"], c["open"], c["high"], c["low"], c["close"], c["volume"]])
    try:
        with gzip.open(tmp, "wt", newline="") as fh:
            fh.write(buf.getvalue())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


class RateLimiter:
    """Token bucket at `rpm`, +/-10% jitter per interval, honoring Retry-After via backoff()."""

    def __init__(self, rpm=30, clock=time.monotonic, sleep=time.sleep, rng=random.random):
        self.interval = 60.0 / rpm
        self.clock, self.sleep, self.rng = clock, sleep, rng
        self.next_at = 0.0

    def wait(self):
        now = self.clock()
        if now < self.next_at:
            self.sleep(self.next_at - now)
        factor = 0.9 + 0.2 * self.rng()
        self.next_at = self.clock() + self.interval * factor

    def backoff(self, retry_after=None):
        self.next_at = self.clock() + float(retry_after or 60)


def dry_run_plan(products, timeframes, depth_days, now, rpm):
    total = 0
    for tf in timeframes:
        gran = TIMEFRAMES[tf]
        days = depth_days.get(tf)
        depth = days * 86400 if days else None
        per = len(list(page_windows(now, gran, depth)))
        total += per * len(products)
    return {"requests": total, "eta_seconds": total * (60.0 / rpm)}


def candle_params(start, end, granularity):
    """Coinbase candle query: INTEGER epoch seconds (floats are rejected with HTTP 400)."""
    return {"start": str(int(start)), "end": str(int(end)), "granularity": granularity}


def run(products, timeframes, depth_days, out_dir: Path, fetch, clock, sleep, rpm,
        continue_on_429: bool, rng=random.random, wall_now=time.time) -> int:
    """`clock`/`sleep` pace the RateLimiter only; `wall_now` (time.time) builds the windows."""
    limiter = RateLimiter(rpm=rpm, clock=clock, sleep=sleep, rng=rng)
    for product in products:
        for tf in timeframes:
            gran = TIMEFRAMES[tf]
            days = depth_days.get(tf)
            depth = days * 86400 if days else None
            path = Path(out_dir) / tf / f"{product}.csv.gz"
            existing = read_candles(path)
            plan = resume_windows(existing, wall_now(), gran, depth)
            print(f"[{product} {tf}] archived={len(existing)} windows={len(plan)}", flush=True)
            new = []
            for start, end in plan:
                # Integer epoch seconds, never before the floor; a window wholly below it is past the listing.
                start, end = max(int(start), FLOOR_EPOCH), int(end)
                if end <= start:
                    break
                while True:
                    limiter.wait()
                    try:
                        rows = fetch(product, tf, start, end)
                    except Exception as exc:  # noqa: BLE001 - only 429 is special-cased
                        if getattr(exc, "status", None) != 429:
                            raise
                        if not continue_on_429:
                            print(f"ABORT: HTTP 429 on {product} {tf}; no further requests "
                                  f"(rerun later, or pass --continue-on-429)", flush=True)
                            return EXIT_RATE_LIMITED
                        limiter.backoff(getattr(exc, "retry_after", None))
                        print(f"429 on {product} {tf}; waiting and retrying this window", flush=True)
                        continue
                    new.extend(rows)
                    break
                if not rows:
                    # Paging backwards: an empty window means no listing this far back; stop the series.
                    break
            merged = merge_candles(existing, new)
            write_candles_atomic(path, merged)
            print(f"[{product} {tf}] total={len(merged)} new={len(new)} -> {path}", flush=True)
    return 0


def _real_fetch(product, granularity, start, end):  # pragma: no cover - live path, run by Louis only
    import asyncio

    from app.coinbase_api import public_market_data as pmd

    params = candle_params(start, end, granularity)
    try:
        data = asyncio.run(pmd._public_request(
            f"/api/v3/brokerage/market/products/{product}/candles", params, retry_on_failure=False,
        ))
    except Exception as exc:
        response = getattr(exc, "response", None)
        if response is not None and getattr(response, "status_code", None) == 429:
            raise RateLimited(response.headers.get("Retry-After")) from exc
        raise
    return [
        {"start": int(c["start"]), "open": float(c["open"]), "high": float(c["high"]),
         "low": float(c["low"]), "close": float(c["close"]), "volume": float(c["volume"])}
        for c in data.get("candles", [])
    ]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--products", help="comma list; default: online USD/USDC/BTC products")
    ap.add_argument("--timeframes", default=",".join(TIMEFRAMES))
    ap.add_argument("--depth-days", help="tf=days,... overrides (ONE_DAY empty = all)")
    ap.add_argument("--out", default=str(Path.home() / "zenith-research" / "candles"))
    ap.add_argument("--rpm", type=int, default=30)
    ap.add_argument("--continue-on-429", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    timeframes = [t.strip() for t in args.timeframes.split(",") if t.strip()]
    depth_days = dict(DEFAULT_DEPTH_DAYS)
    for item in (args.depth_days or "").split(","):
        if item.strip():
            tf, _, days = item.partition("=")
            depth_days[tf.strip()] = float(days) if days.strip() else None
    now = time.time()
    if args.products:
        products = [p.strip() for p in args.products.split(",") if p.strip()]
    else:
        import asyncio

        from app.coinbase_api import public_market_data as pmd
        listing = asyncio.run(pmd.list_products())
        products = sorted(
            p["product_id"] for p in listing
            if p.get("status") == "online" and p.get("quote_currency_id") in ("USD", "USDC", "BTC")
        )
    if args.dry_run:
        plan = dry_run_plan(products, timeframes, depth_days, now, args.rpm)
        print(f"products={len(products)} timeframes={timeframes} requests={plan['requests']} "
              f"eta={plan['eta_seconds'] / 60:.1f} min at {args.rpm} rpm (no network)")
        return 0
    return run(products, timeframes, depth_days, Path(args.out), _real_fetch,
               time.monotonic, time.sleep, args.rpm, args.continue_on_429, wall_now=time.time)


if __name__ == "__main__":
    sys.exit(main())
