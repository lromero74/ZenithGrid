"""Certification: perps + sell-portfolio pins stay Python (T-cert-perps-pins).

- The 4 perps routes stay pinned: products/portfolio resolve-then-500
  without a live INTX fetch; close always-500s without a confirmed market
  fill (success would be invented); modify-tp-sl commits only the DB half.
  close/modify are additionally TRADING_PATH (owner rule); products and
  portfolio are not (they fetch no order, they just cannot serve).
- POST /api/account/sell-portfolio-to-base stays PYTHON_ONLY (not merely
  routed): it runs on the process-local portfolio-conversion task registry,
  which has no Rust counterpart — and it is therefore NOT covered by any
  parity scenario (parity cannot prove it; see test_system.py docstring).
  A future port must add both the counterpart AND the scenarios.

Static only (no servers): set membership in parity/ledger.py, scenario
presence in test_perps.py, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

PERPS_PINS = {
    "GET /api/perps/products",
    "GET /api/perps/portfolio",
    "POST /api/perps/positions/{position_id}/close",
    "POST /api/perps/positions/{position_id}/modify-tp-sl",
}

PERPS_TRADING = {
    "POST /api/perps/positions/{position_id}/close",
    "POST /api/perps/positions/{position_id}/modify-tp-sl",
}

SELL_PORTFOLIO = "POST /api/account/sell-portfolio-to-base"

_HERE = Path(__file__).resolve().parent


def test_perps_pins_are_python_routed():
    missing = sorted(k for k in PERPS_PINS if k not in ledger.PYTHON_ROUTED)
    assert not missing, f"perps routes missing from PYTHON_ROUTED: {missing}"


def test_perps_trading_split():
    missing = sorted(k for k in PERPS_TRADING if k not in ledger.TRADING_PATH)
    assert not missing, f"perps close/modify missing from TRADING_PATH: {missing}"
    non_trading = sorted(
        k for k in PERPS_PINS - PERPS_TRADING if k in ledger.TRADING_PATH
    )
    assert not non_trading, (
        f"perps products/portfolio wrongly trading-path: {non_trading}"
    )


def test_perps_pins_have_parity_scenarios():
    body = (_HERE / "test_perps.py").read_text()
    unscenariod = sorted(k for k in PERPS_PINS if k not in body)
    assert not unscenariod, f"perps routes lack parity scenarios: {unscenariod}"


def test_sell_portfolio_stays_python_only_uncovered():
    assert SELL_PORTFOLIO in ledger.PYTHON_ONLY
    assert SELL_PORTFOLIO in ledger.TRADING_PATH
    assert SELL_PORTFOLIO not in ledger.PYTHON_ROUTED


def test_committed_ledger_flags_perps_and_sell_portfolio():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    for k in PERPS_PINS | {SELL_PORTFOLIO}:
        assert k in flags, f"{k} missing from committed ledger"
        assert not flags[k].get("rust"), f"{k} rendered to Rust in ledger"
    bad = sorted(k for k in PERPS_PINS if not flags[k].get("pinned"))
    assert not bad, f"perps routes not pinned in ledger: {bad}"
