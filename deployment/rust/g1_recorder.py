#!/usr/bin/env python3
"""G1a recorder + verdict: are Rust's (and Python's) candles CORRECT vs Coinbase?

Schema v4. Read-only against Redis (LRANGE/GET only); the only network use is the
PUBLIC, unauthenticated Coinbase candles endpoint, once per --truth-interval inside `run`
(never the authenticated shared REST budget). Stdlib + redis-py; reuses compare_stream.py.

    python3 g1_recorder.py sample  --out g1.jsonl [--redis-url URL] [--with-truth]
    python3 g1_recorder.py run     --out g1.jsonl --interval 300 --truth-interval 3600
    python3 g1_recorder.py verdict --in g1.jsonl --hours 24 [--allow-universe-change] [--experimental]
    # verdict exit codes: 0 pass, 1 fail, 2 insufficient / refused / EXPERIMENTAL

WHY v4 (the original G1 was a flawed measurement): both builders make only 1m from ticks and
roll 3m..1d up from 1m; candles sampled shortly after close were caught mid-finalization;
Coinbase's own 1m candles sum to ~26-28% MORE volume than its native 15m, so the oracle is
Coinbase's candle of the SAME native timeframe (never a roll-up of its 1m); the expected series
set changed mid-run; and the examples were the 20 newest-start mismatches (age and
concentration unmeasurable). G1 is split: G1a (this module: correctness vs Coinbase) and G1b
(decision/signal equivalence: NOT implemented, see `g1b_decision_equivalence`).

DELIBERATE REDEFINITION (advisor consult 2026-11-10): the Python incumbent is NOT a valid
oracle (ground truth showed it often wrong vs Coinbase, e.g. 1m volume TRUMP py 66.1 vs CB 6.45
with Rust exact; 1d Python off 0.2-1.6%), so a correct Rust could never pass an exact-equality-
to-Python gate. Rust-vs-Python agreement and the clock-hour rule are therefore INFORMATIONAL
only (`incumbent_divergence` in the verdict: pooled, worst hour, causes, by age and provenance);
they add no fail reason and never change the exit code. G1a pass is NECESSARY, NOT SUFFICIENT
for the flip: the incumbent divergence figure is the INPUT to G1b (decision/signal equivalence,
still a stub), because the Python trader would see candles that differ from today's by that
amount. EXPECT G1a TO FAIL on 5m/15m/1h/6h until native-canonical slow candles are wired in
Rust (and enabled in Python): both builders roll those from 1m (STREAM_NATIVE_CANONICAL is off),
and measured 0.1-0.9% away from Coinbase's native candles.

THRESHOLDS (frozen here, before any data; flags may only make them STRICTER; relaxing one
needs --experimental, which prints EXPERIMENTAL and exits 2 whatever the result). GATES:
  series coverage >= MIN_COVERAGE (0.995: Rust must have the series); candles Python has in
  the settled common window that Rust lacks <= MAX_RUST_MISSING (0.005) of that window per
  timeframe (Rust-has/Python-lacks stays informational); >= MIN_SAMPLES (200) samples spanning
  >= 95% of --hours with no recording gap; --hours >= MIN_HOURS (24); an ADEQUATE universe:
  >= MIN_PRODUCTS (100) distinct products and >= MIN_SERIES_PER_TF (100) series per native
  timeframe in every sample (prod had 466 series at start, ~251 products per timeframe),
  else insufficient; the series universe (hash of the
  expected (product, timeframe) set) constant over that window;
  ground truth, for every timeframe Coinbase serves natively (1m 5m 15m 1h 6h 1d; 3m/10m/4h
  have none and are skipped): >= MIN_TRUTH_COMPARED (100) candles scored, Rust within
  TRUTH_PRICE_TICKS (1) tick on o/h/l/c and TRUTH_VOLUME_REL (0.1%) on volume of Coinbase's
  candle in >= TRUTH_MIN_AGREE (0.995) of them, and Rust >= Python - RUST_VS_PY_MARGIN (0.5 pp)
  on the same candles. On the CLI, --now and a --max-gap-seconds above 1800 also mark the
  verdict EXPERIMENTAL (exit 2): they defeat the staleness and recording-gap checks. Timeframes
  with no native Coinbase candle (3m 10m 4h) are NOT validated against the exchange; the verdict
  output says so (`validated_against_exchange: false`, `not_exchange_validated`). Recorder
  parameters weaker than SETTLE_*/MAX_LAG_INTERVALS also mark
  the verdict EXPERIMENTAL.

Settled: a candle is compared only once it closed >= settle age ago (SETTLE_1M_SECONDS = 600
for 1m, SETTLE_PERIODS = 2 candle periods for slower timeframes). Younger candles are
excluded from pass/fail and only counted (`live`). Rust-vs-Python agreement (informational) per
(product, timeframe) is over
the COMMON window of the two streams: matches / |union of settled starts|; a settled candle in
only one stream is a mismatch ("missing"). Counters are also kept per candle-age bucket, per
provenance class (native 'e' / synthetic 'x' / partial xn>0 / rest n==0 / live) and per price
difference in ticks (tick = 10^-d, d = most decimals among the candles' o/h/l/c strings,
capped at 12: a heuristic, see compare_stream.tick_size; it can be up to ~10x looser than the
exchange's true tick when prices have trailing zeros). Mismatch examples are a seeded RANDOM
reservoir (--seed, --examples) with age and both candles. A bounded set (200) of candles that
mismatched at first sight is re-compared on later samples and its time-to-agreement (or
still-open after --convergence-hours) persisted in <out>.convergence.json.

Two lag rules are counted separately: `series_lag_stale` (the series' newest candle trails now
by > --max-lag-intervals) and `series_lag_diverged` (the two streams' newest candles differ by
> that); either makes the series a coverage hole, and a diverged series adds the leader's
settled tail to the union as mismatches (`lag_candles`).

`verdict` computes over the longest window with a constant universe hash and is insufficient
(exit 2) if that window is shorter than 95% of --hours (--allow-universe-change evaluates the
whole window but marks it EXPERIMENTAL). It refuses samples that are not schema v4 or that mix
versions, and is insufficient on recording gaps (consecutive samples > --max-gap-seconds apart,
default max(3 x median gap, 1800) or an hour bucket with no sample). `run` takes an flock on
--out: one recorder per file.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import random
import signal
import sys
import threading
import time
from itertools import zip_longest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_stream as cs  # noqa: E402  one implementation of loading/decoding/equality/Coinbase fetch

SCHEMA_VERSION = 4
DEFAULT_REDIS_URL = "redis://127.0.0.1:6379/0"
# ---- pass bars: frozen before data; flags may only tighten them (see resolve_thresholds) ----
MIN_COVERAGE = 0.995
MIN_SAMPLES = 200
MIN_HOURS = 24             # --hours below this is a relaxation (EXPERIMENTAL); above is stricter
MAX_RUST_MISSING = 0.005   # python's settled candles (common window) that Rust lacks, as a share of the window
MIN_PRODUCTS = 100         # distinct products in the expected universe (prod: 466 series at start, ~251/timeframe)
MIN_SERIES_PER_TF = 100    # expected series per native timeframe
TRUTH_MIN_AGREE = 0.995
TRUTH_PRICE_TICKS = 1
TRUTH_VOLUME_REL = 0.001
RUST_VS_PY_MARGIN = 0.005
MIN_TRUTH_COMPARED = 100
SETTLE_1M_SECONDS = 600
SETTLE_PERIODS = 2
MAX_LAG_INTERVALS = 3
# ---- recorder defaults (not pass bars) ----
DEFAULT_CHUNK = 250
MIN_MAX_GAP_SECONDS = 1800
MAX_GAP_CEILING = MIN_MAX_GAP_SECONDS  # a larger --max-gap-seconds is a relaxation (EXPERIMENTAL)
TOP_N = 20
SAMPLE_EXAMPLES = 20       # random mismatches kept per timeframe per sample line
DEFAULT_TAIL = 120         # newest candles read per series (bounds Redis/memory cost)
MAX_LINE_BYTES = 256 * 1024
MIN_WINDOW_FRACTION = 0.95
MAX_STALENESS_SECONDS = 1800
CONVERGENCE_MAX_OPEN = 200
CONVERGENCE_MAX_CLOSED = 500
CONVERGENCE_HOURS = 6.0
TRUTH_INTERVAL_SECONDS = 3600
TRUTH_PER_TF = 20
TRUTH_MAX_REQUESTS = 80
TRUTH_REQUEST_SPACING = 0.3
TRUTH_EXAMPLES = 5
DEFAULT_TRUTH_FETCH = cs.coinbase_fetch     # public endpoint only
CAUSES = ("missing-in-rust", "missing-in-python", "price-differs", "volume-differs")
AGE_BUCKETS = (("lt10m", 600), ("10-30m", 1800), ("30-60m", 3600), ("1-6h", 21600), ("gt6h", None))
TICK_BUCKETS = ("0", "1", "2-5", "6-20", ">20")
# Copied from app.utils.candle_utils.TIMEFRAME_MAP (this file ships stdlib-only); a test
# asserts it stays identical. ONE_MONTH is the app's 30-day approximation.
TF_SECONDS = {"ONE_MINUTE": 60, "THREE_MINUTE": 180, "FIVE_MINUTE": 300, "TEN_MINUTE": 600,
              "FIFTEEN_MINUTE": 900, "THIRTY_MINUTE": 1800, "ONE_HOUR": 3600, "TWO_HOUR": 7200,
              "FOUR_HOUR": 14400, "SIX_HOUR": 21600, "ONE_DAY": 86400, "TWO_DAY": 172800,
              "THREE_DAY": 259200, "ONE_WEEK": 604800, "TWO_WEEK": 1209600, "ONE_MONTH": 2592000}


def g1b_decision_equivalence(*_args, **_kwargs):
    """Extension point for G1b: do Rust-built and Python-built candles lead the strategies to
    the SAME signals/decisions? Deliberately unimplemented (G1a first)."""
    # TODO(G1b): replay both candle sets through the signal path and compare decisions.
    raise NotImplementedError("G1b (decision equivalence) is not implemented; G1a only")


class Reservoir:
    """Seeded reservoir sample of up to k items (uniform over everything added)."""

    def __init__(self, k: int, rng: random.Random):
        self.k, self.rng, self.n, self.items = k, rng, 0, []

    def add(self, item) -> None:
        self.n += 1
        if len(self.items) < self.k:
            self.items.append(item)
        else:
            j = self.rng.randrange(self.n)
            if j < self.k:
                self.items[j] = item


def provenance(c: dict) -> str:
    """native (exchange 'e'), synthetic (no-trade fill 'x'), partial (some synthetic children
    xn>0), rest (n == 0: REST-finalized/rolled) or live (built from ticks)."""
    if c.get("e"):
        return "native"
    if c.get("x"):
        return "synthetic"
    if (c.get("xn") or 0) > 0:
        return "partial"
    return "rest" if c.get("n") == 0 else "live"


def age_bucket(age_seconds: float) -> str:
    for name, limit in AGE_BUCKETS:
        if limit is None or age_seconds < limit:
            return name
    return AGE_BUCKETS[-1][0]


def tick_bucket(ticks: int | None) -> str:
    if ticks is None or ticks > 20:
        return ">20"
    return "0" if ticks == 0 else "1" if ticks == 1 else "2-5" if ticks <= 5 else "6-20"


def settle_seconds(tf: str, secs: int, settle_1m: float, settle_periods: float) -> float:
    return settle_1m if tf == "ONE_MINUTE" else settle_periods * secs


def universe_hash(ordered) -> str:
    return hashlib.sha1("\n".join(f"{p}|{t}" for p, t in sorted(ordered)).encode()).hexdigest()[:16]


def cause_bucket(py: dict | None, rs: dict | None) -> str | None:
    """Mismatch cause, or None when OHLCV agrees. Trade-count-only differences
    are not mismatches (canonical REST candles carry n=0)."""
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


def agreement(py: dict, rs: dict, settled=lambda _s: True) -> dict | None:
    """Counts over the common window of two decoded series (start -> candle); None when
    either side is empty or the windows do not overlap. Only starts passing `settled` enter
    the union; the rest are counted in `live`. `rows` = [(start, py, rs, cause|None)]."""
    if not py or not rs:
        return None
    lo, hi = max(min(py), min(rs)), min(max(py), max(rs))
    if lo > hi:
        return None
    starts = sorted({s for s in list(py) + list(rs) if lo <= s <= hi})
    out = {"matches": 0, "union": 0, "live": 0, "trade_count_diff": 0, "rows": []}
    for s in starts:
        if not settled(s):
            out["live"] += 1
            continue
        a, b = py.get(s), rs.get(s)
        cause = cause_bucket(a, b)
        out["union"] += 1
        out["rows"].append((s, a, b, cause))
        if cause is None:
            out["matches"] += 1
            out["trade_count_diff"] += trade_count_differs(a, b)
    return out


class Convergence:
    """Bounded persisted set of candles that mismatched at first sight; tracks when (if) they
    agree later. State: {"open": {key: {"first": ts, "checks": n}}, "closed": [...]}."""

    def __init__(self, path: str | None, horizon_seconds: float = CONVERGENCE_HOURS * 3600,
                 max_open: int = CONVERGENCE_MAX_OPEN, max_closed: int = CONVERGENCE_MAX_CLOSED):
        self.path, self.horizon, self.max_open, self.max_closed = path, horizon_seconds, max_open, max_closed
        self.state = {"open": {}, "closed": []}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    loaded = json.load(fh)
                if isinstance(loaded.get("open"), dict) and isinstance(loaded.get("closed"), list):
                    self.state = loaded
            except (OSError, ValueError, AttributeError):
                pass  # a corrupt side file only loses convergence history
        self._by_series: dict = {}
        for key in self.state["open"]:
            p, tf, start = key.rsplit("|", 2)
            self._by_series.setdefault((p, tf), set()).add(int(start))

    def _close(self, key: str, now: float, status: str) -> None:
        entry = self.state["open"].pop(key)
        p, tf, start = key.rsplit("|", 2)
        self._by_series[(p, tf)].discard(int(start))
        self.state["closed"].append({"key": key, "first": entry["first"], "closed_at": now, "status": status,
                                     "seconds": now - entry["first"] if status == "agreed" else None})
        del self.state["closed"][:-self.max_closed]

    def observe(self, product: str, tf: str, py: dict, rs: dict, new_starts, now: float) -> None:
        for start in sorted(self._by_series.get((product, tf), ())):
            key = f"{product}|{tf}|{start}"
            a, b = py.get(start), rs.get(start)
            if a is not None and b is not None and cs.ohlcv_equal(a, b):
                self._close(key, now, "agreed")
            elif now - self.state["open"][key]["first"] > self.horizon:
                self._close(key, now, "still-open")
            else:
                self.state["open"][key]["checks"] += 1
        known = {c["key"] for c in self.state["closed"]}
        for start in new_starts:
            key = f"{product}|{tf}|{start}"
            if len(self.state["open"]) >= self.max_open:
                break
            if key not in self.state["open"] and key not in known:
                self.state["open"][key] = {"first": now, "checks": 0}
                self._by_series.setdefault((product, tf), set()).add(start)

    def summary(self) -> dict:
        taa = sorted(c["seconds"] for c in self.state["closed"] if c["status"] == "agreed")
        return {"open": len(self.state["open"]), "agreed": len(taa),
                "still_open": sum(c["status"] == "still-open" for c in self.state["closed"]),
                "tta_median": taa[len(taa) // 2] if taa else None, "tta_max": taa[-1] if taa else None}

    def save(self) -> None:
        if not self.path:
            return
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, separators=(",", ":"))
        os.replace(tmp, self.path)


def _new_tf(examples: int, rng: random.Random) -> dict:
    return {"series_expected": 0, "series_missing_rust": 0, "series_missing_python": 0,
            "series_no_overlap": 0, "series_both_empty": 0, "series_lagging": 0,
            "series_lag_stale": 0, "series_lag_diverged": 0, "lag_candles": 0,
            "series": 0, "matches": 0, "union": 0, "live": 0, "python_only": 0, "rust_only": 0, "price_diff": 0,
            "volume_diff": 0, "trade_count_diff": 0, "canonical_matches": 0, "canonical_union": 0,
            "age": {b: {"matches": 0, "price_diff": 0, "volume_diff": 0, "missing": 0} for b, _ in AGE_BUCKETS},
            "prov": {"python": {}, "rust": {}}, "ticks": {b: 0 for b in TICK_BUCKETS},
            "_res": Reservoir(examples, rng)}


def lag_state(py: dict, rs: dict, secs: int | None, now: float, max_lag: int,
              settled=lambda _s: True) -> tuple[bool, bool, int]:
    """(stale, diverged, lag_candles). stale: the series' newest candle (the newer of the two
    streams') trails `now` by more than `max_lag` intervals. diverged: the streams' newest
    starts differ by more than `max_lag` intervals; the leader's settled candles beyond the
    other's newest start are then stalled-tail mismatches (`lag_candles`)."""
    if not secs:  # unknown timeframe: fail closed (caller marks it)
        return True, False, 0
    py_new, rs_new = max(py), max(rs)
    stale = now - max(py_new, rs_new) > max_lag * secs
    if abs(py_new - rs_new) > max_lag * secs:
        lead, trail = (py, rs_new) if py_new > rs_new else (rs, py_new)
        return stale, True, sum(1 for s in lead if s > trail and settled(s))
    return stale, False, 0


