"""Certification: GET /api/products is Rust-served (T-rust-batch-a1).

Product listing + filtering moved to the Rust signed client
(backend-rs/src/routes/market_data.rs); parity covers the offline
shape/scoping contract (parity/test_product_catalog.py) and the ledger
flags the route rust:true + covered. It places no order, so it is NOT
trading-path. The removal from PYTHON_ONLY is machine-checked below, as
is the absence of stale STAY markers (a resurrected marker fails).

Static only (no servers): PYTHON_ONLY non-membership in parity/ledger.py,
coverage documentation in test_product_catalog.py, and flags in the
committed ledger.
"""

import json
from pathlib import Path

import ledger

PRODUCTS = "GET /api/products"

_HERE = Path(__file__).resolve().parent


def test_products_pin_left_python_only():
    assert PRODUCTS not in ledger.PYTHON_ONLY, (
        "products still in PYTHON_ONLY: the Rust port is live"
    )


def test_products_pin_is_not_trading_path():
    assert PRODUCTS not in ledger.TRADING_PATH, (
        "products places no order and must NOT be trading-path"
    )


def test_products_coverage_is_deliberate():
    body = (_HERE / "test_product_catalog.py").read_text()
    assert PRODUCTS in body, (
        "products parity coverage missing from test_product_catalog.py"
    )
    sources = (_HERE / "test_sources.py").read_text()
    assert PRODUCTS not in sources, (
        "products still listed as parity-excluded in test_sources.py"
    )


def test_committed_ledger_flags_products():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    assert PRODUCTS in flags, "products missing from committed ledger"
    assert flags[PRODUCTS].get("rust") is True, (
        "products not marked rust:true in ledger"
    )
    assert flags[PRODUCTS].get("covered") is True, (
        "products not marked covered in ledger"
    )


def test_products_stay_marker_is_gone():
    lines = (_HERE / "ledger.py").read_text().splitlines()
    stale = [ln for ln in lines if '"GET /api/products"' in ln and "STAY" in ln]
    assert not stale, f"stale STAY marker for products: {stale}"
