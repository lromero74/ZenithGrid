"""Parity: PUT /api/accounts/{account_id}/blacklist-liquidation-settings served
by Rust — the write half of the pair whose GET is already ported.

Owner-only toggle (no superuser ownership bypass), accounts:write gate,
pydantic-shape 422s, and the ORM no-op semantics (updated_at moves only when
the value changes; masked in snapshots).
"""

import pytest

import seed

PUT = "PUT /api/accounts/{account_id}/blacklist-liquidation-settings"
ACCOUNTS = ("trading.accounts",)
ACCT_TS = ("created_at", "updated_at", "last_used_at")


def req(pair, path, user_id=None, **kw):
    token = seed.token(user_id) if user_id is not None else None
    return pair.call("PUT", path, token=token, **kw)


@pytest.mark.covers(PUT)
def test_put_ok(pair):
    r = req(
        pair,
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/blacklist-liquidation-settings",
        seed.ADMIN_ID,
        json_body={"auto_liquidate_blacklisted": True},
        tables=ACCOUNTS,
        ignore_columns=ACCT_TS,
    ).assert_same()
    assert r.py.json == {"auto_liquidate_blacklisted": True}


@pytest.mark.covers(PUT)
def test_put_requires_auth(pair):
    req(
        pair,
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/blacklist-liquidation-settings",
        json_body={"auto_liquidate_blacklisted": True},
    ).assert_same()


@pytest.mark.covers(PUT)
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.OTHER_ID])
def test_put_requires_accounts_write(pair, user_id):
    # USER owns USER_ACCOUNT but lacks the write permission; OTHER owns nothing.
    req(
        pair,
        f"/api/accounts/{seed.USER_ACCOUNT}/blacklist-liquidation-settings",
        user_id,
        json_body={"auto_liquidate_blacklisted": True},
    ).assert_same()


@pytest.mark.covers(PUT)
@pytest.mark.parametrize("account_id", [seed.USER_ACCOUNT, 999, "x"])
def test_put_not_owned_or_bad_id(pair, account_id):
    req(
        pair,
        f"/api/accounts/{account_id}/blacklist-liquidation-settings",
        seed.ADMIN_ID,
        json_body={"auto_liquidate_blacklisted": True},
    ).assert_same()


@pytest.mark.covers(PUT)
@pytest.mark.parametrize(
    "body",
    [{}, {"auto_liquidate_blacklisted": "yes"}, {"auto_liquidate_blacklisted": None}],
)
def test_put_bad_body(pair, body):
    req(
        pair,
        f"/api/accounts/{seed.ADMIN_ACCOUNT}/blacklist-liquidation-settings",
        seed.ADMIN_ID,
        json_body=body,
    ).assert_same()
