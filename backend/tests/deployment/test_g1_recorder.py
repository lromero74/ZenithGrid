"""G1 recorder + verdict tests against a REAL local redis-server (ephemeral port)."""

import importlib.util
import json
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = ROOT / "deployment" / "rust"
SCRIPT = SCRIPT_DIR / "g1_recorder.py"
PY = "zenith:market-stream:candle-history"
RS = "zenith:market-stream-rs:candle-history"
NOW = 1_800_000_000.0
NOSETTLE = {"settle_1m": 0, "settle_periods": 0}  # sample every candle, not only settled ones


def _load(name):
    sys.path.insert(0, str(SCRIPT_DIR))
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


g1 = _load("g1_recorder")
cs = sys.modules["compare_stream"]


@pytest.fixture(scope="module")
def redis_url():
    binary = shutil.which("redis-server")
    if binary is None:
        pytest.skip("redis-server is required for G1 recorder tests (not on PATH)")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([binary, "--port", str(port), "--save", "", "--appendonly", "no"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import redis as redis_lib
    client = redis_lib.Redis(host="127.0.0.1", port=port)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if client.ping():
                    break
            except Exception:
                time.sleep(0.05)
        else:
            raise RuntimeError("redis-server did not answer PING")
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        client.close()
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture
def r(redis_url):
    import redis as redis_lib
    client = redis_lib.Redis.from_url(redis_url, decode_responses=True)
    client.flushall()
    yield client
    client.flushall()
    client.close()


def candle(s, close="10", q="5", n=3, x=False, o="10"):
    return json.dumps({"v": 2, "s": s, "o": o, "h": "11", "l": "9", "c": close, "q": q, "n": n, "x": x,
                       "xn": 0, "xt": 0})


def seed(r, product, tf, py_starts, rs_starts, py_over=None, rs_over=None):
    py_over, rs_over = py_over or {}, rs_over or {}
    for ns, starts, over in ((PY, py_starts, py_over), (RS, rs_starts, rs_over)):
        for s in starts:
            r.rpush(f"{ns}:{product}:{tf}", over.get(s, candle(s)))


def require(r, pairs):
    r.set(cs.REQUIREMENTS_KEY, json.dumps({"version": 1, "requirements": [[p, t, 1] for p, t in pairs]}))


def snapshot(r):
    out = {}
    for k in r.keys("*"):
        t = r.type(k)
        out[k] = r.lrange(k, 0, -1) if t == "list" else r.get(k)
    return out


def sample(r, tmp_path, **kw):
    out = tmp_path / "g1.jsonl"
    rec = g1.take_sample(r, str(out), now=NOW, **{**NOSETTLE, **kw})
    return rec["per_timeframe"]["ONE_MINUTE"], out


class TestAgreement:
    def test_identical_is_100pct(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60))
        t, _ = sample(r, tmp_path)
        assert (t["matches"], t["union"], t["examples"]) == (10, 10, [])

    def test_price_difference_counted(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60), rs_over={120: candle(120, "99")})
        t, _ = sample(r, tmp_path)
        assert (t["matches"], t["union"], t["price_diff"]) == (9, 10, 1)
        assert t["examples"][0]["cause"] == "price-differs"

    def test_candle_in_one_stream_inside_window_counts_against(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), [s for s in range(0, 600, 60) if s != 240])
        t, _ = sample(r, tmp_path)
        assert (t["matches"], t["union"], t["python_only"]) == (9, 10, 1)
        assert t["examples"][0]["cause"] == "missing-in-rust"

    def test_tail_depth_difference_outside_common_window_ignored(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(180, 600, 60))  # rust warmed less deep
        t, _ = sample(r, tmp_path)
        assert (t["matches"], t["union"]) == (7, 7)

    def test_volume_and_missing_in_python_causes(self):
        a, b = json.loads(candle(0)), json.loads(candle(0, q="6"))
        assert g1.cause_bucket(a, b) == "volume-differs"
        assert g1.cause_bucket(None, b) == "missing-in-python"
        assert g1.cause_bucket(a, None) == "missing-in-rust"
        assert g1.cause_bucket(a, json.loads(candle(0, n=9))) is None
        assert g1.trade_count_differs(a, json.loads(candle(0, n=9)))

    def test_canonical_figures_reported_alongside(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 300, 60), range(0, 300, 60),
             py_over={0: candle(0, n=0, x=False)}, rs_over={0: candle(0, n=0, x=False)})
        t, _ = sample(r, tmp_path)
        assert (t["canonical_matches"], t["canonical_union"]) == (1, 1)
        assert t["union"] == 5

    def test_sample_is_read_only_and_appends_valid_jsonl(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60), rs_over={60: candle(60, "99")})
        before = snapshot(r)
        size = r.dbsize()
        _, out = sample(r, tmp_path)
        g1.take_sample(r, str(out), now=NOW + 300, **NOSETTLE)
        assert snapshot(r) == before and r.dbsize() == size
        lines = out.read_text().splitlines()
        assert len(lines) == 2
        rec = json.loads(lines[0])
        assert rec["ts"] == NOW and rec["products_compared"] == 1 and "ONE_MINUTE" in rec["per_timeframe"]

    def test_missing_requirements_raises(self, r, tmp_path):
        with pytest.raises(RuntimeError):
            g1.take_sample(r, str(tmp_path / "x.jsonl"))

    def test_tail_limits_candles_read(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60))
        t, _ = sample(r, tmp_path, tail=4)
        assert t["union"] == 4

    def test_oversized_line_drops_examples(self):
        big = {"per_timeframe": {"X": {"examples": ["y" * 300_000]}}}
        line = g1.bound_line(big)
        assert json.loads(line)["examples_dropped"] is True


def rec(ts, matches, union, cov=True, version=None, truth=None, uhash="u1", expected=100, products=100, **extra):
    row = {"matches": matches, "union": union, **extra}
    if cov:
        row = {"series_expected": expected, "series_missing_rust": 0, "series_missing_python": 0,
               "series_no_overlap": 0, "series_both_empty": 0, "series_lagging": 0, "lag_candles": 0, **row}
    out = {"v": version if version is not None else 4, "ts": ts, "universe_hash": uhash, "products_compared": products,
           "per_timeframe": {"ONE_MINUTE": row}}
    if truth is not None:
        out["truth"] = {"by_timeframe": {"ONE_MINUTE": truth}}
    return out


def tr(compared=2, rust_ok=None, python_ok=None):
    """One sample's ground-truth tally for ONE_MINUTE."""
    return {"compared": compared, "rust_ok": compared if rust_ok is None else rust_ok,
            "python_ok": compared if python_ok is None else python_ok}


def series(n=100, hours=24, matches=1000, union=1000, **kw):
    step = hours * 3600 / (n - 1)
    return [rec(NOW - hours * 3600 + i * step, matches, union, **kw) for i in range(n)]


def ev(samples, **kw):
    args = dict(now=NOW, hours=24, min_samples=50, top_n=20, require_truth=False,
                min_products=0, min_series_per_tf=0)
    args.update(kw)
    return g1.evaluate(samples, **args)


