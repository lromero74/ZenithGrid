#!/usr/bin/env python3
"""Compare the Rust shadow stream's candle histories with the Python stream's.

Run on the prod host inside zenith-box with the backend venv (it needs the
`redis` package):

    distrobox enter zenith-box -- ~/ZenithGrid/backend/venv/bin/python3 \\
        ~/ZenithGrid-rs/current/compare_stream.py [--redis-url URL] [--examples N]

Read-only: it only GETs/LRANGEs both namespaces. For every series the trader
publishes in zenith:market-stream:requirements it compares candles whose
start both histories hold, and prints a JSON summary per timeframe.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict

REQUIREMENTS_KEY = "zenith:market-stream:requirements"
PY_HISTORY = "zenith:market-stream:candle-history"
RS_HISTORY = "zenith:market-stream-rs:candle-history"
FIELDS = ("o", "h", "l", "c", "q", "n", "x", "xn", "xt")
# Market values only: Python's canonical REST-finalized candles carry n=0, so
# trade-count metadata differs from raw live candles with identical prices.
OHLCV = ("o", "h", "l", "c", "q")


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
        if all(a.get(f) == b.get(f) for f in OHLCV):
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    parser.add_argument("--examples", type=int, default=3)
    parser.add_argument("--canonical-only", action="store_true",
                        help="Compare only canonical candles (synthetic=false & n=0) from both sides for ONE_MINUTE")
    args = parser.parse_args(argv)

    import redis  # the backend venv has it

    r = redis.Redis.from_url(args.redis_url, decode_responses=True)
    raw = r.get(REQUIREMENTS_KEY)
    if raw is None:
        print(f"{REQUIREMENTS_KEY} is missing", file=sys.stderr)
        return 2
    series = {(p, t) for p, t, _n in json.loads(raw)["requirements"]}
    pipe = r.pipeline(transaction=False)
    ordered = sorted(series)
    for p, t in ordered:
        pipe.lrange(f"{PY_HISTORY}:{p}:{t}", 0, -1)
        pipe.lrange(f"{RS_HISTORY}:{p}:{t}", 0, -1)
    lists = pipe.execute()
    per_series = {
        key: compare_series(lists[2 * i], lists[2 * i + 1], args.canonical_only)
        for i, key in enumerate(ordered)
    }
    health = r.get("zenith:market-stream-rs:health")
    print(json.dumps({
        "requirements_version": json.loads(raw).get("version"),
        "rust_health": json.loads(health) if health else None,
        "by_timeframe": summarize(per_series, args.examples),
        "canonical_filter": args.canonical_only,
    }, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
