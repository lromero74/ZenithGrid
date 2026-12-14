"""Live smoke comparator (deployment/rust/live_parity.py).

The smoke fetches Python then Rust sequentially, so `now()`-derived floats
can never match exactly; the comparator absorbs clock skew with a tight
epsilon while flagging material divergence. Budget fields on bots routes are
carved out (Rust has no signed exchange client; the math itself is proven by
the parity suite on paper accounts).
"""

import base64
import http.client
import importlib.util
import json
import sys
from pathlib import Path

import pytest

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


def test_nonvolatile_persistent_diff_fails_after_one_reprobe():
    raced = (body({"running_days": 14.6}), body({"running_days": 15.9}))
    fetch = scripted([((200, raced[0]), (200, raced[1]))])
    same, report = live_parity.probe(STATS, STATS, "tok", fetcher=fetch)
    assert not same
    assert fetch.calls["n"] == 4  # initial pair + exactly one re-probe pair
    assert "rust_body=" in report
    assert "(persistent after re-probe)" in report


def test_ordinary_route_first_pair_diff_then_identical_passes():
    """One log row landing between the Python and Rust fetch (T-live-parity-retry)."""
    summary = "/api/bots/{bot_id}/indicator-logs/scan-telemetry"  # ordinary: not a live-count route
    raced = (body({"count": 10}), body({"count": 11}))
    settled = (body({"count": 11}), body({"count": 11}))
    fetch = scripted([((200, raced[0]), (200, raced[1])), ((200, settled[0]), (200, settled[1]))])
    same, report = live_parity.probe(summary, summary, "tok", fetcher=fetch)
    assert same
    assert report.startswith("OK")
    assert fetch.calls["n"] == 4


def test_ordinary_route_status_mismatch_not_reprobed():
    fetch = scripted([((500, body({"e": 1})), (200, body({"e": 1})))])
    same, _ = live_parity.probe(STATS, STATS, "tok", fetcher=fetch)
    assert not same
    assert fetch.calls["n"] == 2


def flaky(failures, exc):
    """Fetcher that raises exc for the first `failures` calls, then answers."""
    state = {"n": 0}

    def fake_fetch(port, path, token):
        state["n"] += 1
        if state["n"] <= failures:
            raise exc
        return (200, body([{"id": 7}, {"id": 8}]))

    fake_fetch.state = state
    return fake_fetch


def test_param_source_timeout_once_then_ok_resolves(monkeypatch):
    # Each source now makes a warm-up GET (absorbing the first failure, then its retry) and the real read.
    fetch = flaky(1, TimeoutError("timed out"))
    monkeypatch.setattr(live_parity, "fetch", fetch)
    assert live_parity.resolve_params("tok") == {
        "bot_id": ["7", "8"],
        "account_id": ["7", "8"],
    }
    assert fetch.state["n"] == 5


def test_param_source_timeout_twice_fails_clearly(monkeypatch):
    # Warm-up absorbs the first two timeouts; the real read then also times out twice and must fail clearly.
    fetch = flaky(4, TimeoutError("timed out"))
    monkeypatch.setattr(live_parity, "fetch", fetch)
    with pytest.raises(live_parity.ParamSourceError) as err:
        live_parity.resolve_params("tok")
    assert "/api/bots/" in str(err.value)
    assert "8100" in str(err.value)
    assert fetch.state["n"] == 4


def accounts_fetch(accounts):
    """Fetcher serving a canned accounts list on /api/accounts and one bot on /api/bots/."""
    def fake_fetch(port, path, token):
        if path == "/api/accounts":
            return (200, body(accounts))
        return (200, body([{"id": 7}]))  # a host with one bot (empty sources are loud errors)
    return fake_fetch


def test_account_ids_cover_every_kind(monkeypatch):
    accounts = [
        {"id": 1, "type": "cex", "is_paper_trading": True},
        {"id": 2, "type": "cex", "is_paper_trading": False},
        {"id": 3, "type": "dex", "is_paper_trading": False},
    ]
    monkeypatch.setattr(live_parity, "fetch", accounts_fetch(accounts))
    values = live_parity.resolve_params("tok")
    assert values["account_id"] == ["1", "2", "3"]
    paths = live_parity.concrete_paths(
        "/api/accounts/{account_id}/portfolio", values
    )
    assert paths == [
        "/api/accounts/1/portfolio",
        "/api/accounts/2/portfolio",
        "/api/accounts/3/portfolio",
    ]


def test_account_id_cap_is_loud_not_silent(monkeypatch, capsys):
    accounts = [{"id": i} for i in range(1, 13)]
    monkeypatch.setattr(live_parity, "fetch", accounts_fetch(accounts))
    values = live_parity.resolve_params("tok")
    assert values["account_id"] == [str(i) for i in range(1, 11)]
    out = capsys.readouterr().err  # NOTE goes to stderr (bench_routes captures stdout)
    assert "NOTE param account_id" in out and "'11'" in out and "'12'" in out


def test_main_reports_unreachable_param_source_without_traceback(monkeypatch, tmp_path, capsys):
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({"routes": []}))
    monkeypatch.setattr(live_parity.hostauth, "mint_access_token", lambda uid: "tok")
    monkeypatch.setattr(live_parity, "fetch", flaky(99, TimeoutError("timed out")))
    monkeypatch.setattr(sys, "argv", ["live_parity.py", str(ledger)])
    with pytest.raises(SystemExit) as exit_info:
        live_parity.main()
    assert exit_info.value.code == 1
    assert "FAIL" in capsys.readouterr().out


def _token_claims(token):
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def test_smoke_token_default_ttl_outlasts_a_full_parity_run(monkeypatch):
    # A full live-parity run can exceed 5 minutes; the default must not expire mid-run.
    monkeypatch.setattr(live_parity.hostauth, "_env_value", lambda key: "test-secret")
    claims = _token_claims(live_parity.hostauth.mint_access_token(7))
    assert claims["exp"] - claims["iat"] == 1800
    assert claims["sub"] == "7" and claims["type"] == "access"


def test_smoke_token_explicit_ttl_still_wins(monkeypatch):
    monkeypatch.setattr(live_parity.hostauth, "_env_value", lambda key: "test-secret")
    claims = _token_claims(live_parity.hostauth.mint_access_token(7, ttl_seconds=900))
    assert claims["exp"] - claims["iat"] == 900


def test_smoke_token_without_secret_refuses_to_mint(monkeypatch):
    monkeypatch.setattr(live_parity.hostauth, "_env_value", lambda key: None)
    with pytest.raises(SystemExit):
        live_parity.hostauth.mint_access_token(7)


def test_probe_retries_a_single_timeout_once():
    fetch = flaky(1, TimeoutError("timed out"))
    same, report = live_parity.probe(STATS, STATS, "tok", fetcher=fetch)
    assert same
    assert fetch.state["n"] == 3  # python retried once, then rust


