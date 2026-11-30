"""Parity: accounts mutation + settings-write + sharing-write routes.

Covers the DB-only remainder of app/accounts_routers/ not in
test_accounts.py: create/update/delete, auto-buy/rebalance/dust-sweep
settings writes, set-default, speculative dismiss/apply-proposal,
sharing invite/role/remove/revoke, and reset-trade-history.

Live-exchange routes are out of scope (no signed exchange client in
Rust): GET /{id}/portfolio, GET /{id}/account-value-summary,
GET /{id}/fee-summary, GET /{id}/rebalance-status,
GET /{id}/dust-sweep-settings, GET /{id}/speculative-bucket,
POST /{id}/dust-sweep, POST /{id}/link-perps-portfolio.
"""

import pytest

import seed

CREATE = "POST /api/accounts"
UPDATE = "PUT /api/accounts/{account_id}"
DELETE = "DELETE /api/accounts/{account_id}"
AUTO_BUY_PUT = "PUT /api/accounts/{account_id}/auto-buy-settings"
REBAL_PUT = "PUT /api/accounts/{account_id}/rebalance-settings"
DUST_PUT = "PUT /api/accounts/{account_id}/dust-sweep-settings"
SET_DEFAULT = "POST /api/accounts/{account_id}/set-default"
DISMISS = "POST /api/accounts/{account_id}/speculative-calibration/dismiss"
APPLY = "POST /api/accounts/{account_id}/speculative-weights/apply-proposal"
INVITE = "POST /api/accounts/{account_id}/sharing/invite"
ROLE_PUT = "PUT /api/accounts/{account_id}/sharing/members/{target_user_id}"
MEMBER_DEL = "DELETE /api/accounts/{account_id}/sharing/members/{target_user_id}"
INV_DEL = "DELETE /api/accounts/{account_id}/sharing/invitations/{invitation_id}"
RESET = "POST /api/accounts/{account_id}/reset-trade-history"

ACCOUNTS = ("trading.accounts",)
ACCT_TS = ("created_at", "updated_at", "last_used_at")


def req(pair, method, path, user_id=None, **kw):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call(method, path, token=token, **kw)


# --- POST /api/accounts ------------------------------------------------

DEX_BODY = {"name": "New DEX", "type": "dex", "chain_id": 1, "wallet_address": "0xabc"}


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    req(pair, "POST", "/api/accounts", json_body=DEX_BODY).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.OTHER_ID, seed.EXPIRED_MEMBER_ID])
def test_create_requires_accounts_write(pair, user_id):
    req(pair, "POST", "/api/accounts", user_id, json_body=DEX_BODY).assert_same()


@pytest.mark.covers(CREATE)
def test_create_dex_ok(pair):
    req(pair, "POST", "/api/accounts", seed.ADMIN_ID, json_body=DEX_BODY,
        tables=ACCOUNTS, ignore={"id", "created_at", "updated_at"},
        ignore_columns=ACCT_TS).assert_same()


@pytest.mark.covers(CREATE)
def test_create_cex_no_credentials_ok(pair):
    req(pair, "POST", "/api/accounts", seed.ADMIN_ID,
        json_body={"name": "Keyless", "type": "cex", "exchange": "coinbase"},
        tables=ACCOUNTS, ignore={"id", "created_at", "updated_at"},
        ignore_columns=ACCT_TS).assert_same()


@pytest.mark.covers(CREATE)
def test_create_is_default(pair):
    req(pair, "POST", "/api/accounts", seed.ADMIN_ID,
        json_body={**DEX_BODY, "is_default": True},
        tables=ACCOUNTS, ignore={"id", "created_at", "updated_at"},
        ignore_columns=ACCT_TS).assert_same()


