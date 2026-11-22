"""Parity: GET /api/accounts/{account_id}/dust-sweep-settings.

Ported onto the Rust signed exchange client (backend-rs/src/routes/dust_sweep.rs).
The sandbox holds no exchange credentials and blocks outbound network, so
every reachable path degrades deterministically on both sides: a live
account without keys has no balances, and a paper account cannot price its
coins, so dust_positions is empty while the settings fields still render.
The success shaping (available>0 balances, locked-amount subtraction, 40
coin cap, USD threshold, rounding, sort) is pinned by recorded-response
unit tests in backend-rs/src/routes/dust_sweep.rs.
"""

import pytest

import seed

DUST = "GET /api/accounts/{account_id}/dust-sweep-settings"


def call(pair, account_id, user_id=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", f"/api/accounts/{account_id}/dust-sweep-settings", token=token)


@pytest.mark.covers(DUST)
def test_dust_settings_requires_auth(pair):
    call(pair, seed.USER_ACCOUNT).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_unknown_account(pair):
    call(pair, 9999, seed.USER_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_bad_account_id(pair):
    call(pair, "abc", seed.USER_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_inaccessible_to_stranger(pair):
    # Account 1 belongs to USER; ADMIN has no membership.
    call(pair, seed.USER_ACCOUNT, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_expired_member_has_no_access(pair):
    call(pair, seed.USER_ACCOUNT, seed.EXPIRED_MEMBER_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_live_account_without_keys(pair):
    # Keyless live account: balances fall back to empty, settings render.
    call(pair, seed.USER_ACCOUNT, seed.USER_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_active_member_sees_shared_account(pair):
    # OTHER holds a live shadow membership on USER's account.
    call(pair, seed.USER_ACCOUNT, seed.OTHER_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_paper_account_without_prices(pair):
    # Paper balances come from the DB; no network means no prices, so no
    # dust positions on either side.
    call(pair, seed.ADMIN_ACCOUNT, seed.ADMIN_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_non_cex_account(pair):
    # Owned DEX account: Python's keyless/non-CEX client path is swallowed.
    call(pair, seed.INACTIVE_ACCOUNT, seed.USER_ID).assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_scoped_per_account_same_user(pair):
    # Same user, two accounts: each answer is its own account's settings.
    first = call(pair, seed.USER_ACCOUNT, seed.USER_ID)
    first.assert_same()
    second = call(pair, seed.INACTIVE_ACCOUNT, seed.USER_ID)
    second.assert_same()
    third = call(pair, seed.USER_ACCOUNT, seed.USER_ID)
    third.assert_same()


@pytest.mark.covers(DUST)
def test_dust_settings_other_users_account_never_served(pair):
    # A different user's request for each account must follow that user's
    # own access, never a cached answer from the owner's earlier request.
    call(pair, seed.ADMIN_ACCOUNT, seed.ADMIN_ID).assert_same()
    call(pair, seed.ADMIN_ACCOUNT, seed.USER_ID).assert_same()
    call(pair, seed.USER_ACCOUNT, seed.USER_ID).assert_same()
    call(pair, seed.USER_ACCOUNT, seed.ADMIN_ID).assert_same()
