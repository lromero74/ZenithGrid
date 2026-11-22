"""Parity: GET /api/positions/page-summary (T-rust-account-reads-b).

One response carrying completed-trade stats, realized P&L and the account
balances. The three panels reuse the already-ported Rust handlers' logic; the
balances panel resolves THIS account's client through account_client::resolve.

The sandbox holds no exchange credentials and blocks the network, so only
sandbox-reachable paths are compared here (auth, 422, 404 scoping, keyless
503). Success shaping (panel assembly, key order, cache key/TTL) is pinned by
backend-rs unit tests; paper success needs public prices that Python's DNS
shim blocks while the Rust subprocess can reach them, so asserting equality
there would enshrine the shim artifact (see test_exchange_reads.py).
Python caches successful responses for 20s; every scenario below returns an
error from one of the panels, which neither backend caches.
"""

import pytest

import seed

PAGE = "GET /api/positions/page-summary"


def call(pair, user_id=None, params=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", "/api/positions/page-summary", token=token, params=params)


@pytest.mark.covers(PAGE)
def test_page_summary_requires_auth(pair):
    call(pair, None, {"account_id": 1}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_missing_account_id(pair):
    call(pair, seed.USER_ID).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_bad_account_id(pair):
    call(pair, seed.USER_ID, {"account_id": "abc"}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_unknown_account(pair):
    call(pair, seed.USER_ID, {"account_id": 9999}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_zero_account(pair):
    call(pair, seed.USER_ID, {"account_id": 0}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_inaccessible_to_stranger(pair):
    # Account 1 belongs to USER; ADMIN has no access.
    call(pair, seed.ADMIN_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_expired_member_has_no_access(pair):
    call(pair, seed.EXPIRED_MEMBER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_live_account_without_keys(pair):
    # Keyless live Coinbase account: the balances panel 503s on both sides.
    call(pair, seed.USER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(PAGE)
def test_page_summary_scoped_per_account_same_user(pair):
    # Same user, two accounts: each 503 names its own account id.
    first = call(pair, seed.USER_ID, {"account_id": 1})
    first.assert_same()
    third = call(pair, seed.USER_ID, {"account_id": 3})
    third.assert_same()
    assert first.py.json != third.py.json


@pytest.mark.covers(PAGE)
def test_page_summary_no_bleed_across_users(pair):
    # OTHER shadows USER's account 1 (accessible); a different user's account
    # (ADMIN's paper account 2) is a 404 for USER and OTHER.
    shadow = call(pair, seed.OTHER_ID, {"account_id": 1})
    shadow.assert_same()
    assert shadow.py.status == 503
    for uid in (seed.USER_ID, seed.OTHER_ID):
        res = call(pair, uid, {"account_id": 2})
        res.assert_same()
        assert res.py.status == 404