@pytest.mark.covers(CREATE)
def test_create_with_api_key_masked(pair):
    req(pair, "POST", "/api/accounts", seed.ADMIN_ID,
        json_body={"name": "Keyed", "type": "cex", "exchange": "coinbase",
                   "api_key_name": "organizations/123/keys/abcdefg12345"},
        tables=ACCOUNTS, ignore={"id", "created_at", "updated_at"},
        ignore_columns=(*ACCT_TS, "api_key_name", "api_private_key",
                        "wallet_private_key")).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {"name": "Bad", "type": "spot"},
    {"name": "NoEx", "type": "cex"},
    {"name": "BadEx", "type": "cex", "exchange": "kraken"},
    {"name": "NoChain", "type": "dex", "wallet_address": "0xabc"},
    {"name": "NoWallet", "type": "dex", "chain_id": 1},
    {"name": "BadFirm", "type": "dex", "chain_id": 1, "wallet_address": "0xabc",
     "prop_firm": "acme"},
    {"name": "BadCfg", "type": "cex", "exchange": "coinbase",
     "prop_firm": "ftmo", "prop_firm_config": {"bogus": 1}},
    {"name": "BadPct", "type": "dex", "chain_id": 1, "wallet_address": "0xabc",
     "prop_daily_drawdown_pct": 500.0},
    {"type": "dex", "chain_id": 1, "wallet_address": "0xabc"},
    {"name": 7, "type": "dex", "chain_id": 1, "wallet_address": "0xabc"},
])
def test_create_validation(pair, body):
    req(pair, "POST", "/api/accounts", seed.ADMIN_ID, json_body=body).assert_same()


@pytest.mark.covers(CREATE)
def test_create_no_body(pair):
    req(pair, "POST", "/api/accounts", seed.ADMIN_ID).assert_same()


# --- PUT /api/accounts/{id} ---------------------------------------------

@pytest.mark.covers(UPDATE)
def test_update_requires_auth(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}", json_body={"name": "X"}).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.OTHER_ID])
def test_update_requires_accounts_write(pair, user_id):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}", user_id,
        json_body={"name": "X"}).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_ok(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}", seed.ADMIN_ID,
        json_body={"name": "Renamed"},
        tables=ACCOUNTS, ignore={"created_at", "updated_at"},
        ignore_columns=("updated_at",)).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_api_key_masked(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}", seed.ADMIN_ID,
        json_body={"api_key_name": "organizations/123/keys/abcdefg12345"},
        tables=ACCOUNTS, ignore={"created_at", "updated_at"},
        ignore_columns=("updated_at", "api_key_name", "api_private_key",
                        "wallet_private_key")).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("account_id", [seed.USER_ACCOUNT, 999, "x"])
def test_update_not_owned_or_bad_id(pair, account_id):
    req(pair, "PUT", f"/api/accounts/{account_id}", seed.ADMIN_ID,
        json_body={"name": "X"}).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("body", [
    {"prop_firm": "acme"},
    {"prop_firm_config": {"bogus": 1}},
    {"prop_total_drawdown_pct": 500.0},
    {"speculative_allocation_pct": 150.0},
])
def test_update_validation(pair, body):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}", seed.ADMIN_ID,
        json_body=body).assert_same()


# --- DELETE /api/accounts/{id} ------------------------------------------

@pytest.mark.covers(DELETE)
def test_delete_requires_auth(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.ADMIN_ACCOUNT}",
        params={"confirm": "true"}).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_requires_accounts_write(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.INACTIVE_ACCOUNT}", seed.USER_ID,
        params={"confirm": "true"}).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_needs_confirm(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.ADMIN_ACCOUNT}", seed.ADMIN_ID).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_bad_confirm(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.ADMIN_ACCOUNT}", seed.ADMIN_ID,
        params={"confirm": "maybe"}).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_linked_bots(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.ADMIN_ACCOUNT}", seed.ADMIN_ID,
        params={"confirm": "true"}).assert_same()