def test_probe_http_client_error_fails_cleanly():
    fetch = flaky(99, http.client.RemoteDisconnected("closed"))
    same, report = live_parity.probe(STATS, STATS, "tok", fetcher=fetch)
    assert not same
    assert "unreachable" in report and "8100" in report


def test_latency_gate_retries_single_timeout_once():
    fetch = flaky(1, TimeoutError("timed out"))
    ok, _ = live_parity.check_latency(BAL, BAL, "tok", fetcher=fetch)
    assert ok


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


# ---- append-only log tails and live-metric bot lists (T-live-parity-volatile) ----

SIGNALS = "/api/signals"
DECISIONS = "/api/bots/{bot_id}/decision-logs"
BOTS = "/api/bots/"


def sig(row_id, price=1.5, action="buy"):
    return {"id": row_id, "timestamp": "2026-11-22T01:00:00", "price": price, "action_taken": action}


def test_log_tail_new_rows_on_one_side_pass():
    py = [sig(5), sig(4), sig(3)]
    ru = [sig(7), sig(6), sig(5), sig(4), sig(3)]
    assert live_parity.log_tail_equal(SIGNALS, body(py), body(ru))


def test_log_tail_both_empty_pass():
    assert live_parity.log_tail_equal(SIGNALS, body([]), body([]))


def test_log_tail_one_side_empty_fails():
    assert not live_parity.log_tail_equal(SIGNALS, body([]), body([sig(1)]))
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(1)]), body([]))
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(i) for i in range(50, 0, -1)]), body([]))


def ids(*row_ids):
    return body([sig(i) for i in row_ids])


def test_log_tail_reversed_order_fails():
    assert not live_parity.log_tail_equal(SIGNALS, ids(5, 4, 3), ids(3, 4, 5))
    assert not live_parity.log_tail_equal(SIGNALS, ids(5, 4, 3), ids(4, 5, 3))


def test_log_tail_one_sided_row_between_shared_rows_fails():
    assert not live_parity.log_tail_equal(SIGNALS, ids(9, 7, 5), ids(9, 8, 7, 5))
    assert not live_parity.log_tail_equal(SIGNALS, ids(9, 7, 5), ids(9, 7, 6, 5))


def test_log_tail_sliding_full_page_passes():
    py = list(range(50, 0, -1))
    ru = list(range(56, 6, -1))
    assert live_parity.log_tail_equal(SIGNALS, ids(*py), ids(*ru))
    assert live_parity.log_tail_equal(SIGNALS, ids(*ru), ids(*py))


def test_log_tail_limit_ignored_by_one_side_fails():
    full = list(range(50, 0, -1))
    assert not live_parity.log_tail_equal(SIGNALS, ids(*full), ids(50))
    assert not live_parity.log_tail_equal(SIGNALS, ids(*full), ids(*full[:10]))
    assert not live_parity.log_tail_equal(SIGNALS, ids(50), ids(*full))


def test_log_tail_older_rows_with_single_overlap_fails():
    assert not live_parity.log_tail_equal(SIGNALS, ids(47, 46, 45, 44), ids(50, 49, 48, 47))
    assert not live_parity.log_tail_equal(SIGNALS, ids(50, 49, 48, 47), ids(47, 46, 45, 44))


def test_log_tail_head_extras_on_both_sides_fail():
    assert not live_parity.log_tail_equal(SIGNALS, ids(9, 5, 4, 3), ids(8, 5, 4, 3))


def test_log_tail_identical_lists_pass():
    assert live_parity.log_tail_equal(SIGNALS, ids(5, 4, 3), ids(5, 4, 3))


def test_log_tail_overlapping_row_mutated_fails():
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(5), sig(4)]), body([sig(5), sig(4, price=9.0)]))


def test_log_tail_schema_key_difference_fails():
    odd = sig(5)
    odd["extra"] = 1
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(5)]), body([sig(6), odd]))


def test_log_tail_type_difference_fails():
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(5)]), body([sig(6, price="1.5")]))


def test_log_tail_int_float_difference_fails():
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(5, price=2)]), body([sig(5, price=2.0)]))


def test_log_tail_null_in_one_new_row_is_not_schema_drift():
    assert live_parity.log_tail_equal(SIGNALS, body([sig(5)]), body([sig(6, price=None), sig(5)]))


def test_log_tail_disjoint_non_empty_windows_fail():
    assert not live_parity.log_tail_equal(SIGNALS, body([sig(1)]), body([sig(9)]))


def test_log_tail_non_list_or_bad_json_fails():
    assert not live_parity.log_tail_equal(SIGNALS, body({"id": 1}), body([sig(1)]))
    assert not live_parity.log_tail_equal(SIGNALS, b"not json", body([sig(1)]))


def test_log_tail_row_without_id_fails():
    assert not live_parity.log_tail_equal(SIGNALS, body([{"price": 1}]), body([{"price": 1}]))


def test_unified_decision_logs_identity_includes_log_type():
    ai = {"log_type": "ai", "id": 7, "thinking": "a"}
    ind = {"log_type": "indicator", "id": 7, "thinking": "b"}
    assert live_parity.log_tail_equal(DECISIONS, body([ai, ind]), body([ai, ind]))
    clash = {"log_type": "indicator", "id": 7, "thinking": "CHANGED"}
    assert not live_parity.log_tail_equal(DECISIONS, body([ai, ind]), body([ai, clash]))


def test_log_tail_routes_cover_each_append_only_list():
    for template in (
        SIGNALS,
        DECISIONS,
        "/api/bots/{bot_id}/logs",
        "/api/bots/{bot_id}/indicator-logs",
        "/api/bots/{bot_id}/scanner-logs",
    ):
        assert template in live_parity.LOG_TAIL


def test_observed_prod_signals_tail_race_settles_on_overlap():
    # python top id 10692810, rust top id 10692816: six new rows on the rust side.
    py = [sig(i) for i in range(10692810, 10692810 - 5, -1)]
    ru = [sig(i) for i in range(10692816, 10692816 - 11, -1)]
    assert live_parity.log_tail_equal(SIGNALS, body(py), body(ru))


def test_observed_prod_decision_logs_tail_race_passes():
    py = [{"log_type": "indicator", "id": i, "decision": "x"} for i in (31669947, 31669946, 31669945)]
    ru = [{"log_type": "indicator", "id": i, "decision": "x"} for i in (31670368, 31669947, 31669946)]
    assert live_parity.log_tail_equal(DECISIONS, body(py), body(ru))


def test_log_tail_probe_reprobes_disjoint_windows_then_passes():
    fetch = scripted([
        ((200, body([sig(1)])), (200, body([sig(9)]))),
        ((200, body([sig(9), sig(1)])), (200, body([sig(9), sig(1)]))),
    ])
    same, report = live_parity.probe(SIGNALS, SIGNALS, "t", fetcher=fetch)
    assert same and "re-probe settled" in report


