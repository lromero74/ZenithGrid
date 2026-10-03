"""Live smoke comparator (deployment/rust/live_parity.py).

The smoke fetches Python then Rust sequentially, so `now()`-derived floats
can never match exactly; the comparator absorbs clock skew with a tight
epsilon while flagging material divergence. Budget fields on bots routes are
carved out (Rust has no signed exchange client; the math itself is proven by
the parity suite on paper accounts).
"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "live_parity", ROOT / "deployment" / "rust" / "live_parity.py"
)
live_parity = importlib.util.module_from_spec(_spec)
sys.modules["live_parity"] = live_parity
_spec.loader.exec_module(live_parity)


def body(data):
    return json.dumps(data).encode()


STATS = "/api/bots/{bot_id}/stats"


def test_clock_skew_absorbed():
    first = {"running_days": 14.633551320416666, "total_profit": 1.5}
    second = {"running_days": 14.633552577083332, "total_profit": 1.5}
    assert live_parity.bodies_equal(STATS, body(first), body(second))


def test_material_divergence_flagged():
    first = {"running_days": 14.6, "total_profit": 11.825442261444024}
    second = {"running_days": 14.6, "total_profit": 0.0}
    assert not live_parity.bodies_equal(STATS, body(first), body(second))


def test_budget_fields_carved_out_on_stats():
    first = {
        "running_days": 14.6,
        "budget_utilization_percentage": 11.825442261444024,
        "budget_data_available": True,
        "insufficient_funds": False,
    }
    second = {
        "running_days": 14.6,
        "budget_utilization_percentage": 0.0,
        "budget_data_available": False,
        "insufficient_funds": False,
    }
    assert live_parity.bodies_equal(STATS, body(first), body(second))


def test_budget_fields_carved_out_on_list_items():
    first = [{"id": 68, "budget_utilization_percentage": 27.33, "budget_data_available": True}]
    second = [{"id": 68, "budget_utilization_percentage": 0.0, "budget_data_available": False}]
    assert live_parity.bodies_equal("/api/bots/", body(first), body(second))


def test_non_budget_bools_still_exact():
    first = {"id": 68, "active": True}
    second = {"id": 68, "active": False}
    assert not live_parity.bodies_equal("/api/bots/", body(first), body(second))


def test_key_sets_still_exact():
    first = {"id": 68, "stats": {"a": 1}}
    second = {"id": 68}
    assert not live_parity.bodies_equal("/api/bots/", body(first), body(second))


def test_diff_report_logs_both_bodies():
    report = live_parity.diff_report("/api/bots/", 200, body({"id": 68}), 200, body({"id": 69}))
    assert "python_body=" in report and "rust_body=" in report
    assert '"id": 68' in report and '"id": 69' in report


def test_diff_report_truncates_long_bodies():
    big = body({"blob": "x" * 5000})
    report = live_parity.diff_report("/api/bots/", 200, big, 200, body({}))
    assert "truncated" in report
    assert len(report) < 5000


AGG = "/api/account/aggregate-value"


def scripted(pairs):
    calls = {"n": 0}

    def fake_fetch(port, path, token):
        pair = pairs[min(calls["n"] // 2, len(pairs) - 1)]
        calls["n"] += 1
        return pair[0] if port == 8100 else pair[1]

    fake_fetch.calls = calls
    return fake_fetch


def test_volatile_number_race_settles_on_reprobe():
    raced = (body({"total_value": 100.0000001}), body({"total_value": 101.5}))
    settled = (body({"total_value": 101.5}), body({"total_value": 101.5}))
    fetch = scripted([((200, raced[0]), (200, raced[1])), ((200, settled[0]), (200, settled[1]))])
    same, report = live_parity.probe(AGG, AGG, "tok", fetcher=fetch)
    assert same
    assert report.startswith("OK")


def test_volatile_key_drift_fails_after_reprobes():
    dropped = (body({"total_value": 1.0, "cash": 2.0}), body({"total_value": 1.0}))
    fetch = scripted([((200, dropped[0]), (200, dropped[1]))])
    same, report = live_parity.probe(AGG, AGG, "tok", fetcher=fetch)
    assert not same
    assert "rust_body=" in report
    assert fetch.calls["n"] == 6  # initial pair + 2 re-probe pairs


def test_volatile_type_drift_fails():
    typed = (body({"bot_count": 5}), body({"bot_count": 5.0}))
    fetch = scripted([((200, typed[0]), (200, typed[1]))])
    same, _ = live_parity.probe(AGG, AGG, "tok", fetcher=fetch)
    assert not same


def test_status_mismatch_never_reprobed():
    fetch = scripted([((500, body({"error": 1})), (200, body({})))])
    same, _ = live_parity.probe(AGG, AGG, "tok", fetcher=fetch)
    assert not same
    assert fetch.calls["n"] == 2  # exactly one pair, no re-probe


def test_nonvolatile_route_never_reprobed():
    raced = (body({"running_days": 14.6}), body({"running_days": 15.9}))
    fetch = scripted([((200, raced[0]), (200, raced[1]))])
    same, report = live_parity.probe(STATS, STATS, "tok", fetcher=fetch)
    assert not same
    assert fetch.calls["n"] == 2
    assert "rust_body=" in report


PERF = "/api/performance/summary"
BAL = "/api/account/balances"


def test_volatile_price_drift_passes():
    # Real C-095 numbers: btc_usd_price 86428.005 vs 86457.335 (~0.03%).
    py = body({"btc_usd_price": 86428.005, "total_usd_value": 1000.0})
    ru = body({"btc_usd_price": 86457.335, "total_usd_value": 1000.34})
    fetch = scripted([((200, py), (200, ru))])
    same, report = live_parity.probe(AGG, AGG, "tok", fetcher=fetch)
    assert same
    assert fetch.calls["n"] == 2  # no re-probe needed


def test_perf_summary_shape_only():
    py = body({"aggregate-value": {"count": 7, "p50_ms": 12.0}, "balances": {"count": 7, "p50_ms": 740.0}})
    ru = body({"aggregate-value": {"count": 3, "p50_ms": 5811.0}, "balances": {"count": 3, "p50_ms": 2459.0}})
    fetch = scripted([((200, py), (200, ru))])
    same, _ = live_parity.probe(PERF, PERF, "tok", fetcher=fetch)
    assert same
    assert fetch.calls["n"] == 2  # never re-probed


def test_perf_summary_key_drift_fails():
    py = body({"aggregate-value": {"count": 7}})
    ru = body({"other-route": {"count": 3}})
    fetch = scripted([((200, py), (200, ru))])
    same, _ = live_parity.probe(PERF, PERF, "tok", fetcher=fetch)
    assert not same


def test_perf_summary_status_mismatch_fails():
    fetch = scripted([((500, body({})), (200, body({})))])
    same, _ = live_parity.probe(PERF, PERF, "tok", fetcher=fetch)
    assert not same
    assert fetch.calls["n"] == 2


def clocked(durations):
    """Scripted fetcher + fake monotonic clock: each call takes durations[i] ms."""
    state = {"n": 0, "t": 1000.0}

    def fake_fetch(port, path, token):
        dt = durations[min(state["n"], len(durations) - 1)] / 1000.0
        state["n"] += 1
        state["t"] += dt
        return (200, body({"ok": True}))

    def fake_clock():
        return state["t"]

    return fake_fetch, fake_clock


def test_latency_gate_passes():
    fetch, clock = clocked([10, 10, 10, 15, 15, 15])
    ok, report = live_parity.check_latency(BAL, BAL, "tok", fetcher=fetch, time_fn=clock)
    assert ok
    assert "p50" in report


def test_latency_gate_trips():
    fetch, clock = clocked([12, 12, 12, 5811, 5811, 5811])
    ok, report = live_parity.check_latency(BAL, BAL, "tok", fetcher=fetch, time_fn=clock)
    assert not ok
    assert "5811" in report


def test_latency_gate_fails_cleanly_when_a_backend_refuses():
    """A backend restarting mid-smoke used to crash the script with a traceback;
    it must be reported as a failed check (the caller then rolls back)."""
    def refused(port, path, token):
        raise ConnectionRefusedError(111, "Connection refused")

    ok, report = live_parity.check_latency(BAL, BAL, "tok", fetcher=refused)
    assert not ok
    assert "unreachable" in report


def test_probe_fails_cleanly_when_a_backend_refuses():
    def refused(port, path, token):
        raise ConnectionRefusedError(111, "Connection refused")

    same, report = live_parity.probe(BAL, BAL, "tok", fetcher=refused)
    assert not same
    assert "unreachable" in report
