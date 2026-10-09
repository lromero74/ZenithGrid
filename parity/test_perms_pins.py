"""Certification: perms-pinned routes stay Python (T-cert-perms-pins).

These 5 mutations stay pinned for the v3.60.0 engine-adjacent reason, not
the trading-path owner rule: they end live sessions, move money, or re-arm
a killed account — effects beyond local prefs — and their Rust handlers
still lack the require_permission checks. None places an order, so none is
TRADING_PATH (asserted explicitly: miscategorizing one would silently
change which guard applies).

Static only (no servers): set membership in parity/ledger.py, scenario
presence in the auth/system parity files, and flags in the committed
ledger.
"""

import json
from pathlib import Path

import ledger

PERMS_PINS = {
    "POST /api/sessions/terminate",
    "POST /api/sessions/terminate-others",
    "POST /api/transfers",
    "DELETE /api/transfers/{transfer_id}",
    "POST /api/propguard/{account_id}/reset",
}

SCENARIO_FILES = ("test_auth.py", "test_system.py", "test_rust_auth_batch.py")

_HERE = Path(__file__).resolve().parent


def test_perms_pins_are_python_routed():
    missing = sorted(k for k in PERMS_PINS if k not in ledger.PYTHON_ROUTED)
    assert not missing, f"perms pins missing from PYTHON_ROUTED: {missing}"


def test_perms_pins_are_not_trading_path():
    miscat = sorted(k for k in PERMS_PINS if k in ledger.TRADING_PATH)
    assert not miscat, (
        f"perms pins wrongly in TRADING_PATH (they place no orders): {miscat}"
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
