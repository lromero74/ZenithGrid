#!/usr/bin/env python3
"""Compare the Rust shadow stream's candle histories with the Python stream's.

Run on the prod host with the backend venv (it needs the `redis` package):

    backend/venv/bin/python3 \\
        deployment/rust/compare_stream.py [--redis-url URL] [--examples N]

Read-only: it only GETs/LRANGEs both namespaces. For every series the trader
publishes in zenith:market-stream:requirements it compares candles whose
start both histories hold, and prints a JSON summary per timeframe.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from math import ceil

REQUIREMENTS_KEY = "zenith:market-stream:requirements"
PY_HISTORY = "zenith:market-stream:candle-history"
RS_HISTORY = "zenith:market-stream-rs:candle-history"
FIELDS = ("o", "h", "l", "c", "q", "n", "x", "xn", "xt")
# Market values only: Python's canonical REST-finalized candles carry n=0, so
# trade-count metadata differs from raw live candles with identical prices.
OHLCV = ("o", "h", "l", "c", "q")

# Timeframes Coinbase serves natively (THREE_MINUTE / FOUR_HOUR are synthetic).
NATIVE_SECONDS = {"ONE_MINUTE": 60, "FIVE_MINUTE": 300, "FIFTEEN_MINUTE": 900, "ONE_HOUR": 3600,
                  "SIX_HOUR": 21600, "ONE_DAY": 86400}
CB_FIELDS = {"o": "open", "h": "high", "l": "low", "c": "close", "q": "volume"}
CB_URL = "https://api.coinbase.com/api/v3/brokerage/market/products/{product}/candles"
CB_MAX_CANDLES = 350
SETTLE_SECONDS = 3600


def ohlcv_equal(a: dict, b: dict, numeric: bool = False) -> bool:
    """Market values agree. Exact encoded equality by default; `numeric` compares
    as decimals (Coinbase formats numbers differently from our encoding)."""
    if not numeric:
        return all(a.get(f) == b.get(f) for f in OHLCV)
    try:
        return all(Decimal(str(a.get(f))) == Decimal(str(b.get(f))) for f in OHLCV)
    except (InvalidOperation, ValueError):
        return False


TICK_MAX_DECIMALS = 12
PRICE_FIELDS = ("o", "h", "l", "c")


def decimals(value) -> int:
    """Decimal places of a price string ('0.00012' -> 5, '31.5' -> 1, '7' -> 0)."""
    exp = Decimal(str(value)).as_tuple().exponent
    return -exp if isinstance(exp, int) and exp < 0 else 0


def tick_size(*candles: dict) -> Decimal:
    """Heuristic price tick: 10^-d where d is the most decimals any o/h/l/c string of
    the given candles carries (capped at TICK_MAX_DECIMALS). The encoding strips no
    information we could use to learn the exchange's real increment, so a pair whose
    prices all happen to end in zeros is measured on a coarser tick than the exchange's (up to
    ~10x looser than the true tick per trailing zero)."""
    places = 0
    for c in candles:
        for f in PRICE_FIELDS:
            try:
                places = max(places, decimals(c.get(f)))
            except (InvalidOperation, ValueError):
                continue
    return Decimal(1).scaleb(-min(places, TICK_MAX_DECIMALS))


def price_diff_ticks(a: dict, b: dict) -> int | None:
    """Largest |o/h/l/c difference| in ticks (rounded up), or None if a price is unparsable."""
    if all(a.get(f) == b.get(f) for f in PRICE_FIELDS):
        return 0
    tick = tick_size(a, b)
    try:
        worst = max(abs(Decimal(str(a.get(f))) - Decimal(str(b.get(f)))) for f in PRICE_FIELDS)
    except (InvalidOperation, ValueError):
        return None
    return ceil(worst / tick)


def ohlcv_close(a: dict, b: dict, price_ticks: int = 1, volume_rel: float = 0.001) -> bool:
    """OHLC within `price_ticks` ticks and volume within `volume_rel` (relative)."""
    ticks = price_diff_ticks(a, b)
    if ticks is None or ticks > price_ticks:
        return False
    try:
        qa, qb = Decimal(str(a.get("q"))), Decimal(str(b.get("q")))
    except (InvalidOperation, ValueError):
        return False
    return abs(qa - qb) <= Decimal(str(volume_rel)) * max(abs(qa), abs(qb))


def cb_as_candle(cb: dict) -> dict:
    """A Coinbase REST candle in our o/h/l/c/q field names."""
    return {f: cb.get(name) for f, name in CB_FIELDS.items()}


def decode(entries) -> dict[int, dict]:
    """start -> candle payload; undecodable entries are skipped (counted by caller)."""
    out = {}
    for raw in entries:
        try:
            candle = json.loads(raw)
            out[int(candle["s"])] = candle
        except (ValueError, KeyError, TypeError):
            continue
    return out


def classify(py: dict, rs: dict) -> str:
    """Why two candles for the same start differ (first matching reason)."""
    if py.get("x") != rs.get("x"):
        return "synthetic_vs_real"
    if py.get("n") != rs.get("n"):
        return "trade_count"
    if py.get("q") != rs.get("q"):
        return "volume"
    if any(py.get(f) != rs.get(f) for f in ("o", "h", "l", "c")):
        return "price"
    return "metadata"


def compare_series(py_entries, rs_entries, canonical_only=False) -> dict:
    """Overlap statistics for one series. Equality is exact on the encoded
    fields (values AND their decimal formatting)."""
    py, rs = decode(py_entries), decode(rs_entries)

    # Filter to canonical candles if requested (ONE_MINUTE specific logic)
    if canonical_only:
        py = {k: v for k, v in py.items() if not v.get("x", True) and v.get("n") == 0}
        rs = {k: v for k, v in rs.items() if not v.get("x", True) and v.get("n") == 0}
    overlap = sorted(set(py) & set(rs))
    result = {"python": len(py), "rust": len(rs), "overlap": len(overlap), "match": 0, "ohlcv_match": 0,
              "mismatch": defaultdict(int), "examples": []}
    if overlap:
        lo, hi = overlap[0], overlap[-1]
        result["python_only_in_overlap"] = sum(1 for s in py if lo <= s <= hi and s not in rs)
        result["rust_only_in_overlap"] = sum(1 for s in rs if lo <= s <= hi and s not in py)
    for start in overlap:
        a, b = py[start], rs[start]
        if ohlcv_equal(a, b):
            result["ohlcv_match"] += 1
        if all(a.get(f) == b.get(f) for f in FIELDS):
            result["match"] += 1
        else:
            reason = classify(a, b)
            result["mismatch"][reason] += 1
            result["examples"].append({"start": start, "reason": reason, "python": a, "rust": b})
    result["mismatch"] = dict(result["mismatch"])
    return result


def summarize(per_series: dict[tuple[str, str], dict], examples: int) -> dict:
    by_tf: dict[str, dict] = {}
    for (_product, timeframe), r in sorted(per_series.items()):
        t = by_tf.setdefault(timeframe, {"series": 0, "series_with_overlap": 0, "overlap": 0, "match": 0,
                                         "ohlcv_match": 0,
                                         "mismatch": defaultdict(int), "python_only_in_overlap": 0,
                                         "rust_only_in_overlap": 0, "examples": []})
        t["series"] += 1
        t["series_with_overlap"] += bool(r["overlap"])
        t["overlap"] += r["overlap"]
        t["match"] += r["match"]
        t["ohlcv_match"] += r["ohlcv_match"]
        t["python_only_in_overlap"] += r.get("python_only_in_overlap", 0)
        t["rust_only_in_overlap"] += r.get("rust_only_in_overlap", 0)
        for k, v in r["mismatch"].items():
            t["mismatch"][k] += v
        for ex in r["examples"]:
            if len(t["examples"]) < examples:
                t["examples"].append({"product": _product, **ex})
    for t in by_tf.values():
        t["mismatch"] = dict(t["mismatch"])
        t["match_pct"] = round(100.0 * t["match"] / t["overlap"], 3) if t["overlap"] else None
        t["ohlcv_match_pct"] = round(100.0 * t["ohlcv_match"] / t["overlap"], 3) if t["overlap"] else None
    return by_tf


class RateLimited(Exception):
    """Coinbase answered HTTP 429."""


def coinbase_fetch(product: str, timeframe: str, start: int, end: int) -> list[dict]:
    """One public, unauthenticated candles request (<= 350 candles)."""
    url = (CB_URL.format(product=product)
           + f"?start={start}&end={end}&granularity={timeframe}")
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 fixed https URL
            return json.loads(resp.read().decode())["candles"]
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited() from exc
        raise


def settled_overlap(py_entries, rs_entries, timeframe: str, now: float) -> dict[int, tuple[dict, dict]]:
    """start -> (python, rust) for candles both hold whose window closed >= 1h ago."""
    secs = NATIVE_SECONDS[timeframe]
    py, rs = decode(py_entries), decode(rs_entries)
    cutoff = now - SETTLE_SECONDS
    return {s: (py[s], rs[s]) for s in sorted(set(py) & set(rs)) if s + secs <= cutoff}


def pick_series(candidates: list, n: int, seed: int) -> list:
    """Deterministic: sort, then a seeded sample of up to n."""
    ordered = sorted(candidates)
    return random.Random(seed).sample(ordered, min(n, len(ordered)))


def request_span(starts: list[int], secs: int) -> tuple[int, int]:
    """(start, end) covering the most recent <= 350 candles of `starts`."""
    end = starts[-1] + secs
    return max(starts[0], end - CB_MAX_CANDLES * secs), end


def score_candle(py: dict, rs: dict, cb: dict) -> str:
    cbc = cb_as_candle(cb)
    p, r = ohlcv_equal(py, cbc, numeric=True), ohlcv_equal(rs, cbc, numeric=True)
    return "both_match_cb" if p and r else "py_only_matches_cb" if p else \
        "rs_only_matches_cb" if r else "neither_matches_cb"


def _empty_gt() -> dict:
    return {"compared": 0, "both_match_cb": 0, "py_only_matches_cb": 0, "rs_only_matches_cb": 0,
            "neither_matches_cb": 0, "examples": []}


def tally_series(tally: dict, product: str, overlap: dict, cb_candles: list[dict], examples: int) -> None:
    by_start = {}
    for c in cb_candles:
        try:
            by_start[int(c["start"])] = c
        except (KeyError, ValueError, TypeError):
            continue
    for start in sorted(set(overlap) & set(by_start)):
        py, rs = overlap[start]
        verdict = score_candle(py, rs, by_start[start])
        tally["compared"] += 1
        tally[verdict] += 1
        if verdict != "both_match_cb" and len(tally["examples"]) < examples:
            tally["examples"].append({"product": product, "start": start, "python": py, "rust": rs,
                                      "coinbase": by_start[start]})


def finish_gt(tally: dict) -> dict:
    n = tally["compared"]
    tally["py_cb_match_pct"] = round(100.0 * (tally["both_match_cb"] + tally["py_only_matches_cb"]) / n, 3) \
        if n else None
    tally["rs_cb_match_pct"] = round(100.0 * (tally["both_match_cb"] + tally["rs_only_matches_cb"]) / n, 3) \
        if n else None
    return tally


def ground_truth(lists: dict, n: int, seed: int, interval: float, max_requests: int, examples: int,
                 now: float, fetch, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Three-way (python / rust / coinbase) agreement on settled candles.
    `lists` maps (product, timeframe) -> (python_entries, rust_entries)."""
    cands = {}
    for (product, tf), (py_e, rs_e) in lists.items():
        if tf in NATIVE_SECONDS:
            overlap = settled_overlap(py_e, rs_e, tf, now)
            if overlap:
                cands[(product, tf)] = overlap
    out = {"requests": 0, "errors": 0, "rate_limited": False, "by_timeframe": {}}
    last = None
    for product, tf in pick_series(list(cands), n, seed):
        if out["requests"] >= max_requests:
            break
        if last is not None and clock() - last < interval:
            sleep(interval - (clock() - last))
        last = clock()
        out["requests"] += 1
        starts = sorted(cands[(product, tf)])
        window = request_span(starts, NATIVE_SECONDS[tf])
        try:
            cb = fetch(product, tf, *window)
        except RateLimited:
            out["rate_limited"] = True
            break
        except Exception:  # noqa: BLE001 per-request failures are counted, never fatal
            out["errors"] += 1
            continue
        tally = out["by_timeframe"].setdefault(tf, _empty_gt())
        tally_series(tally, product, cands[(product, tf)], cb, examples)
    out["by_timeframe"] = {tf: finish_gt(t) for tf, t in sorted(out["by_timeframe"].items())}
    return out


