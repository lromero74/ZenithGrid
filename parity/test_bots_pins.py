"""Certification: bots-write policy pins stay Python (T-cert-bots-pins).

The 6 trading-path bot mutations below must never render to zg_rust:
starting/stopping/force-running a bot and selling or cancelling all of its
positions place, cancel, or drive real orders through the live exchange
client, which Rust does not have. Owner rule: TRADING_PATH entries must be
in PYTHON_ROUTED or PYTHON_ONLY (enforced broadly by test_ledger.py); this
file pins the 6 bots entries explicitly so an accidental unpin fails here
with the route name in the message.

Static only (no servers): set membership in parity/ledger.py, scenario
presence in test_bots_detail.py, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

BOTS_WRITE_PINS = {
    "PUT /api/bots/rebalancer",
    "POST /api/bots/{bot_id}/cancel-all-positions",
    "POST /api/bots/{bot_id}/force-run",
    "POST /api/bots/{bot_id}/sell-all-positions",
    "POST /api/bots/{bot_id}/start",
    "POST /api/bots/{bot_id}/stop",
}

# The 5 order-driving mutations are TRADING_PATH (owner rule). Rebalancer
# config is NOT trading-path — it places no order — but stays pinned: its
# config drives live trading (v3.60.0 engine-adjacent reason in ledger.py).
TRADING_PATH_PINS = BOTS_WRITE_PINS - {"PUT /api/bots/rebalancer"}

_HERE = Path(__file__).resolve().parent


def test_bots_write_pins_are_python_routed():
    missing = sorted(k for k in BOTS_WRITE_PINS if k not in ledger.PYTHON_ROUTED)
    assert not missing, f"bots-write routes missing from PYTHON_ROUTED: {missing}"


def test_bots_write_pins_are_trading_path():
    missing = sorted(k for k in TRADING_PATH_PINS if k not in ledger.TRADING_PATH)
    assert not missing, f"bots-write routes missing from TRADING_PATH: {missing}"
    assert "PUT /api/bots/rebalancer" not in ledger.TRADING_PATH, (
        "rebalancer config places no order and must NOT be trading-path; "
        "it stays pinned via the engine-adjacent PYTHON_ROUTED reason"
    )


def test_bots_write_pins_have_parity_scenarios():
    body = (_HERE / "test_bots_detail.py").read_text()
    unscenariod = sorted(k for k in BOTS_WRITE_PINS if k not in body)
    assert not unscenariod, f"bots-write routes lack parity scenarios: {unscenariod}"


def test_committed_ledger_flags_bots_write_pins():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in BOTS_WRITE_PINS if k not in flags)
    assert not missing, f"bots-write routes missing from committed ledger: {missing}"
    bad = sorted(
        k for k in BOTS_WRITE_PINS if not flags[k].get("pinned") or flags[k].get("rust")
    )
    assert not bad, f"bots-write routes not pinned-python in ledger: {bad}"