@pytest.mark.covers(DELETE)
@pytest.mark.parametrize("account_id", [seed.USER_ACCOUNT, 999, "x"])
def test_delete_not_owned_or_bad_id(pair, account_id):
    req(pair, "DELETE", f"/api/accounts/{account_id}", seed.ADMIN_ID,
        params={"confirm": "true"}).assert_same()


# --- PUT auto-buy settings -----------------------------------------------

@pytest.mark.covers(AUTO_BUY_PUT)
def test_auto_buy_put_requires_auth(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/auto-buy-settings",
        json_body={"enabled": True}).assert_same()


@pytest.mark.covers(AUTO_BUY_PUT)
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.OTHER_ID])
def test_auto_buy_put_requires_accounts_write(pair, user_id):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/auto-buy-settings", user_id,
        json_body={"enabled": True}).assert_same()


@pytest.mark.covers(AUTO_BUY_PUT)
def test_auto_buy_put_ok(pair):
    # updated_at is ORM onupdate noise (wall-clock on both sides): masked.
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/auto-buy-settings",
        seed.ADMIN_ID,
        json_body={"enabled": True, "check_interval_minutes": 15, "order_type": "limit",
                   "usd_enabled": True, "usd_min": 25.0},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()


@pytest.mark.covers(AUTO_BUY_PUT)
@pytest.mark.parametrize("account_id", [seed.USER_ACCOUNT, 999, "x"])
def test_auto_buy_put_not_owned_or_bad_id(pair, account_id):
    req(pair, "PUT", f"/api/accounts/{account_id}/auto-buy-settings", seed.ADMIN_ID,
        json_body={"enabled": True}).assert_same()


# --- PUT rebalance settings -----------------------------------------------

