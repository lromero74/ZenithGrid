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
    rec = g1.take_sample(r, str(out), now=NOW, **kw)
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
        g1.take_sample(r, str(out), now=NOW + 300)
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


def rec(ts, matches, union, cov=True, version=None, **extra):
    row = {"matches": matches, "union": union, **extra}
    if cov:
        row = {"series_expected": 10, "series_missing_rust": 0, "series_missing_python": 0,
               "series_no_overlap": 0, "series_both_empty": 0, "series_lagging": 0, "lag_candles": 0, **row}
    return {"v": version if version is not None else (3 if cov else 1), "ts": ts, "per_timeframe": {"ONE_MINUTE": row}}


def series(n=100, hours=24, matches=1000, union=1000, **kw):
    step = hours * 3600 / (n - 1)
    return [rec(NOW - hours * 3600 + i * step, matches, union, **kw) for i in range(n)]


def ev(samples, **kw):
    args = dict(now=NOW, hours=24, min_samples=50, min_pooled=0.995, min_sample=0.97, top_n=20)
    args.update(kw)
    return g1.evaluate(samples, **args)


class TestVerdict:
    def test_pass(self):
        s = series()
        s[10] = rec(s[10]["ts"], 990, 1000)  # one 99% sample, pooled still >= 99.5%
        rep = ev(s)
        assert rep["verdict"] == "pass" and rep["per_timeframe"]["ONE_MINUTE"]["pass"]

    def test_fail_on_pooled_below(self):
        rep = ev(series(matches=990))  # 99.0% everywhere, no sample below 97%
        assert rep["verdict"] == "fail" and rep["failed_timeframes"] == ["ONE_MINUTE"]

    def test_fail_on_one_bad_sample(self):
        s = series(n=1000, matches=10000, union=10000)
        s[500] = rec(s[500]["ts"], 90, 100)  # 90% sample, pooled ~100%
        rep = ev(s, min_samples=50)
        assert rep["verdict"] == "fail"
        assert rep["per_timeframe"]["ONE_MINUTE"]["pooled"] > 0.995
        assert rep["per_timeframe"]["ONE_MINUTE"]["worst_sample"] == 0.9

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
        assert g1.evaluate(samples, 1, 1, 1, .995, .97, 20, bad)["malformed_lines_skipped"] == 3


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
        rec_ = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW)
        assert rec_["per_timeframe"]["FOUR_HOUR"]["union"] == 0
        samples = []
        for s in series():
            s["per_timeframe"]["FOUR_HOUR"] = rec_["per_timeframe"]["FOUR_HOUR"]
            samples.append(s)
        rep = ev(samples)
        assert rep["verdict"] == "fail" and "FOUR_HOUR" in rep["failed_timeframes"]
        assert "never compared" in rep["per_timeframe"]["FOUR_HOUR"]["fail_reasons"]

    def test_v1_lines_without_coverage_fields_are_insufficient(self):
        rep = ev([rec(s["ts"], 1000, 1000, cov=False) for s in series()])
        assert rep["verdict"] == "insufficient" and "samples lack coverage fields" in rep["reasons"]

    def test_mixed_v1_window_is_insufficient(self):
        s = series()
        s[0] = rec(s[0]["ts"], 1000, 1000, cov=False)
        rep = ev(s)
        assert rep["verdict"] == "insufficient"
        assert any("1 samples predate lag detection" in x for x in rep["reasons"])

    def test_288_v2_samples_are_insufficient_not_pass(self):
        rep = ev([rec(s["ts"], 1000, 1000, version=2) for s in series(n=288)])
        assert rep["verdict"] == "insufficient"
        assert any("288 samples predate lag detection" in x and "fresh file" in x for x in rep["reasons"])

    def test_mixed_v2_and_v3_is_insufficient(self):
        s = series(n=288)
        s[5] = rec(s[5]["ts"], 1000, 1000, version=2)
        assert ev(s)["verdict"] == "insufficient"

    def test_all_v3_is_evaluated(self):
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
        rep = ev(series(matches=t["matches"], union=t["union"], series_expected=1, series_lagging=1))
        assert rep["verdict"] == "fail"
        reasons = " ".join(rep["per_timeframe"]["ONE_MINUTE"]["fail_reasons"])
        assert "pooled" in reasons and "coverage" in reasons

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
        rec_ = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW)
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
        t = g1.take_sample(r, str(tmp_path / "g.jsonl"), now=NOW)["per_timeframe"]["TEN_MINUTE"]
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
            out[chunk] = g1.take_sample(r, str(tmp_path / f"c{chunk}.jsonl"), now=NOW, chunk=chunk, examples=5)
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
        for name, matches, code in (("ok", 1000, 0), ("bad", 900, 1)):
            f = tmp_path / f"{name}.jsonl"
            f.write_text("".join(json.dumps(rec(now - 3600 * 24 + i * 864, matches, 1000)) + "\n"
                                 for i in range(101)))
            p = self._run("verdict", "--in", str(f), "--hours", "24", "--min-samples", "50", "--now", str(now))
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
