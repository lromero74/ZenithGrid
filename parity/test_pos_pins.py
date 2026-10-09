"""Certification: positions-write policy pins stay Python (T-cert-pos-pins).

The 10 order-driving position mutations must never render to zg_rust
(owner rule: they place, cancel, or resize real orders through the live
exchange client, which Rust does not have). panic-sell-send-mfa is pinned
too but is NOT trading-path — it only sends the MFA code for the
panic-sell flow step (v3.60.0 engine-adjacent reason, like rebalancer).

Static only (no servers): set membership in parity/ledger.py, scenario
presence in the positions parity files, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

POS_WRITE_PINS = {
    "POST /api/positions/panic-sell",
    "POST /api/positions/panic-sell-send-mfa",
    "POST /api/positions/resize-all-budgets",
    "POST /api/positions/{position_id}/add-funds",
    "POST /api/positions/{position_id}/cancel",
    "POST /api/positions/{position_id}/cancel-limit-close",
    "POST /api/positions/{position_id}/execution-mode",
    "POST /api/positions/{position_id}/force-close",
    "POST /api/positions/{position_id}/limit-close",
    "POST /api/positions/{position_id}/resize-budget",
    "POST /api/positions/{position_id}/update-limit-close",
}

# send-mfa only sends the flow's MFA code; it places no order itself.
TRADING_PATH_PINS = POS_WRITE_PINS - {"POST /api/positions/panic-sell-send-mfa"}

SCENARIO_FILES = ("test_positions.py", "test_positions_detail.py")

_HERE = Path(__file__).resolve().parent


def test_pos_write_pins_are_python_routed():
    missing = sorted(k for k in POS_WRITE_PINS if k not in ledger.PYTHON_ROUTED)
    assert not missing, f"pos-write routes missing from PYTHON_ROUTED: {missing}"


def test_pos_write_pins_are_trading_path():
    missing = sorted(k for k in TRADING_PATH_PINS if k not in ledger.TRADING_PATH)
    assert not missing, f"pos-write routes missing from TRADING_PATH: {missing}"
    assert "POST /api/positions/panic-sell-send-mfa" not in ledger.TRADING_PATH, (
        "send-mfa places no order and must NOT be trading-path; it stays "
        "pinned via the engine-adjacent PYTHON_ROUTED reason"
    )


def test_pos_write_pins_have_parity_scenarios():
    bodies = [(f, (_HERE / f).read_text()) for f in SCENARIO_FILES]
    unscenariod = sorted(
        k for k in POS_WRITE_PINS if not any(k in body for _, body in bodies)
    )
    assert not unscenariod, f"pos-write routes lack parity scenarios: {unscenariod}"


def test_committed_ledger_flags_pos_write_pins():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in POS_WRITE_PINS if k not in flags)
    assert not missing, f"pos-write routes missing from committed ledger: {missing}"
    bad = sorted(
        k for k in POS_WRITE_PINS if not flags[k].get("pinned") or flags[k].get("rust")
    )
    assert not bad, f"pos-write routes not pinned-python in ledger: {bad}"