def test_log_tail_probe_persistent_mutation_fails():
    pair = ((200, body([sig(5)])), (200, body([sig(5, price=9.0)])))
    same, report = live_parity.probe(SIGNALS, SIGNALS, "t", fetcher=scripted([pair]))
    assert not same and "persistent after re-probe" in report


def bot(**over):
    row = {
        "id": 148, "name": "b", "is_active": True, "strategy_config": {"x": 1.5},
        "aggregate_running_days": 10.39128890, "calendar_days": 12.5, "avg_daily_pnl_btc": 0.001,
        "avg_daily_pnl_btc_active": 0.002, "avg_daily_pnl_usd": 1.5, "avg_daily_pnl_usd_active": 2.5,
        "total_pnl_btc": 0.5, "total_pnl_usd": 40.0, "total_pnl_percentage": 3.0, "trades_per_day": 2.0,
        "budget_utilization_percentage": 39.75, "win_rate": 55.5, "reserved_btc_balance": 0.1,
    }
    row.update(over)
    return row


def test_live_metric_routes_registered():
    assert BOTS in live_parity.LIVE_METRIC


def test_live_metric_identical_passes():
    assert live_parity.live_metric_equal(BOTS, body([bot()]), body([bot()]))


def test_live_metric_price_derived_within_two_percent_passes():
    for field in live_parity.LIVE_METRIC_PRICE_FIELDS:
        py, ru = bot(), bot()
        py[field], ru[field] = 100.0, 101.5
        assert live_parity.live_metric_equal(BOTS, body([py]), body([ru])), field


def test_live_metric_price_derived_five_percent_off_fails():
    py = [bot(total_pnl_usd=40.0)]
    assert not live_parity.live_metric_equal(BOTS, body(py), body([bot(total_pnl_usd=42.0)]))


def test_live_metric_time_derived_one_percent_off_fails():
    py = [bot(avg_daily_pnl_btc=0.001)]
    assert not live_parity.live_metric_equal(BOTS, body(py), body([bot(avg_daily_pnl_btc=0.00101)]))


def test_live_metric_time_derived_1e4_off_passes():
    for field in live_parity.LIVE_METRIC_TIME_FIELDS:
        py, ru = bot(), bot()
        py[field], ru[field] = 100.0, 100.01
        assert live_parity.live_metric_equal(BOTS, body([py]), body([ru])), field


def test_live_metric_time_fields_do_not_get_price_tolerance():
    for field in live_parity.LIVE_METRIC_TIME_FIELDS:
        py, ru = bot(), bot()
        py[field], ru[field] = 100.0, 101.5
        assert not live_parity.live_metric_equal(BOTS, body([py]), body([ru])), field


def test_observed_prod_total_pnl_btc_pair_passes():
    py = [bot(total_pnl_btc=1.3083625286710149e-05)]
    assert live_parity.live_metric_equal(BOTS, body(py), body([bot(total_pnl_btc=1.308362528671015e-05)]))


def test_live_metric_non_allow_listed_float_difference_fails():
    py = [bot(win_rate=55.5)]
    assert not live_parity.live_metric_equal(BOTS, body(py), body([bot(win_rate=55.6)]))
    assert not live_parity.live_metric_equal(BOTS, body([bot()]), body([bot(reserved_btc_balance=0.11)]))


def test_live_metric_non_allow_listed_float_keeps_normal_tolerance():
    ru = [bot(win_rate=55.5 * (1 + 1e-8))]
    assert live_parity.live_metric_equal(BOTS, body([bot()]), body(ru))


def test_live_metric_nested_float_named_like_allow_listed_stays_tight():
    py = [bot(strategy_config={"trades_per_day": 1.0})]
    ru = [bot(strategy_config={"trades_per_day": 1.05})]
    assert not live_parity.live_metric_equal(BOTS, body(py), body(ru))


def test_live_metric_string_int_bool_none_stay_exact():
    base = body([bot()])
    assert not live_parity.live_metric_equal(BOTS, base, body([bot(name="other")]))
    assert not live_parity.live_metric_equal(BOTS, base, body([bot(id=149)]))
    assert not live_parity.live_metric_equal(BOTS, base, body([bot(is_active=False)]))
    assert not live_parity.live_metric_equal(BOTS, base, body([bot(name=None)]))


def test_live_metric_int_vs_float_and_key_drift_fail():
    assert not live_parity.live_metric_equal(BOTS, body([bot(trades_per_day=2)]), body([bot(trades_per_day=2.0)]))
    extra = bot()
    extra["new_field"] = 1
    assert not live_parity.live_metric_equal(BOTS, body([bot()]), body([extra]))


def test_live_metric_list_length_difference_fails():
    assert not live_parity.live_metric_equal(BOTS, body([bot()]), body([bot(), bot(id=2)]))


def test_observed_prod_bots_pairs_pass():
    py = [bot(aggregate_running_days=10.39128890, budget_utilization_percentage=82.93),
          bot(id=2, budget_utilization_percentage=77.35)]
    ru = [bot(aggregate_running_days=10.39129029, budget_utilization_percentage=85.40),
          bot(id=2, budget_utilization_percentage=81.10)]
    assert live_parity.live_metric_equal(BOTS, body(py), body(ru))


def test_live_metric_probe_settles_after_reprobe_and_fails_persistently():
    drift = ((200, body([bot(total_pnl_btc=0.5)])), (200, body([bot(total_pnl_btc=0.9)])))
    ok = ((200, body([bot()])), (200, body([bot()])))
    same, report = live_parity.probe(BOTS, BOTS, "t", fetcher=scripted([drift, ok]))
    assert same and "re-probe settled" in report
    same, report = live_parity.probe(BOTS, BOTS, "t", fetcher=scripted([drift]))
    assert not same and "persistent after re-probe" in report


def test_live_metric_status_mismatch_never_reprobed():
    fetch = scripted([((200, body([bot()])), (500, b"boom"))])
    same, _ = live_parity.probe(BOTS, BOTS, "t", fetcher=fetch)
    assert not same and fetch.calls["n"] == 2


# --- live prices (VOLATILE) and rolling 24h counts (LIVE_COUNTS) -------------

SUMMARY = "/api/bots/{bot_id}/indicator-logs/summary"


def test_live_price_routes_registered_volatile():
    for route in ("/api/market/btc-usd-price", "/api/market/eth-usd-price",
                  "/api/ticker/{product_id}", "/api/prices/batch"):
        assert route in live_parity.VOLATILE
        assert live_parity.comparator(route) is not None


def test_live_price_drift_passes_and_structure_fails():
    route = "/api/market/btc-usd-price"
    drift = scripted([((200, body({"price": 86428.005})), (200, body({"price": 86457.335})))])
    assert live_parity.probe(route, route, "tok", fetcher=drift)[0]
    swap = scripted([((200, body({"price": 86428.005})), (200, body({"price": 86428})))])
    assert not live_parity.probe(route, route, "tok", fetcher=swap)[0]
    far = scripted([((200, body({"price": 86428.0})), (200, body({"price": 95000.0})))])
    assert not live_parity.probe(route, route, "tok", fetcher=far)[0]


