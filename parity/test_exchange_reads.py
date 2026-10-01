"""Parity: signed-client account reads — GET /api/account/balances and
GET /api/account/aggregate-value.

Proves the Rust port of the two simplest live-client reads against Python.
The sandbox holds no exchange credentials and blocks outbound network, so
the live-Coinbase path degrades deterministically on both sides (keyless
503 / zeroed aggregate / 500 where Python itself hits the network); the
success shaping (endpoints, pagination, balance math) is pinned by the
recorded-response unit tests in backend-rs/src/exchange.rs and
backend/tests/coinbase_api/test_exchange_reads.py.
"""

import pytest

import seed

BAL = "GET /api/account/balances"
AGG = "GET /api/account/aggregate-value"


def call(pair, path, user_id=None, params=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", path, token=token, params=params)


# --- auth ---------------------------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_requires_auth(pair):
    call(pair, "/api/account/balances").assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_requires_auth(pair):
    call(pair, "/api/account/aggregate-value").assert_same()


# --- not found / access -------------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_unknown_account(pair):
    call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 9999}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_unknown_account(pair):
    call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 9999}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_inaccessible_to_stranger(pair):
    # Account 1 belongs to USER (OTHER only shadows it); ADMIN has no access.
    call(pair, "/api/account/balances", seed.ADMIN_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_inaccessible_to_stranger(pair):
    call(pair, "/api/account/aggregate-value", seed.ADMIN_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_expired_member_has_no_access(pair):
    call(pair, "/api/account/balances", seed.EXPIRED_MEMBER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_expired_member_has_no_access(pair):
    call(pair, "/api/account/aggregate-value", seed.EXPIRED_MEMBER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_bad_account_id(pair):
    call(pair, "/api/account/balances", seed.USER_ID, {"account_id": "abc"}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_bad_account_id(pair):
    call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": "abc"}).assert_same()


# --- degraded live paths (deterministic, no network) --------------------

@pytest.mark.covers(BAL)
def test_balances_live_account_without_keys(pair):
    # Live coinbase account, no credentials in sandbox: both sides 503 with
    # the same "no exchange client" detail (no network attempted).
    call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(BAL)
def test_balances_default_account_without_keys(pair):
    # Default for USER is the owned live CEX account: same 503 as explicit.
    call(pair, "/api/account/balances", seed.USER_ID).assert_same()


@pytest.mark.covers(BAL)
def test_balances_no_owned_account(pair):
    # OTHER owns no CEX account: 404, never a membership-shared one.
    call(pair, "/api/account/balances", seed.OTHER_ID).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_live_account_without_keys(pair):
    # Clientless account: both sides return the zeroed payload (200).
    call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1}).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_default_live_without_keys(pair):
    # Default for USER resolves to the owned primary CEX, which has no
    # credentials in sandbox: same 503 "missing API credentials" detail.
    call(pair, "/api/account/aggregate-value", seed.USER_ID).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_default_paper_without_keys(pair):
    # Default for ADMIN is the owned paper account with no client: zeroed
    # payload (200), never the owned live prop accounts.
    call(pair, "/api/account/aggregate-value", seed.ADMIN_ID).assert_same()


@pytest.mark.covers(AGG)
def test_aggregate_no_account_configured(pair):
    # OTHER owns nothing: 503, not the zeroed payload.
    call(pair, "/api/account/aggregate-value", seed.OTHER_ID).assert_same()


# NOTE: no paper-wallet scenario. The paper path needs public-market prices:
# the parity safety shim blocks Python's DNS (so Python 500s) while the Rust
# subprocess can reach api.coinbase.com (live prices, 200). Asserting
# equality here would enshrine the shim artifact as contract — the exact
# failure mode behind the 2026-09-29 Balances-box outage. The paper shaping
# (wallet parse, reserved math) is pinned by the recorded-response unit
# tests instead.


# --- cross-account scoping ----------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_scoped_per_account_same_user(pair):
    # Same user, two explicit accounts: each 503 names its own account.
    first = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1})
    first.assert_same()
    third = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 3})
    third.assert_same()
    assert first.py.json != third.py.json


@pytest.mark.covers(BAL)
def test_balances_no_bleed_across_users(pair):
    # OTHER shadows account 1: sees the same account-scoped result as owner.
    owner = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1})
    owner.assert_same()
    shadow = call(pair, "/api/account/balances", seed.OTHER_ID, {"account_id": 1})
    shadow.assert_same()
    assert owner.py.status == shadow.py.status
    assert owner.py.json == shadow.py.json


@pytest.mark.covers(AGG)
def test_aggregate_no_bleed_across_users(pair):
    owner = call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1})
    owner.assert_same()
    shadow = call(pair, "/api/account/aggregate-value", seed.OTHER_ID, {"account_id": 1})
    shadow.assert_same()
    assert owner.py.status == shadow.py.status
    assert owner.py.json == shadow.py.json


# --- ordering ------------------------------------------------------------

@pytest.mark.covers(BAL)
def test_balances_out_of_order(pair):
    second_first = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 3})
    second_first.assert_same()
    first_after = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 1})
    first_after.assert_same()
    repeat = call(pair, "/api/account/balances", seed.USER_ID, {"account_id": 3})
    repeat.assert_same()
    assert repeat.py.json == second_first.py.json


@pytest.mark.covers(AGG)
def test_aggregate_out_of_order(pair):
    keyed = call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1})
    keyed.assert_same()
    default = call(pair, "/api/account/aggregate-value", seed.ADMIN_ID)
    default.assert_same()
    repeat = call(pair, "/api/account/aggregate-value", seed.USER_ID, {"account_id": 1})
    repeat.assert_same()
    assert repeat.py.json == keyed.py.json
