"""Parity: signed-client fee summary — GET /api/accounts/{account_id}/fee-summary.

Proves the Rust port of the live-client route against Python. No ORDER BY
applies (single object, no lists). The sandbox holds no exchange credentials
and blocks outbound network, so the live-Coinbase path degrades
deterministically on both sides (503 missing-credentials for the keyless live
account); the success path against real Coinbase is covered by the unit-level
recorded-response tests in backend-rs/src/exchange.rs.
"""

import pytest

import seed

FEE = "GET /api/accounts/{account_id}/fee-summary"


def call(pair, path, user_id=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", path, token=token)


# --- auth ---------------------------------------------------------------

@pytest.mark.covers(FEE)
def test_fee_summary_requires_auth(pair):
    call(pair, "/api/accounts/1/fee-summary").assert_same()


@pytest.mark.covers(FEE)
def test_fee_summary_not_found(pair):
    call(pair, "/api/accounts/9999/fee-summary", seed.USER_ID).assert_same()


@pytest.mark.covers(FEE)
def test_fee_summary_inaccessible_to_stranger(pair):
    # Account 1 belongs to USER (OTHER only shadows it); ADMIN has no access.
    call(pair, "/api/accounts/1/fee-summary", seed.ADMIN_ID).assert_same()


# --- happy paths (degraded deterministically, no live network) -----------

@pytest.mark.covers(FEE)
def test_fee_summary_live_account_without_keys(pair):
    # Live coinbase account, no credentials in sandbox: both sides 503 with
    # the same "missing API credentials" detail (no network attempted).
    call(pair, "/api/accounts/1/fee-summary", seed.USER_ID).assert_same()


@pytest.mark.covers(FEE)
def test_fee_summary_paper_account_unavailable(pair):
    call(pair, "/api/accounts/2/fee-summary", seed.ADMIN_ID).assert_same()


@pytest.mark.covers(FEE)
def test_fee_summary_dex_account_unavailable(pair):
    call(pair, "/api/accounts/3/fee-summary", seed.USER_ID).assert_same()


# --- cross-account scoping (cf. TestGetCoinbaseFromDbAccountScoping) -----

@pytest.mark.covers(FEE)
def test_fee_summary_scoped_per_account_same_user(pair):
    # Same user, two accounts: live-coinbase (503) vs dex (available:false).
    # Results must reflect each account, never bleed across.
    live = call(pair, "/api/accounts/1/fee-summary", seed.USER_ID)
    live.assert_same()
    dex = call(pair, "/api/accounts/3/fee-summary", seed.USER_ID)
    dex.assert_same()
    assert live.py.status != dex.py.status or live.py.json != dex.py.json


@pytest.mark.covers(FEE)
def test_fee_summary_no_bleed_across_users(pair):
    # OTHER shadows account 1: sees the same account-scoped result as owner.
    owner = call(pair, "/api/accounts/1/fee-summary", seed.USER_ID)
    owner.assert_same()
    shadow = call(pair, "/api/accounts/1/fee-summary", seed.OTHER_ID)
    shadow.assert_same()
    assert owner.py.status == shadow.py.status
    assert owner.py.json == shadow.py.json


@pytest.mark.covers(FEE)
def test_fee_summary_out_of_order(pair):
    # Reverse fetch order yields identical per-account results (cache keyed
    # by account_id, order-independent).
    second_first = call(pair, "/api/accounts/2/fee-summary", seed.ADMIN_ID)
    second_first.assert_same()
    first_after = call(pair, "/api/accounts/1/fee-summary", seed.USER_ID)
    first_after.assert_same()
    repeat = call(pair, "/api/accounts/2/fee-summary", seed.ADMIN_ID)
    repeat.assert_same()
    assert repeat.py.json == second_first.py.json