class TestVerdict:
    def test_pass(self):
        s = series()
        s[10] = rec(s[10]["ts"], 990, 1000)  # one 99% sample, pooled still >= 99.5%
        rep = ev(s)
        assert rep["verdict"] == "pass" and rep["per_timeframe"]["ONE_MINUTE"]["pass"]

    def test_rust_python_agreement_is_informational_not_a_gate(self):
        rep = ev(series(matches=700))  # Rust differs from the incumbent on 30% of candles
        inc = rep["per_timeframe"]["ONE_MINUTE"]["incumbent_divergence"]
        assert rep["verdict"] == "pass" and rep["failed_timeframes"] == []
        assert inc["pooled_agreement"] == pytest.approx(0.7) and inc["divergence"] == pytest.approx(0.3)

    def test_bad_hour_is_reported_but_does_not_gate(self):
        s = series(n=1000, matches=10000, union=10000)
        bad_hour = int(s[500]["ts"] // 3600)
        s = [rec(x["ts"], 9000, 10000) if int(x["ts"] // 3600) == bad_hour else x for x in s]
        rep = ev(s)
        inc = rep["per_timeframe"]["ONE_MINUTE"]["incumbent_divergence"]
        assert rep["verdict"] == "pass"
        assert inc["worst_hour"] == pytest.approx(0.9) and inc["worst_hour_ts"] == bad_hour * 3600

    def test_insufficient_too_few_samples(self):
        assert ev(series(n=10))["verdict"] == "insufficient"

    def test_insufficient_window_too_short(self):
        assert ev(series(hours=10))["verdict"] == "insufficient"

    def test_insufficient_stale_newest(self):
        assert ev(series(), now=NOW + 7200)["verdict"] == "insufficient"

    def test_empty_timeframe_union_fails(self):
        assert ev(series(matches=0, union=0))["verdict"] == "fail"

    def test_window_trims_old_samples(self):
        old = [rec(NOW - 30 * 3600 - i, 0, 1000) for i in range(5)]  # terrible but outside 24h
        assert ev(old + series())["verdict"] == "pass"

    def test_top_mismatches_aggregated(self):
        ex = {"product": "A-USD", "start": 60, "cause": "price-differs", "python": {}, "rust": {}}
        rep = ev(series(price_diff=0, examples=[ex]))
        top = rep["per_timeframe"]["ONE_MINUTE"]["top_mismatches"]
        assert len(top) == 1 and top[0]["samples_seen"] == 100

    def test_read_samples_skips_malformed(self, tmp_path):
        f = tmp_path / "g.jsonl"
        f.write_text(json.dumps(rec(1, 1, 1)) + "\n{bad json\n[1]\n{\"ts\": \"x\", \"per_timeframe\": {}}\n\n")
        samples, bad = g1.read_samples(str(f))
        assert len(samples) == 1 and bad == 3
        assert ev(samples, min_samples=1, hours=0.0001, now=1)["malformed_lines_skipped"] == 0
        assert g1.evaluate(samples, 1, 1, 1, 20, bad)["malformed_lines_skipped"] == 3


class TestCoverage:
    def test_series_missing_in_rust_fails_coverage_but_not_agreement(self, r, tmp_path):
        pairs = [(f"P{i}-USD", "ONE_MINUTE") for i in range(10)]
        require(r, pairs)
        for i, (p, tf) in enumerate(pairs):
            seed(r, p, tf, range(0, 600, 60), [] if i == 0 else range(0, 600, 60))
        t, _ = sample(r, tmp_path)
        assert (t["series_expected"], t["series_missing_rust"], t["matches"], t["union"]) == (10, 1, 90, 90)
        rep = ev(series(**{k: t[k] for k in ("series_expected", "series_missing_rust")}), min_coverage=0.0)
        assert rep["verdict"] == "pass"  # agreement alone is blind to the hole
        rep = ev(series(**{k: t[k] for k in ("series_expected", "series_missing_rust")}))
        assert rep["verdict"] == "fail"
        tf = rep["per_timeframe"]["ONE_MINUTE"]
        assert tf["coverage"] == pytest.approx(0.9) and "coverage" in tf["fail_reasons"][0]

    def test_missing_python_no_overlap_and_both_empty_classified(self, r, tmp_path):
        pairs = [(f"P{i}-USD", "ONE_MINUTE") for i in range(4)]
        require(r, pairs)
        seed(r, "P0-USD", "ONE_MINUTE", [], range(0, 600, 60))            # missing python
        seed(r, "P1-USD", "ONE_MINUTE", range(0, 300, 60), range(600, 900, 60))  # no overlap
        # P2 both empty; P3 fine
        seed(r, "P3-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60))
        t, _ = sample(r, tmp_path)
        assert (t["series_expected"], t["series_missing_python"], t["series_no_overlap"],
                t["series_both_empty"], t["series_missing_rust"], t["series"]) == (4, 1, 1, 1, 0, 1)

    def test_both_empty_not_counted_against_coverage(self):
        rows = series(series_both_empty=3, series_expected=10)
        for s in rows:
            s["per_timeframe"]["ONE_MINUTE"]["series_expected"] = 10
        assert ev(rows)["per_timeframe"]["ONE_MINUTE"]["coverage"] == 1.0

    def test_coverage_above_threshold_passes(self):
        rep = ev(series(series_expected=1000, series_missing_rust=4))
        assert rep["verdict"] == "pass" and rep["per_timeframe"]["ONE_MINUTE"]["coverage"] == pytest.approx(0.996)

    def test_timeframe_rust_never_produces_fails_never_compared(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE"), ("A-USD", "FOUR_HOUR")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60))
        seed(r, "A-USD", "FOUR_HOUR", range(0, 14400 * 3, 14400), [])
        rec_ = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW, **NOSETTLE)
        assert rec_["per_timeframe"]["FOUR_HOUR"]["union"] == 0
        samples = []
        for s in series():
            s["per_timeframe"]["FOUR_HOUR"] = rec_["per_timeframe"]["FOUR_HOUR"]
            samples.append(s)
        rep = ev(samples)
        assert rep["verdict"] == "fail" and "FOUR_HOUR" in rep["failed_timeframes"]
        assert "never compared" in rep["per_timeframe"]["FOUR_HOUR"]["fail_reasons"]

    def test_old_schema_samples_are_insufficient(self):
        for v in (1, 2, 3):
            rep = ev([rec(x["ts"], 1000, 1000, version=v) for x in series(n=288)])
            assert rep["verdict"] == "insufficient"
            assert any(f"schema v{v}" in x and "fresh file" in x for x in rep["reasons"])

    def test_mixing_v3_and_v4_is_refused(self):
        s = series(n=288)
        s[5] = rec(s[5]["ts"], 1000, 1000, version=3)
        rep = ev(s)
        assert rep["verdict"] == "insufficient"
        assert any("mixed schema versions [3, 4]" in x for x in rep["reasons"])

    def test_all_v4_is_evaluated(self):
        assert ev(series(n=288))["verdict"] == "pass"


class TestLag:
    def _tail(self, r, py_n, rs_n, n=120, end=NOW):
        starts = [end - (n - i) * 60 for i in range(n)]
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", starts[:py_n], starts[:rs_n])

    def test_stalled_rust_fails_instead_of_100pct(self, r, tmp_path):
        self._tail(r, 120, 60)
        t, _ = sample(r, tmp_path, tail=0)
        assert (t["series_lagging"], t["lag_candles"], t["matches"], t["union"]) == (1, 60, 60, 120)
        assert (t["series_lag_diverged"], t["series_lag_stale"]) == (1, 0)
        rep = ev(series(matches=t["matches"], union=t["union"], series_expected=1, series_lagging=1))
        assert rep["verdict"] == "fail"
        reasons = " ".join(rep["per_timeframe"]["ONE_MINUTE"]["fail_reasons"])
        assert "coverage" in reasons and "pooled" not in reasons

    def test_rust_trailing_one_interval_is_healthy(self, r, tmp_path):
        self._tail(r, 120, 119)
        t, _ = sample(r, tmp_path, tail=0)
        assert (t["series_lagging"], t["lag_candles"], t["matches"], t["union"]) == (0, 0, 119, 119)

    def test_both_streams_stale_vs_now_is_lagging(self, r, tmp_path):
        self._tail(r, 50, 50, n=50, end=NOW - 600 * 60)
        t, _ = sample(r, tmp_path, tail=0)
        assert (t["series_lagging"], t["lag_candles"], t["matches"], t["union"]) == (1, 0, 50, 50)

    def test_max_lag_flag_is_honored(self, r, tmp_path):
        self._tail(r, 120, 117)
        t, _ = sample(r, tmp_path, tail=0, max_lag_intervals=2)
        assert t["series_lagging"] == 1 and t["lag_candles"] == 3

    def test_lagging_series_counts_in_coverage(self):
        rep = ev(series(series_expected=1000, series_lagging=10))
        assert rep["per_timeframe"]["ONE_MINUTE"]["coverage"] == pytest.approx(0.99)
        assert rep["verdict"] == "fail"


class TestUnknownTimeframe:
    def test_unknown_timeframe_is_a_lagging_hole(self, r, tmp_path):
        require(r, [("A-USD", "ONE_FORTNIGHT")])
        starts = [NOW - (10 - i) * 60 for i in range(10)]
        seed(r, "A-USD", "ONE_FORTNIGHT", starts, starts)
        rec_ = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW, **NOSETTLE)
        t = rec_["per_timeframe"]["ONE_FORTNIGHT"]
        assert t["series_lagging"] == 1 and t["unknown_timeframe"] is True
        samples = [{**x, "per_timeframe": {"ONE_FORTNIGHT": {**t, "series_expected": 1}}} for x in series()]
        rep = ev(samples)
        assert rep["verdict"] == "fail"
        assert "unknown timeframe ONE_FORTNIGHT" in rep["per_timeframe"]["ONE_FORTNIGHT"]["fail_reasons"]

    def test_known_timeframes_not_marked_unknown(self, r, tmp_path):
        require(r, [("A-USD", "TEN_MINUTE")])
        starts = [NOW - (10 - i) * 600 for i in range(10)]
        seed(r, "A-USD", "TEN_MINUTE", starts, starts)
        t = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW, **NOSETTLE)["per_timeframe"]["TEN_MINUTE"]
        assert t["series_lagging"] == 0 and not t.get("unknown_timeframe")

    def test_tf_seconds_matches_app_timeframe_map(self):
        sys.path.insert(0, str(ROOT / "backend"))
        from app.utils.candle_utils import TIMEFRAME_MAP
        assert g1.TF_SECONDS == dict(TIMEFRAME_MAP)


class TestRecordingGaps:
    def test_23h_hole_in_middle_is_insufficient(self):
        early = [rec(NOW - 86400 + i * 30, 1000, 1000) for i in range(100)]
        late = [rec(NOW - 3000 + i * 30, 1000, 1000) for i in range(100)]
        rep = ev(early + late)
        assert rep["verdict"] == "insufficient"
        assert any(x.startswith("recording gap of") for x in rep["reasons"])

    def test_hour_bucket_without_samples_is_insufficient(self):
        early = [rec(NOW - 86400 + i * 30, 1000, 1000) for i in range(100)]
        late = [rec(NOW - 3000 + i * 30, 1000, 1000) for i in range(100)]
        rep = ev(early + late, max_gap_seconds=10**9)
        assert any(x.startswith("no samples in hour") for x in rep["reasons"])

    def test_single_dropped_sample_is_fine(self):
        s = series()
        del s[40]
        assert ev(s)["verdict"] == "pass"

    def test_clean_run_passes(self):
        assert ev(series(n=288))["verdict"] == "pass"


class TestChunking:
    def test_identical_output_for_any_chunk_size(self, r, tmp_path):
        pairs = [(f"P{i}-USD", tf) for i in range(20) for tf in ("ONE_MINUTE", "FIVE_MINUTE")]
        require(r, pairs)
        for i, (p, tf) in enumerate(pairs):
            sec = 60 if tf == "ONE_MINUTE" else 300
            starts = [NOW - (30 - k) * sec for k in range(30)]
            seed(r, p, tf, starts, starts[: 30 - (i % 4 == 0) * 20], rs_over={starts[3]: candle(starts[3], "77")}
                 if i % 3 == 0 else None)
        out = {}
        for chunk in (1, 7, 100000):
            out[chunk] = g1.take_sample(r, str(tmp_path / f"c{chunk}.jsonl"), now=NOW, chunk=chunk, examples=5,
                                        **NOSETTLE)
        assert out[1] == out[7] == out[100000]
        assert out[1]["per_timeframe"]["ONE_MINUTE"]["union"] > 0

    def test_chunks_issue_bounded_pipelines(self, r):
        pairs = [(f"P{i}-USD", "ONE_MINUTE") for i in range(10)]
        sizes = [len(sub) for sub, _ in cs.iter_histories(r, pairs, 0, 4)]
        assert sizes == [4, 4, 2]


class TestSingleRecorderLock:
    def test_second_run_refuses_to_start(self, r, redis_url, tmp_path):
        import signal
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 300, 60), range(0, 300, 60))
        out = tmp_path / "lock.jsonl"
        cmd = [sys.executable, str(SCRIPT), "run", "--out", str(out), "--redis-url", redis_url, "--interval", "300"]
        first = subprocess.Popen(cmd, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not (out.exists() and out.read_text().strip()):
                time.sleep(0.1)
            second = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            assert second.returncode == 2 and "already running" in second.stderr
        finally:
            first.send_signal(signal.SIGTERM)
            first.wait(timeout=20)
        assert len(out.read_text().splitlines()) == 1


class TestCli:
    def _run(self, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60,
                              env=env)

    def test_sample_then_verdict_exit_codes(self, r, redis_url, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(0, 600, 60))
        out = tmp_path / "g.jsonl"
        before = snapshot(r)
        p = self._run("sample", "--out", str(out), "--redis-url", redis_url)
        assert p.returncode == 0, p.stderr
        assert snapshot(r) == before
        # one fresh sample: too few samples / too short a window -> insufficient (2)
        p = self._run("verdict", "--in", str(out), "--hours", "24")
        assert p.returncode == 2 and json.loads(p.stdout)["verdict"] == "insufficient"

    def test_verdict_pass_and_fail_exit_codes(self, tmp_path):
        now = time.time()
        for name, truth, code in (("ok", tr(2), 0), ("bad", tr(2, rust_ok=1, python_ok=1), 1)):
            f = tmp_path / f"{name}.jsonl"
            f.write_text("".join(json.dumps(rec(now - 3600 * 24 + i * 345.6, 1000, 1000, truth=truth)) + "\n"
                                 for i in range(251)))
            p = self._run("verdict", "--in", str(f), "--hours", "24")
            assert p.returncode == code, p.stderr
            assert "G1 verdict" in p.stderr

    def test_sample_without_requirements_exits_2(self, r, redis_url, tmp_path):
        p = self._run("sample", "--out", str(tmp_path / "x.jsonl"), "--redis-url", redis_url)
        assert p.returncode == 2

    def test_run_stops_on_sigterm(self, r, redis_url, tmp_path):
        import signal
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 300, 60), range(0, 300, 60))
        out = tmp_path / "run.jsonl"
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "run", "--out", str(out), "--redis-url", redis_url,
                                 "--interval", "300"], stderr=subprocess.PIPE)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (out.exists() and out.read_text().strip()):
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=20) == 0
        proc.stderr.close()
        assert len(out.read_text().splitlines()) == 1


