"""Certification: 5 account-read routes stay Python (T-cert-account-reads);
1 released to Rust (see ledger.RELEASED_TO_RUST).

Each route below is a read-only GET: per-account or cross-account
aggregation over live exchange balances (CEX API / chain RPC / virtual
paper balances) plus live prices and budget math. None places, cancels,
or drives an order, so none is TRADING_PATH material. Parity blocks
network, so a green parity run could never prove a port live — the
live-client aggregation is the STAY reason. The STAY marker on each
pinned ledger entry is machine-checked below (same line, 120-char
flake8 gate) so a dropped or overlong marker fails. A released route
leaves this pin only via ledger.RELEASED_TO_RUST (reason plus task id),
and the release test fails unless the committed ledger flips it to
rust:true — a flip without a port, or a port without a flip, both fail.

Static only (no servers): set membership in parity/ledger.py, exclusion
documentation in test_sources.py, flags in the committed ledger, and
the STAY marker on each pinned ledger entry line.
"""

import json
from pathlib import Path

import ledger

ACCOUNT_READS = {
    "GET /api/account/portfolio",
    "GET /api/accounts/{account_id}/portfolio",
    "GET /api/accounts/{account_id}/account-value-summary",
    "GET /api/accounts/{account_id}/speculative-bucket",
    "GET /api/accounts/{account_id}/rebalance-status",
    "GET /api/account-value/reservations",
}

_HERE = Path(__file__).resolve().parent

# The pin covers only routes still Python-side: certified-and-ported routes
# leave via ledger.RELEASED_TO_RUST (one line each, reason plus task id).
PINNED = ACCOUNT_READS - ledger.RELEASED_TO_RUST


def test_released_routes_are_rust_in_committed_ledger():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in ledger.RELEASED_TO_RUST if k not in flags)
    assert not missing, (
        f"released routes missing from committed ledger: {missing}"
    )
    unflipped = sorted(k for k in ledger.RELEASED_TO_RUST if not flags[k].get("rust"))
    assert not unflipped, (
        f"released routes not flipped to rust:true in ledger: {unflipped}"
    )


def test_account_reads_are_python_only():
    missing = sorted(k for k in PINNED if k not in ledger.PYTHON_ONLY)
    assert not missing, (
        f"account reads missing from PYTHON_ONLY: {missing}"
    )


def test_account_reads_are_not_trading_path():
    bad = sorted(k for k in ACCOUNT_READS if k in ledger.TRADING_PATH)
    assert not bad, (
        f"account reads place no order and must NOT be trading-path: {bad}"
    )


def test_account_reads_exclusions_are_deliberate():
    body = (_HERE / "test_sources.py").read_text()
    missing = sorted(k for k in ACCOUNT_READS if k not in body)
    assert not missing, (
        "account reads excluded from parity without documentation "
        f"in test_sources.py: {missing}"
    )


def test_committed_ledger_flags_account_reads():
    committed = json.loads((_HERE / "route_ledger.json").read_text())
    flags = {r["method"] + " " + r["path"]: r for r in committed["routes"]}
    missing = sorted(k for k in PINNED if k not in flags)
    assert not missing, (
        f"account reads missing from committed ledger: {missing}"
    )
    bad = sorted(k for k in PINNED if flags[k].get("rust"))
    assert not bad, f"account reads rendered to Rust in ledger: {bad}"


def test_account_reads_stay_is_marked_in_ledger():
    lines = (_HERE / "ledger.py").read_text().splitlines()
    unmarked = []
    overlong = []
    for key in sorted(PINNED):
        entry = [ln for ln in lines if f'"{key}"' in ln]
        assert entry, f"{key} entry missing from parity/ledger.py"
        marked = [ln for ln in entry if "STAY" in ln]
        if not marked:
            unmarked.append(key)
        overlong.extend(ln for ln in marked if len(ln) > 120)
    assert not unmarked, (
        f"account reads lack same-line STAY marker in ledger.py: {unmarked}"
    )
    assert not overlong, f"STAY marker exceeds 120-char gate: {overlong}"