@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_requires_auth(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        json_body={"enabled": True}).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_requires_accounts_write(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/rebalance-settings",
        seed.USER_ID, json_body={"enabled": True}).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_ok(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID,
        json_body={"enabled": True, "target_usd_pct": 40.0, "target_btc_pct": 30.0,
                   "target_eth_pct": 30.0, "target_usdc_pct": 0.0, "target_usdt_pct": 0.0,
                   "drift_threshold_pct": 3.0, "min_balance_usd": 5.0},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_disable(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID, json_body={"enabled": False},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_bad_sum(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID,
        json_body={"enabled": True, "target_usd_pct": 90.0, "target_btc_pct": 30.0,
                   "target_eth_pct": 30.0}).assert_same()


@pytest.mark.covers(REBAL_PUT)
@pytest.mark.parametrize("body", [
    {"drift_threshold_pct": 50.0},
    {"check_interval_minutes": 5},
    {"min_trade_pct": 50.0},
    {"target_btc_pct": 500.0},
    {"drift_over_pct": 500.0},
    {"drift_under_pct": -1.0},
    {"clear_drift_over_pct": None},
])
def test_rebalance_put_bounds(pair, body):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID, json_body=body).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_drift_over_under(pair):
    # Asymmetric overrides are stored verbatim; effective falls back to the
    # threshold (6.0 here) only for the side left null.
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID,
        json_body={"drift_threshold_pct": 6.0, "drift_over_pct": 8.0},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()
    body = req(pair, "GET", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
               seed.ADMIN_ID).assert_same().py.json
    assert body["drift_threshold_pct"] == 6.0
    assert body["drift_over_pct"] == 8.0
    assert body["drift_under_pct"] is None
    assert body["drift_over_effective"] == 8.0
    assert body["drift_under_effective"] == 6.0


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_drift_clear(pair):
    # A clear flag wins over a same-request value and resets to NULL;
    # effective then falls back to the threshold.
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID,
        json_body={"drift_threshold_pct": 6.0, "drift_over_pct": 8.0,
                   "drift_under_pct": 2.0},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID,
        json_body={"drift_over_pct": 9.0, "clear_drift_over_pct": True},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()
    body = req(pair, "GET", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
               seed.ADMIN_ID).assert_same().py.json
    assert body["drift_over_pct"] is None
    assert body["drift_under_pct"] == 2.0
    assert body["drift_over_effective"] == 6.0
    assert body["drift_under_effective"] == 2.0


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_get_drift_nulls(pair):
    # Seeded accounts carry NULL over/under: raw nulls, effective 5.0.
    body = req(pair, "GET", f"/api/accounts/{seed.ADMIN_ACCOUNT}/rebalance-settings",
               seed.ADMIN_ID).assert_same().py.json
    assert body["drift_over_pct"] is None
    assert body["drift_under_pct"] is None
    assert body["drift_over_effective"] == 5.0
    assert body["drift_under_effective"] == 5.0


@pytest.mark.covers(REBAL_PUT)
def test_rebalance_put_foreign(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/rebalance-settings",
        seed.ADMIN_ID, json_body={"enabled": True}).assert_same()


# --- PUT dust-sweep settings -----------------------------------------------

@pytest.mark.covers(DUST_PUT)
def test_dust_put_requires_auth(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/dust-sweep-settings",
        json_body={"enabled": True}).assert_same()


@pytest.mark.covers(DUST_PUT)
def test_dust_put_requires_accounts_write(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/dust-sweep-settings",
        seed.USER_ID, json_body={"enabled": True}).assert_same()


@pytest.mark.covers(DUST_PUT)
def test_dust_put_ok(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/dust-sweep-settings",
        seed.ADMIN_ID, json_body={"enabled": True, "threshold_usd": 10.0},
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()


@pytest.mark.covers(DUST_PUT)
def test_dust_put_bad_threshold(pair):
    req(pair, "PUT", f"/api/accounts/{seed.ADMIN_ACCOUNT}/dust-sweep-settings",
        seed.ADMIN_ID, json_body={"threshold_usd": 0.5}).assert_same()


@pytest.mark.covers(DUST_PUT)
def test_dust_put_foreign(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/dust-sweep-settings",
        seed.ADMIN_ID, json_body={"enabled": True}).assert_same()


# --- POST set-default ------------------------------------------------------

@pytest.mark.covers(SET_DEFAULT)
def test_set_default_requires_auth(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/set-default").assert_same()


@pytest.mark.covers(SET_DEFAULT)
def test_set_default_requires_accounts_write(pair):
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/set-default",
        seed.USER_ID).assert_same()


@pytest.mark.covers(SET_DEFAULT)
def test_set_default_ok(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/set-default", seed.ADMIN_ID,
        tables=ACCOUNTS, ignore_columns=("updated_at",)).assert_same()


@pytest.mark.covers(SET_DEFAULT)
@pytest.mark.parametrize("account_id", [seed.USER_ACCOUNT, 999, "x"])
def test_set_default_not_owned_or_bad_id(pair, account_id):
    req(pair, "POST", f"/api/accounts/{account_id}/set-default",
        seed.ADMIN_ID).assert_same()


# --- POST dismiss ------------------------------------------------------------

def _dismiss_token(user_id, account_id):
    from app.services.speculative.speculative_calibration_token import (
        create_dismiss_token,
    )
    return create_dismiss_token(user_id=user_id, account_id=account_id)


@pytest.mark.covers(DISMISS)
def test_dismiss_requires_auth(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-calibration/dismiss",
        params={"dismiss_token": _dismiss_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT)}).assert_same()


@pytest.mark.covers(DISMISS)
def test_dismiss_requires_accounts_write(pair):
    # USER owns account 1 but lacks accounts:write: 403 before any DB work.
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/speculative-calibration/dismiss",
        seed.USER_ID,
        params={"dismiss_token": _dismiss_token(seed.USER_ID, seed.USER_ACCOUNT)}).assert_same()


