"""Parity: GET /api/accounts/{account_id}/portfolio served by Rust.

Offline sandbox: live paths fail on both sides (paper needs public prices,
coinbase needs creds+network, DEX needs RPC) with identical shapes, so the
differential proof lives in (a) the shared-disk-cache path, served verbatim
by both backends from one seeded file, (b) auth/scope/validation parity, and
(c) Rust unit tests with Python-verified math vectors. Live equivalence is
covered by the fedora live smoke per the approved plan.
"""

from datetime import datetime, timezone
import json

import pytest

import seed

ROUTE = "GET /api/accounts/{account_id}/portfolio"
CACHES = ("acct_1.json",)


def _payload():
    # NOTE: the real response has no computed_at key; only the on-disk file
    # gains a _saved_at envelope (naive, like Python's own save() writes it).
    return {
        "total_usd_value": 1000.0,
        "total_btc_value": 0.01,
        "btc_usd_price": 100000.0,
        "holdings": [
            {
                "asset": "USD",
                "total_balance": 1000.0,
                "available": 1000.0,
                "in_positions": 0.0,
                "hold": 0.0,
                "current_price_usd": 1.0,
                "usd_value": 1000.0,
                "btc_value": 0.01,
                "percentage": 100.0,
                "unrealized_pnl_usd": 0.0,
                "unrealized_pnl_percentage": 0.0,
            }
        ],
        "holdings_count": 1,
        "balance_breakdown": {
            "btc": {"total": 0.01, "reserved_by_bots": 0.0, "in_open_positions": 0.0, "free": 0.01},
            "usd": {"total": 1000.0, "reserved_by_bots": 0.0, "in_open_positions": 0.0, "free": 1000.0},
            "usdc": {"total": 0.0, "reserved_by_bots": 0.0, "in_open_positions": 0.0, "free": 0.0},
        },
        "pnl": {
            "today": {"usd": 0.0, "btc": 0.0, "usdc": 0.0},
            "all_time": {"usd": 0.0, "btc": 0.0, "usdc": 0.0},
        },
        "account_id": seed.USER_ACCOUNT,
        "account_name": "User CB",
        "account_type": "cex",
        "is_dex": False,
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
def test_cached_full_response_verbatim(pair, seeded_cache):
    assert seeded_cache is not None
    r = get(pair, f"/api/accounts/{seed.USER_ACCOUNT}/portfolio").assert_same()
    expected = _payload()
    assert r.py.json == expected


@pytest.mark.covers(ROUTE)
def test_cached_slim_flag_still_serves_full(pair):
    # Python's cache key ignores include_details: a cached full response is
    # served even for the summary flag. Rust mirrors the quirk exactly.
    r = get(pair, f"/api/accounts/{seed.USER_ACCOUNT}/portfolio",
            params={"include_details": "false"}).assert_same()
    assert r.py.json == _payload()


@pytest.mark.covers(ROUTE)
def test_shared_member_reads_cached(pair):
    # OTHER_ID holds a shadow (active) membership on USER_ACCOUNT.
    r = get(pair, f"/api/accounts/{seed.USER_ACCOUNT}/portfolio",
            user_id=seed.OTHER_ID).assert_same()
    assert r.py.status == 200


@pytest.mark.covers(ROUTE)
def test_missing_credentials_503(pair):
    # Seeded accounts carry no API keys: both sides refuse identically.
    r = get(pair, f"/api/accounts/{seed.USER_ACCOUNT}/portfolio",
            params={"force_fresh": "true"}).assert_same()
    assert r.py.status == 503


@pytest.mark.covers(ROUTE)
def test_paper_account_offline_fails_identically(pair):
    # No network in the sandbox: public-price fetch fails on both sides.
    r = get(pair, f"/api/accounts/{seed.ADMIN_ACCOUNT}/portfolio", user_id=seed.ADMIN_ID).assert_same()
    assert r.py.status == 500


# NOTE: no offline DEX parity case on purpose. Delegation needs the live
# Python backend over HTTP, which the sandbox cannot provide (py_app is
# ASGI-only); the live smoke on fedora proves verbatim pass-through there,
# and the Rust HTTP tests prove the delegate branch is taken (502 when the
# upstream is unreachable). Covering it here would compare Python's real
# response against a stub and prove nothing.


@pytest.mark.covers(ROUTE)
def test_requires_auth(pair):
    pair.call("GET", f"/api/accounts/{seed.USER_ACCOUNT}/portfolio").assert_same()


@pytest.mark.covers(ROUTE)
def test_not_found_and_bad_id(pair):
    r = get(pair, "/api/accounts/999/portfolio").assert_same()
    assert r.py.status == 404
    assert r.py.json == {"detail": "Not found"}
    # Out-of-int32 ids: Python's driver raises, the route answers the generic
    # 500; Rust mirrors with the same body.
    r = get(pair, "/api/accounts/99999999999999999999/portfolio").assert_same()
    assert r.py.status == 500
    assert r.py.json == {"detail": "An internal error occurred"}
    r = get(pair, "/api/accounts/x/portfolio").assert_same()
    assert r.py.status == 422


@pytest.mark.covers(ROUTE)
@pytest.mark.parametrize("params", [
    {"force_fresh": "yes-please"},
    {"include_details": "2"},
])
def test_bad_flags_422(pair, params):
    r = get(pair, f"/api/accounts/{seed.USER_ACCOUNT}/portfolio", params=params).assert_same()
    assert r.py.status == 422