def _canonical(c: dict) -> bool:
    return not c.get("x", True) and c.get("n") == 0 and not c.get("e")


def _tally_rows(t: dict, product: str, tf: str, res: dict, secs: int, now: float, pool) -> list[int]:
    """Fold the settled rows of one series into its timeframe tally; returns mismatch starts."""
    bad = []
    for s, a, b, cause in res["rows"]:
        age = now - (s + secs)
        ab = t["age"][age_bucket(age)]
        for side, c in (("python", a), ("rust", b)):
            if c is not None:
                pv = t["prov"][side].setdefault(provenance(c), {"n": 0, "mismatch": 0})
                pv["n"] += 1
                pv["mismatch"] += cause is not None
        ticks = cs.price_diff_ticks(a, b) if a is not None and b is not None else None
        if ticks is not None or (a is not None and b is not None):
            t["ticks"][tick_bucket(ticks)] += 1
        if cause is None:
            ab["matches"] += 1
        else:
            key = {"missing-in-rust": "python_only", "missing-in-python": "rust_only",
                   "price-differs": "price_diff", "volume-differs": "volume_diff"}[cause]
            t[key] += 1
            ab["missing" if key.endswith("only") else key] += 1
            bad.append(s)
            t["_res"].add({"product": product, "start": s, "cause": cause, "age_s": age, "ticks": ticks,
                           "prov": {"python": provenance(a) if a else None, "rust": provenance(b) if b else None},
                           "python": a, "rust": b})
        if pool is not None and a is not None and b is not None and tf in cs.NATIVE_SECONDS:
            pool.setdefault(tf, Reservoir(pool["_k"], pool["_rng"])).add((product, s, a, b))
    return bad