@pytest.mark.covers(DISMISS)
def test_dismiss_ok(pair):
    # Real path needs accounts:write, so the admin/paper pair exercises it.
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-calibration/dismiss",
        seed.ADMIN_ID,
        params={"dismiss_token": _dismiss_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT)},
        tables=ACCOUNTS,
        ignore_columns=("speculative_calibration_last_alerted_at", "updated_at")).assert_same()


@pytest.mark.covers(DISMISS)
@pytest.mark.parametrize("token_user,token_acct", [
    (999, seed.ADMIN_ACCOUNT),
    (seed.ADMIN_ID, 999),
    (seed.USER_ID, seed.ADMIN_ACCOUNT),
])
def test_dismiss_bad_scope(pair, token_user, token_acct):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-calibration/dismiss",
        seed.ADMIN_ID,
        params={"dismiss_token": _dismiss_token(token_user, token_acct)}).assert_same()


@pytest.mark.covers(DISMISS)
def test_dismiss_garbage_token(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-calibration/dismiss",
        seed.ADMIN_ID, params={"dismiss_token": "not-a-jwt"}).assert_same()


@pytest.mark.covers(DISMISS)
def test_dismiss_missing_token(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-calibration/dismiss",
        seed.ADMIN_ID).assert_same()


@pytest.mark.covers(DISMISS)
def test_dismiss_foreign_account(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-calibration/dismiss",
        seed.ADMIN_ID,
        params={"dismiss_token": _dismiss_token(seed.ADMIN_ID, seed.USER_ACCOUNT)}).assert_same()


# --- POST apply-proposal -------------------------------------------------------

def _apply_token(user_id, account_id, proposal_id):
    from app.services.speculative.speculative_calibration_apply_token import (
        create_apply_proposal_token,
    )
    return create_apply_proposal_token(
        user_id=user_id, account_id=account_id, proposal_id=proposal_id)


@pytest.mark.covers(APPLY)
def test_apply_requires_auth(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        params={"apply_token": _apply_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT, 2),
                "proposal_id": "2"}).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_requires_accounts_write(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.USER_ACCOUNT}/speculative-weights/apply-proposal",
        seed.USER_ID,
        params={"apply_token": _apply_token(seed.USER_ID, seed.USER_ACCOUNT, 2),
                "proposal_id": "2"}).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_ok(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID,
        params={"apply_token": _apply_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT, 2),
                "proposal_id": "2"},
        tables=("trading.speculative_weights_proposals",),
        ignore_columns=("decided_at",)).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_already_decided(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID,
        params={"apply_token": _apply_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT, 1),
                "proposal_id": "1"}).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_token_mismatch(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID,
        params={"apply_token": _apply_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT, 2),
                "proposal_id": "1"}).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_unknown_proposal(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID,
        params={"apply_token": _apply_token(seed.ADMIN_ID, seed.ADMIN_ACCOUNT, 999),
                "proposal_id": "999"}).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_garbage_token(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID,
        params={"apply_token": "not-a-jwt", "proposal_id": "2"}).assert_same()


@pytest.mark.covers(APPLY)
@pytest.mark.parametrize("params", [
    None,
    {"proposal_id": "2"},
    {"apply_token": "x", "proposal_id": "x"},
])
def test_apply_bad_params(pair, params):
    req(pair, "POST",
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID, params=params).assert_same()


@pytest.mark.covers(APPLY)
def test_apply_foreign_account(pair):
    req(pair, "POST",
        f"/api/accounts/{seed.USER_ACCOUNT}/speculative-weights/apply-proposal",
        seed.ADMIN_ID,
        params={"apply_token": _apply_token(seed.ADMIN_ID, seed.USER_ACCOUNT, 2),
                "proposal_id": "2"}).assert_same()


# --- POST sharing/invite -------------------------------------------------------

INV_TABLES = ("auth.account_invitations", "auth.account_membership_events")
INV_IGNORE_COLS = ("token", "expires_at", "created_at")