PORTFOLIO = "/api/accounts/{account_id}/portfolio"
AGG_PORTFOLIO = "/api/account/portfolio"


def test_portfolio_route_registered_volatile():
    assert PORTFOLIO in live_parity.VOLATILE
    assert live_parity.comparator(PORTFOLIO) is not None


def test_aggregate_portfolio_route_registered_volatile():
    assert AGG_PORTFOLIO in live_parity.VOLATILE
    assert live_parity.comparator(AGG_PORTFOLIO) is not None


def test_aggregate_portfolio_drift_passes_and_structure_fails():
    near = (
        {"scope": "owned_accounts", "account_ids": [2], "total_usd_value": 100000.0,
         "holdings": [{"asset": "BTC", "usd_value": 100000.0, "percentage": 100.0}]},
        {"scope": "owned_accounts", "account_ids": [2], "total_usd_value": 100030.0,
         "holdings": [{"asset": "BTC", "usd_value": 100030.0, "percentage": 100.0}]},
    )
    drift = scripted([((200, body(near[0])), (200, body(near[1])))])
    assert live_parity.probe(AGG_PORTFOLIO, AGG_PORTFOLIO, "tok", fetcher=drift)[0]
    keyed = scripted([((200, body(near[0])),
                       (200, body(dict(near[1], extra=1))))])
    assert not live_parity.probe(AGG_PORTFOLIO, AGG_PORTFOLIO, "tok", fetcher=keyed, sleep=no_sleep)[0]


def test_portfolio_price_drift_passes_and_structure_fails():
    def holding(usd):
        return {
            "asset": "BTC",
            "usd_value": usd,
            "percentage": 100.0,
        }

    near = (
        {"account_id": 2, "total_usd_value": 100000.0,
         "holdings": [holding(100000.0)]},
        {"account_id": 2, "total_usd_value": 100030.0,
         "holdings": [holding(100030.0)]},
    )
    drift = scripted([((200, body(near[0])), (200, body(near[1])))])
    assert live_parity.probe(PORTFOLIO, PORTFOLIO, "tok", fetcher=drift)[0]
    keyed = scripted([((200, body(near[0])),
                       (200, body({**near[1], "extra": 1})))])
    assert not live_parity.probe(PORTFOLIO, PORTFOLIO, "tok", fetcher=keyed, sleep=no_sleep)[0]


DUST_SWEEP = "/api/accounts/{account_id}/dust-sweep-settings"


def test_dust_sweep_route_registered_volatile():
    assert DUST_SWEEP in live_parity.VOLATILE
    assert live_parity.comparator(DUST_SWEEP) is not None


def test_dust_sweep_drift_passes_and_structure_fails():
    near = (
        {"enabled": True, "threshold_usd": 5.0, "last_sweep_at": None,
         "dust_positions": [{"coin": "BCH", "amount": 0.045, "usd_value": 9.84}]},
        {"enabled": True, "threshold_usd": 5.0, "last_sweep_at": None,
         "dust_positions": [{"coin": "BCH", "amount": 0.045, "usd_value": 9.88}]},
    )
    drift = scripted([((200, body(near[0])), (200, body(near[1])))])
    assert live_parity.probe(DUST_SWEEP, DUST_SWEEP, "tok", fetcher=drift)[0]
    keyed = scripted([((200, body(near[0])),
                       (200, body(dict(near[1], extra=1))))])
    assert not live_parity.probe(DUST_SWEEP, DUST_SWEEP, "tok", fetcher=keyed)[0]


def test_tolerance_for_routes_to_wide_and_tight():
    dust = body({"enabled": True, "dust_positions": []})
    assert live_parity.tolerance_for(DUST_SWEEP, dust) == 0.03
    paper = body({"account_id": 9, "is_paper_trading": True, "total_usd_value": 1.0})
    assert live_parity.tolerance_for(PORTFOLIO, paper) == 0.03
    live = body({"account_id": 1, "total_usd_value": 1.0})
    assert live_parity.tolerance_for(PORTFOLIO, live) == live_parity.VOLATILE_FLOAT_REL_TOL
    assert live_parity.tolerance_for("/api/other", live) == live_parity.VOLATILE_FLOAT_REL_TOL
    assert live_parity.tolerance_for(PORTFOLIO, b"not-json") == live_parity.VOLATILE_FLOAT_REL_TOL


def test_paper_price_staleness_passes_and_structure_fails():
    near = (
        {"account_id": 9, "is_paper_trading": True, "total_usd_value": 100000.0,
         "holdings": [{"asset": "AAVE", "usd_value": 100000.0}]},
        {"account_id": 9, "is_paper_trading": True, "total_usd_value": 101500.0,
         "holdings": [{"asset": "AAVE", "usd_value": 101500.0}]},
    )
    drift = scripted([((200, body(near[0])), (200, body(near[1])))])
    assert live_parity.probe(PORTFOLIO, PORTFOLIO, "tok", fetcher=drift)[0]
    far = (
        near[0],
        {"account_id": 9, "is_paper_trading": True, "total_usd_value": 110000.0,
         "holdings": [{"asset": "AAVE", "usd_value": 110000.0}]},
    )
    wide = scripted([((200, body(far[0])), (200, body(far[1])))])
    assert not live_parity.probe(PORTFOLIO, PORTFOLIO, "tok", fetcher=wide, sleep=no_sleep)[0]


ACCT_BOTS = "/api/accounts/{account_id}/bots"


def test_bots_product_ids_compare_unordered():
    a = {"account_id": 7, "bots": [{"id": 51, "product_ids": ["ETH-BTC", "SOL-BTC"]}], "bots_available": True}
    b = {"account_id": 7, "bots": [{"id": 51, "product_ids": ["SOL-BTC", "ETH-BTC"]}], "bots_available": True}
    assert live_parity.bodies_equal(ACCT_BOTS, body(a), body(b))
    c = {"account_id": 7, "bots": [{"id": 51, "product_ids": ["ETH-BTC", "DOGE-BTC"]}], "bots_available": True}
    assert not live_parity.bodies_equal(ACCT_BOTS, body(a), body(c))
    # Other routes still compare lists in order.
    assert not live_parity.bodies_equal(PORTFOLIO, body(a), body(b))


def summary(total=18394, hours=24, **over):
    data = {
        "total_evaluations": total,
        "time_period_hours": hours,
        "by_phase": {
            "safety_order": {"total": 9197, "met": 0, "not_met": 9197},
            "take_profit": {"total": 9197, "met": 12, "not_met": 9185},
        },
        "by_product": {
            "AERO-USDC": {"total": 924, "met": 365, "not_met": 559},
            "BTC-USD": {"total": 500, "met": 1, "not_met": 499},
        },
    }
    data.update(over)
    return body(data)