def iter_histories(r, ordered: list, tail: int = 0, chunk: int = 0):
    """Yield (sub_ordered, lists) with at most `chunk` series per pipeline execute
    (0 = all at once), so a caller can aggregate and free each chunk. Read-only
    LRANGE; `tail` > 0 keeps only the newest `tail` entries per list."""
    start = -tail if tail > 0 else 0
    step = chunk if chunk > 0 else max(len(ordered), 1)
    for i in range(0, len(ordered), step):
        sub = ordered[i:i + step]
        pipe = r.pipeline(transaction=False)
        for p, t in sub:
            pipe.lrange(f"{PY_HISTORY}:{p}:{t}", start, -1)
            pipe.lrange(f"{RS_HISTORY}:{p}:{t}", start, -1)
        yield sub, pipe.execute()


def load_histories(r, ordered: list, tail: int = 0) -> list:
    """Both namespaces' raw candle lists, [py0, rs0, py1, rs1, ...] in `ordered` order."""
    out: list = []
    for _sub, lists in iter_histories(r, ordered, tail):
        out.extend(lists)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    parser.add_argument("--examples", type=int, default=3)
    parser.add_argument("--canonical-only", action="store_true",
                        help="Compare only canonical candles (synthetic=false & n=0) from both sides for ONE_MINUTE")
    parser.add_argument("--ground-truth", type=int, default=0, metavar="N",
                        help="Also check up to N series against Coinbase's own candles (public REST)")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--now", type=float, default=None, help="Override 'now' (epoch seconds)")
    parser.add_argument("--gt-interval", type=float, default=2.0, help="Min seconds between Coinbase requests")
    parser.add_argument("--gt-max-requests", type=int, default=60)
    args = parser.parse_args(argv)

    import redis  # the backend venv has it

    r = redis.Redis.from_url(args.redis_url, decode_responses=True)
    raw = r.get(REQUIREMENTS_KEY)
    if raw is None:
        print(f"{REQUIREMENTS_KEY} is missing", file=sys.stderr)
        return 2
    series = {(p, t) for p, t, _n in json.loads(raw)["requirements"]}
    ordered = sorted(series)
    lists = load_histories(r, ordered)
    per_series = {
        key: compare_series(lists[2 * i], lists[2 * i + 1], args.canonical_only)
        for i, key in enumerate(ordered)
    }
    health = r.get("zenith:market-stream-rs:health")
    summary = {
        "requirements_version": json.loads(raw).get("version"),
        "rust_health": json.loads(health) if health else None,
        "by_timeframe": summarize(per_series, args.examples),
        "canonical_filter": args.canonical_only,
    }
    if args.ground_truth > 0:
        pairs = {key: (lists[2 * i], lists[2 * i + 1]) for i, key in enumerate(ordered)}
        summary["ground_truth"] = ground_truth(
            pairs, args.ground_truth, args.seed, args.gt_interval, args.gt_max_requests, args.examples,
            args.now if args.now is not None else time.time(), coinbase_fetch)
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