@pytest.mark.covers(INVITE)
def test_invite_requires_auth(pair):
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invite",
        json_body={"email": "new@gmail.com", "role": "shadow"}).assert_same()


@pytest.mark.covers(INVITE)
def test_invite_shadow_forbidden(pair):
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invite",
        seed.OTHER_ID, json_body={"email": "new@gmail.com", "role": "shadow"}).assert_same()


@pytest.mark.covers(INVITE)
def test_invite_ok(pair):
    # NOTE: gmail.com — @parity.test is a reserved domain for EmailStr.
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invite",
        seed.USER_ID, json_body={"email": "newmember@gmail.com", "role": "shadow"},
        tables=INV_TABLES, ignore_columns=INV_IGNORE_COLS).assert_same()


# NOTE: the service-level 400s (self-invite, existing member, duplicate
# pending) are unreachable in this seed: every user's email is @parity.test,
# which EmailStr rejects before the service runs. These lock the 422s.
@pytest.mark.covers(INVITE)
@pytest.mark.parametrize("email", [
    "pending@parity.test",
    "user@parity.test",
    "other@parity.test",
])
def test_invite_reserved_domain(pair, email):
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invite",
        seed.USER_ID, json_body={"email": email, "role": "shadow"}).assert_same()


@pytest.mark.covers(INVITE)
@pytest.mark.parametrize("body", [
    {"email": "new2@gmail.com", "role": "admin"},
    {"email": "not-an-email", "role": "shadow"},
    {"email": "a@b", "role": "shadow"},
    {"role": "shadow"},
    {"email": "new2@gmail.com"},
])
def test_invite_validation(pair, body):
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invite",
        seed.USER_ID, json_body=body).assert_same()


@pytest.mark.covers(INVITE)
def test_invite_no_such_account(pair):
    req(pair, "POST", "/api/accounts/999/sharing/invite",
        seed.USER_ID, json_body={"email": "new@gmail.com", "role": "shadow"}).assert_same()


# --- PUT sharing/members/{uid} ---------------------------------------------------

MEM_TABLES = ("auth.account_memberships", "auth.account_membership_events")
MEM_IGNORE_COLS = ("created_at",)


@pytest.mark.covers(ROLE_PUT)
def test_role_put_requires_auth(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}",
        json_body={"role": "manager"}).assert_same()


@pytest.mark.covers(ROLE_PUT)
def test_role_put_shadow_forbidden(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}",
        seed.OTHER_ID, json_body={"role": "manager"}).assert_same()


@pytest.mark.covers(ROLE_PUT)
def test_role_put_ok(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}",
        seed.USER_ID, json_body={"role": "manager"},
        tables=MEM_TABLES, ignore_columns=MEM_IGNORE_COLS).assert_same()


@pytest.mark.covers(ROLE_PUT)
def test_role_put_unknown_member(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/999",
        seed.USER_ID, json_body={"role": "manager"}).assert_same()


@pytest.mark.covers(ROLE_PUT)
def test_role_put_bad_role(pair):
    req(pair, "PUT", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}",
        seed.USER_ID, json_body={"role": "admin"}).assert_same()


# --- DELETE sharing/members/{uid} --------------------------------------------------

@pytest.mark.covers(MEMBER_DEL)
def test_member_del_requires_auth(pair):
    req(pair, "DELETE",
        f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}").assert_same()


@pytest.mark.covers(MEMBER_DEL)
def test_member_del_owner_removes(pair):
    req(pair, "DELETE",
        f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}",
        seed.USER_ID, tables=MEM_TABLES, ignore_columns=MEM_IGNORE_COLS).assert_same()


@pytest.mark.covers(MEMBER_DEL)
def test_member_del_self_leave(pair):
    req(pair, "DELETE",
        f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.OTHER_ID}",
        seed.OTHER_ID, tables=MEM_TABLES, ignore_columns=MEM_IGNORE_COLS).assert_same()