def test_live_counts_route_registered():
    assert live_parity.comparator(SUMMARY) is live_parity.live_counts_equal


def test_live_counts_identical_passes():
    assert live_parity.live_counts_equal(SUMMARY, summary(), summary())


def test_live_counts_within_tolerance_passes():
    # 2% of 18394 = 368; +300 passes.
    assert live_parity.live_counts_equal(SUMMARY, summary(18394), summary(18694))
    assert live_parity.live_counts_equal(SUMMARY, summary(5000), summary(5100))
    a = json.loads(summary())
    b = json.loads(summary())
    b["by_product"]["BTC-USD"]["total"] += 10  # 2% of 500 = 10
    assert live_parity.live_counts_equal(SUMMARY, body(a), body(b))


def test_live_counts_beyond_tolerance_fails():
    assert not live_parity.live_counts_equal(SUMMARY, summary(18394), summary(19000))
    assert not live_parity.live_counts_equal(SUMMARY, summary(5000), summary(5300))
    b = json.loads(summary())
    b["by_product"]["BTC-USD"]["total"] += 40
    assert not live_parity.live_counts_equal(SUMMARY, summary(), body(b))


def small_summary(total, per=0):
    return body({
        "total_evaluations": total,
        "time_period_hours": 24,
        "by_phase": {"take_profit": {"total": per, "met": 0, "not_met": per}},
        "by_product": {"BTC-USD": {"total": per, "met": 0, "not_met": per}},
    })


def test_live_counts_small_counts_are_not_confused_with_zero():
    assert not live_parity.live_counts_equal(SUMMARY, small_summary(20, 2), small_summary(0, 0))
    assert not live_parity.live_counts_equal(SUMMARY, small_summary(0, 0), small_summary(20, 0))
    assert not live_parity.live_counts_equal(SUMMARY, small_summary(0, 0), small_summary(5, 5))


def test_live_counts_small_honest_drift_passes():
    assert live_parity.live_counts_equal(SUMMARY, small_summary(20, 2), small_summary(22, 4))
    assert live_parity.live_counts_equal(SUMMARY, small_summary(20, 2), small_summary(18, 2))
    assert not live_parity.live_counts_equal(SUMMARY, small_summary(20, 2), small_summary(24, 2))


def test_live_counts_time_period_hours_exact():
    assert not live_parity.live_counts_equal(SUMMARY, summary(hours=24), summary(hours=25))


def test_live_counts_by_phase_key_difference_fails():
    b = json.loads(summary())
    del b["by_phase"]["take_profit"]
    assert not live_parity.live_counts_equal(SUMMARY, summary(), body(b))


def test_live_counts_leaf_or_top_level_key_difference_fails():
    b = json.loads(summary())
    del b["by_product"]["BTC-USD"]["met"]
    assert not live_parity.live_counts_equal(SUMMARY, summary(), body(b))
    c = json.loads(summary())
    c["extra"] = 1
    assert not live_parity.live_counts_equal(SUMMARY, summary(), body(c))


def ten_products(drop=(), add=(), add_total=1):
    prods = {f"P{i}-USD": {"total": 2, "met": 1, "not_met": 1} for i in range(10) if i not in drop}
    for name in add:
        prods[name] = {"total": add_total, "met": 0, "not_met": add_total}
    data = json.loads(summary())
    data["by_product"] = prods
    return body(data)


def test_live_counts_one_dropped_product_with_tiny_count_passes():
    # 1 of 10 vanished with a handful of rows: allowed (max(1, 5% of 10)).
    assert live_parity.live_counts_equal(SUMMARY, ten_products(), ten_products(drop=(3,)))
    assert live_parity.live_counts_equal(SUMMARY, ten_products(), ten_products(add=("NEW-USD",)))


def test_live_counts_two_of_ten_products_dropped_fails():
    assert not live_parity.live_counts_equal(SUMMARY, ten_products(), ten_products(drop=(3, 4)))
    assert not live_parity.live_counts_equal(
        SUMMARY, ten_products(), ten_products(add=("NEW1-USD", "NEW2-USD")))


def test_live_counts_one_dropped_product_with_big_count_fails():
    a = json.loads(ten_products())
    a["by_product"]["BIG-USD"] = {"total": 924, "met": 365, "not_met": 559}
    b = json.loads(ten_products())
    assert not live_parity.live_counts_equal(SUMMARY, body(a), body(b))
    assert not live_parity.live_counts_equal(SUMMARY, body(b), body(a))


def test_live_counts_one_sided_key_outside_by_product_fails():
    a = json.loads(summary())
    b = json.loads(summary())
    b["by_phase"]["new_phase"] = {"total": 1, "met": 0, "not_met": 1}
    assert not live_parity.live_counts_equal(SUMMARY, body(a), body(b))


def test_live_counts_int_float_swap_and_float_drift_fail():
    b = json.loads(summary())
    b["total_evaluations"] = 18394.0
    assert not live_parity.live_counts_equal(SUMMARY, summary(), body(b))
    a2 = json.loads(summary(extra_ratio=0.5))
    b2 = json.loads(summary(extra_ratio=0.5000001))
    assert not live_parity.live_counts_equal(SUMMARY, body(a2), body(b2))


def test_live_counts_non_count_string_and_bool_stay_exact():
    assert not live_parity.live_counts_equal(SUMMARY, summary(status="a"), summary(status="b"))
    assert not live_parity.live_counts_equal(SUMMARY, summary(flag=True), summary(flag=1))


def test_live_counts_bad_json_or_non_dict_fails():
    assert not live_parity.live_counts_equal(SUMMARY, b"nope", summary())
    assert not live_parity.live_counts_equal(SUMMARY, body([1]), body([1]))


def test_live_counts_probe_drift_settles_without_reprobe_and_far_fails():
    fetch = scripted([((200, summary(18394)), (200, summary(18430)))])
    same, _ = live_parity.probe(SUMMARY, "/api/bots/3/indicator-logs/summary", "tok", fetcher=fetch)
    assert same and fetch.calls["n"] == 2
    far = scripted([((200, summary(18394)), (200, summary(30000)))])
    same, report = live_parity.probe(SUMMARY, "/api/bots/3/indicator-logs/summary", "tok", fetcher=far)
    assert not same and "persistent after re-probe" in report
    assert far.calls["n"] == 2 * live_parity.REPROBE_ATTEMPTS


def test_live_counts_probe_reprobe_settles_a_race():
    fetch = scripted([
        ((200, summary(18394)), (200, summary(30000))),
        ((200, summary(18400)), (200, summary(18410))),
    ])
    same, report = live_parity.probe(SUMMARY, "/api/bots/3/indicator-logs/summary", "tok", fetcher=fetch)
    assert same and "re-probe settled" in report


# --- realistic live price bodies: per-fetch "time" stamp ----------------------

TICKER = "/api/ticker/{product_id}"
BATCH = "/api/prices/batch"
BTC = "/api/market/btc-usd-price"


