"""Parity: T-route-port-batch1 routes.

GET /api/accounts/{id}/blacklist-liquidation-settings
GET /api/positions/blacklisted/by-account
Both DB-only (no exchange, price or Redis). Scenarios: happy, empty,
other-account-of-same-user, other-user (must not see rows), inaccessible
account, bad id, unauthenticated.
"""

import pytest

import pgcluster
import seed

SETTINGS = "GET /api/accounts/{account_id}/blacklist-liquidation-settings"
BY_ACCOUNT = "GET /api/positions/blacklisted/by-account"

TABLES = ("trading.accounts", "trading.positions", "trading.blacklisted_coins")


def auth(user_id):
    return {"token": seed.token(user_id)}


def _pos(pid, account, user, product, status="open", direction="long"):
    return (
        "INSERT INTO trading.positions (id, bot_id, account_id, user_id, product_id, status, opened_at, "
        "direction, exchange_type, initial_quote_balance, max_quote_allowed, total_quote_spent, "
        "total_base_acquired, average_buy_price, closing_via_limit, entry_fees_quote, exit_fees_quote) VALUES "
        f"({pid}, {seed.USER_BOT}, {account}, {user}, '{product}', '{status}', '2026-09-05 10:00:00', "
        f"'{direction}', 'cex', 30.0, 30.0, 10.0, 1.0, 10.0, false, 0.0, 0.0);"
    )


def _coin(cid, user, symbol, reason, exchange="NULL"):
    uid = "NULL" if user is None else user
    reason_sql = "NULL" if reason is None else f"'{reason}'"
    ex = exchange if exchange == "NULL" else f"'{exchange}'"
    return (
        "INSERT INTO trading.blacklisted_coins (id, user_id, symbol, reason, created_at, exchange) VALUES "
        f"({cid}, {uid}, '{symbol}', {reason_sql}, '2026-09-01 00:00:00', {ex});"
    )


U, A = seed.USER_ID, seed.USER_ACCOUNT
# Positions that must / must not be reported for USER_ACCOUNT (owner USER_ID):
EXTRA = "".join([
    # eligible: global true blacklist (reason 'rug risk' seeded for DOGE)
    _pos(7001, A, U, "DOGE-USD"),
    # excluded: short, closed
    _pos(7002, A, U, "DOGE-USD", direction="short"),
    _pos(7003, A, U, "DOGE-USD", status="closed"),
    # eligible: user-specific true blacklist, NULL reason, and user [BLACKLISTED] beating a global [APPROVED]
    _pos(7004, A, U, "PEPE-USD"),
    _pos(7005, A, U, "NULLR-USD"),
    _pos(7006, A, U, "BONK-USD"),
    # not eligible: user [APPROVED] beats global blacklist; other user's row; binance-only row;
    # tradeable categories (existing seed: SOL [MEME] user row, ETH [APPROVED]); no row at all
    _pos(7007, A, U, "WIF-USD"),
    _pos(7008, A, U, "SHIB-USD"),
    _pos(7009, A, U, "FLOKI-USD"),
    _pos(7010, A, U, "SOL-USD"),
    _pos(7011, A, U, "ETH-USD"),
    _pos(7012, A, U, "NOROW-USD"),
    # same user, other account / different user's account: never reported for USER_ACCOUNT
    _pos(7013, seed.INACTIVE_ACCOUNT, U, "DOGE-USD"),
    _pos(7014, seed.ADMIN_ACCOUNT, seed.ADMIN_ID, "PEPE-USD"),
    _coin(7001, U, "PEPE", "scam"),
    _coin(7002, U, "NULLR", None),
    _coin(7003, None, "BONK", "[APPROVED] global"),
    _coin(7004, U, "BONK", "[BLACKLISTED] mine"),
    _coin(7005, None, "WIF", "rug"),
    _coin(7006, U, "WIF", "[APPROVED] mine"),
    _coin(7007, seed.OTHER_ID, "SHIB", "banned by other"),
    _coin(7008, None, "FLOKI", "banned on binance", "binance"),
    "UPDATE trading.accounts SET auto_liquidate_blacklisted = true WHERE id = " + str(A) + ";",
])


def call_seeded(pair, path, extra=EXTRA, **kw):
    """pair.call on databases that also carry ``extra`` SQL (reset hook, restored after)."""
    orig = pair.reset

    def reset():
        orig()
        pgcluster.psql(extra, pair.run_db)

    pair.reset = reset
    try:
        return pair.call("GET", path, tables=list(TABLES), **kw)
    finally:
        pair.reset = orig


def test_seeded_by_account_reports_only_eligible_open_longs(pair):
    """Sanity: the seeded scenario really exercises positive and negative rows."""
    r = call_seeded(pair, f"/api/positions/blacklisted/by-account?account_id={A}", **auth(U)).assert_same()  # 104 = base seed
    assert r.py.json == {"position_ids": [104, 7001, 7004, 7005, 7006]}
    assert r.rs.json == r.py.json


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


BY = f"/api/positions/blacklisted/by-account?account_id={A}"
ST = f"/api/accounts/{A}/blacklist-liquidation-settings"


@pytest.mark.covers(BY_ACCOUNT)
@pytest.mark.parametrize("who", [seed.USER_ID, seed.OTHER_ID, seed.EXPIRED_MEMBER_ID, seed.ADMIN_ID])
def test_seeded_by_account_per_caller(pair, who):
    # owner, active shadow member (owner-scoped blacklist applies), expired member (404), unrelated admin
    call_seeded(pair, BY, **auth(who)).assert_same()


@pytest.mark.covers(BY_ACCOUNT)
def test_seeded_by_account_other_accounts_not_bled(pair):
    call_seeded(pair, f"/api/positions/blacklisted/by-account?account_id={seed.INACTIVE_ACCOUNT}",
                **auth(U)).assert_same()
    call_seeded(pair, f"/api/positions/blacklisted/by-account?account_id={seed.ADMIN_ACCOUNT}",
                **auth(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(BY_ACCOUNT)
@pytest.mark.parametrize("query", ["", "?account_id=abc", "?account_id=999999", "?account_id=0", "?account_id=1.5"])
def test_by_account_bad_account_id(pair, query):
    pair.call("GET", "/api/positions/blacklisted/by-account" + query, **auth(U)).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_toggle_true_and_false(pair):
    r = call_seeded(pair, ST, **auth(U)).assert_same()
    assert r.py.json == {"auto_liquidate_blacklisted": True}
    call_seeded(pair, ST, extra=f"UPDATE trading.accounts SET auto_liquidate_blacklisted = false WHERE id = {A};",
                **auth(U)).assert_same()


@pytest.mark.covers(SETTINGS)
@pytest.mark.parametrize("who", [seed.OTHER_ID, seed.EXPIRED_MEMBER_ID, seed.ADMIN_ID])
def test_settings_member_expired_unrelated(pair, who):
    call_seeded(pair, ST, **auth(who)).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_missing_account_matches_python(pair):
    pair.call("GET", "/api/accounts/999999/blacklist-liquidation-settings", **auth(U)).assert_same()