@pytest.mark.covers(MEMBER_DEL)
def test_member_del_owner_protected(pair):
    req(pair, "DELETE",
        f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.USER_ID}",
        seed.ADMIN_ID).assert_same()


@pytest.mark.covers(MEMBER_DEL)
def test_member_del_shadow_cannot_remove_other(pair):
    req(pair, "DELETE",
        f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/{seed.EXPIRED_MEMBER_ID}",
        seed.OTHER_ID).assert_same()


@pytest.mark.covers(MEMBER_DEL)
def test_member_del_unknown(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/members/999",
        seed.USER_ID).assert_same()


# --- DELETE sharing/invitations/{iid} --------------------------------------------------

@pytest.mark.covers(INV_DEL)
def test_inv_del_requires_auth(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invitations/1").assert_same()


@pytest.mark.covers(INV_DEL)
def test_inv_del_ok(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invitations/1",
        seed.USER_ID, tables=INV_TABLES, ignore_columns=(*INV_IGNORE_COLS, "revoked_at")).assert_same()


@pytest.mark.covers(INV_DEL)
def test_inv_del_not_pending(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invitations/4",
        seed.USER_ID).assert_same()


@pytest.mark.covers(INV_DEL)
def test_inv_del_unknown(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invitations/999",
        seed.USER_ID).assert_same()


@pytest.mark.covers(INV_DEL)
def test_inv_del_wrong_account(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.ADMIN_ACCOUNT}/sharing/invitations/1",
        seed.ADMIN_ID).assert_same()


@pytest.mark.covers(INV_DEL)
def test_inv_del_shadow_forbidden(pair):
    req(pair, "DELETE", f"/api/accounts/{seed.USER_ACCOUNT}/sharing/invitations/1",
        seed.OTHER_ID).assert_same()


# --- POST reset-trade-history ----------------------------------------------------------
# Doubles as the account-scoping proof: purging account 2 must leave
# account 1's positions/trades (same user? no — different user) and
# account 1's rows intact, and vice versa.

RESET_TABLES = ("trading.positions", "trading.trades", "trading.pending_orders",
                "trading.order_history", "trading.signals", "trading.bots",
                "reporting.account_value_snapshots")
RESET_IGNORE_COLS = ("updated_at",)


@pytest.mark.covers(RESET)
def test_reset_requires_auth(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/reset-trade-history",
        json_body={"confirm": True}).assert_same()


@pytest.mark.covers(RESET)
def test_reset_requires_accounts_write(pair):
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/reset-trade-history",
        seed.USER_ID, json_body={"confirm": True}).assert_same()


@pytest.mark.covers(RESET)
def test_reset_needs_confirm(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/reset-trade-history",
        seed.ADMIN_ID, json_body={"confirm": False}).assert_same()


@pytest.mark.covers(RESET)
def test_reset_no_body(pair):
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/reset-trade-history",
        seed.ADMIN_ID).assert_same()


@pytest.mark.covers(RESET)
def test_reset_paper_account_scoped(pair):
    """Purge account 2 (admin paper): account 1 rows must survive on both sides."""
    req(pair, "POST", f"/api/accounts/{seed.ADMIN_ACCOUNT}/reset-trade-history",
        seed.ADMIN_ID, json_body={"confirm": True},
        tables=RESET_TABLES, ignore_columns=RESET_IGNORE_COLS).assert_same()


@pytest.mark.covers(RESET)
def test_reset_live_account_scoped(pair):
    """Purge account 1 is forbidden for admin (not owner/manager): 403, no bleed."""
    req(pair, "POST", f"/api/accounts/{seed.USER_ACCOUNT}/reset-trade-history",
        seed.ADMIN_ID, json_body={"confirm": True}).assert_same()


@pytest.mark.covers(RESET)
def test_reset_unknown_account(pair):
    req(pair, "POST", "/api/accounts/999/reset-trade-history",
        seed.ADMIN_ID, json_body={"confirm": True}).assert_same()