class TestCompareStreamUnchanged:
    def test_cli_still_reports_overlap_only_percentage(self, r, redis_url, capsys):
        require(r, [("A-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 600, 60), range(180, 600, 60), rs_over={240: candle(240, "99")})
        assert cs.main(["--redis-url", redis_url]) == 0
        tf = json.loads(capsys.readouterr().out)["by_timeframe"]["ONE_MINUTE"]
        assert (tf["overlap"], tf["ohlcv_match"], tf["ohlcv_match_pct"]) == (7, 6, 85.714)

    def test_load_histories_tail(self, r):
        seed(r, "A-USD", "ONE_MINUTE", range(0, 300, 60), range(0, 300, 60))
        lists = cs.load_histories(r, [("A-USD", "ONE_MINUTE")], tail=2)
        assert [len(lists[0]), len(lists[1])] == [2, 2]


# ------------------------------------------------------------------ v4 (G1a)

def cb_row(start, o="10", h="11", low="9", c="10", q="5"):
    return {"start": str(start), "open": o, "high": h, "low": low, "close": c, "volume": q}


def aligned(tf_secs, ks):
    return [NOW - tf_secs * k for k in ks]


class TestSettleAge:
    def test_young_one_minute_candles_are_live_not_compared(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = aligned(60, range(1, 31))
        seed(r, "A-USD", "ONE_MINUTE", starts, starts, rs_over={starts[0]: candle(starts[0], "99")})
        t = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW)["per_timeframe"]["ONE_MINUTE"]
        # settled iff start + 60 + 600 <= NOW  ->  k >= 11 -> 20 settled, 10 live; the young mismatch is excluded
        assert (t["union"], t["live"], t["matches"], t["price_diff"]) == (20, 10, 20, 0)

    def test_slower_timeframes_settle_after_two_periods(self, r, tmp_path):
        require(r, [("A-USD", "FIVE_MINUTE")])
        starts = aligned(300, range(1, 11))
        seed(r, "A-USD", "FIVE_MINUTE", starts, starts)
        t = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW)["per_timeframe"]["FIVE_MINUTE"]
        assert (t["union"], t["live"]) == (8, 2)  # start + 300 + 600 <= NOW -> k >= 3

    def test_flags_override_the_constants(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = aligned(60, range(1, 31))
        seed(r, "A-USD", "ONE_MINUTE", starts, starts)
        t = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW, settle_1m=60)["per_timeframe"]["ONE_MINUTE"]
        assert (t["union"], t["live"]) == (29, 1)

    def test_constants_are_the_documented_ones(self):
        assert (g1.SETTLE_1M_SECONDS, g1.SETTLE_PERIODS) == (600, 2)


class TestAgeBuckets:
    def test_bucket_edges(self):
        assert [g1.age_bucket(a) for a in (0, 599, 600, 1799, 1800, 3599, 3600, 21599, 21600, 10 ** 6)] == [
            "lt10m", "lt10m", "10-30m", "10-30m", "30-60m", "30-60m", "1-6h", "1-6h", "gt6h", "gt6h"]

    def test_counters_per_age_bucket(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        ks = (1, 21, 41, 101, 500)  # candle age = 60 * (k - 1): 0s, 20m, 40m, 100m, ~8.3h
        starts = sorted(aligned(60, ks))
        seed(r, "A-USD", "ONE_MINUTE", starts, starts,
             rs_over={s: candle(s, "99") for s in starts if s != starts[-1]})  # newest (k=1) matches
        t, _ = sample(r, tmp_path)
        age = t["age"]
        assert age["lt10m"] == {"matches": 1, "price_diff": 0, "volume_diff": 0, "missing": 0}
        for bucket in ("10-30m", "30-60m", "1-6h", "gt6h"):
            assert age[bucket]["price_diff"] == 1 and age[bucket]["matches"] == 0

    def test_missing_counted_in_its_bucket(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(60, (1, 21, 41)))
        seed(r, "A-USD", "ONE_MINUTE", starts, [s for s in starts if s != starts[1]])
        t, _ = sample(r, tmp_path)
        assert t["age"]["10-30m"]["missing"] == 1  # the middle start is k=21: age 1200 s


class TestProvenance:
    def test_classes(self):
        P = g1.provenance
        assert P({"e": True, "x": False}) == "native"
        assert P({"x": True}) == "synthetic"
        assert P({"x": False, "xn": 2, "xt": 5, "n": 0}) == "partial"
        assert P({"x": False, "xn": 0, "xt": 5, "n": 0}) == "rest"
        assert P({"x": False, "xn": 0, "xt": 5, "n": 9}) == "live"

    def test_counted_per_side_and_in_examples(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        s0, s1 = sorted(aligned(60, (50, 51)))
        nat = json.dumps({"v": 2, "s": s0, "o": "10", "h": "11", "l": "9", "c": "10", "q": "5", "n": 0, "x": False,
                          "xn": 0, "xt": 0, "e": True})
        seed(r, "A-USD", "ONE_MINUTE", [s0, s1], [s0, s1], py_over={s0: nat}, rs_over={s1: candle(s1, "99")})
        t, _ = sample(r, tmp_path)
        assert t["prov"]["python"]["native"] == {"n": 1, "mismatch": 0}
        assert t["prov"]["rust"]["live"] == {"n": 2, "mismatch": 1}
        assert t["examples"][0]["prov"] == {"python": "live", "rust": "live"}


class TestRandomExamples:
    def _mismatching(self, r, n=100):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(60, range(20, 20 + n)))
        seed(r, "A-USD", "ONE_MINUTE", starts, starts, rs_over={s: candle(s, "99") for s in starts})
        return starts

    def test_seeded_reproducible_and_not_newest_first(self, r, tmp_path):
        starts = self._mismatching(r)
        a = g1.take_sample(r, str(tmp_path / "a.jsonl"), now=NOW, examples=10, seed=1, **NOSETTLE)
        b = g1.take_sample(r, str(tmp_path / "b.jsonl"), now=NOW, examples=10, seed=1, **NOSETTLE)
        c = g1.take_sample(r, str(tmp_path / "c.jsonl"), now=NOW, examples=10, seed=2, **NOSETTLE)
        ex = lambda rec_: [e["start"] for e in rec_["per_timeframe"]["ONE_MINUTE"]["examples"]]  # noqa: E731
        assert ex(a) == ex(b) and ex(a) != ex(c)
        assert len(ex(a)) == 10 and set(ex(a)) <= set(starts)
        assert sorted(ex(a)) != sorted(starts, reverse=True)[:10]  # not the newest 10
        assert sorted(ex(a)) != starts[:10]                          # not the alphabetical first 10
        assert a["per_timeframe"]["ONE_MINUTE"]["mismatches_total"] == 100

    def test_examples_carry_age_and_both_candles(self, r, tmp_path):
        self._mismatching(r, 5)
        e = g1.take_sample(r, str(tmp_path / "a.jsonl"), now=NOW, examples=3,
                           **NOSETTLE)["per_timeframe"]["ONE_MINUTE"]["examples"][0]
        assert e["age_s"] == NOW - (e["start"] + 60) and e["python"]["c"] == "10" and e["rust"]["c"] == "99"
        assert e["ticks"] == 89


class TestTicks:
    def test_decimals_and_tick_size(self):
        assert cs.decimals("31.5") == 1 and cs.decimals("7") == 0 and cs.decimals("0.00001234") == 8
        assert cs.tick_size({"o": "10.123", "h": "10.5", "l": "9", "c": "10"}) == cs.tick_size(
            {"o": "10.123", "h": "10.1", "l": "9", "c": "10"}) == cs.Decimal("0.001")

    def test_three_decimal_prices(self):
        a = {"o": "10.123", "h": "10.200", "l": "10.000", "c": "10.123"}
        b = {**a, "c": "10.125"}
        assert cs.price_diff_ticks(a, a) == 0 and cs.price_diff_ticks(a, b) == 2

    def test_eight_decimal_prices(self):
        a = {"o": "0.00001234", "h": "0.00001300", "l": "0.00001200", "c": "0.00001234"}
        assert cs.price_diff_ticks(a, {**a, "c": "0.00001235"}) == 1
        assert cs.price_diff_ticks(a, {**a, "h": "0.00001400"}) == 100

    def test_unparsable_price_is_none(self):
        bad, ok = {"o": "x", "h": "1", "l": "1", "c": "1"}, {"o": "1", "h": "1", "l": "1", "c": "1"}
        assert cs.price_diff_ticks(bad, ok) is None

    def test_histogram_buckets(self):
        assert [g1.tick_bucket(n) for n in (0, 1, 2, 5, 6, 20, 21, None)] == [
            "0", "1", "2-5", "2-5", "6-20", "6-20", ">20", ">20"]

    def test_sample_histogram(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(60, range(20, 24)))
        seed(r, "A-USD", "ONE_MINUTE", starts, starts, rs_over={
            starts[1]: candle(starts[1], "99"), starts[2]: candle(starts[2], "10", o="10.5")})
        t, _ = sample(r, tmp_path)
        assert t["ticks"] == {"0": 2, "1": 0, "2-5": 1, "6-20": 0, ">20": 1}  # 10 vs 10.5 = 5 ticks
        assert t["price_diff"] == 2

    def test_ohlcv_close_tolerances(self):
        a = {"o": "10.123", "h": "10.2", "l": "10.0", "c": "10.123", "q": "1000"}
        assert cs.ohlcv_close(a, {**a, "c": "10.124"}) and not cs.ohlcv_close(a, {**a, "c": "10.125"})
        assert cs.ohlcv_close(a, {**a, "q": "1000.9"}) and not cs.ohlcv_close(a, {**a, "q": "1002"})


class TestConvergence:
    def test_time_to_agreement_via_samples(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(60, range(30, 40)))
        seed(r, "A-USD", "ONE_MINUTE", starts, starts, rs_over={starts[3]: candle(starts[3], "99")})
        out = str(tmp_path / "g.jsonl")
        first = g1.take_sample(r, out, now=NOW, **NOSETTLE)
        assert first["convergence"]["open"] == 1 and first["convergence"]["agreed"] == 0
        r.lset(f"{RS}:A-USD:ONE_MINUTE", 3, candle(starts[3]))  # rust heals
        second = g1.take_sample(r, out, now=NOW + 3600, **NOSETTLE)
        conv = second["convergence"]
        assert (conv["open"], conv["agreed"], conv["tta_median"], conv["tta_max"]) == (0, 1, 3600, 3600)

    def test_still_open_after_horizon_and_bounded(self, tmp_path):
        c = g1.Convergence(str(tmp_path / "c.json"), horizon_seconds=7200)
        c.observe("A-USD", "ONE_MINUTE", {}, {}, list(range(0, 300 * 60, 60)), NOW)
        assert c.summary()["open"] == 200  # bounded
        c.observe("A-USD", "ONE_MINUTE", {}, {}, [], NOW + 7201)
        s = c.summary()
        assert (s["open"], s["still_open"]) == (0, 200)
        assert len(c.state["closed"]) <= g1.CONVERGENCE_MAX_CLOSED

    def test_state_persists(self, tmp_path):
        path = str(tmp_path / "c.json")
        a = g1.Convergence(path)
        a.observe("A-USD", "ONE_MINUTE", {}, {}, [60], NOW)
        a.save()
        assert g1.Convergence(path).summary()["open"] == 1


class TestSeparateLagRules:
    def test_both_stale_only_stale_counts(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = [NOW - 600 * 60 - (50 - i) * 60 for i in range(50)]
        seed(r, "A-USD", "ONE_MINUTE", starts, starts)
        t, _ = sample(r, tmp_path, tail=0)
        assert (t["series_lag_stale"], t["series_lag_diverged"], t["series_lagging"]) == (1, 0, 1)

    def test_streams_differ_only_diverged_counts(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = [NOW - (120 - i) * 60 for i in range(120)]
        seed(r, "A-USD", "ONE_MINUTE", starts, starts[:100])
        t, _ = sample(r, tmp_path, tail=0)
        assert (t["series_lag_stale"], t["series_lag_diverged"], t["series_lagging"]) == (0, 1, 1)

    def test_healthy_counts_neither(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = [NOW - (120 - i) * 60 for i in range(120)]
        seed(r, "A-USD", "ONE_MINUTE", starts, starts[:119])
        t, _ = sample(r, tmp_path, tail=0)
        assert (t["series_lag_stale"], t["series_lag_diverged"], t["series_lagging"]) == (0, 0, 0)


class TestUniverse:
    def test_hash_is_order_independent_and_recorded(self, r, tmp_path):
        assert g1.universe_hash([("B", "X"), ("A", "X")]) == g1.universe_hash([("A", "X"), ("B", "X")])
        assert g1.universe_hash([("A", "X")]) != g1.universe_hash([("A", "X"), ("B", "X")])
        require(r, [("A-USD", "ONE_MINUTE"), ("B-USD", "ONE_MINUTE")])
        seed(r, "A-USD", "ONE_MINUTE", range(0, 300, 60), range(0, 300, 60))
        rec_ = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW, **NOSETTLE)
        assert rec_["v"] == 4 and rec_["series_expected"] == 2
        assert rec_["universe_hash"] == g1.universe_hash([("A-USD", "ONE_MINUTE"), ("B-USD", "ONE_MINUTE")])

    def _changing(self, change_at=0.5):
        s = series(n=288)
        cut = s[int(len(s) * change_at)]["ts"]
        return [rec(x["ts"], 1000, 1000, uhash="u1" if x["ts"] < cut else "u2") for x in s]

    def test_changed_universe_is_insufficient_exit2_semantics(self):
        rep = ev(self._changing())
        assert rep["verdict"] == "insufficient" and rep["universe_changes"] == 1
        assert any("universe changed" in x and "longest constant-universe window" in x for x in rep["reasons"])

    def test_allow_universe_change_marks_experimental(self):
        rep = ev(self._changing(), allow_universe_change=True)
        assert rep["verdict"] == "pass" and rep["experimental"] is True

    def test_long_enough_constant_run_is_evaluated(self):
        s = series(n=288)
        s[0] = rec(s[0]["ts"], 1000, 1000, uhash="old")  # one stray sample at the very start
        rep = ev(s)
        assert rep["verdict"] == "pass" and rep["universe_changes"] == 1 and not rep["experimental"]


def _stub(calls, behaviour=None):
    def fetch(product, tf, start, end):
        calls.append((product, tf, start, end))
        if behaviour:
            behaviour(len(calls))
        return [cb_row(start)]
    return fetch


class TestGroundTruth:
    def _setup(self, r):
        pairs = [("A-USD", "ONE_MINUTE"), ("A-USD", "FIVE_MINUTE")]
        require(r, pairs)
        for _p, tf in pairs:
            secs = cs.NATIVE_SECONDS[tf]
            starts = sorted(aligned(secs, range(10, 60)))
            seed(r, "A-USD", tf, starts, starts)
        return pairs

    def _truth(self, r, tmp_path, fetch, **cfg):
        sleeps = []
        conf = {"per_tf": 20, "max_requests": 80, "interval": 0.3, "fetch": fetch, "sleep": sleeps.append, **cfg}
        rec_ = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW, truth=conf)
        return rec_["truth"], sleeps

    def test_samples_per_timeframe_and_paces_requests(self, r, tmp_path):
        self._setup(r)
        calls = []
        truth, sleeps = self._truth(r, tmp_path, _stub(calls), per_tf=5)
        assert truth["requests"] == len(calls) == 10 and truth["error"] is None
        assert {tf: v["compared"] for tf, v in truth["by_timeframe"].items()} == {"ONE_MINUTE": 5, "FIVE_MINUTE": 5}
        assert sleeps == [0.3] * 9
        for _p, tf, start, end in calls:  # NATIVE granularity of the SAME candle, one candle per request
            assert end - start == cs.NATIVE_SECONDS[tf]

    def test_max_requests_is_respected(self, r, tmp_path):
        self._setup(r)
        calls = []
        truth, _ = self._truth(r, tmp_path, _stub(calls), max_requests=7)
        assert truth["requests"] == len(calls) == 7

    def test_429_stops_the_round_and_is_recorded(self, r, tmp_path):
        self._setup(r)
        calls = []

        def boom(n):
            if n == 3:
                raise cs.RateLimited()
        truth, _ = self._truth(r, tmp_path, _stub(calls, boom))
        assert len(calls) == 3 and truth["rate_limited"] is True and truth["error"] == "http-429"

    def test_any_error_stops_the_round_and_is_recorded(self, r, tmp_path):
        self._setup(r)
        calls = []

        def boom(n):
            if n == 2:
                raise OSError("net down")
        truth, _ = self._truth(r, tmp_path, _stub(calls, boom))
        assert len(calls) == 2 and truth["errors"] == 1 and "net down" in truth["error"]

    def test_scores_rust_and_python_on_the_same_candles_with_tolerance(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(60, range(20, 30)))
        # python is wrong by 89 ticks on every candle; rust is within 1 tick of Coinbase's close
        seed(r, "A-USD", "ONE_MINUTE", starts, starts, py_over={s: candle(s, "99") for s in starts},
             rs_over={s: candle(s, "10") for s in starts})
        truth, _ = self._truth(r, tmp_path, lambda p, tf, st, en: [cb_row(st, c="10")])
        t = truth["by_timeframe"]["ONE_MINUTE"]
        assert (t["compared"], t["rust_ok"], t["python_ok"], t["rust_only_ok"]) == (10, 10, 0, 10)
        assert t["by_prov"]["rust"]["live"] == {"n": 10, "ok": 10}
        assert t["by_prov"]["python"]["live"] == {"n": 10, "ok": 0}
        assert t["examples"] and t["examples"][0]["coinbase"]["close"] == "10"

    def test_candle_missing_at_coinbase_is_not_compared(self, r, tmp_path):
        self._setup(r)
        truth, _ = self._truth(r, tmp_path, lambda *a: [], per_tf=2)
        assert all(v["compared"] == 0 and v["cb_missing"] == 2 for v in truth["by_timeframe"].values())

    def test_non_native_timeframes_are_skipped_and_young_candles_excluded(self, r, tmp_path):
        require(r, [("A-USD", "THREE_MINUTE"), ("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(180, range(10, 20)))
        seed(r, "A-USD", "THREE_MINUTE", starts, starts)
        young = sorted(aligned(60, range(1, 6)))
        seed(r, "A-USD", "ONE_MINUTE", young, young)
        calls = []
        truth, _ = self._truth(r, tmp_path, _stub(calls))
        assert calls == [] and truth["by_timeframe"] == {}

    def test_no_truth_without_a_config(self, r, tmp_path):
        self._setup(r)
        assert "truth" not in g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW)

    def test_default_fetch_is_the_public_compare_stream_helper(self):
        assert g1.DEFAULT_TRUTH_FETCH is cs.coinbase_fetch
        assert g1.TRUTH_MAX_REQUESTS == 80 and g1.TRUTH_PER_TF == 20 and g1.TRUTH_INTERVAL_SECONDS == 3600


class TestTruthVerdict:
    def test_missing_truth_is_insufficient(self):
        rep = ev(series(), require_truth=True)
        assert rep["verdict"] == "insufficient"
        assert any("ONE_MINUTE" in x and "ground-truth" in x for x in rep["reasons"])

    def test_pass_with_enough_agreeing_truth(self):
        rep = ev(series(truth=tr(2)), require_truth=True)
        t = rep["per_timeframe"]["ONE_MINUTE"]
        assert rep["verdict"] == "pass" and t["truth"]["rust_pct"] == 1.0 and t["truth"]["compared"] == 200

    def test_rust_below_bar_fails(self):
        rep = ev(series(truth=tr(2, rust_ok=1, python_ok=1)), require_truth=True)
        assert rep["verdict"] == "fail"
        assert any("rust vs coinbase" in x for x in rep["per_timeframe"]["ONE_MINUTE"]["fail_reasons"])

    def test_rust_worse_than_python_fails_even_above_bar(self):
        # rust 99.6% >= 99.5% but python 100%: rust < python - 0.5pp is false (0.4pp) -> pass; 99.4 -> fail
        ok = ev(series(truth=tr(1000, rust_ok=997, python_ok=1000)), require_truth=True, min_truth_agree=0.99)
        assert ok["verdict"] == "pass"
        bad = ev(series(truth=tr(1000, rust_ok=993, python_ok=1000)), require_truth=True, min_truth_agree=0.99)
        assert bad["verdict"] == "fail"
        assert any("python" in x for x in bad["per_timeframe"]["ONE_MINUTE"]["fail_reasons"])

    def test_no_native_granularity_needs_no_truth(self):
        s = series()
        for x in s:
            x["per_timeframe"] = {"THREE_MINUTE": x["per_timeframe"]["ONE_MINUTE"]}
        assert ev(s, require_truth=True)["verdict"] == "pass"


class TestFailClosed:
    def test_missing_settled_candle_is_a_mismatch_reported_as_divergence(self, r, tmp_path):
        require(r, [("A-USD", "ONE_MINUTE")])
        starts = sorted(aligned(60, range(20, 40)))
        seed(r, "A-USD", "ONE_MINUTE", starts, [s for s in starts if s != starts[10]])
        t, _ = sample(r, tmp_path)
        assert (t["matches"], t["union"], t["python_only"]) == (19, 20, 1)
        rep = ev(series(matches=t["matches"], union=t["union"]))
        assert rep["verdict"] == "pass"  # informational; a whole missing SERIES is what gates (coverage)
        assert rep["per_timeframe"]["ONE_MINUTE"]["incumbent_divergence"]["pooled_agreement"] == pytest.approx(0.95)


class TestThresholds:
    def test_documented_values(self):
        assert (g1.MIN_COVERAGE, g1.MIN_SAMPLES) == (0.995, 200)
        assert not hasattr(g1, "MIN_POOLED") and not hasattr(g1, "MIN_HOUR")
        assert (g1.TRUTH_MIN_AGREE, g1.TRUTH_PRICE_TICKS, g1.TRUTH_VOLUME_REL, g1.RUST_VS_PY_MARGIN) == (
            0.995, 1, 0.001, 0.005)

    @staticmethod
    def _args(**kw):
        import argparse
        base = dict(hours=24.0, min_products=g1.MIN_PRODUCTS, min_series_per_tf=g1.MIN_SERIES_PER_TF,
                    max_rust_missing=g1.MAX_RUST_MISSING, min_coverage=g1.MIN_COVERAGE,
                    min_samples=g1.MIN_SAMPLES, min_truth_agree=g1.TRUTH_MIN_AGREE,
                    min_truth_compared=g1.MIN_TRUTH_COMPARED, rust_margin=g1.RUST_VS_PY_MARGIN, experimental=False)
        return argparse.Namespace(**{**base, **kw})

    def test_defaults_are_not_experimental(self):
        assert g1.resolve_thresholds(self._args()) is False

    def test_stricter_flags_are_fine(self):
        assert g1.resolve_thresholds(self._args(min_coverage=0.999, rust_margin=0.001, min_samples=250)) is False

    @pytest.mark.parametrize("flag,value", [("min_coverage", 0.9), ("hours", 18.0), ("min_products", 10),
                                            ("min_series_per_tf", 10),
                                            ("max_rust_missing", 0.3),
                                            ("min_samples", 10), ("min_truth_agree", 0.9),
                                            ("min_truth_compared", 1), ("rust_margin", 0.05)])
    def test_relaxing_without_experimental_is_refused(self, flag, value):
        with pytest.raises(g1.ThresholdError, match=flag):
            g1.resolve_thresholds(self._args(**{flag: value}))

    def test_relaxing_with_experimental_is_allowed_and_flagged(self):
        assert g1.resolve_thresholds(self._args(min_coverage=0.9, experimental=True)) is True

    def test_relaxed_recorder_params_mark_the_verdict_experimental(self):
        s = series()
        for x in s:
            x["params"] = {"settle_1m": 0, "settle_periods": 2, "max_lag": 3}
        rep = ev(s)
        assert rep["experimental"] is True and rep["relaxed_params"] == ["settle_1m"]

    def test_g1b_extension_point_exists_and_is_unimplemented(self):
        with pytest.raises(NotImplementedError, match="G1b"):
            g1.g1b_decision_equivalence()


class TestVerdictCliV4:
    def _file(self, tmp_path, name, matches, now, truth=None, **kw):
        f = tmp_path / name
        f.write_text("".join(json.dumps(rec(now - 86400 + i * 345.6, matches, 1000,
                                            truth=truth or tr(2), **kw)) + "\n"
                             for i in range(251)))
        return f

    def _run(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "verdict", *args], capture_output=True, text=True,
                              timeout=60)

    def test_exit_codes_pass_fail_insufficient(self, tmp_path):
        now = time.time()
        ok = self._run("--in", str(self._file(tmp_path, "ok.jsonl", 1000, now)))
        bad = self._run("--in", str(self._file(tmp_path, "bad.jsonl", 1000, now,
                                               truth=tr(2, rust_ok=1, python_ok=1))))
        short = self._run("--in", str(self._file(tmp_path, "ok.jsonl", 1000, now)), "--hours", "48")
        assert (ok.returncode, bad.returncode, short.returncode) == (0, 1, 2)

    def test_relaxed_flag_without_experimental_exits_2_and_says_why(self, tmp_path):
        now = time.time()
        p = self._run("--in", str(self._file(tmp_path, "bad.jsonl", 900, now)), "--now", str(now),
                      "--min-coverage", "0.5")
        assert p.returncode == 2 and "--experimental" in p.stderr and p.stdout == ""

    def test_experimental_prints_experimental_and_exits_2_even_on_pass(self, tmp_path):
        now = time.time()
        p = self._run("--in", str(self._file(tmp_path, "bad.jsonl", 900, now)), "--now", str(now),
                      "--min-coverage", "0.5", "--experimental")
        assert p.returncode == 2 and "EXPERIMENTAL" in p.stderr and json.loads(p.stdout)["experimental"] is True

    def test_allow_universe_change_flag_is_experimental(self, tmp_path):
        now = time.time()
        f = tmp_path / "u.jsonl"
        rows = (rec(now - 86400 + i * 345.6, 1000, 1000, truth=tr(2), uhash="a" if i < 125 else "b")
                for i in range(251))
        f.write_text("".join(json.dumps(x) + "\n" for x in rows))
        assert self._run("--in", str(f)).returncode == 2
        p = self._run("--in", str(f), "--now", str(now), "--allow-universe-change")
        assert p.returncode == 2 and "EXPERIMENTAL" in p.stderr

    def test_rust_equals_coinbase_but_not_python_passes_and_reports_divergence(self, tmp_path):
        now = time.time()
        # Rust matches Coinbase on every candle; the incumbent is wrong on 20% and differs from Rust there
        f = self._file(tmp_path, "a.jsonl", 800, now, truth=tr(10, rust_ok=10, python_ok=8))
        p = self._run("--in", str(f))
        assert p.returncode == 0, p.stderr
        inc = json.loads(p.stdout)["per_timeframe"]["ONE_MINUTE"]["incumbent_divergence"]
        assert inc["pooled_agreement"] == pytest.approx(0.8) and inc["divergence"] == pytest.approx(0.2)
        assert "info only" in p.stderr

    def test_rust_equals_python_but_both_off_coinbase_fails(self, tmp_path):
        now = time.time()
        f = self._file(tmp_path, "b.jsonl", 1000, now, truth=tr(10, rust_ok=0, python_ok=0))
        p = self._run("--in", str(f))
        assert p.returncode == 1
        why = json.loads(p.stdout)["per_timeframe"]["ONE_MINUTE"]["fail_reasons"]
        assert any("rust vs coinbase" in x for x in why)


class TestReviewerBlockers:
    """Fail-open paths found by the reviewer of dbcf8b79b; each fixture must NOT pass."""

    def _cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "verdict", *args], capture_output=True, text=True,
                              timeout=60)

    def _file(self, tmp_path, name, hours=24, n=251, end=None, **kw):
        end = end if end is not None else time.time()
        f = tmp_path / name
        step = hours * 3600 / (n - 1)
        rows = (rec(end - hours * 3600 + i * step, 1000, 1000, **{"truth": tr(2), **kw}) for i in range(n))
        f.write_text("".join(json.dumps(x) + "\n" for x in rows))
        return f

    # 1: Rust missing candles
    def test_rust_missing_30pct_of_pythons_candles_fails(self):
        rep = ev(series(matches=7000, union=10000, python_only=3000, truth=tr(2)), require_truth=True)
        t = rep["per_timeframe"]["ONE_MINUTE"]
        assert rep["verdict"] == "fail"
        assert any("rust missing 30.00% of python's settled candles" in x for x in t["fail_reasons"])
        assert t["rust_missing_rate"] == pytest.approx(0.3)

    def test_rust_missing_under_the_bar_passes_and_rust_extra_is_informational(self):
        ok = ev(series(matches=9960, union=10000, python_only=40, truth=tr(2)), require_truth=True)
        assert ok["verdict"] == "pass"
        extra = ev(series(matches=7000, union=10000, rust_only=3000, truth=tr(2)), require_truth=True)
        assert extra["verdict"] == "pass"

    # 2: tiny universe
    def test_two_series_universe_is_insufficient(self):
        rep = ev(series(n=289, expected=2, products=2, truth=tr(2)), require_truth=True,
                 min_products=g1.MIN_PRODUCTS, min_series_per_tf=g1.MIN_SERIES_PER_TF)
        assert rep["verdict"] == "insufficient"
        assert any("products" in x for x in rep["reasons"])
        assert any("ONE_MINUTE" in x and "series" in x for x in rep["reasons"])

    def test_adequate_universe_is_fine(self):
        rep = ev(series(n=289, truth=tr(2)), require_truth=True, min_products=g1.MIN_PRODUCTS,
                 min_series_per_tf=g1.MIN_SERIES_PER_TF)
        assert rep["verdict"] == "pass"

    def test_tiny_universe_cli_exits_2(self, tmp_path):
        f = tmp_path / "t.jsonl"
        now = time.time()
        rows = (rec(now - 86400 + i * 300, 1000, 1000, truth=tr(2), expected=2, products=2) for i in range(289))
        f.write_text("".join(json.dumps(x) + "\n" for x in rows))
        assert self._cli("--in", str(f)).returncode == 2

    # 3: --hours
    def test_hours_below_24_is_refused_and_experimental(self, tmp_path):
        f = self._file(tmp_path, "h.jsonl", hours=18)
        refused = self._cli("--in", str(f), "--hours", "18")
        assert refused.returncode == 2 and "hours" in refused.stderr and refused.stdout == ""
        exp = self._cli("--in", str(f), "--hours", "18", "--experimental", "--min-samples", "100")
        assert exp.returncode == 2 and "EXPERIMENTAL" in exp.stderr

    def test_hours_above_24_is_stricter_and_allowed(self):
        assert g1.MIN_HOURS == 24
        args = TestThresholds._args(hours=48.0)
        assert g1.resolve_thresholds(args) is False

    # 4: --now / --max-gap-seconds
    def test_now_flag_marks_experimental(self, tmp_path):
        f = self._file(tmp_path, "n.jsonl")
        assert self._cli("--in", str(f)).returncode == 0
        p = self._cli("--in", str(f), "--now", str(time.time()))
        assert p.returncode == 2 and "EXPERIMENTAL" in p.stderr

    def test_stale_recording_cannot_pass_with_now(self, tmp_path):
        old = time.time() - 5 * 86400
        f = self._file(tmp_path, "old.jsonl", end=old)
        assert self._cli("--in", str(f)).returncode == 2
        assert self._cli("--in", str(f), "--now", str(old + 60)).returncode == 2

    def test_loose_max_gap_marks_experimental(self, tmp_path):
        f = self._file(tmp_path, "g.jsonl")
        p = self._cli("--in", str(f), "--max-gap-seconds", "999999")
        assert p.returncode == 2 and "EXPERIMENTAL" in p.stderr
        assert self._cli("--in", str(f), "--max-gap-seconds", "900").returncode == 0

    # non-blocking: say which timeframes the exchange never validated
    def test_non_native_timeframes_are_labelled_not_validated(self):
        s = series(truth=tr(2))
        for x in s:
            x["per_timeframe"]["THREE_MINUTE"] = dict(x["per_timeframe"]["ONE_MINUTE"])
        rep = ev(s, require_truth=True)
        assert rep["verdict"] == "pass"
        assert rep["per_timeframe"]["THREE_MINUTE"]["validated_against_exchange"] is False
        assert rep["per_timeframe"]["ONE_MINUTE"]["validated_against_exchange"] is True
        assert rep["not_exchange_validated"] == ["THREE_MINUTE"]
        text = g1.human_summary(rep)
        assert "not validated against the exchange" in text and "THREE_MINUTE" in text.splitlines()[0]