def price_probe(route, py, ru):
    fetch = scripted([((200, body(py)), (200, body(ru)))])
    return live_parity.probe(route, route, "tok", fetcher=fetch)[0]


def test_price_routes_differing_time_stamps_pass():
    t1, t2 = "2026-11-22T00:00:01.123456", "2026-11-22T00:00:01.456789"
    assert price_probe(BTC, {"price": 86428.005, "time": t1}, {"price": 86457.335, "time": t2})
    assert price_probe("/api/market/eth-usd-price", {"price": 2800.5, "time": t1}, {"price": 2801.0, "time": t2})
    assert price_probe(TICKER, {"product_id": "ETH-BTC", "price": 0.03105, "time": t1},
                       {"product_id": "ETH-BTC", "price": 0.03106, "time": t2})
    assert price_probe(BATCH, {"prices": {"ETH-BTC": 0.03105, "AAVE-BTC": 0.0021}, "time": t1},
                       {"prices": {"ETH-BTC": 0.03106, "AAVE-BTC": 0.0021}, "time": t2})


def test_price_routes_missing_or_renamed_time_key_fails():
    t = "2026-11-22T00:00:01.123456"
    for route, base in ((BTC, {"price": 1.5}), (TICKER, {"product_id": "X-USD", "price": 1.5}),
                        (BATCH, {"prices": {"X-USD": 1.5}})):
        assert not price_probe(route, {**base, "time": t}, base)
        assert not price_probe(route, {**base, "time": t}, {**base, "timestamp": t})


def test_price_routes_non_string_time_and_batch_key_drift_fail():
    t = "2026-11-22T00:00:01.123456"
    assert not price_probe(BTC, {"price": 1.5, "time": t}, {"price": 1.5, "time": 12345})
    assert not price_probe(BATCH, {"prices": {"A-USD": 1.5}, "time": t}, {"prices": {"B-USD": 1.5}, "time": t})


def test_price_tolerance_unchanged_one_percent_fails_point_three_passes():
    t = "2026-11-22T00:00:01"
    assert price_probe(BTC, {"price": 100000.0, "time": t}, {"price": 100300.0, "time": t})
    assert not price_probe(BTC, {"price": 100000.0, "time": t}, {"price": 101000.0, "time": t})


# --- hardening (T-live-parity-hardening) -------------------------------------

class _Clock:
    """Injected clock/sleep: sleep advances time, nothing actually waits."""
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds

    def clock(self):
        return self.t


def test_account_source_is_the_real_json_list_route(monkeypatch):
    assert live_parity.PARAM_SOURCES["account_id"][0] == "/api/accounts"
    seen = []

    def fake(port, path, token):
        seen.append(path)
        return (200, body([{"id": 5}]))
    monkeypatch.setattr(live_parity, "fetch", fake)
    assert live_parity.resolve_params("tok")["account_id"] == ["5"]
    assert "/api/accounts" in seen


def test_html_param_source_is_a_loud_error_not_a_silent_skip(monkeypatch):
    def fake(port, path, token):
        if path == "/api/accounts":
            return (200, b"<!doctype html><title>spa</title>")
        return (200, body([{"id": 1}]))
    monkeypatch.setattr(live_parity, "fetch", fake)
    with pytest.raises(live_parity.ParamSourceError) as err:
        live_parity.resolve_params("tok")
    assert "/api/accounts" in str(err.value)


def test_empty_param_source_is_a_loud_error_not_a_silent_skip(monkeypatch):
    monkeypatch.setattr(live_parity, "fetch", accounts_fetch([]))
    with pytest.raises(live_parity.ParamSourceError):
        live_parity.resolve_params("tok")


def test_must_probe_route_with_no_live_values_is_a_failure():
    must = "/api/accounts/{account_id}/portfolio"
    assert must in live_parity.MUST_PROBE
    assert live_parity.is_failed_skip(must, []) is True
    assert live_parity.is_failed_skip(must, ["/api/accounts/1/portfolio"]) is False
    assert live_parity.is_failed_skip("/api/some/other/{x}", []) is False


def test_fetch_retry_waits_out_a_refused_backend_then_reprobes_once():
    calls = {"n": 0}

    def fake(port, path, token):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionRefusedError("refused")
        return (200, b"ok")
    waited_ports = []

    def waiter(port):
        waited_ports.append(port)
        return 1.0
    assert live_parity.fetch_retry(8100, "/x", None, fetcher=fake, wait=waiter) == (200, b"ok")
    assert waited_ports == [8100]
    assert calls["n"] == 2


def test_wait_backend_polls_health_then_returns_seconds_waited(capsys):
    clock = _Clock()
    health = {"n": 0}

    def fake_health(port, path, token):
        assert path == "/api/health"
        health["n"] += 1
        if health["n"] <= 2:
            raise ConnectionRefusedError("down")
        return (200, b"{}")
    wait = live_parity.make_backend_waiter(fetcher=fake_health, sleep=clock.sleep, clock=clock.clock)
    waited = wait(8100)
    assert waited == pytest.approx(4.0)
    assert clock.sleeps == [2, 2]
    assert "WAIT backend :8100 back after 4s" in capsys.readouterr().err


def test_wait_backend_gives_up_after_ninety_seconds():
    clock = _Clock()

    def always_down(port, path, token):
        raise ConnectionRefusedError("down")
    wait = live_parity.make_backend_waiter(fetcher=always_down, sleep=clock.sleep, clock=clock.clock)
    with pytest.raises(live_parity.BackendUnavailable) as err:
        wait(8200)
    assert "8200" in str(err.value)
    assert clock.t >= 90


# --- T-live-parity-timeout: per-backend timeouts and a warm-up GET (rust-0.9.69 smoke) ---

def test_python_probes_get_120s_and_rust_probes_60s(monkeypatch):
    seen = {}

    class FakeConn:
        def __init__(self, host, port, timeout=None):
            seen[port] = timeout

        def request(self, *a, **k):
            pass

        def getresponse(self):
            class R:
                status = 200

                def read(self):
                    return b"{}"
            return R()

        def close(self):
            pass
    monkeypatch.setattr(live_parity.http.client, "HTTPConnection", FakeConn)
    live_parity.fetch(8100, "/api/bots/", None)
    live_parity.fetch(8200, "/api/bots/", None)
    assert seen[8100] == 120
    assert seen[8200] == 60
    assert live_parity.PY_TIMEOUT_S == 120 and live_parity.RUST_TIMEOUT_S == 60


def test_param_source_gets_a_warm_up_get_before_the_real_one(monkeypatch):
    calls = []

    def fake(port, path, token):
        calls.append((port, path))
        return (200, body([{"id": 7}]) if path == "/api/bots/" else body([{"id": 1, "type": "cex"}]))
    monkeypatch.setattr(live_parity, "fetch", fake)
    live_parity.resolve_params("tok")
    bot_calls = [c for c in calls if c == (8100, "/api/bots/")]
    assert len(bot_calls) >= 2, calls  # one warm-up, then the real read


