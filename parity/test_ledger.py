"""The route ledger is generated from reality and must be committed current."""

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

import ledger
from conftest import covered_routes

_ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "nginx_rust_map", _ROOT / "deployment" / "rust" / "nginx_rust_map.py"
)
rust_map = importlib.util.module_from_spec(_spec)
sys.modules["nginx_rust_map"] = rust_map
_spec.loader.exec_module(rust_map)


@pytest.fixture(scope="module")
def generated(py_app, rust_server, all_items):
    with httpx.Client(base_url=rust_server, timeout=30) as client:
        return ledger.build(py_app, client, covered_routes(all_items))


def test_every_marker_names_a_real_python_route(generated, all_items):
    known = {f"{r['method']} {r['path']}" for r in generated["routes"]}
    unknown = covered_routes(all_items) - known
    assert not unknown, f"covers() markers for routes Python does not have: {sorted(unknown)}"


def test_every_ported_route_has_a_parity_scenario(generated):
    untested = [f"{r['method']} {r['path']}" for r in generated["routes"] if r["rust"] and not r["covered"]]
    assert not untested, f"Rust serves routes with no parity scenario: {untested}"


# Routes that need a live signed exchange client stay python-side: the
# parity sandbox has no network, so a green parity run can NEVER prove live
# behavior for them (2026-09-29: GET /api/positions/page-summary passed
# parity on paper/unavailable paths but 500d on every live account,
# emptying the Positions page Balances box in production). The set lives in
# ledger.PYTHON_ONLY (single source); re-porting one of these requires a
# working Rust exchange client AND removing it there.
def test_client_dependent_routes_stay_python_side(generated, rust_server):
    known = {f"{r['method']} {r['path']}" for r in generated["routes"]}
    stale = sorted(set(ledger.PYTHON_ONLY) - known)
    assert not stale, f"PYTHON_ONLY names routes Python no longer has: {stale}"
    # Probe the Rust server directly: ledger.build() masks PYTHON_ONLY keys
    # to rust=False, so reading the ledger back can never catch a
    # re-ported route — only a live probe can. A served probe is a
    # violation unless a Rust capture template shadows the static path
    # (e.g. /api/positions/{position_id} answers for page-summary); then
    # the nginx exact pin (asserted below) is the production enforcement.
    rust_templates = [
        (r["method"], r["path"])
        for r in generated["routes"]
        if r["rust"] and r["method"] != "WS" and "{" in r["path"]
    ]
    with httpx.Client(base_url=rust_server, timeout=30) as client:
        served, shadowed = [], []
        for key in sorted(ledger.PYTHON_ONLY):
            if key not in known:
                continue
            method, path = key.split(" ", 1)
            if not ledger.rust_serves(client, method, path):
                continue
            if any(m == method and rust_map.shadows(t, path) for m, t in rust_templates):
                shadowed.append(key)
            else:
                served.append(key)
    assert not served, f"Rust serves python-only routes (live client or process-local state): {served}"
    # Every shadowed python-only route needs an exact zg_python pin or
    # nginx delivers it to Rust despite the ledger (2026-09-29 Balances
    # box outage).
    rendered = rust_map.render(generated)
    unpinned = [k for k in shadowed if f'"{k}" zg_python;' not in rendered]
    assert not unpinned, f"shadowed python-only routes without an nginx exact pin: {unpinned}"
    # PYTHON_ROUTED (pinned) routes: Rust serves them for sandbox parity
    # only, never for live traffic. Static ones need exact zg_python pins
    # like the shadowed routes above; templated ones cannot be exact
    # entries, so instead no rendered zg_rust regex may match their
    # concrete probe path (else nginx would deliver live traffic to Rust).
    import re as _re

    rust_regexes = [
        line.split('"')[1][1:]
        for line in rendered.splitlines()
        if line.rstrip().endswith("zg_rust;") and line.split('"')[1].startswith("~")
    ]
    for r in generated["routes"]:
        if not r.get("pinned"):
            continue
        key = f"{r['method']} {r['path']}"
        if "{" not in r["path"]:
            assert f'"{key}" zg_python;' in rendered, f"pinned route without an nginx exact pin: {key}"
            continue
        concrete = f"{r['method']} {ledger.probe_path(r['path'])}"
        hitting = [rx for rx in rust_regexes if _re.match(rx, concrete)]
        assert not hitting, f"pinned template reachable on Rust via nginx: {key} matched {hitting}"