def _accumulate(per_tf: dict, ordered: list, lists: list, now: float, max_lag: int, *, examples: int,
                rng: random.Random, settle_1m: float, settle_periods: float, conv: Convergence | None,
                pool: dict | None) -> int:
    compared = 0
    for i, (product, tf) in enumerate(ordered):
        py, rs = cs.decode(lists[2 * i]), cs.decode(lists[2 * i + 1])
        t = per_tf.setdefault(tf, _new_tf(examples, rng))
        t["series_expected"] += 1
        secs = TF_SECONDS.get(tf)
        settle = settle_seconds(tf, secs, settle_1m, settle_periods) if secs else 0

        def settled(s, secs=secs, settle=settle):
            return not secs or s + secs + settle <= now
        res = agreement(py, rs, settled)
        if res is None:
            gap = ("series_both_empty" if not py and not rs else "series_missing_rust" if not rs
                   else "series_missing_python" if not py else "series_no_overlap")
            t[gap] += 1
            if conv:
                conv.observe(product, tf, py, rs, (), now)
            continue
        compared += 1
        t["series"] += 1
        stale, diverged, lag_candles = lag_state(py, rs, secs, now, max_lag, settled)
        if tf not in TF_SECONDS:
            t["unknown_timeframe"] = True
        t["series_lag_stale"] += stale
        t["series_lag_diverged"] += diverged
        t["series_lagging"] += stale or diverged
        t["lag_candles"] += lag_candles
        t["matches"] += res["matches"]
        t["live"] += res["live"]
        t["union"] += res["union"] + lag_candles
        t["trade_count_diff"] += res["trade_count_diff"]
        bad = _tally_rows(t, product, tf, res, secs or 0, now, pool)
        if conv:
            conv.observe(product, tf, py, rs, bad, now)
        can = agreement({k: v for k, v in py.items() if _canonical(v)},
                        {k: v for k, v in rs.items() if _canonical(v)}, settled)
        if can:
            t["canonical_matches"] += can["matches"]
            t["canonical_union"] += can["union"]
    return compared


