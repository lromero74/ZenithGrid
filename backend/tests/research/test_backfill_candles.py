"""Tests for scripts/research/backfill_candles.py (no network: fake fetcher, fake clock)."""
import gzip
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "backfill_candles", ROOT / "scripts" / "research" / "backfill_candles.py"
)
bf = importlib.util.module_from_spec(_spec)
sys.modules["backfill_candles"] = bf
_spec.loader.exec_module(bf)

HOUR = 3600


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def candle(start):
    return {"start": int(start), "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 3.0}


# --- paging boundary math -------------------------------------------------

def test_windows_page_backwards_300_candles_each_until_the_depth_floor():
    now = 10_000 * HOUR
    windows = list(bf.page_windows(now, HOUR, depth_seconds=1_000 * HOUR, floor=None))
    assert windows[0] == (now - 300 * HOUR, now)
    assert windows[1] == (now - 600 * HOUR, now - 300 * HOUR)
    assert all(end - start == 300 * HOUR for start, end in windows)
    assert windows[-1][0] <= now - 1_000 * HOUR          # the last window reaches the depth floor
    assert windows[-2][0] > now - 1_000 * HOUR           # and not a window more than needed


def test_windows_stop_at_an_explicit_floor_when_depth_is_unbounded():
    now = 5_000 * HOUR
    windows = list(bf.page_windows(now, HOUR, depth_seconds=None, floor=now - 350 * HOUR))
    assert windows == [(now - 300 * HOUR, now), (now - 600 * HOUR, now - 300 * HOUR)]


def test_max_candles_per_request_is_300():
    assert bf.MAX_CANDLES == 300


# --- merge: dedup by start, sorted ---------------------------------------

def test_merge_dedups_by_start_and_sorts_oldest_first():
    old = [candle(3600), candle(7200)]
    new = [candle(7200), candle(0), candle(10800)]
    merged = bf.merge_candles(old, new)
    assert [c["start"] for c in merged] == [0, 3600, 7200, 10800]


# --- resume gap logic -------------------------------------------------------

def test_resume_fetches_only_the_gap_after_the_newest_archived_candle():
    now = 100 * HOUR
    existing = [candle(90 * HOUR), candle(95 * HOUR)]
    plan = bf.resume_windows(existing, now, HOUR, depth_seconds=None, floor=now - 200 * HOUR)
    # newest archived is 95h: the first window must end at now and reach back only to 95h
    newer = [w for w in plan if w[1] == now]
    assert newer, plan
    assert newer[-1][0] <= 95 * HOUR                     # the gap is paged back to the newest archived candle
    assert all(w[1] <= 90 * HOUR for w in plan if w[1] != now)  # older windows only cover the archived past


def test_resume_with_no_archive_plans_the_full_depth():
    now = 100 * HOUR
    plan = bf.resume_windows([], now, HOUR, depth_seconds=400 * HOUR, floor=None)
    assert plan[0] == (now - 300 * HOUR, now)
    assert plan[-1][0] <= now - 400 * HOUR


# --- atomic gzip CSV write ----------------------------------------------------

def test_write_is_atomic_and_round_trips(tmp_path):
    target = tmp_path / "ONE_HOUR" / "BTC-USD.csv.gz"
    bf.write_candles_atomic(target, [candle(7200), candle(3600)])
    assert not list(target.parent.glob("*.tmp"))
    with gzip.open(target, "rt") as fh:
        lines = fh.read().splitlines()
    assert lines[0] == "start,open,high,low,close,volume"
    assert [line.split(",")[0] for line in lines[1:]] == ["3600", "7200"]
    assert [c["start"] for c in bf.read_candles(target)] == [3600, 7200]


def test_failed_write_leaves_the_previous_archive_untouched(tmp_path, monkeypatch):
    target = tmp_path / "ONE_HOUR" / "BTC-USD.csv.gz"
    bf.write_candles_atomic(target, [candle(3600)])
    before = target.read_bytes()

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(bf.os, "replace", boom)
    with pytest.raises(OSError):
        bf.write_candles_atomic(target, [candle(7200)])
    assert target.read_bytes() == before


# --- rate limiter -------------------------------------------------------------

def test_rate_limiter_paces_to_rpm_with_jitter_bounds():
    clock = FakeClock()
    limiter = bf.RateLimiter(rpm=30, clock=clock.now, sleep=clock.sleep, rng=lambda: 0.5)
    for _ in range(4):
        limiter.wait()
    # 30 rpm = one request every 2.0 s; with rng=0.5 the jitter term is zero
    assert clock.sleeps == pytest.approx([2.0, 2.0, 2.0])


def test_rate_limiter_jitter_stays_within_ten_percent():
    clock = FakeClock()
    limiter = bf.RateLimiter(rpm=30, clock=clock.now, sleep=clock.sleep, rng=lambda: 1.0)
    for _ in range(3):
        limiter.wait()
    assert all(2.0 <= s <= 2.2 + 1e-9 for s in clock.sleeps)


def test_retry_after_is_honored():
    clock = FakeClock()
    limiter = bf.RateLimiter(rpm=30, clock=clock.now, sleep=clock.sleep, rng=lambda: 0.5)
    limiter.backoff(retry_after=7)
    limiter.wait()
    assert clock.sleeps[-1] >= 7


# --- run: 429 abort, dry-run, end-to-end with a fake fetcher ------------------

class Http429(Exception):
    def __init__(self, retry_after=None):
        self.status = 429
        self.retry_after = retry_after


def test_first_429_aborts_the_run_with_exit_code_3(tmp_path):
    clock = FakeClock()
    calls = []

    def fetcher(product, granularity, start, end):
        calls.append((product, start, end))
        if len(calls) == 2:
            raise Http429(retry_after=5)
        return [candle(start + i * HOUR) for i in range(3)]
    code = bf.run(
        products=["BTC-USD"], timeframes=["ONE_HOUR"], depth_days={"ONE_HOUR": 60}, out_dir=tmp_path,
        fetch=fetcher, clock=clock.now, sleep=clock.sleep, rpm=30, continue_on_429=False, rng=lambda: 0.5,
    )
    assert code == 3
    assert len(calls) == 2  # no request after the 429


def test_continue_on_429_waits_and_retries_the_same_window(tmp_path):
    clock = FakeClock()
    calls = []

    def fetcher(product, granularity, start, end):
        calls.append((start, end))
        if len(calls) == 1:
            raise Http429(retry_after=5)
        return []
    code = bf.run(
        products=["BTC-USD"], timeframes=["ONE_HOUR"], depth_days={"ONE_HOUR": 1}, out_dir=tmp_path,
        fetch=fetcher, clock=clock.now, sleep=clock.sleep, rpm=30, continue_on_429=True, rng=lambda: 0.5,
    )
    assert code == 0
    assert calls[0] == calls[1]  # the same window was retried


def test_dry_run_plan_counts_requests_and_eta_without_network():
    plan = bf.dry_run_plan(
        products=["BTC-USD", "ETH-USD"], timeframes=["ONE_HOUR"], depth_days={"ONE_HOUR": 365},
        now=1_000_000.0, rpm=30,
    )
    per_product = 365 * 24 // 300 + 1
    assert plan["requests"] == 2 * per_product
    assert plan["eta_seconds"] == pytest.approx(plan["requests"] * 2.0)


def test_end_to_end_writes_sorted_archive_and_resumes(tmp_path):
    clock = FakeClock(t=EPOCH0 + 10 * HOUR)

    def fetcher(product, granularity, start, end):
        out = []
        t = start
        while t < end and t <= EPOCH0 + 10 * HOUR:
            out.append(candle(t))
            t += HOUR
        return out

    bf.run(products=["BTC-USD"], timeframes=["ONE_HOUR"], depth_days={"ONE_HOUR": 0.5}, out_dir=tmp_path,
           fetch=fetcher, clock=clock.now, sleep=clock.sleep, rpm=30, continue_on_429=False, rng=lambda: 0.5,
           wall_now=clock.now)
    target = tmp_path / "ONE_HOUR" / "BTC-USD.csv.gz"
    first = bf.read_candles(target)
    assert first == sorted(first, key=lambda c: c["start"])
    assert len({c["start"] for c in first}) == len(first)
    # second run only fetches the gap after the newest archived candle
    clock.t += 2 * HOUR
    calls = []

    def fetcher2(product, granularity, start, end):
        calls.append(start)
        return []
    bf.run(products=["BTC-USD"], timeframes=["ONE_HOUR"], depth_days={"ONE_HOUR": 0.5}, out_dir=tmp_path,
           fetch=fetcher2, clock=clock.now, sleep=clock.sleep, rpm=30, continue_on_429=False, rng=lambda: 0.5,
           wall_now=clock.now)
    assert calls and min(calls) >= first[-1]["start"] - 300 * HOUR


# --- NO-GO #14895: depth "all" must terminate -------------------------------------

from itertools import islice  # noqa: E402


def test_depth_all_page_windows_terminate_at_the_floor_epoch():
    windows = list(islice(bf.page_windows(now=1_700_000_000, granularity_seconds=86400,
                                          depth_seconds=None, floor=None), 1000))
    assert len(windows) < 1000
    assert windows[-1][0] <= bf.FLOOR_EPOCH
    assert bf.FLOOR_EPOCH == 1420070400  # 2015-01-01T00:00:00Z


def test_dry_run_plan_with_default_depths_terminates_and_is_finite():
    plan = bf.dry_run_plan(products=["BTC-USD"], timeframes=list(bf.TIMEFRAMES),
                           depth_days=dict(bf.DEFAULT_DEPTH_DAYS), now=1_700_000_000, rpm=30)
    assert 0 < plan["requests"] < 100_000


def test_run_stops_a_series_at_the_first_empty_window(tmp_path):
    clock = FakeClock(t=EPOCH0 + 1_000 * HOUR)
    listed_from = EPOCH0 + 900 * HOUR
    calls = []

    def fetcher(product, granularity, start, end):
        calls.append(start)
        if end <= listed_from:
            return []  # no listing before this point
        return [candle(t) for t in range(max(start, listed_from), end, HOUR)]
    bf.run(products=["BTC-USD"], timeframes=["ONE_HOUR"], depth_days={"ONE_HOUR": None}, out_dir=tmp_path,
           fetch=fetcher, clock=clock.now, sleep=clock.sleep, rpm=30, continue_on_429=False, rng=lambda: 0.5,
           wall_now=clock.now)
    # paging backwards: the first window that is empty ends the series; no further older requests
    empties = [s for s in calls if s + 300 * HOUR <= listed_from]
    assert len(empties) <= 1
    assert len(calls) < 10


# --- T-research-backfill-fix: wall clock for windows; integer epoch requests --------

WALL_NOW = 1_700_000_000.4  # float wall time, as time.time() returns
EPOCH0 = 1_700_000_000  # realistic epoch base for legacy fake clocks


def test_run_builds_windows_from_wall_time_not_the_limiter_clock(tmp_path):
    limiter_clock = FakeClock(t=2_500_000.0)  # monotonic-like: small, far from wall time
    calls = []

    def fetch(product, granularity, start, end):
        calls.append((start, end))
        return [candle(start)]  # non-empty so paging continues
    bf.run(products=["BTC-USD"], timeframes=["ONE_DAY"], depth_days={"ONE_DAY": 2000}, out_dir=tmp_path,
           fetch=fetch, clock=limiter_clock.now, sleep=limiter_clock.sleep, rpm=30,
           continue_on_429=False, rng=lambda: 0.5, wall_now=lambda: WALL_NOW)
    assert calls
    for start, end in calls:
        assert isinstance(start, int) and isinstance(end, int)
        assert end <= int(WALL_NOW)
        assert start >= bf.FLOOR_EPOCH
    for (s_prev, _e_prev), (_s_next, e_next) in zip(calls, calls[1:]):
        assert e_next == s_prev  # contiguous, paging backwards


def test_candle_request_params_are_integer_epoch_strings():
    params = bf.candle_params(1_420_070_400.7, 1_700_000_000.2, "ONE_DAY")
    assert params == {"start": "1420070400", "end": "1700000000", "granularity": "ONE_DAY"}


def test_a_window_is_never_requested_below_the_floor(tmp_path):
    wall = FakeClock(t=WALL_NOW)
    calls = []

    def fetch(product, granularity, start, end):
        calls.append(start)
        return [candle(start)]
    bf.run(products=["BTC-USD"], timeframes=["ONE_DAY"], depth_days={"ONE_DAY": None}, out_dir=tmp_path,
           fetch=fetch, clock=wall.now, sleep=wall.sleep, rpm=30, continue_on_429=False,
           rng=lambda: 0.5, wall_now=lambda: WALL_NOW)
    assert calls and min(calls) >= bf.FLOOR_EPOCH
