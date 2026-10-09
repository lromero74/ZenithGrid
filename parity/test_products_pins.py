"""Certification: GET /api/products stays Python (T-cert-products).

Product listing + filtering (tradeable pairs only) comes from the Coinbase
exchange client (network-dependent, cached up to 1h), so parity (which
blocks network) could never prove a port live. It places no order, so it
is NOT
trading-path. The STAY marker on the ledger entry is machine-checked below
(same line, 120-char flake8 gate) so a dropped or overlong marker fails.

Static only (no servers): set membership in parity/ledger.py, exclusion
documentation in test_sources.py, flags in the committed ledger, and the
STAY marker on the ledger entry line.
"""

import json
from pathlib import Path

import ledger

PRODUCTS = "GET /api/products"

_HERE = Path(__file__).resolve().parent


def test_products_pin_is_python_only():
    assert PRODUCTS in ledger.PYTHON_ONLY, (
        "products missing from PYTHON_ONLY: live listing would be portable"
    )


def test_products_pin_is_not_trading_path():
    assert PRODUCTS not in ledger.TRADING_PATH, (
        "products places no order and must NOT be trading-path"
    )


def test_products_exclusion_is_deliberate():
    body = (_HERE / "test_sources.py").read_text()
    assert PRODUCTS in body, (
        "products excluded from parity without documentation in test_sources.py"
    )


def test_committed_ledger_flags_products():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    assert PRODUCTS in flags, "products missing from committed ledger"
    assert not flags[PRODUCTS].get("rust"), "products rendered to Rust in ledger"


def test_products_stay_is_marked_in_ledger():
    lines = (_HERE / "ledger.py").read_text().splitlines()
    entry = [ln for ln in lines if '"GET /api/products"' in ln]
    assert entry, "products entry missing from parity/ledger.py"
    marked = [ln for ln in entry if "STAY" in ln]
    assert marked, "products entry lacks same-line STAY marker in ledger.py"
    long_lines = [ln for ln in marked if len(ln) > 120]
    assert not long_lines, f"STAY marker exceeds 120-char gate: {long_lines}"