def test_trading_path_routes_never_render_to_rust():
    """Owner rule: order-placing/cancelling/modifying routes stay on Python."""
    import re as _re

    committed = ledger.load()
    known = {f"{r['method']} {r['path']}" for r in committed["routes"]}
    missing = sorted(ledger.TRADING_PATH - known)
    assert not missing, f"TRADING_PATH names routes Python does not have: {missing}"
    unpinned = sorted(ledger.TRADING_PATH - ledger.PYTHON_ROUTED - ledger.PYTHON_ONLY)
    assert not unpinned, f"TRADING_PATH routes not Python-pinned: {unpinned}"
    rendered = rust_map.render(committed)
    rust_regexes = [
        line.split('"')[1][1:]
        for line in rendered.splitlines()
        if line.rstrip().endswith("zg_rust;") and line.split('"')[1].startswith("~")
    ]
    for key in sorted(ledger.TRADING_PATH):
        method, path = key.split(" ", 1)
        concrete = f"{method} {ledger.probe_path(path)}"
        hitting = [rx for rx in rust_regexes if _re.match(rx, concrete)]
        assert not hitting, f"trading-path route renders to zg_rust: {key} matched {hitting}"
    rust_rows = [f"{r['method']} {r['path']}" for r in committed["routes"] if r["rust"]]
    assert not (ledger.TRADING_PATH & set(rust_rows)), "TRADING_PATH route marked rust in ledger"


def test_committed_ledger_is_current(generated, request):
    if request.config.getoption("--write-ledger"):
        ledger.write(generated)
    committed = ledger.load()
    assert committed == generated, (
        "parity/route_ledger.json is stale; regenerate with `pytest parity --write-ledger`"
    )


def test_no_python_route_disappears(generated):
    committed = {f"{r['method']} {r['path']}" for r in ledger.load().get("routes", [])}
    current = {f"{r['method']} {r['path']}" for r in generated["routes"]}
    assert committed <= current, f"routes vanished from Python: {sorted(committed - current)}"


def test_unwired_side_effect_routes_stay_pinned():
    """Routes whose Rust port drops a Python side effect (report generation,
    metric-cache refresh, SES mail) must stay on Python until reproduced."""
    import re as _re

    committed = ledger.load()
    by_key = {f"{r['method']} {r['path']}": r for r in committed["routes"]}
    missing = sorted(ledger.UNWIRED_SIDE_EFFECTS - set(by_key))
    assert not missing, f"UNWIRED_SIDE_EFFECTS names routes Python lacks: {missing}"
    unpinned = sorted(ledger.UNWIRED_SIDE_EFFECTS - ledger.PYTHON_ROUTED)
    assert not unpinned, f"not in PYTHON_ROUTED: {unpinned}"
    rendered = rust_map.render(committed)
    rust_regexes = [
        line.split('"')[1][1:]
        for line in rendered.splitlines()
        if line.rstrip().endswith("zg_rust;") and line.split('"')[1].startswith("~")
    ]
    for key in sorted(ledger.UNWIRED_SIDE_EFFECTS):
        row = by_key[key]
        assert row["pinned"] and not row["rust"], f"ledger row not pinned/python: {key}"
        concrete = f"{row['method']} {ledger.probe_path(row['path'])}"
        hitting = [rx for rx in rust_regexes if _re.match(rx, concrete)]
        assert not hitting, f"side-effect route renders to zg_rust: {key} matched {hitting}"


