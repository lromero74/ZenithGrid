"""Parity: read-only GET routes in app/accounts_routers/.

Covers list/default/get, account bots, auto-buy/perps/rebalance settings
reads, speculative proposals, sharing members/invitations lists, and
conversion status. Everything executing trades, touching a live exchange
client, or mutating state is out of scope (see backend-rs/src/routes/accounts.rs).
"""

import pytest

import seed

LIST = "GET /api/accounts"
DEFAULT = "GET /api/accounts/default"
GET = "GET /api/accounts/{account_id}"
BOTS = "GET /api/accounts/{account_id}/bots"
AUTO_BUY = "GET /api/accounts/{account_id}/auto-buy-settings"
PERPS = "GET /api/accounts/{account_id}/perps-portfolio"
REBALANCE = "GET /api/accounts/{account_id}/rebalance-settings"
PROPOSALS = "GET /api/accounts/{account_id}/speculative-weights/proposals"
MEMBERS = "GET /api/accounts/{account_id}/sharing/members"
INVITATIONS = "GET /api/accounts/{account_id}/sharing/invitations"
CONVERSION = "GET /api/account/conversion-status/{task_id}"


def call(pair, path, user_id=None, params=None):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("GET", path, token=token, params=params)


# --- list ---------------------------------------------------------------

@pytest.mark.covers(LIST)
@pytest.mark.parametrize("params", [
    None,
    {"include_inactive": "false"},
    {"include_inactive": "0"},
    {"include_inactive": "true"},
    {"include_inactive": "1"},
    {"include_inactive": "yes"},
    {"include_inactive": "maybe"},
    {"include_inactive": ""},
])
def test_list_accounts_user(pair, params):
    call(pair, "/api/accounts", seed.USER_ID, params).assert_same()


@pytest.mark.covers(LIST)
def test_list_accounts_admin(pair):
    call(pair, "/api/accounts", seed.ADMIN_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_accounts_shared_member(pair):
    """OTHER_ID owns nothing but shadows account 1: sees it as non-owner."""
    call(pair, "/api/accounts", seed.OTHER_ID).assert_same()


@pytest.mark.covers(LIST)
def test_list_accounts_requires_auth(pair):
    call(pair, "/api/accounts").assert_same()


# --- default ------------------------------------------------------------

@pytest.mark.covers(DEFAULT)
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.ADMIN_ID, seed.OTHER_ID])
def test_default_account(pair, user_id):
    call(pair, "/api/accounts/default", user_id).assert_same()


@pytest.mark.covers(DEFAULT)
def test_default_account_requires_auth(pair):
    call(pair, "/api/accounts/default").assert_same()


# --- get one ------------------------------------------------------------

@pytest.mark.covers(GET)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),      # owner
    (seed.USER_ID, seed.INACTIVE_ACCOUNT),  # inactive but owned: still visible
    (seed.OTHER_ID, seed.USER_ACCOUNT),     # shadow member: redacted view
    (seed.ADMIN_ID, seed.USER_ACCOUNT),     # superuser, not owner: redacted view
    (seed.USER_ID, seed.ADMIN_ACCOUNT),     # no access
    (seed.EXPIRED_MEMBER_ID, seed.USER_ACCOUNT),  # expired membership
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
    (seed.USER_ID, 99999999999999999999),   # int4 overflow in Python
])
def test_get_account(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}", user_id).assert_same()


@pytest.mark.covers(GET)
def test_get_account_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}").assert_same()


# --- bots ---------------------------------------------------------------