def build_sample(chunks, ordered: list, now: float, examples: int = SAMPLE_EXAMPLES,
                 max_lag: int = MAX_LAG_INTERVALS, *, seed: int = 0, settle_1m: float = SETTLE_1M_SECONDS,
                 settle_periods: float = SETTLE_PERIODS, conv: Convergence | None = None,
                 truth: dict | None = None) -> dict:
    """One sample record from an iterable of (sub_ordered, raw lists) chunks; each chunk is
    decoded, aggregated and released before the next is touched. `truth` (a config dict, see
    take_sample) adds a ground-truth round against Coinbase."""
    rng = random.Random(f"{seed}:{now}")
    per_tf: dict[str, dict] = {}
    pool = {"_k": truth.get("per_tf", TRUTH_PER_TF), "_rng": rng} if truth is not None else None
    compared = 0
    for sub, lists in chunks:
        compared += _accumulate(per_tf, sub, lists, now, max_lag, examples=examples, rng=rng,
                                settle_1m=settle_1m, settle_periods=settle_periods, conv=conv, pool=pool)
    for t in per_tf.values():
        res = t.pop("_res")
        t["examples"], t["mismatches_total"] = res.items, res.n
    record = {"v": SCHEMA_VERSION, "ts": now, "universe_hash": universe_hash(ordered),
              "series_expected": len(ordered), "products_compared": len({p for p, _ in ordered}),
              "series_compared": compared,
              "params": {"settle_1m": settle_1m, "settle_periods": settle_periods, "max_lag": max_lag},
              "per_timeframe": dict(sorted(per_tf.items()))}
    if conv is not None:
        record["convergence"] = conv.summary()
    if truth is not None:
        record["truth"] = truth_round(pool, truth, now)
    return record


# ------------------------------------------------------- ground truth (public Coinbase)

def _new_truth_tf() -> dict:
    return {"compared": 0, "cb_missing": 0, "rust_ok": 0, "python_ok": 0, "rust_only_ok": 0,
            "python_only_ok": 0, "neither_ok": 0, "by_prov": {"python": {}, "rust": {}}, "examples": []}