# -- retires_with: python-trader (T-ledger-retires-with) ----------------------
# Pure bookkeeping: routes that control or read the in-process Python TRADER
# (MultiBotMonitor, shutdown manager, trading pair monitor) can never be
# ported at the web layer; they retire with the Python trader. They stay
# Python-served and tracked, but leave the "routes to port" denominator.

EXPECTED_RETIRES_WITH_TRADER = {
    "POST /api/monitor/start",
    "POST /api/monitor/stop",
    "POST /api/system/cancel-shutdown",
    "POST /api/system/prepare-shutdown",
    "GET /api/system/shutdown-status",
    "GET /api/system/pair-monitor/status",
    "POST /api/system/pair-monitor/sync",
    "GET /api/dashboard",
    "GET /api/status",
}


def test_retires_with_set_is_exactly_the_reviewed_members():
    assert set(ledger.RETIRES_WITH_TRADER) == EXPECTED_RETIRES_WITH_TRADER


def test_retires_with_field_is_on_exactly_the_set(generated):
    marked = {f"{r['method']} {r['path']}" for r in generated["routes"] if r.get("retires_with")}
    assert marked == set(ledger.RETIRES_WITH_TRADER)
    assert all(
        r["retires_with"] == "python-trader" for r in generated["routes"] if r.get("retires_with")
    )


def test_retires_with_members_exist_and_stay_python_served(generated):
    by_key = {f"{r['method']} {r['path']}": r for r in generated["routes"]}
    missing = sorted(ledger.RETIRES_WITH_TRADER - set(by_key))
    assert not missing, f"RETIRES_WITH_TRADER names routes Python does not have: {missing}"
    rust_served = sorted(k for k in ledger.RETIRES_WITH_TRADER if by_key[k]["rust"])
    assert not rust_served, f"retires_with routes must be Python-served, not rust:true: {rust_served}"
    assert not [r for r in generated["routes"] if r["rust"] and r.get("retires_with")]


def test_retires_with_summary_counts_add_up(generated):
    s, routes = generated["summary"], generated["routes"]
    python_only = [r for r in routes if not r["rust"]]
    retiring = [r for r in routes if r.get("retires_with") == "python-trader"]
    assert s["rust"] + len(python_only) == s["routes"]
    assert s["retires_with_python_trader"] == len(retiring) == len(ledger.RETIRES_WITH_TRADER)
    assert all(not r["rust"] for r in retiring)  # subset of python-only
    portable = [r for r in python_only if not r.get("retires_with") and r.get("served_by") != "nginx"]
    assert s["portable_remaining"] == len(portable)
    assert s["portable_remaining"] + s["retires_with_python_trader"] + s["nginx_served"] == len(python_only)


def test_retires_with_does_not_change_existing_counts_or_nginx_map(generated):
    committed = ledger.load()
    for key in ("routes", "rust", "verified", "api_routes", "nginx_served"):
        assert committed["summary"][key] == generated["summary"][key]
    rendered = rust_map.render(generated)
    for key in sorted(ledger.RETIRES_WITH_TRADER):
        method, path = key.split(" ", 1)
        concrete = f"{method} {ledger.probe_path(path)}"
        for line in rendered.splitlines():
            if line.rstrip().endswith("zg_rust;") and line.split('"')[1:2] and line.split('"')[1].startswith("~"):
                assert not _re_match(line.split('"')[1][1:], concrete), f"{key} renders to zg_rust"


def _re_match(rx, s):
    import re

    return re.match(rx, s)


def test_adding_a_rust_served_route_to_retires_with_fails(generated, monkeypatch):
    rust_key = next(f"{r['method']} {r['path']}" for r in generated["routes"] if r["rust"])
    monkeypatch.setattr(ledger, "RETIRES_WITH_TRADER", set(ledger.RETIRES_WITH_TRADER) | {rust_key})
    with pytest.raises(ValueError, match="retires_with"):
        ledger.check_retires_with(generated["routes"])
