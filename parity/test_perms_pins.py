"""Certification: perms-pinned routes (T-cert-perms-pins).

The propguard kill-switch reset stays pinned to Python for the v3.60.0
engine-adjacent reason, not the trading-path owner rule: it re-arms a killed
prop account, an effect beyond local prefs, and its Rust handler still lacks
the require_permission check. It places no order, so it is not TRADING_PATH
(asserted explicitly: miscategorizing it would silently change which guard
applies).

The four routes that used to be pinned here (POST/DELETE /api/transfers,
POST /api/sessions/terminate and /terminate-others) now carry the
require_permission gate in Rust and are certified by
test_perm_gates_transfers_sessions.py; they are asserted UNPINNED below so a
revert of the unpin fails with the route name in the message.

Static only (no servers): set membership in parity/ledger.py, scenario
presence in the parity files, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

PERMS_PINS = {
    "POST /api/propguard/{account_id}/reset",
}

# Gate ported to Rust, parity-certified, no longer pinned.
UNPINNED_GATED = {
    "POST /api/sessions/terminate",
    "POST /api/sessions/terminate-others",
    "POST /api/transfers",
    "DELETE /api/transfers/{transfer_id}",
}

SCENARIO_FILES = ("test_auth.py", "test_system.py", "test_rust_auth_batch.py")
GATE_SCENARIO_FILE = "test_perm_gates_transfers_sessions.py"

_HERE = Path(__file__).resolve().parent


def test_perms_pins_are_python_routed():
    missing = sorted(k for k in PERMS_PINS if k not in ledger.PYTHON_ROUTED)
    assert not missing, f"perms pins missing from PYTHON_ROUTED: {missing}"


def test_perms_pins_are_not_trading_path():
    miscat = sorted(k for k in PERMS_PINS | UNPINNED_GATED if k in ledger.TRADING_PATH)
    assert not miscat, (
        f"perms routes wrongly in TRADING_PATH (they place no orders): {miscat}"
    )


def test_perms_pins_have_parity_scenarios():
    bodies = [(f, (_HERE / f).read_text()) for f in SCENARIO_FILES]
    unscenariod = sorted(
        k for k in PERMS_PINS if not any(k in body for _, body in bodies)
    )
    assert not unscenariod, f"perms pins lack parity scenarios: {unscenariod}"


def test_committed_ledger_flags_perms_pins():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in PERMS_PINS if k not in flags)
    assert not missing, f"perms pins missing from committed ledger: {missing}"
    bad = sorted(
        k for k in PERMS_PINS if not flags[k].get("pinned") or flags[k].get("rust")
    )
    assert not bad, f"perms pins not pinned-python in ledger: {bad}"


def test_gated_routes_are_unpinned():
    still_pinned = sorted(k for k in UNPINNED_GATED if k in ledger.PYTHON_ROUTED)
    assert not still_pinned, f"gated routes pinned again in PYTHON_ROUTED: {still_pinned}"


def test_gated_routes_have_gate_scenarios():
    body = (_HERE / GATE_SCENARIO_FILE).read_text()
    consts = {
        "POST /api/transfers": "TR_CREATE",
        "DELETE /api/transfers/{transfer_id}": "TR_DELETE",
        "POST /api/sessions/terminate": "SESS_TERM",
        "POST /api/sessions/terminate-others": "SESS_TERM_OTHERS",
    }
    assert set(consts) == UNPINNED_GATED
    bad = sorted(
        route for route, name in consts.items()
        if f'{name} = "{route}"' not in body or f"covers({name})" not in body
    )
    assert not bad, f"gated routes lack scenarios in {GATE_SCENARIO_FILE}: {bad}"


def test_committed_ledger_flags_gated_routes():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in UNPINNED_GATED if k not in flags)
    assert not missing, f"gated routes missing from committed ledger: {missing}"
    bad = sorted(
        k for k in UNPINNED_GATED
        if flags[k].get("pinned") or not flags[k].get("rust") or not flags[k].get("covered")
    )
    assert not bad, f"gated routes not rust-served and covered in ledger: {bad}"
