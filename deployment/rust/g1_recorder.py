#!/usr/bin/env python3
"""G1 recorder + verdict: Rust vs Python candle agreement over a 24h window.

Read-only against Redis (LRANGE/GET only); never calls Coinbase. Ships as a
plain file next to compare_stream.py (it imports that module's loaders).

    python3 g1_recorder.py sample  --out g1.jsonl [--redis-url URL]
    python3 g1_recorder.py run     --out g1.jsonl --interval 300
    python3 g1_recorder.py verdict --in g1.jsonl --hours 24      # exit 0/1/2

Agreement per (product, timeframe) sample, over the COMMON window
[max(first start of each side), min(last start of each side)]:

    agreement = candles with equal OHLCV in both / |union of starts in either|

A candle present in only one stream inside the window is a mismatch; warmup
depth differences outside the window are ignored. Non-canonical candles are
included; canonical-only figures are recorded alongside.

Stall detection: a series is LAGGING when the two newest starts differ by more than
--max-lag-intervals (default 3) timeframe intervals, or either newest start trails the
sample time by more than max-lag + 1 intervals. Lagging series count as coverage holes
and the leading stream's candles past the other's newest start are added to the union
as mismatches (`lag_candles`). `verdict` is insufficient when consecutive samples are
more than --max-gap-seconds apart (default max(3 x median gap, 1800)) or any hour
bucket of the window has no sample. `run` takes an flock on --out: one recorder per file.

Whole-series holes count too: a series in the requirements with data in only one
stream (or no overlap) lowers coverage = 1 - holes / series-with-any-data, and a
timeframe never compared (union 0) fails.

Verdict passes when, for EVERY timeframe, the pooled agreement over the window
(sum matches / sum union) >= --min-pooled AND no single sample is below
--min-sample AND series coverage >= --min-coverage.
Exit 0 pass, 1 fail, 2 insufficient data (fail closed).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_stream as cs  # noqa: E402  one implementation of loading/decoding/equality

DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"
MIN_POOLED = 0.995
MIN_SAMPLE = 0.97
MIN_COVERAGE = 0.995
MAX_LAG_INTERVALS = 3
DEFAULT_CHUNK = 250
MIN_MAX_GAP_SECONDS = 1800
TOP_N = 20
SAMPLE_EXAMPLES = 20       # mismatches kept per timeframe per sample line
DEFAULT_TAIL = 120         # newest candles read per series (bounds Redis/memory cost)
MAX_LINE_BYTES = 256 * 1024
MIN_WINDOW_FRACTION = 0.95
MAX_STALENESS_SECONDS = 1800
CAUSES = ("missing-in-rust", "missing-in-python", "price-differs", "volume-differs")
# Copied from app.utils.candle_utils.TIMEFRAME_MAP (this file ships stdlib-only); a test
# asserts it stays identical. ONE_MONTH is the app's 30-day approximation.
TF_SECONDS = {"ONE_MINUTE": 60, "THREE_MINUTE": 180, "FIVE_MINUTE": 300, "TEN_MINUTE": 600,
              "FIFTEEN_MINUTE": 900, "THIRTY_MINUTE": 1800, "ONE_HOUR": 3600, "TWO_HOUR": 7200,
              "FOUR_HOUR": 14400, "SIX_HOUR": 21600, "ONE_DAY": 86400, "TWO_DAY": 172800,
              "THREE_DAY": 259200, "ONE_WEEK": 604800, "TWO_WEEK": 1209600, "ONE_MONTH": 2592000}


def _canonical(c: dict) -> bool:
    return not c.get("x", True) and c.get("n") == 0


def cause_bucket(py: dict | None, rs: dict | None) -> str | None:
    """Mismatch cause, or None when OHLCV agrees. Trade-count-only differences
    are not mismatches (canonical REST candles carry n=0) and bucket as
    'trade-count-differs' only via `trade_count_differs`."""
    if py is None:
        return "missing-in-python"
    if rs is None:
        return "missing-in-rust"
    if cs.ohlcv_equal(py, rs):
        return None
    if any(py.get(f) != rs.get(f) for f in ("o", "h", "l", "c")):
        return "price-differs"
    return "volume-differs"


def trade_count_differs(py: dict, rs: dict) -> bool:
    return cs.ohlcv_equal(py, rs) and py.get("n") != rs.get("n")


def agreement(py: dict, rs: dict) -> dict | None:
    """Counts over the common window of two decoded series (start -> candle);
    None when either side is empty or the windows do not overlap."""
    if not py or not rs:
        return None
    lo, hi = max(min(py), min(rs)), min(max(py), max(rs))
    if lo > hi:
        return None
    starts = sorted({s for s in list(py) + list(rs) if lo <= s <= hi})
    out = {"matches": 0, "union": len(starts), "trade_count_diff": 0, "mismatches": []}
    for s in starts:
        a, b = py.get(s), rs.get(s)
        cause = cause_bucket(a, b)
        if cause is None:
            out["matches"] += 1
            out["trade_count_diff"] += trade_count_differs(a, b)
        else:
            out["mismatches"].append({"start": s, "cause": cause, "python": a, "rust": b})
    return out


def _new_tf() -> dict:
    return {"series_expected": 0, "series_missing_rust": 0, "series_missing_python": 0,
            "series_no_overlap": 0, "series_both_empty": 0, "series_lagging": 0,
            "lag_candles": 0,
            "series": 0, "matches": 0, "union": 0, "python_only": 0, "rust_only": 0, "price_diff": 0,
            "volume_diff": 0, "trade_count_diff": 0, "canonical_matches": 0, "canonical_union": 0,
            "examples": []}


def lag_state(py: dict, rs: dict, secs: int | None, now: float, max_lag: int) -> tuple[bool, int]:
    """(lagging, lag_candles). A series lags when the streams' newest starts differ by
    more than `max_lag` intervals (then the leading stream's candles beyond the other's
    newest start are stalled-tail mismatches) or either newest start is over
    max_lag + 1 intervals behind `now`."""
    if not secs:  # unknown timeframe: fail closed (caller marks it)
        return True, 0
    py_new, rs_new = max(py), max(rs)
    if abs(py_new - rs_new) > max_lag * secs:
        lead, trail = (py, rs_new) if py_new > rs_new else (rs, py_new)
        return True, sum(1 for s in lead if s > trail)
    return now - min(py_new, rs_new) > (max_lag + 1) * secs, 0


def _accumulate(per_tf: dict, ordered: list, lists: list, now: float, max_lag: int) -> int:
    compared = 0
    for i, (product, tf) in enumerate(ordered):
        py, rs = cs.decode(lists[2 * i]), cs.decode(lists[2 * i + 1])
        t = per_tf.setdefault(tf, _new_tf())
        t["series_expected"] += 1
        res = agreement(py, rs)
        if res is None:
            gap = ("series_both_empty" if not py and not rs else "series_missing_rust" if not rs
                   else "series_missing_python" if not py else "series_no_overlap")
            t[gap] += 1
            continue
        compared += 1
        t["series"] += 1
        lagging, lag_candles = lag_state(py, rs, TF_SECONDS.get(tf), now, max_lag)
        if tf not in TF_SECONDS:
            t["unknown_timeframe"] = True
        t["series_lagging"] += lagging
        t["lag_candles"] += lag_candles
        t["matches"] += res["matches"]
        t["union"] += res["union"] + lag_candles
        t["trade_count_diff"] += res["trade_count_diff"]
        for m in res["mismatches"]:
            key = {"missing-in-rust": "python_only", "missing-in-python": "rust_only",
                   "price-differs": "price_diff", "volume-differs": "volume_diff"}[m["cause"]]
            t[key] += 1
            t["examples"].append({"product": product, **m})
        can = agreement({k: v for k, v in py.items() if _canonical(v)},
                        {k: v for k, v in rs.items() if _canonical(v)})
        if can:
            t["canonical_matches"] += can["matches"]
            t["canonical_union"] += can["union"]
    return compared


def _trim_examples(per_tf: dict, examples: int) -> None:
    for t in per_tf.values():
        t["examples"] = sorted(t["examples"], key=lambda e: -e["start"])[:examples]


def build_sample(chunks, ordered: list, now: float, examples: int = SAMPLE_EXAMPLES,
                 max_lag: int = MAX_LAG_INTERVALS) -> dict:
    """One sample record from an iterable of (sub_ordered, raw lists) chunks; each
    chunk is decoded, aggregated and released before the next is touched."""
    per_tf: dict[str, dict] = {}
    compared = 0
    for sub, lists in chunks:
        compared += _accumulate(per_tf, sub, lists, now, max_lag)
        _trim_examples(per_tf, examples)
    return {"v": 3, "ts": now, "products_compared": len({p for p, _ in ordered}),
            "series_compared": compared, "per_timeframe": dict(sorted(per_tf.items()))}


def bound_line(record: dict) -> str:
    """Serialize; drop examples if the line would exceed MAX_LINE_BYTES."""
    line = json.dumps(record, separators=(",", ":"))
    if len(line.encode()) > MAX_LINE_BYTES:
        for t in record["per_timeframe"].values():
            t["examples"] = []
        record["examples_dropped"] = True
        line = json.dumps(record, separators=(",", ":"))
    if len(line.encode()) > MAX_LINE_BYTES:
        raise ValueError("sample line exceeds MAX_LINE_BYTES even without examples")
    return line


def append_line(path: str, line: str) -> None:
    """Single O_APPEND write (atomic for one line) then fsync."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
    try:
        os.write(fd, (line + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def take_sample(r, out: str, tail: int = DEFAULT_TAIL, examples: int = SAMPLE_EXAMPLES,
                now: float | None = None, chunk: int = DEFAULT_CHUNK,
                max_lag_intervals: int = MAX_LAG_INTERVALS) -> dict:
    raw = r.get(cs.REQUIREMENTS_KEY)
    if raw is None:
        raise RuntimeError(f"{cs.REQUIREMENTS_KEY} is missing")
    ordered = sorted({(p, t) for p, t, _n in json.loads(raw)["requirements"]})
    record = build_sample(cs.iter_histories(r, ordered, tail, chunk), ordered,
                          time.time() if now is None else now, examples, max_lag_intervals)
    append_line(out, bound_line(record))
    return record


# ---------------------------------------------------------------- verdict

def read_samples(path: str) -> tuple[list[dict], int]:
    samples, bad = [], 0
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
                if not isinstance(rec["ts"], (int, float)) or not isinstance(rec["per_timeframe"], dict):
                    raise TypeError("bad shape")
                samples.append(rec)
            except (ValueError, KeyError, TypeError):
                bad += 1
    return samples, bad


def _pct(m: int, u: int) -> float | None:
    return m / u if u else None


def recording_gap_reasons(win: list[dict], cutoff: float, hours: float,
                          max_gap_seconds: float | None) -> list[str]:
    """Gaps BETWEEN samples: the largest consecutive gap, and every hour bucket of the window."""
    out = []
    gaps = [(b["ts"] - a["ts"], a["ts"]) for a, b in zip(win, win[1:])]
    if gaps:
        ordered = sorted(g for g, _ in gaps)
        limit = max_gap_seconds if max_gap_seconds is not None else max(
            3 * ordered[len(ordered) // 2], MIN_MAX_GAP_SECONDS)
        big, at = max(gaps)
        if big > limit:
            out.append(f"recording gap of {big / 3600:.2f}h at {at:.0f}")
    buckets = math.ceil(hours)
    seen = {min(int((s["ts"] - cutoff) // 3600), buckets - 1) for s in win}
    out.extend(f"no samples in hour {h}" for h in range(buckets) if h not in seen)
    return out


def evaluate(samples: list[dict], now: float, hours: float, min_samples: int, min_pooled: float,
             min_sample: float, top_n: int, malformed: int = 0, min_coverage: float = MIN_COVERAGE,
             max_gap_seconds: float | None = None) -> dict:
    cutoff = now - hours * 3600
    win = sorted((s for s in samples if cutoff <= s["ts"] <= now), key=lambda s: s["ts"])
    report = {"hours": hours, "samples": len(win), "malformed_lines_skipped": malformed,
              "min_pooled": min_pooled, "min_sample": min_sample, "min_coverage": min_coverage,
              "per_timeframe": {}}
    reasons = []
    if len(win) < min_samples:
        reasons.append(f"only {len(win)} samples, need {min_samples}")
    if win:
        span = win[-1]["ts"] - win[0]["ts"]
        report["window_seconds"] = span
        if span < hours * 3600 * MIN_WINDOW_FRACTION:
            reasons.append(f"window {span / 3600:.2f}h shorter than {MIN_WINDOW_FRACTION:.0%} of {hours}h")
        if now - win[-1]["ts"] > MAX_STALENESS_SECONDS:
            reasons.append(f"newest sample is {now - win[-1]['ts']:.0f}s old")
    if win:
        reasons.extend(recording_gap_reasons(win, cutoff, hours, max_gap_seconds))
    legacy = sum(1 for s in win if s.get("v", 1) < 3)
    if legacy:
        reasons.append(f"{legacy} samples predate lag detection (recorded by an older recorder); "
                       "start the 24h run on a fresh file")
    if win and not any("series_expected" in t for s in win for t in s["per_timeframe"].values()):
        reasons.append("samples lack coverage fields")
    if reasons:
        report.update(verdict="insufficient", reasons=reasons)
        return report
    tfs = sorted({tf for s in win for tf in s["per_timeframe"]})
    failures = []
    for tf in tfs:
        rows = [s["per_timeframe"][tf] for s in win if tf in s["per_timeframe"]]
        m, u = sum(r["matches"] for r in rows), sum(r["union"] for r in rows)
        cm, cu = sum(r.get("canonical_matches", 0) for r in rows), sum(r.get("canonical_union", 0) for r in rows)
        per_sample = [(_pct(r["matches"], r["union"]), s["ts"]) for s in win
                      for r in [s["per_timeframe"].get(tf)] if r and r["union"]]
        worst = min(per_sample, default=(None, None))
        causes = {c: 0 for c in CAUSES}
        for r in rows:
            causes["missing-in-rust"] += r.get("python_only", 0)
            causes["missing-in-python"] += r.get("rust_only", 0)
            causes["price-differs"] += r.get("price_diff", 0)
            causes["volume-differs"] += r.get("volume_diff", 0)
        seen: dict = {}
        for s in win:
            for e in s["per_timeframe"].get(tf, {}).get("examples", []):
                k = (e["product"], e["start"])
                seen.setdefault(k, {**e, "samples_seen": 0})["samples_seen"] += 1
        top = sorted(seen.values(), key=lambda e: (-e["samples_seen"], -e["start"]))[:top_n]
        pooled = _pct(m, u)
        expected = sum(r.get("series_expected", 0) - r.get("series_both_empty", 0) for r in rows)
        holes = sum(r.get("series_missing_rust", 0) + r.get("series_missing_python", 0)
                    + r.get("series_no_overlap", 0) + r.get("series_lagging", 0) for r in rows)
        coverage = 1 - holes / expected if expected else None
        why = []
        if any(r.get("unknown_timeframe") for r in rows):
            why.append(f"unknown timeframe {tf}")
        if not u:
            why.append("never compared")
        else:
            if pooled < min_pooled:
                why.append(f"pooled {pooled:.4f} < {min_pooled}")
            if worst[0] is not None and worst[0] < min_sample:
                why.append(f"worst sample {worst[0]:.4f} < {min_sample}")
            if coverage is None or coverage < min_coverage:
                why.append(f"coverage {coverage} < {min_coverage}")
        ok = not why
        if not ok:
            failures.append(tf)
        report["per_timeframe"][tf] = {
            "pooled": pooled, "coverage": coverage, "series_holes": holes,
            "lagging_series": sum(r.get("series_lagging", 0) for r in rows),
            "lag_candles": sum(r.get("lag_candles", 0) for r in rows), "series_expected": expected,
            "fail_reasons": why, "canonical_pooled": _pct(cm, cu), "matches": m, "union": u,
            "worst_sample": worst[0], "worst_sample_ts": worst[1], "pass": ok,
            "mismatch_causes": causes, "trade_count_diff_candles": sum(r.get("trade_count_diff", 0) for r in rows),
            "top_mismatches": top}
    report["failed_timeframes"] = failures
    report["verdict"] = "pass" if not failures and tfs else "fail"
    return report


def human_summary(rep: dict) -> str:
    lines = [f"G1 verdict: {rep['verdict'].upper()}  samples={rep['samples']} hours={rep['hours']} "
             f"malformed_skipped={rep['malformed_lines_skipped']}"]
    for reason in rep.get("reasons", []):
        lines.append(f"  insufficient: {reason}")
    for tf, t in rep["per_timeframe"].items():
        pooled = "n/a" if t["pooled"] is None else f"{100 * t['pooled']:.3f}%"
        worst = "n/a" if t["worst_sample"] is None else f"{100 * t['worst_sample']:.2f}%"
        cov = "n/a" if t["coverage"] is None else f"{100 * t['coverage']:.3f}%"
        lines.append(f"  {tf:15s} pooled={pooled} coverage={cov} worst_sample={worst} "
                     f"{'PASS' if t['pass'] else 'FAIL'} causes={t['mismatch_causes']}")
    return "\n".join(lines)


# -------------------------------------------------------------------- CLI

def _client(url: str):
    import redis  # the app venv has it
    return redis.Redis.from_url(url, decode_responses=True)


def run_loop(r, out: str, interval: float, tail: int, examples: int, stop: threading.Event,
             chunk: int = DEFAULT_CHUNK, max_lag: int = MAX_LAG_INTERVALS) -> None:
    while not stop.is_set():
        started = time.monotonic()
        try:
            rec = take_sample(r, out, tail, examples, chunk=chunk, max_lag_intervals=max_lag)
            print(f"sample ok series={rec['series_compared']}", file=sys.stderr, flush=True)
        except Exception as exc:  # noqa: BLE001 a failed sample is a gap, never fatal
            print(f"sample failed: {exc!r}", file=sys.stderr, flush=True)
        stop.wait(max(0.0, interval - (time.monotonic() - started)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sample", "run"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.add_argument("--redis-url", default=os.environ.get("REDIS_URL", DEFAULT_REDIS_URL))
        p.add_argument("--tail", type=int, default=DEFAULT_TAIL, help="newest candles per series (0 = all)")
        p.add_argument("--examples", type=int, default=SAMPLE_EXAMPLES)
        p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK, help="series per Redis pipeline execute")
        p.add_argument("--max-lag-intervals", type=int, default=MAX_LAG_INTERVALS)
        if name == "run":
            p.add_argument("--interval", type=float, default=300.0)
    v = sub.add_parser("verdict")
    v.add_argument("--in", dest="infile", required=True)
    v.add_argument("--hours", type=float, default=24.0)
    v.add_argument("--min-samples", type=int, default=200)
    v.add_argument("--min-pooled", type=float, default=MIN_POOLED)
    v.add_argument("--min-sample", type=float, default=MIN_SAMPLE)
    v.add_argument("--min-coverage", type=float, default=MIN_COVERAGE)
    v.add_argument("--max-gap-seconds", type=float, default=None,
                   help="largest allowed gap between samples (default max(3 x median gap, 1800))")
    v.add_argument("--top", type=int, default=TOP_N)
    v.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)

    if args.cmd == "verdict":
        samples, bad = read_samples(args.infile)
        rep = evaluate(samples, time.time() if args.now is None else args.now, args.hours, args.min_samples,
                       args.min_pooled, args.min_sample, args.top, bad, args.min_coverage, args.max_gap_seconds)
        print(json.dumps(rep, indent=1))
        print(human_summary(rep), file=sys.stderr)
        return {"pass": 0, "fail": 1}.get(rep["verdict"], 2)

    lock_fd = None
    if args.cmd == "run":  # one recorder per file: the gap check does not dedupe samples
        lock_fd = os.open(args.out, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"another recorder is already running on {args.out}", file=sys.stderr)
            return 2
    r = _client(args.redis_url)
    if args.cmd == "sample":
        try:
            rec = take_sample(r, args.out, args.tail, args.examples, chunk=args.chunk,
                              max_lag_intervals=args.max_lag_intervals)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"ts": rec["ts"], "series_compared": rec["series_compared"]}))
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    run_loop(r, args.out, args.interval, args.tail, args.examples, stop, args.chunk, args.max_lag_intervals)
    os.close(lock_fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
