"""Certification: remaining market reads stay Python (T-cert-market-rest).

GET /api/coins, GET /api/orderbook/{product_id} and
GET /api/coin-icons/{symbol} are PYTHON_ONLY: live Coinbase/CoinCap
network behind every call, so parity (which blocks network) could never
prove a port live. Their exclusion from parity is deliberate and
documented in test_sources.py — not an oversight. Unit-level pins exist
(TestGetUniqueCoins/TestGetOrderbook/test_coin_icons_router.py, all
green); none places an order, so none is TRADING_PATH.

Static only (no servers): set membership in parity/ledger.py, exclusion
documentation, and flags in the committed ledger.
"""

import json
from pathlib import Path

import ledger

MARKET_REST = {
    "GET /api/coins",
    "GET /api/orderbook/{product_id}",
    "GET /api/coin-icons/{symbol}",
}

_HERE = Path(__file__).resolve().parent


def test_market_rest_are_python_only():
    missing = sorted(k for k in MARKET_REST if k not in ledger.PYTHON_ONLY)
    assert not missing, f"market reads missing from PYTHON_ONLY: {missing}"


def test_market_rest_are_not_trading_path():
    miscat = sorted(k for k in MARKET_REST if k in ledger.TRADING_PATH)
    assert not miscat, f"market reads wrongly in TRADING_PATH: {miscat}"


def test_market_rest_exclusion_is_deliberate():
    body = (_HERE / "test_sources.py").read_text()
    undocumented = sorted(k for k in MARKET_REST if k not in body)
    assert not undocumented, (
        f"market reads excluded from parity without documentation: {undocumented}"
    )


def test_committed_ledger_flags_market_rest():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in MARKET_REST if k not in flags)
    assert not missing, f"market reads missing from committed ledger: {missing}"
    bad = sorted(k for k in MARKET_REST if flags[k].get("rust"))
    assert not bad, f"market reads rendered to Rust in ledger: {bad}"