# --- T-live-parity-materiality: dust holdings get a looser per-holding price tolerance ---

PORTFOLIO = "/api/accounts/{account_id}/portfolio"


def _portfolio(total, *holdings):
    # is_paper_trading marks a paper body: only paper portfolios get the wide route tolerance.
    return {"is_paper_trading": True, "total_usd_value": total, "holdings": list(holdings),
            "holdings_count": len(holdings)}


def _holding(asset, usd_value, price=1.0, percentage=None):
    return {
        "asset": asset, "total_balance": 1.0, "available": 1.0, "hold": 0.0,
        "current_price_usd": price, "usd_value": usd_value, "btc_value": 0.0,
        "percentage": percentage if percentage is not None else usd_value,
    }


def test_dust_holding_with_a_large_price_gap_passes():
    # EUL-like: 0.087% of a 917 USD portfolio, price 0.787 (python, stale) vs 0.914 (rust, live): 14% apart.
    py = _portfolio(917.0, _holding("EUL", 0.787 * 1.0, price=0.787), _holding("USD", 916.2))
    rs = _portfolio(917.0, _holding("EUL", 0.914, price=0.914), _holding("USD", 916.1))
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is True


def test_material_holding_with_the_same_gap_fails():
    # 50% of the portfolio: a 14% price gap is a real divergence, not dust.
    py = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    rs = _portfolio(900.0, _holding("BTC", 513.0, price=68400.0), _holding("USD", 387.0))
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is False


def test_material_holding_within_three_percent_still_passes():
    py = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    rs = _portfolio(900.0, _holding("BTC", 461.25, price=61500.0), _holding("USD", 438.75))  # 2.5% apart
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is True


def test_probe_comparison_uses_materiality_on_portfolio_routes():
    dust_py = _portfolio(917.0, _holding("EUL", 0.787, price=0.787), _holding("USD", 916.2))
    dust_rs = _portfolio(917.0, _holding("EUL", 0.914, price=0.914), _holding("USD", 916.1))
    assert live_parity.volatile_equal(PORTFOLIO, body(dust_py), body(dust_rs)) is True


# --- NO-GO rule change: per-holding CONTRIBUTION tolerance; first-diffs printout ---

def test_robo_like_holding_six_percent_weight_five_percent_stale_passes():
    py = _portfolio(800.0, _holding("ROBO", 48.0, price=0.48), _holding("USD", 752.0))
    rs = _portfolio(800.0, _holding("ROBO", 50.6, price=0.506), _holding("USD", 749.4))
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is True


def test_ten_percent_holding_fourteen_percent_off_fails():
    py = _portfolio(1000.0, _holding("MID", 100.0, price=1.0), _holding("USD", 900.0))
    rs = _portfolio(1000.0, _holding("MID", 114.0, price=1.14), _holding("USD", 886.0))
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is False


def test_any_weight_thirty_percent_off_fails():
    py = _portfolio(100.0, _holding("BIG", 30.0, price=1.0), _holding("USD", 70.0))
    rs = _portfolio(100.0, _holding("BIG", 39.0, price=1.3), _holding("USD", 61.0))
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is False


def test_total_usd_value_three_point_five_percent_off_fails():
    py = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    rs = _portfolio(932.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 482.0))
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is False


def test_balance_fifty_percent_off_fails():
    py = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    rs = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    rs["holdings"][1]["total_balance"] = 1.5  # py is 1.0
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is False


def test_dropped_key_fails():
    py = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    rs = _portfolio(900.0, _holding("BTC", 450.0, price=60000.0), _holding("USD", 450.0))
    del rs["holdings"][0]["btc_value"]
    assert live_parity.portfolio_close(PORTFOLIO, body(py), body(rs)) is False


def test_first_diffs_lists_up_to_five_differing_paths_with_both_values():
    py = {"total_usd_value": 1.0, "holdings": [{"usd_value": 1.0}, {"usd_value": 2.0}]}
    rs = {"total_usd_value": 9.0, "holdings": [{"usd_value": 8.0}, {"usd_value": 7.0}]}
    lines = live_parity.first_diffs(py, rs)
    assert 0 < len(lines) <= 5
    assert any("total_usd_value" in line and "1.0" in line and "9.0" in line for line in lines)


def test_diff_report_includes_first_diffs_for_json_bodies():
    report = live_parity.diff_report("/api/accounts/{account_id}/portfolio", 200, body({"total_usd_value": 1.0}),
                                     200, body({"total_usd_value": 9.0}))
    assert "first diffs:" in report
    assert "total_usd_value" in report and "1.0" in report and "9.0" in report


def test_capped_param_source_writes_nothing_to_stdout(monkeypatch, capsys):
    # bench_routes.py imports resolve_params and captures stdout as JSON: diagnostics must go to stderr.
    accounts = [{"id": i} for i in range(1, 13)]
    monkeypatch.setattr(live_parity, "fetch", accounts_fetch(accounts))
    live_parity.resolve_params("tok")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "NOTE param account_id" in captured.err


COINS = "/api/coins"
PRODUCTS = "/api/products"


def coins_body(markets, product_ids, symbol="ALGO"):
    return body(
        {
            "coins": [
                {"symbol": symbol, "markets": markets, "product_ids": product_ids}
            ],
            "count": 1,
        }
    )


def test_coins_markets_and_products_reordered_equal():
    # Live finding: Coinbase's catalog order is not stable between fetches,
    # so the same coin group arrives with markets/product_ids permuted.
    # Both sides group in first-seen catalog order; compare as sorted lists.
    a = coins_body(["USD", "USDC"], ["ALGO-USD", "ALGO-USDC"])
    b = coins_body(["USDC", "USD"], ["ALGO-USDC", "ALGO-USD"])
    assert live_parity.bodies_equal(COINS, a, b)


def test_coins_missing_or_extra_entry_still_diffs():
    a = coins_body(["USD", "USDC"], ["ALGO-USD", "ALGO-USDC"])
    missing = coins_body(["USD"], ["ALGO-USD"])
    assert not live_parity.bodies_equal(COINS, a, missing)
    extra = coins_body(["USD", "USDC", "EUR"], ["ALGO-USD", "ALGO-USDC", "ALGO-EUR"])
    assert not live_parity.bodies_equal(COINS, a, extra)


def test_coins_reordered_coin_list_still_diffs():
    # The coin ORDER (symbol-sorted) stays strict: only the contents of each
    # group's markets/product_ids are order-insensitive.
    a = body(
        {
            "coins": [
                {"symbol": "BTC", "markets": ["USD"], "product_ids": ["BTC-USD"]},
                {"symbol": "ETH", "markets": ["USD"], "product_ids": ["ETH-USD"]},
            ],
            "count": 2,
        }
    )
    b = body(
        {
            "coins": [
                {"symbol": "ETH", "markets": ["USD"], "product_ids": ["ETH-USD"]},
                {"symbol": "BTC", "markets": ["USD"], "product_ids": ["BTC-USD"]},
            ],
            "count": 2,
        }
    )
    assert not live_parity.bodies_equal(COINS, a, b)