@pytest.mark.covers(BOTS)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),
    (seed.ADMIN_ID, seed.ADMIN_ACCOUNT),    # empty bots list
    (seed.OTHER_ID, seed.USER_ACCOUNT),     # shadow member can read
    (seed.USER_ID, seed.ADMIN_ACCOUNT),     # 404 "Not found"
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
])
def test_account_bots(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/bots", user_id).assert_same()


@pytest.mark.covers(BOTS)
def test_account_bots_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/bots").assert_same()


@pytest.mark.covers(BOTS)
def test_account_bots_keep_configured_pair_order(pair):
    # USER_BOT's JSON config is non-alphabetical (ETH before BTC); the live
    # smoke caught Rust returning junction index order instead.
    r = call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/bots", seed.USER_ID).assert_same()
    bots = {b["id"]: b for b in r.py.json["bots"]}
    assert bots[seed.USER_BOT]["product_ids"] == ["ETH-USD", "BTC-USD"]


# --- settings reads -----------------------------------------------------

@pytest.mark.covers(AUTO_BUY)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),
    (seed.OTHER_ID, seed.USER_ACCOUNT),
    (seed.USER_ID, seed.ADMIN_ACCOUNT),
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
])
def test_auto_buy_settings(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/auto-buy-settings", user_id).assert_same()


@pytest.mark.covers(AUTO_BUY)
def test_auto_buy_settings_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/auto-buy-settings").assert_same()


@pytest.mark.covers(PERPS)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),
    (seed.OTHER_ID, seed.USER_ACCOUNT),
    (seed.USER_ID, seed.ADMIN_ACCOUNT),
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
])
def test_perps_portfolio(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/perps-portfolio", user_id).assert_same()


@pytest.mark.covers(PERPS)
def test_perps_portfolio_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/perps-portfolio").assert_same()


@pytest.mark.covers(REBALANCE)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),
    (seed.OTHER_ID, seed.USER_ACCOUNT),
    (seed.USER_ID, seed.ADMIN_ACCOUNT),
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
])
def test_rebalance_settings(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/rebalance-settings", user_id).assert_same()


@pytest.mark.covers(REBALANCE)
def test_rebalance_settings_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/rebalance-settings").assert_same()


# --- speculative proposals (owner-only + accounts:read) -----------------

@pytest.mark.covers(PROPOSALS)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.ADMIN_ID, seed.ADMIN_ACCOUNT),  # owner + superuser: two proposals
    (seed.USER_ID, seed.USER_ACCOUNT),    # owner but lacks accounts:read -> 403
    (seed.USER_ID, seed.ADMIN_ACCOUNT),   # lacks permission (and ownership)
    (seed.ADMIN_ID, seed.USER_ACCOUNT),   # permitted but not owner -> 404
    (seed.ADMIN_ID, 999),
    (seed.ADMIN_ID, "x"),
])
def test_speculative_proposals(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/speculative-weights/proposals",
         user_id).assert_same()


@pytest.mark.covers(PROPOSALS)
def test_speculative_proposals_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/proposals") \
        .assert_same()


# --- sharing members (any role) ------------------------------------------

@pytest.mark.covers(MEMBERS)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),    # owner: full emails
    (seed.OTHER_ID, seed.USER_ACCOUNT),   # shadow: redacted emails
    (seed.ADMIN_ID, seed.USER_ACCOUNT),   # superuser: owner view
    (seed.ADMIN_ID, seed.ADMIN_ACCOUNT),  # owner, no members
    (seed.EXPIRED_MEMBER_ID, seed.USER_ACCOUNT),  # expired -> 404
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
    (seed.USER_ID, 99999999999999999999),
])
def test_sharing_members(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/sharing/members", user_id).assert_same()


@pytest.mark.covers(MEMBERS)
def test_sharing_members_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members").assert_same()


# --- sharing invitations (owner-only) -------------------------------------

@pytest.mark.covers(INVITATIONS)
@pytest.mark.parametrize("user_id,account_id", [
    (seed.USER_ID, seed.USER_ACCOUNT),    # owner: one pending invitation
    (seed.USER_ID, seed.ADMIN_ACCOUNT),   # owner: none pending
    (seed.OTHER_ID, seed.USER_ACCOUNT),   # shadow -> 403
    (seed.ADMIN_ID, seed.USER_ACCOUNT),   # superuser: owner view
    (seed.EXPIRED_MEMBER_ID, seed.USER_ACCOUNT),  # expired -> 404
    (seed.USER_ID, 999),
    (seed.USER_ID, "x"),
])
def test_sharing_invitations(pair, user_id, account_id):
    call(pair, f"/api/accounts/{account_id}/sharing/invitations", user_id) \
        .assert_same()


@pytest.mark.covers(INVITATIONS)
def test_sharing_invitations_requires_auth(pair):
    call(pair, f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invitations").assert_same()


# --- conversion status (task store always empty in parity) ----------------

@pytest.mark.covers(CONVERSION)
def test_conversion_status_unknown_task(pair):
    call(pair, "/api/account/conversion-status/does-not-exist",
         seed.USER_ID).assert_same()


@pytest.mark.covers(CONVERSION)
def test_conversion_status_requires_auth(pair):
    call(pair, "/api/account/conversion-status/does-not-exist").assert_same()
