"""Certification: remaining market reads, split by port status.

GET /api/orderbook/{product_id} stays Python (live signed exchange client;
parity has no network so green proves nothing live). Its exclusion from
parity is deliberate and documented in test_sources.py — not an oversight.

GET /api/coins moved to the Rust signed client (T-rust-batch-a1b);
parity covers it (parity/test_product_catalog.py) and the ledger flags it
rust:true + covered. Neither places an order, so neither is TRADING_PATH.

Static only (no servers): set membership in parity/ledger.py, exclusion
documentation in test_sources.py for the staying route, coverage
documentation for the ported route, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

MARKET_REST_PYTHON_ONLY = {
    "GET /api/orderbook/{product_id}",
}
MARKET_REST_PORTED = {
    "GET /api/coins",
}

_HERE = Path(__file__).resolve().parent


def test_market_rest_are_python_only():
    missing = sorted(k for k in MARKET_REST_PYTHON_ONLY if k not in ledger.PYTHON_ONLY)
    assert not missing, f"market reads missing from PYTHON_ONLY: {missing}"


def test_market_rest_ported_left_python_only():
    moved = sorted(k for k in MARKET_REST_PORTED if k in ledger.PYTHON_ONLY)
    assert not moved, f"ported market reads still in PYTHON_ONLY: {moved}"


def test_market_rest_are_not_trading_path():
    miscat = sorted(k for k in (MARKET_REST_PYTHON_ONLY | MARKET_REST_PORTED) if k in ledger.TRADING_PATH)
    assert not miscat, f"market reads wrongly in TRADING_PATH: {miscat}"


def test_market_rest_exclusion_is_deliberate():
    body = (_HERE / "test_sources.py").read_text()
    undocumented = sorted(k for k in MARKET_REST_PYTHON_ONLY if k not in body)
    assert not undocumented, (
        f"market reads excluded from parity without documentation: {undocumented}"
    )


def test_market_rest_port_is_covered():
    body = (_HERE / "test_product_catalog.py").read_text()
    uncovered = sorted(k for k in MARKET_REST_PORTED if k not in body)
    assert not uncovered, (
        f"ported market reads missing parity coverage: {uncovered}"
    )
    sources = (_HERE / "test_sources.py").read_text()
    stale = sorted(k for k in MARKET_REST_PORTED if k in sources)
    assert not stale, (
        f"ported market reads still listed as parity-excluded: {stale}"
    )


def test_committed_ledger_flags_market_rest():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in (MARKET_REST_PYTHON_ONLY | MARKET_REST_PORTED) if k not in flags)
    assert not missing, f"market reads missing from committed ledger: {missing}"
    bad = sorted(k for k in MARKET_REST_PYTHON_ONLY if flags[k].get("rust"))
    assert not bad, f"staying market reads rendered to Rust in ledger: {bad}"
    unported = sorted(k for k in MARKET_REST_PORTED if not flags[k].get("rust"))
    assert not unported, f"ported market reads not flagged rust in ledger: {unported}"
    uncovered = sorted(k for k in MARKET_REST_PORTED if not flags[k].get("covered"))
    assert not uncovered, f"ported market reads not flagged covered in ledger: {uncovered}"