def test_products_route_not_affected_by_tolerance():
    # /api/products has no nested unordered lists: reordered top-level
    # products must still differ (no blanket tolerance was added).
    a = body(
        {
            "products": [
                {"product_id": "BTC-USD", "base_currency": "BTC"},
                {"product_id": "ETH-USD", "base_currency": "ETH"},
            ],
            "count": 2,
        }
    )
    b = body(
        {
            "products": [
                {"product_id": "ETH-USD", "base_currency": "ETH"},
                {"product_id": "BTC-USD", "base_currency": "BTC"},
            ],
            "count": 2,
        }
    )
    assert not live_parity.bodies_equal(PRODUCTS, a, b)


def test_coins_same_length_different_content_still_diffs():
    # A length-only comparison would wrongly pass here: same count, but
    # different markets must still diverge.
    a = coins_body(["USD"], ["ALGO-USD"])
    b = coins_body(["EUR"], ["ALGO-EUR"])
    assert not live_parity.bodies_equal(COINS, a, b)


# --- exchange-probing routes: one retry after a pause (T-smoke-robustness) ----
# Some routes make live Coinbase calls on BOTH backends. A rate-limit window
# (429) or a still-cold cache can make the first Python-vs-Rust compare differ
# for a few seconds; an immediate re-probe would only add exchange load. Only
# these named routes get ONE more compare after EXCHANGE_RETRY_PAUSE_S; every
# other route still fails on its first compare.

UNTRADABLE = "/api/untradable-positions"
EXCHANGE_ROUTES = {
    UNTRADABLE,
    PORTFOLIO,
    AGG_PORTFOLIO,
    BAL,
}
EXCHANGE_PATHS = {
    UNTRADABLE: UNTRADABLE,
    PORTFOLIO: "/api/accounts/3/portfolio",
    AGG_PORTFOLIO: AGG_PORTFOLIO,
    BAL: BAL,
}
DIFFERING = ((200, body({"total": 1.0, "cash": 2.0})), (200, body({"total": 1.0})))
IDENTICAL = ((200, body({"total": 1.0, "cash": 2.0})), (200, body({"total": 1.0, "cash": 2.0})))


def no_sleep(seconds):
    """Injected sleeper for tests whose retry is not under test: never waits."""


def probe_recording_sleeps(route, pairs):
    sleeps = []
    fetch = scripted(pairs)
    same, report = live_parity.probe(
        route, EXCHANGE_PATHS.get(route, route), "tok", fetcher=fetch, sleep=sleeps.append
    )
    return same, report, fetch, sleeps


def test_exchange_probing_set_is_exactly_the_named_routes():
    assert live_parity.EXCHANGE_PROBING == EXCHANGE_ROUTES
    assert live_parity.EXCHANGE_RETRY_PAUSE_S == 8.0


def test_exchange_probing_routes_are_ledger_verified_probed_gets():
    ledger = json.loads((ROOT / "parity" / "route_ledger.json").read_text())
    probed = {
        r["path"]
        for r in ledger["routes"]
        if r["rust"] and r["covered"] and r["method"] == "GET" and r["path"] not in live_parity.SKIP
    }
    assert live_parity.EXCHANGE_PROBING <= probed


@pytest.mark.parametrize("route", sorted(EXCHANGE_ROUTES))
def test_exchange_route_differing_then_identical_after_pause_passes(route):
    same, report, fetch, sleeps = probe_recording_sleeps(route, [DIFFERING, IDENTICAL])
    assert same
    assert f"RETRY identical after pause: {EXCHANGE_PATHS[route]}" in report
    assert sleeps == [live_parity.EXCHANGE_RETRY_PAUSE_S]
    assert fetch.calls["n"] == 4  # first pair + the one pair after the pause


@pytest.mark.parametrize("route", sorted(EXCHANGE_ROUTES))
def test_exchange_route_persistent_diff_still_fails_after_one_pause(route):
    same, report, fetch, sleeps = probe_recording_sleeps(route, [DIFFERING])
    assert not same
    assert report.startswith("DIFF GET")
    assert "RETRY identical" not in report
    assert sleeps == [live_parity.EXCHANGE_RETRY_PAUSE_S]  # exactly one pause
    # first pair + the pair after the pause + the unchanged back-to-back re-probes
    reprobes = live_parity.REPROBE_ATTEMPTS - 1 if route in live_parity.VOLATILE else 1
    assert fetch.calls["n"] == 2 * (2 + reprobes)


def test_exchange_route_status_mismatch_is_retried_once_after_the_pause():
    boom = ((200, body({"a": 1})), (502, b"bad gateway"))
    same, report, fetch, sleeps = probe_recording_sleeps(UNTRADABLE, [boom])
    assert not same
    assert sleeps == [live_parity.EXCHANGE_RETRY_PAUSE_S]
    assert fetch.calls["n"] == 4  # status mismatches never get the back-to-back re-probes
    same, report, _, sleeps = probe_recording_sleeps(UNTRADABLE, [boom, IDENTICAL])
    assert same and "RETRY identical after pause" in report and len(sleeps) == 1


def test_exchange_route_matching_first_compare_never_pauses():
    same, report, fetch, sleeps = probe_recording_sleeps(UNTRADABLE, [IDENTICAL])
    assert same and report.startswith("OK")
    assert sleeps == []
    assert fetch.calls["n"] == 2


@pytest.mark.parametrize("route", [STATS, AGG, SUMMARY, "/api/bots/", "/api/positions/"])
def test_routes_outside_the_set_are_never_pause_retried(route):
    assert route not in live_parity.EXCHANGE_PROBING
    same, report, fetch, sleeps = probe_recording_sleeps(
        route, [((200, body({"a": 1})), (200, body({"a": 2}))), IDENTICAL]
    )
    assert sleeps == []
    assert "RETRY identical" not in report


def test_exchange_route_backend_gone_during_the_pause_fails_cleanly():
    state = {"n": 0}

    def dies_after_first_pair(port, path, token):
        state["n"] += 1
        if state["n"] > 2:
            raise ConnectionRefusedError("down")
        return DIFFERING[0] if port == 8100 else DIFFERING[1]

    same, report = live_parity.probe(
        UNTRADABLE, UNTRADABLE, "tok", fetcher=dies_after_first_pair, sleep=no_sleep
    )
    assert not same
    assert "unreachable after pause" in report and "8100" in report


def test_pause_length_is_injectable():
    sleeps = []
    live_parity.probe(
        UNTRADABLE, UNTRADABLE, "tok", fetcher=scripted([DIFFERING, IDENTICAL]),
        sleep=sleeps.append, pause_s=0.25,
    )
    assert sleeps == [0.25]