def truth_round(pool: dict, cfg: dict, now: float) -> dict:
    """Score random settled candles present in BOTH streams against Coinbase's candle of the
    same native timeframe. One public request per candle, paced; the first 429 or other error
    ends the round (recorded). Items were chosen by seeded reservoir during aggregation."""
    fetch = cfg.get("fetch", DEFAULT_TRUTH_FETCH)
    sleep = cfg.get("sleep", time.sleep)
    spacing = cfg.get("interval", TRUTH_REQUEST_SPACING)
    max_requests = cfg.get("max_requests", TRUTH_MAX_REQUESTS)
    lanes = [[(tf, *item) for item in sorted(pool[tf].items, key=lambda i: (i[0], i[1]))]
             for tf in sorted(k for k in pool if not k.startswith("_"))]
    out = {"requests": 0, "errors": 0, "rate_limited": False, "error": None, "by_timeframe": {}}
    for item in (i for batch in zip_longest(*lanes) for i in batch if i is not None):
        if out["requests"] >= max_requests:
            break
        tf, product, start, py, rs = item
        if out["requests"]:
            sleep(spacing)
        out["requests"] += 1
        secs = cs.NATIVE_SECONDS[tf]
        t = out["by_timeframe"].setdefault(tf, _new_truth_tf())
        try:
            rows = fetch(product, tf, start, start + secs)
        except cs.RateLimited:
            out["rate_limited"], out["error"] = True, "http-429"
            break
        except Exception as exc:  # noqa: BLE001 any failure ends the round; recorded, never fatal
            out["errors"] += 1
            out["error"] = f"{type(exc).__name__}: {exc}"[:200]
            break
        cb = next((r for r in rows if str(r.get("start")) == str(start)), None)
        if cb is None:
            t["cb_missing"] += 1
            continue
        cbc = cs.cb_as_candle(cb)
        ok = {side: cs.ohlcv_close(c, cbc, TRUTH_PRICE_TICKS, TRUTH_VOLUME_REL)
              for side, c in (("python", py), ("rust", rs))}
        t["compared"] += 1
        for side, c in (("python", py), ("rust", rs)):
            t[f"{side}_ok"] += ok[side]
            pv = t["by_prov"][side].setdefault(provenance(c), {"n": 0, "ok": 0})
            pv["n"] += 1
            pv["ok"] += ok[side]
        t["rust_only_ok"] += ok["rust"] and not ok["python"]
        t["python_only_ok"] += ok["python"] and not ok["rust"]
        t["neither_ok"] += not ok["rust"] and not ok["python"]
        if not (ok["rust"] and ok["python"]) and len(t["examples"]) < TRUTH_EXAMPLES:
            t["examples"].append({"product": product, "start": start, "python": py, "rust": rs, "coinbase": cb,
                                  "age_s": now - (start + secs)})
    out["by_timeframe"] = dict(sorted(out["by_timeframe"].items()))
    return out


def bound_line(record: dict) -> str:
    """Serialize; drop examples if the line would exceed MAX_LINE_BYTES."""
    line = json.dumps(record, separators=(",", ":"))
    if len(line.encode()) > MAX_LINE_BYTES:
        for t in record["per_timeframe"].values():
            t["examples"] = []
        for t in record.get("truth", {}).get("by_timeframe", {}).values():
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
                max_lag_intervals: int = MAX_LAG_INTERVALS, *, seed: int = 0,
                settle_1m: float = SETTLE_1M_SECONDS, settle_periods: float = SETTLE_PERIODS,
                convergence_hours: float = CONVERGENCE_HOURS, truth: dict | None = None) -> dict:
    """Append one v4 sample line to `out`. `truth` = {"per_tf", "max_requests", "interval",
    "fetch", "sleep"} (all optional) turns on a ground-truth round; omit it for none."""
    raw = r.get(cs.REQUIREMENTS_KEY)
    if raw is None:
        raise RuntimeError(f"{cs.REQUIREMENTS_KEY} is missing")
    ordered = sorted({(p, t) for p, t, _n in json.loads(raw)["requirements"]})
    conv = Convergence(f"{out}.convergence.json", convergence_hours * 3600)
    record = build_sample(cs.iter_histories(r, ordered, tail, chunk), ordered,
                          time.time() if now is None else now, examples, max_lag_intervals, seed=seed,
                          settle_1m=settle_1m, settle_periods=settle_periods, conv=conv, truth=truth)
    append_line(out, bound_line(record))
    conv.save()
    return record


# ---------------------------------------------------------------- verdict

class ThresholdError(ValueError):
    """A pass bar was relaxed without --experimental."""


def resolve_thresholds(args) -> bool:
    """True when the run is EXPERIMENTAL. Looser-than-default bars without --experimental raise
    ThresholdError: the bars can only be tightened by flag. --now and a --max-gap-seconds above
    MAX_GAP_CEILING defeat the staleness / recording-gap checks, so they mark the run
    EXPERIMENTAL on their own."""
    floors = {"hours": MIN_HOURS, "min_products": MIN_PRODUCTS, "min_series_per_tf": MIN_SERIES_PER_TF,
              "min_coverage": MIN_COVERAGE,
              "min_samples": MIN_SAMPLES, "min_truth_agree": TRUTH_MIN_AGREE,
              "min_truth_compared": MIN_TRUTH_COMPARED}
    relaxed = [f"{k}={getattr(args, k)} is looser than {v}" for k, v in floors.items() if getattr(args, k) < v]
    if args.rust_margin > RUST_VS_PY_MARGIN:
        relaxed.append(f"rust_margin={args.rust_margin} is looser than {RUST_VS_PY_MARGIN}")
    if args.max_rust_missing > MAX_RUST_MISSING:
        relaxed.append(f"max_rust_missing={args.max_rust_missing} is looser than {MAX_RUST_MISSING}")
    if relaxed and not args.experimental:
        raise ThresholdError("; ".join(relaxed) + " (pass --experimental to run with relaxed bars; "
                             "the result is then EXPERIMENTAL and exits 2)")
    overrides = getattr(args, "now", None) is not None or (
        getattr(args, "max_gap_seconds", None) or 0) > MAX_GAP_CEILING
    return bool(args.experimental) or overrides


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


