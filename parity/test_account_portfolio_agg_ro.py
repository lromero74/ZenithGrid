"""Parity: GET /api/account/portfolio served by Rust.

Offline sandbox: live paths fail on both sides (keyless live CEX skips to
an all-fail 503, paper needs public prices) with identical shapes, so the
differential proof lives in (a) the shared user-keyed disk cache, served
verbatim by both backends from one seeded file, (b) the empty scope for a
user with no accounts, (c) auth/scope/validation parity, and (d) Rust
unit tests with Python-verified merge vectors. Live equivalence is
covered by the fedora live smoke per the approved plan.
"""

from datetime import datetime, timezone
import json

import pytest

import seed

ROUTE = "GET /api/account/portfolio"
CACHES = ("user_2.json",)


def _payload():
    # NOTE: the real response has no computed_at key; only the on-disk file
    # gains a _saved_at envelope (naive, like Python's own save() writes it).
    return {
        "total_usd_value": 5000.0,
        "total_btc_value": 0.05,
        "btc_usd_price": 100000.0,
        "holdings": [],
        "holdings_count": 0,
        "pnl": {
            "today": {"usd": 0.0, "btc": 0.0, "usdc": 0.0},
            "all_time": {"usd": 0.0, "btc": 0.0, "usdc": 0.0},
        },
        "scope": "paper_only",
        "account_ids": [seed.ADMIN_ACCOUNT],
        "is_paper_trading": True,
    }


@pytest.fixture(scope="module", autouse=True)
def seeded_cache(database):
    from conftest import ROOT

    cache_dir = ROOT / "backend" / ".portfolio_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name in CACHES:
        path = cache_dir / name
        backup = None
        if path.exists():
            backup = path.with_suffix(".parity-aside")
            path.rename(backup)
        payload = dict(_payload(), _saved_at=datetime.now(timezone.utc).replace(tzinfo=None).isoformat())
        path.write_text(json.dumps(payload))
        written.append((path, backup))
    yield True
    for path, backup in written:
        path.unlink(missing_ok=True)
        if backup is not None and backup.exists():
            backup.rename(path)


def get(pair, path, user_id=seed.USER_ID, **kw):
    return pair.call("GET", path, token=seed.token(user_id), **kw)


@pytest.mark.covers(ROUTE)
def test_cached_user_response_verbatim(pair, seeded_cache):
    assert seeded_cache is not None
    r = get(pair, "/api/account/portfolio").assert_same()
    assert r.py.json == _payload()


@pytest.mark.covers(ROUTE)
def test_empty_scope_for_user_without_accounts(pair):
    # OTHER_ID owns nothing (only a shadow membership, which must not merge).
    r = get(pair, "/api/account/portfolio", user_id=seed.OTHER_ID).assert_same()
    assert r.py.status == 200
    assert r.py.json == {
        "holdings": [],
        "holdings_count": 0,
        "total_usd_value": 0,
        "total_btc_value": 0,
        "btc_usd_price": 0,
        "is_paper_trading": True,
        "scope": "empty",
        "account_ids": [],
    }


@pytest.mark.covers(ROUTE)
def test_keyless_live_accounts_503_identically(pair):
    # USER_ID's only active account needing a client is keyless: both sides
    # skip it and answer the same all-fail 503.
    r = get(pair, "/api/account/portfolio", params={"force_fresh": "true"}).assert_same()
    assert r.py.status == 503
    assert r.py.json == {"detail": "No Coinbase portfolio data available for owned accounts."}


@pytest.mark.covers(ROUTE)
def test_requires_auth(pair):
    pair.call("GET", "/api/account/portfolio").assert_same()


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize("params", [
    {"force_fresh": "yes-please"},
])
def test_bad_flags_422(pair, params):
    r = get(pair, "/api/account/portfolio", params=params).assert_same()
    assert r.py.status == 422
