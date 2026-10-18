"""The shadow-stream comparator's pure comparison logic
(deployment/rust/compare_stream.py)."""

import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "compare_stream", Path(__file__).resolve().parents[1] / "deployment" / "rust" / "compare_stream.py"
)
cs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cs)


def candle(start, **over):
    c = {"v": 2, "s": start, "o": "1", "h": "2", "l": "0.5", "c": "1.5", "q": "3", "n": 4, "x": False, "xn": 0,
         "xt": 0}
    c.update(over)
    return json.dumps(c)


def test_identical_histories_match_fully():
    entries = [candle(60), candle(120)]
    r = cs.compare_series(entries, list(entries))
    assert (r["overlap"], r["match"], r["mismatch"]) == (2, 2, {})


def test_only_the_overlap_is_compared_and_holes_inside_it_are_counted():
    py = [candle(0), candle(60), candle(180)]
    rs = [candle(60), candle(120), candle(180), candle(240)]
    r = cs.compare_series(py, rs)
    assert r["overlap"] == 2
    assert r["python_only_in_overlap"] == 0
    assert r["rust_only_in_overlap"] == 1  # 120 lies between the shared 60 and 180


def test_differences_are_classified_by_first_cause():
    py = [candle(0), candle(60), candle(120), candle(180), candle(240)]
    rs = [candle(0, x=True, n=0), candle(60, n=5), candle(120, q="3.0"), candle(180, c="1.6"),
          candle(240, xt=1)]
    r = cs.compare_series(py, rs)
    assert r["mismatch"] == {"synthetic_vs_real": 1, "trade_count": 1, "volume": 1, "price": 1, "metadata": 1}
    assert r["match"] == 0


def test_market_values_are_scored_separately_from_trade_metadata():
    # Canonical REST candles carry n=0; identical prices still agree on OHLCV.
    r = cs.compare_series([candle(0, n=0), candle(60, n=0, c="9")], [candle(0, n=7), candle(60, n=7)])
    assert (r["match"], r["ohlcv_match"]) == (0, 1)
    assert r["mismatch"] == {"trade_count": 2}


def test_decimal_formatting_differences_are_mismatches():
    # "3" vs "3.0" is value-equal but the encoded history must be identical.
    r = cs.compare_series([candle(0, q="3")], [candle(0, q="3.0")])
    assert r["mismatch"] == {"volume": 1}


def test_undecodable_entries_are_skipped():
    r = cs.compare_series(["garbage", candle(0)], [candle(0), "{}"])
    assert (r["python"], r["rust"], r["match"]) == (1, 1, 1)


def test_summary_aggregates_per_timeframe_with_bounded_examples():
    per = {
        ("ETH-USD", "ONE_MINUTE"): cs.compare_series([candle(0), candle(60)], [candle(0), candle(60, c="9")]),
        ("BTC-USD", "ONE_MINUTE"): cs.compare_series([candle(0)], [candle(0)]),
        ("ETH-USD", "FIVE_MINUTE"): cs.compare_series([], []),
    }
    s = cs.summarize(per, examples=1)
    one = s["ONE_MINUTE"]
    assert (one["series"], one["overlap"], one["match"], one["match_pct"]) == (2, 3, 2, 66.667)
    assert one["ohlcv_match_pct"] == 66.667
    assert one["mismatch"] == {"price": 1} and len(one["examples"]) == 1
    assert s["FIVE_MINUTE"]["match_pct"] is None


def test_canonical_only_keeps_rest_finalized_candles():
    # Canonical = synthetic=false AND n=0 (REST-finalized ONE_MINUTE).
    py = [candle(0, x=False, n=0), candle(60, x=False, n=5),
          candle(120, x=True, n=0), candle(180, x=False, n=0)]
    rs = [candle(0, x=False, n=0), candle(60, x=False, n=3),
          candle(120, x=True, n=0), candle(180, x=False, n=0)]
    r = cs.compare_series(py, rs, canonical_only=True)
    assert (r["python"], r["rust"], r["overlap"], r["match"]) == (2, 2, 2, 2)


