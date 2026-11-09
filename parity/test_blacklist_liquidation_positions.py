"""Parity: T-route-port-batch1 routes.

GET /api/accounts/{id}/blacklist-liquidation-settings
GET /api/positions/blacklisted/by-account
Both DB-only (no exchange, price or Redis). Scenarios: happy, empty,
other-account-of-same-user, other-user (must not see rows), inaccessible
account, bad id, unauthenticated.
"""

import pytest

import seed

SETTINGS = "GET /api/accounts/{account_id}/blacklist-liquidation-settings"
BY_ACCOUNT = "GET /api/positions/blacklisted/by-account"

TABLES = ("trading.accounts", "trading.positions", "trading.blacklisted_coins")


def auth(user_id):
    return {"token": seed.token(user_id)}


@pytest.mark.covers(SETTINGS)
def test_settings_happy_owner(pair):
    pair.call("GET", f"/api/accounts/{seed.USER_ACCOUNT}/blacklist-liquidation-settings",
              tables=list(TABLES), **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_inaccessible_account_matches_python(pair):
    pair.call("GET", f"/api/accounts/{seed.ADMIN_ACCOUNT}/blacklist-liquidation-settings",
              tables=list(TABLES), **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_requires_auth(pair):
    pair.call("GET", f"/api/accounts/{seed.USER_ACCOUNT}/blacklist-liquidation-settings").assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_bad_id_matches_python(pair):
    pair.call("GET", "/api/accounts/not-a-number/blacklist-liquidation-settings",
              tables=list(TABLES), **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BY_ACCOUNT)
def test_by_account_happy_owner(pair):
    pair.call("GET", f"/api/positions/blacklisted/by-account?account_id={seed.USER_ACCOUNT}",
              tables=list(TABLES), **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BY_ACCOUNT)
def test_by_account_other_user_sees_nothing(pair):
    pair.call("GET", f"/api/positions/blacklisted/by-account?account_id={seed.USER_ACCOUNT}",
              tables=list(TABLES), **auth(seed.OTHER_ID)).assert_same()


@pytest.mark.covers(BY_ACCOUNT)
def test_by_account_inaccessible_account_matches_python(pair):
    pair.call("GET", f"/api/positions/blacklisted/by-account?account_id={seed.ADMIN_ACCOUNT}",
              tables=list(TABLES), **auth(seed.USER_ID)).assert_same()


@pytest.mark.covers(BY_ACCOUNT)
def test_by_account_requires_auth(pair):
    pair.call("GET", f"/api/positions/blacklisted/by-account?account_id={seed.USER_ACCOUNT}").assert_same()