def _merge_counts(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if isinstance(v, dict):
            _merge_counts(dst.setdefault(k, {}), v)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            dst[k] = dst.get(k, 0) + v


def _universe_runs(win: list[dict]) -> list[list[dict]]:
    runs: list[list[dict]] = []
    for s in win:
        if runs and runs[-1][-1].get("universe_hash") == s.get("universe_hash"):
            runs[-1].append(s)
        else:
            runs.append([s])
    return runs


def _truth_summary(win: list[dict], tf: str) -> dict:
    tot: dict = {}
    for s in win:
        _merge_counts(tot, {k: v for k, v in s.get("truth", {}).get("by_timeframe", {}).get(tf, {}).items()
                            if k != "examples"})
    n = tot.get("compared", 0)
    tot["compared"] = n
    tot["rust_pct"] = _pct(tot.get("rust_ok", 0), n)
    tot["python_pct"] = _pct(tot.get("python_ok", 0), n)
    return tot


def evaluate(samples: list[dict], now: float, hours: float, min_samples: int,
             top_n: int, malformed: int = 0, min_coverage: float = MIN_COVERAGE,
             max_gap_seconds: float | None = None, *, min_truth_agree: float = TRUTH_MIN_AGREE,
             min_truth_compared: int = MIN_TRUTH_COMPARED, rust_margin: float = RUST_VS_PY_MARGIN,
             allow_universe_change: bool = False, experimental: bool = False,
             require_truth: bool = True, max_rust_missing: float = MAX_RUST_MISSING,
             min_products: int = MIN_PRODUCTS, min_series_per_tf: int = MIN_SERIES_PER_TF) -> dict:
    cutoff = now - hours * 3600
    win = sorted((s for s in samples if cutoff <= s["ts"] <= now), key=lambda s: s["ts"])
    report = {"schema": SCHEMA_VERSION, "hours": hours, "samples": len(win),
              "malformed_lines_skipped": malformed, "experimental": experimental,
              "min_coverage": min_coverage,
              "per_timeframe": {}}
    reasons = []
    if win and now - win[-1]["ts"] > MAX_STALENESS_SECONDS:
        reasons.append(f"newest sample is {now - win[-1]['ts']:.0f}s old")
    versions = sorted({s.get("v", 1) for s in win})
    if len(versions) > 1:
        reasons.append(f"mixed schema versions {versions} in window; start a fresh file")
    elif versions and versions != [SCHEMA_VERSION]:
        reasons.append(f"samples are schema v{versions[0]}, verdict needs v{SCHEMA_VERSION}; start a fresh file")
    if not reasons or all(r.startswith("newest sample") for r in reasons):
        runs = _universe_runs(win) if win else []
        if len(runs) > 1:
            report["universe_changes"] = len(runs) - 1
            if allow_universe_change:
                report["experimental"] = True
            else:
                win = max(runs, key=lambda run: (run[-1]["ts"] - run[0]["ts"], run[-1]["ts"]))
                span = win[-1]["ts"] - win[0]["ts"]
                if span < hours * 3600 * MIN_WINDOW_FRACTION:
                    reasons.append(f"series universe changed {len(runs) - 1}x in the window; longest "
                                   f"constant-universe window {span / 3600:.2f}h < {hours}h "
                                   "(--allow-universe-change evaluates it anyway, as EXPERIMENTAL)")
        report["samples"] = len(win)
    if len(win) < min_samples:
        reasons.append(f"only {len(win)} samples, need {min_samples}")
    if win:
        span = win[-1]["ts"] - win[0]["ts"]
        report["window_seconds"] = span
        if span < hours * 3600 * MIN_WINDOW_FRACTION:
            reasons.append(f"window {span / 3600:.2f}h shorter than {MIN_WINDOW_FRACTION:.0%} of {hours}h")
        reasons.extend(recording_gap_reasons(win, cutoff, hours, max_gap_seconds))
    params = [s.get("params", {}) for s in win]
    floors = (("settle_1m", SETTLE_1M_SECONDS), ("settle_periods", SETTLE_PERIODS))
    relaxed = sorted({k for p in params for k, floor in floors if p.get(k, floor) < floor}
                     | {"max_lag" for p in params if p.get("max_lag", MAX_LAG_INTERVALS) > MAX_LAG_INTERVALS})
    if relaxed:
        report["relaxed_params"], report["experimental"] = relaxed, True
    if reasons:
        report.update(verdict="insufficient", reasons=reasons)
        return report
    if any("convergence" in s for s in win):
        report["convergence"] = [s["convergence"] for s in win if "convergence" in s][-1]
    report["truth_rounds"] = sum("truth" in s for s in win)
    report["truth_error_rounds"] = sum(bool(s.get("truth", {}).get("error")) for s in win)
    tfs = sorted({tf for s in win for tf in s["per_timeframe"]})
    failures, short = [], []
    products = min((s.get("products_compared", 0) for s in win), default=0)
    report["min_products_seen"] = products
    if products < min_products:
        short.append(f"universe too small: {products} distinct products, need {min_products}")
    for tf in tfs:
        rows = [s["per_timeframe"][tf] for s in win if tf in s["per_timeframe"]]
        m, u = sum(r["matches"] for r in rows), sum(r["union"] for r in rows)
        cm, cu = sum(r.get("canonical_matches", 0) for r in rows), sum(r.get("canonical_union", 0) for r in rows)
        hourly: dict = {}
        for s in win:
            r = s["per_timeframe"].get(tf)
            if r and r["union"]:
                h = hourly.setdefault(int(s["ts"] // 3600), [0, 0])
                h[0] += r["matches"]
                h[1] += r["union"]
        worst = min(((hm / hu, hb * 3600) for hb, (hm, hu) in hourly.items()), default=(None, None))
        causes = {c: 0 for c in CAUSES}
        agg: dict = {}
        for r in rows:
            causes["missing-in-rust"] += r.get("python_only", 0)
            causes["missing-in-python"] += r.get("rust_only", 0)
            causes["price-differs"] += r.get("price_diff", 0)
            causes["volume-differs"] += r.get("volume_diff", 0)
            _merge_counts(agg, {k: r[k] for k in ("age", "prov", "ticks") if k in r})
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
        truth = _truth_summary(win, tf) if tf in cs.NATIVE_SECONDS else None
        rust_missing = causes["missing-in-rust"] / u if u else 0.0
        series_min = min((r.get("series_expected", 0) for r in rows), default=0)
        if tf in cs.NATIVE_SECONDS and series_min < min_series_per_tf:
            short.append(f"{tf}: universe too small: {series_min} series, need {min_series_per_tf}")
        why = []
        if any(r.get("unknown_timeframe") for r in rows):
            why.append(f"unknown timeframe {tf}")
        if not u:
            why.append("never compared")
        else:
            if coverage is None or coverage < min_coverage:
                why.append(f"coverage {coverage} < {min_coverage}")
            if rust_missing > max_rust_missing:
                why.append(f"rust missing {100 * rust_missing:.2f}% of python's settled candles "
                           f"(> {100 * max_rust_missing:.2f}%)")
        if truth is not None and require_truth:
            if truth["compared"] < min_truth_compared:
                short.append(f"{tf}: only {truth['compared']} ground-truth candles, need {min_truth_compared}")
            else:
                if truth["rust_pct"] < min_truth_agree:
                    why.append(f"rust vs coinbase {truth['rust_pct']:.4f} < {min_truth_agree}")
                if truth["rust_pct"] < truth["python_pct"] - rust_margin:
                    why.append(f"rust {truth['rust_pct']:.4f} below python {truth['python_pct']:.4f} "
                               f"by more than {rust_margin}")
        ok = not why
        if not ok:
            failures.append(tf)
        report["per_timeframe"][tf] = {
            "coverage": coverage, "series_holes": holes,
            "lagging_series": sum(r.get("series_lagging", 0) for r in rows),
            "lag_stale_series": sum(r.get("series_lag_stale", 0) for r in rows),
            "lag_diverged_series": sum(r.get("series_lag_diverged", 0) for r in rows),
            "lag_candles": sum(r.get("lag_candles", 0) for r in rows), "series_expected": expected,
            "live_candles_excluded": sum(r.get("live", 0) for r in rows),
            "fail_reasons": why, "pass": ok, "truth": truth, "rust_missing_rate": rust_missing,
            "validated_against_exchange": tf in cs.NATIVE_SECONDS and require_truth,
            # INFORMATIONAL ONLY (never gates): Rust vs the Python incumbent, exact OHLCV, settled.
            "incumbent_divergence": {
                "pooled_agreement": pooled, "divergence": None if pooled is None else 1 - pooled,
                "worst_hour": worst[0], "worst_hour_ts": worst[1], "canonical_pooled": _pct(cm, cu),
                "matches": m, "union": u, "mismatch_causes": causes, "age": agg.get("age", {}),
                "provenance": agg.get("prov", {}), "ticks": agg.get("ticks", {})},
            "trade_count_diff_candles": sum(r.get("trade_count_diff", 0) for r in rows),
            "top_mismatches": top}
    report["failed_timeframes"] = failures
    report["not_exchange_validated"] = [tf for tf, t in report["per_timeframe"].items()
                                        if not t["validated_against_exchange"]]
    if failures or not tfs:
        report["verdict"] = "fail"
    elif short:
        report.update(verdict="insufficient", reasons=short)
    else:
        report["verdict"] = "pass"
    return report


def human_summary(rep: dict) -> str:
    head = (f"G1 verdict: EXPERIMENTAL (computed {rep['verdict'].upper()}; exits 2)" if rep.get("experimental")
            else f"G1 verdict: {rep['verdict'].upper()}")
    lines = [f"{head}  samples={rep['samples']} hours={rep['hours']} "
             f"malformed_skipped={rep['malformed_lines_skipped']}"]
    unvalidated = rep.get("not_exchange_validated") or []
    if unvalidated:
        lines[0] += f"  [not exchange-validated: {', '.join(unvalidated)}]"
    for reason in rep.get("reasons", []):
        lines.append(f"  insufficient: {reason}")
    for tf, t in rep["per_timeframe"].items():
        inc = t["incumbent_divergence"]
        pooled = "n/a" if inc["pooled_agreement"] is None else f"{100 * inc['pooled_agreement']:.3f}%"
        worst = "n/a" if inc["worst_hour"] is None else f"{100 * inc['worst_hour']:.2f}%"
        cov = "n/a" if t["coverage"] is None else f"{100 * t['coverage']:.3f}%"
        tr = t.get("truth")
        truth = "" if not tr or not tr["compared"] else (
            f" truth(n={tr['compared']} rust={100 * tr['rust_pct']:.2f}% python={100 * tr['python_pct']:.2f}%)")
        lines.append(f"  {tf:15s} coverage={cov}{truth} {'PASS' if t['pass'] else 'FAIL'} "
                     f"[info only: incumbent_divergence rust==python {pooled}, worst_hour={worst}, "
                     f"causes={inc['mismatch_causes']}]")
        if not t["validated_against_exchange"]:
            lines.append("      not validated against the exchange (no native Coinbase candle for this timeframe)")
        for why in t["fail_reasons"]:
            lines.append(f"      fail: {why}")
    return "\n".join(lines)


# -------------------------------------------------------------------- CLI

def _client(url: str):
    import redis  # the app venv has it
    return redis.Redis.from_url(url, decode_responses=True)


def run_loop(r, out: str, interval: float, tail: int, examples: int, stop: threading.Event,
             chunk: int = DEFAULT_CHUNK, max_lag: int = MAX_LAG_INTERVALS, *, seed: int = 0,
             settle_1m: float = SETTLE_1M_SECONDS, settle_periods: float = SETTLE_PERIODS,
             convergence_hours: float = CONVERGENCE_HOURS, truth_interval: float = TRUTH_INTERVAL_SECONDS,
             truth_cfg: dict | None = None) -> None:
    last_truth = None
    while not stop.is_set():
        started = time.monotonic()
        due = truth_interval > 0 and (last_truth is None or started - last_truth >= truth_interval)
        try:
            rec = take_sample(r, out, tail, examples, chunk=chunk, max_lag_intervals=max_lag, seed=seed,
                              settle_1m=settle_1m, settle_periods=settle_periods,
                              convergence_hours=convergence_hours, truth=(truth_cfg or {}) if due else None)
            if due:
                last_truth = started
            print(f"sample ok series={rec['series_compared']}"
                  + (f" truth_requests={rec['truth']['requests']} truth_error={rec['truth']['error']}"
                     if due else ""), file=sys.stderr, flush=True)
        except Exception as exc:  # noqa: BLE001 a failed sample is a gap, never fatal
            print(f"sample failed: {exc!r}", file=sys.stderr, flush=True)
        stop.wait(max(0.0, interval - (time.monotonic() - started)))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("sample", "run"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        p.add_argument("--redis-url", default=os.environ.get("REDIS_URL", DEFAULT_REDIS_URL))
        p.add_argument("--tail", type=int, default=DEFAULT_TAIL, help="newest candles per series (0 = all)")
        p.add_argument("--examples", type=int, default=SAMPLE_EXAMPLES, help="random mismatches kept per timeframe")
        p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK, help="series per Redis pipeline execute")
        p.add_argument("--max-lag-intervals", type=int, default=MAX_LAG_INTERVALS)
        p.add_argument("--settle-1m", type=float, default=SETTLE_1M_SECONDS, help="settle age (s) for 1m candles")
        p.add_argument("--settle-periods", type=float, default=SETTLE_PERIODS,
                       help="settle age in candle periods for slower timeframes")
        p.add_argument("--seed", type=int, default=0, help="seed for the random example/truth samples")
        p.add_argument("--convergence-hours", type=float, default=CONVERGENCE_HOURS)
        p.add_argument("--truth-per-tf", type=int, default=TRUTH_PER_TF)
        p.add_argument("--truth-max-requests", type=int, default=TRUTH_MAX_REQUESTS)
        p.add_argument("--truth-request-interval", type=float, default=TRUTH_REQUEST_SPACING,
                       help="seconds between public Coinbase requests")
        if name == "run":
            p.add_argument("--interval", type=float, default=300.0)
            p.add_argument("--truth-interval", type=float, default=float(TRUTH_INTERVAL_SECONDS),
                           help="seconds between ground-truth rounds (<= 0 disables)")
        else:
            p.add_argument("--with-truth", action="store_true", help="also run one ground-truth round")
    v = sub.add_parser("verdict")
    v.add_argument("--in", dest="infile", required=True)
    v.add_argument("--hours", type=float, default=float(MIN_HOURS), help="window; below 24 is EXPERIMENTAL")
    v.add_argument("--min-samples", type=int, default=MIN_SAMPLES)
    v.add_argument("--min-products", type=int, default=MIN_PRODUCTS)
    v.add_argument("--min-series-per-tf", type=int, default=MIN_SERIES_PER_TF)
    v.add_argument("--max-rust-missing", type=float, default=MAX_RUST_MISSING,
                   help="max share of python's settled candles that Rust may lack")
    v.add_argument("--min-coverage", type=float, default=MIN_COVERAGE)
    v.add_argument("--min-truth-agree", type=float, default=TRUTH_MIN_AGREE)
    v.add_argument("--min-truth-compared", type=int, default=MIN_TRUTH_COMPARED)
    v.add_argument("--rust-margin", type=float, default=RUST_VS_PY_MARGIN,
                   help="Rust may trail Python's Coinbase agreement by at most this (fraction)")
    v.add_argument("--max-gap-seconds", type=float, default=None,
                   help="largest allowed gap between samples (default max(3 x median gap, 1800))")
    v.add_argument("--top", type=int, default=TOP_N)
    v.add_argument("--now", type=float, default=None)
    v.add_argument("--allow-universe-change", action="store_true",
                   help="evaluate across a changed series universe; result is EXPERIMENTAL")
    v.add_argument("--experimental", action="store_true",
                   help="permit bars looser than the frozen defaults; result is EXPERIMENTAL (exit 2)")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if args.cmd == "verdict":
        try:
            experimental = resolve_thresholds(args)
        except ThresholdError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        samples, bad = read_samples(args.infile)
        rep = evaluate(samples, time.time() if args.now is None else args.now, args.hours, args.min_samples,
                       args.top, bad, args.min_coverage, args.max_gap_seconds,
                       min_truth_agree=args.min_truth_agree, min_truth_compared=args.min_truth_compared,
                       rust_margin=args.rust_margin, max_rust_missing=args.max_rust_missing,
                       min_products=args.min_products, min_series_per_tf=args.min_series_per_tf,
                       allow_universe_change=args.allow_universe_change,
                       experimental=experimental)
        print(json.dumps(rep, indent=1))
        print(human_summary(rep), file=sys.stderr)
        return 2 if rep["experimental"] else {"pass": 0, "fail": 1}.get(rep["verdict"], 2)

    lock_fd = None
    if args.cmd == "run":  # one recorder per file: the gap check does not dedupe samples
        lock_fd = os.open(args.out, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"another recorder is already running on {args.out}", file=sys.stderr)
            return 2
    r = _client(args.redis_url)
    truth_cfg = {"per_tf": args.truth_per_tf, "max_requests": args.truth_max_requests,
                 "interval": args.truth_request_interval}
    common = dict(chunk=args.chunk, seed=args.seed, settle_1m=args.settle_1m, settle_periods=args.settle_periods,
                  convergence_hours=args.convergence_hours)
    if args.cmd == "sample":
        try:
            rec = take_sample(r, args.out, args.tail, args.examples, max_lag_intervals=args.max_lag_intervals,
                              truth=truth_cfg if args.with_truth else None, **common)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps({"ts": rec["ts"], "series_compared": rec["series_compared"]}))
        return 0
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    run_loop(r, args.out, args.interval, args.tail, args.examples, stop, max_lag=args.max_lag_intervals,
             truth_interval=args.truth_interval, truth_cfg=truth_cfg, **common)
    os.close(lock_fd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