def test_canonical_only_is_off_by_default():
    py = [candle(0, x=False, n=0), candle(60, x=False, n=5)]
    rs = [candle(0, x=False, n=0), candle(60, x=False, n=3)]
    assert cs.compare_series(py, rs)["overlap"] == 2
    assert cs.compare_series(py, rs, canonical_only=False)["overlap"] == 2


def test_canonical_only_with_no_canonical_overlap():
    r = cs.compare_series([candle(0, x=False, n=5)], [candle(0, x=False, n=0)],
                          canonical_only=True)
    assert (r["python"], r["rust"], r["overlap"]) == (0, 1, 0)


# ---------------------------------------------------------------- ground truth

NOW = 86400 * 10000  # aligned to every native granularity
CB_FIELDS = {"o": "open", "h": "high", "l": "low", "c": "close", "q": "volume"}


def cb_candle(start, **over):
    c = {"start": str(start), "open": "1", "high": "2", "low": "0.5", "close": "1.5", "volume": "3"}
    c.update(over)
    return c


class FakeNet:
    """Injected fetcher + clock + sleep; records every call."""

    def __init__(self, responses=None, default=None):
        self.responses = list(responses or [])
        self.default = default
        self.calls = []
        self.t = 0.0
        self.sleeps = []

    def clock(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def fetch(self, product, tf, start, end):
        self.calls.append((self.t, product, tf, start, end))
        r = self.responses.pop(0) if self.responses else self.default
        if isinstance(r, Exception):
            raise r
        return r if r is not None else []


def series_entries(tf_secs, count, base=NOW - 10 * 86400, **over):
    return [candle(base + i * tf_secs, **over) for i in range(count)]


def run_gt(lists, net, n=10, seed=0, interval=2.0, max_requests=60, examples=3, now=NOW):
    return cs.ground_truth(lists, n=n, seed=seed, interval=interval, max_requests=max_requests,
                           examples=examples, now=now, fetch=net.fetch, clock=net.clock, sleep=net.sleep)


def cb_for(entries, **over):
    return [cb_candle(json.loads(e)["s"], **over) for e in entries]


def test_three_way_tally_per_timeframe():
    py = series_entries(300, 4)
    rs = list(py)
    rs[1] = candle(json.loads(py[1])["s"], c="9")  # rust differs from cb
    py[2] = candle(json.loads(py[2])["s"], c="8")  # python differs from cb
    py[3] = candle(json.loads(py[3])["s"], c="8")
    rs[3] = candle(json.loads(py[3])["s"], c="9")  # both differ
    cb = cb_for(py)  # all close "1.5"
    net = FakeNet(default=cb)
    out = run_gt({("BTC-USD", "FIVE_MINUTE"): (py, rs)}, net)
    t = out["by_timeframe"]["FIVE_MINUTE"]
    assert (t["compared"], t["both_match_cb"], t["py_only_matches_cb"], t["rs_only_matches_cb"],
            t["neither_matches_cb"]) == (4, 1, 1, 1, 1)
    assert t["py_cb_match_pct"] == 50.0 and t["rs_cb_match_pct"] == 50.0
    assert (out["requests"], out["errors"], out["rate_limited"]) == (1, 0, False)
    assert len(t["examples"]) == 3 and set(t["examples"][0]) == {"product", "start", "python", "rust", "coinbase"}
    path = net.calls[0]
    assert path[1:3] == ("BTC-USD", "FIVE_MINUTE")


def test_numeric_equal_volume_formatting_counts_as_match():
    py = [candle(NOW - 2 * 86400, q="3")]
    cb = [cb_candle(NOW - 2 * 86400, volume="3.0")]
    out = run_gt({("BTC-USD", "ONE_DAY"): (py, list(py))}, FakeNet(default=cb))
    assert out["by_timeframe"]["ONE_DAY"]["both_match_cb"] == 1


def test_429_stops_immediately_and_is_reported():
    a, b = series_entries(60, 2), series_entries(300, 2)
    lists = {("A-USD", "ONE_MINUTE"): (a, a), ("B-USD", "FIVE_MINUTE"): (b, b)}
    net = FakeNet(responses=[cs.RateLimited()])
    out = run_gt(lists, net)
    assert out["rate_limited"] is True and out["requests"] == 1 and len(net.calls) == 1


def test_request_error_is_counted_and_run_continues():
    a = series_entries(60, 2)
    lists = {("A-USD", "ONE_MINUTE"): (a, a), ("B-USD", "ONE_MINUTE"): (a, a)}
    net = FakeNet(responses=[OSError("boom"), cb_for(a)])
    out = run_gt(lists, net)
    assert (out["requests"], out["errors"], out["rate_limited"]) == (2, 1, False)
    assert sum(t["compared"] for t in out["by_timeframe"].values()) == 2


def test_pacing_spacing_and_max_requests_cap():
    lists = {}
    for i in range(5):
        e = series_entries(60, 2)
        lists[(f"P{i}-USD", "ONE_MINUTE")] = (e, e)
    net = FakeNet(default=[])
    out = run_gt(lists, net, interval=2.0, max_requests=3)
    assert out["requests"] == 3
    times = [c[0] for c in net.calls]
    assert all(b - a >= 2.0 for a, b in zip(times, times[1:]))


def test_synthetic_timeframes_and_unsettled_candles_excluded():
    e = series_entries(180, 3)
    fresh = [candle(NOW - 1800), candle(NOW - 1740)]  # closed < 1h ago
    lists = {("A-USD", "THREE_MINUTE"): (e, e), ("A-USD", "FOUR_HOUR"): (e, e),
             ("B-USD", "ONE_MINUTE"): (fresh, fresh)}
    net = FakeNet(default=[])
    out = run_gt(lists, net)
    assert net.calls == [] and out["requests"] == 0 and out["by_timeframe"] == {}


def test_selection_is_deterministic_and_capped_by_n():
    lists = {}
    for i in range(6):
        e = series_entries(60, 2)
        lists[(f"P{i}-USD", "ONE_MINUTE")] = (e, e)
    n1, n2 = FakeNet(default=[]), FakeNet(default=[])
    run_gt(lists, n1, n=2, seed=7)
    run_gt(lists, n2, n=2, seed=7)
    assert len(n1.calls) == 2 and [c[1] for c in n1.calls] == [c[1] for c in n2.calls]


def test_default_summary_keys_unchanged_without_flag(monkeypatch):
    out = _run_main(monkeypatch, [])
    assert set(out) == {"requirements_version", "rust_health", "by_timeframe", "canonical_filter"}


def test_flag_adds_ground_truth_key(monkeypatch):
    out = _run_main(monkeypatch, ["--ground-truth", "1", "--gt-interval", "0"], fetch=FakeNet(default=[]).fetch)
    assert "ground_truth" in out and out["ground_truth"]["requests"] == 1


def _run_main(monkeypatch, argv, fetch=None):
    import io
    import sys
    import types
    py = series_entries(300, 2)

    class R:
        def get(self, k):
            if k == cs.REQUIREMENTS_KEY:
                return json.dumps({"version": 1, "requirements": [["BTC-USD", "FIVE_MINUTE", 1]]})
            return None

        def pipeline(self, transaction=False):
            class P:
                def lrange(s, *a):
                    pass

                def execute(s):
                    return [py, py]
            return P()

    fake = types.SimpleNamespace(Redis=types.SimpleNamespace(from_url=lambda *a, **k: R()))
    monkeypatch.setitem(sys.modules, "redis", fake)
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    monkeypatch.setattr(cs, "coinbase_fetch", fetch or cs.coinbase_fetch)
    monkeypatch.setattr(cs.time, "time", lambda: NOW)
    assert cs.main(argv) == 0
    return json.loads(buf.getvalue())
