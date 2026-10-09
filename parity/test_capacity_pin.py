"""Certification: capacity pin stays Python (T-cert-capacity, ex-grok).

GET /api/performance/capacity reports the PYTHON web process's own DB
pool and host counters (C-042 S1). Rust serves an identical shape from
its own process state, but routing live traffic there would silently
retire Python pool visibility while Python is still the trading engine.
It places no order, so it is NOT trading-path. Unpin condition (recorded
in parity/ledger.py): retire when the Python web process is retired.

Static only (no servers): set membership in parity/ledger.py, scenario
presence in test_system.py, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

CAPACITY = "GET /api/performance/capacity"

_HERE = Path(__file__).resolve().parent


def test_capacity_pin_is_python_routed():
    assert CAPACITY in ledger.PYTHON_ROUTED, (
        "capacity missing from PYTHON_ROUTED: live traffic would lose "
        "Python pool visibility while Python is still the trading engine"
    )


def test_capacity_pin_is_not_trading_path():
    assert CAPACITY not in ledger.TRADING_PATH, (
        "capacity places no order and must NOT be trading-path"
    )


def test_capacity_pin_has_parity_scenarios():
    body = (_HERE / "test_system.py").read_text()
    assert CAPACITY in body, "capacity lacks parity scenarios in test_system.py"


def test_committed_ledger_flags_capacity_pin():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    assert CAPACITY in flags, "capacity missing from committed ledger"
    assert flags[CAPACITY].get("pinned"), "capacity not pinned in ledger"
    assert not flags[CAPACITY].get("rust"), "capacity rendered to Rust in ledger"
