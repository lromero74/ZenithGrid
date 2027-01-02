"""Parity: bots detail routes (app/bot_routers/* under /api/bots).

Covers every unported /api/bots route: CRUD, control (start/stop/force-run /
cancel-all / sell-all), webhook tokens, clone/copy, stats, AI/scanner/
indicator logs, decision logs, validation, and the budget rebalancer.

Offline notes (parity blocks network, seed accounts carry no API keys):
- Bots are created stopped and stay stopped; start/stop only flip flags.
- Exchange-backed math degrades exactly like Python with no client
  (counts-only list, budget fallbacks, "No exchange client" 400s).
- Seed bots carry NULLs in non-nullable BotResponse columns, so Python's
  BotResponse validation fails and the unhandled-handler 500s; the port
  mirrors that 500. Full-shape BotResponse assertions use freshly created
  (fully populated) rows via clone/copy/create responses — except USER_BOT
  and ADMIN_BOT, whose rows seed.py backfills so list/detail/rebalancer
  routes assert genuine 200-shape parity (a both-sides-500 assert_same would
  pass vacuously and hide port gaps like T-rust-rebalancer-dynamic-max).
"""

import json
import socket
import subprocess
import time
from datetime import datetime, timezone

import pytest

import pgcluster
import seed
from harness import RBAC_GAP

LIST = "GET /api/bots/"
CREATE = "POST /api/bots/"
WORST = "POST /api/bots/get-worst-case-minimum"
REBAL_GET = "GET /api/bots/rebalancer"
REBAL_PUT = "PUT /api/bots/rebalancer"
VALIDATE = "POST /api/bots/validate-config"
GET_ONE = "GET /api/bots/{bot_id}"
UPDATE = "PUT /api/bots/{bot_id}"
DELETE = "DELETE /api/bots/{bot_id}"
CANCEL_ALL = "POST /api/bots/{bot_id}/cancel-all-positions"
CLONE = "POST /api/bots/{bot_id}/clone"
COPY_TO = "POST /api/bots/{bot_id}/copy-to-account"
DECISION = "GET /api/bots/{bot_id}/decision-logs"
FORCE = "POST /api/bots/{bot_id}/force-run"
IND = "GET /api/bots/{bot_id}/indicator-logs"
TELEMETRY = "GET /api/bots/{bot_id}/indicator-logs/scan-telemetry"
SUMMARY = "GET /api/bots/{bot_id}/indicator-logs/summary"
AI_POST = "POST /api/bots/{bot_id}/logs"
SCAN_DEL = "DELETE /api/bots/{bot_id}/scanner-logs"
SCAN_GET = "GET /api/bots/{bot_id}/scanner-logs"
SCAN_POST = "POST /api/bots/{bot_id}/scanner-logs"
SELL_ALL = "POST /api/bots/{bot_id}/sell-all-positions"
START = "POST /api/bots/{bot_id}/start"
STATS = "GET /api/bots/{bot_id}/stats"
STOP = "POST /api/bots/{bot_id}/stop"
WH_DEL = "DELETE /api/bots/{bot_id}/webhook-token"
WH_POST = "POST /api/bots/{bot_id}/webhook-token"

BOT_TABLES = ["trading.bots", "trading.bot_products"]
BOT_VOLATILE = ["trading.bots.created_at", "trading.bots.updated_at",
                "trading.bots.last_signal_check", "trading.bots.last_started_at",
                "trading.bots.webhook_token", "trading.bot_products.created_at"]
TS_IGNORE = {"created_at", "updated_at"}

# Wall-clock-derived list floats: identical math on both sides but
# seconds-apart runs, so exact equality is impossible. Ignored in
# assert_same wherever the list returns 200 with real enrichment; the
# stats-parity scenarios below pin them with approx bounds on both bodies.
STAT_IGNORE = {"*.calendar_days", "*.trades_per_day",
               "*.avg_daily_pnl_usd", "*.avg_daily_pnl_btc"}
STAT_CREATED = datetime(2026, 6, 1, 12, 0, 0)
STAT_EMPTY_CREATED = datetime(2026, 9, 2, 12, 0, 0)


def _by_id(body):
    return {b["id"]: b for b in body}


def valid_create(name="Parity Bot"):
    return {"name": name, "account_id": seed.USER_ACCOUNT,
            "strategy_type": "indicator_based", "strategy_config": {},
            "product_id": "ETH-USD", "product_ids": ["ETH-USD"]}


# ---------------------------------------------------------------------------
# GET /api/bots/ (list)
# ---------------------------------------------------------------------------

@pytest.mark.covers(LIST)
@pytest.mark.parametrize("params", [
    None,
    {"active_only": True},
    {"active_only": "false"},
    {"account_id": seed.USER_ACCOUNT},
    {"account_id": 999},
    {"projection_timeframe": "7d"},
    {"projection_timeframe": "bogus"},
    {"account_id": seed.USER_ACCOUNT, "active_only": True},
])
def test_list(pair, params):
    pair.call("GET", "/api/bots/", token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(LIST)
@pytest.mark.parametrize("params", [
    {"active_only": "maybe"},
    {"account_id": "x"},
])
def test_list_validation_errors(pair, params):
    pair.call("GET", "/api/bots/", token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(LIST)
@pytest.mark.parametrize("user_id", [seed.OTHER_ID, seed.EXPIRED_MEMBER_ID, seed.ADMIN_ID])
def test_list_other_users(pair, user_id):
    pair.call("GET", "/api/bots/", token=seed.token(user_id),
              ignore=STAT_IGNORE).assert_same()


@pytest.fixture
def linked_bots(pair, monkeypatch, request):
    reset = pair.reset
    group = "parity-linked-bots"
    sibling_id = 1010
    drift = request.param

    def reset_with_linked_bots():
        reset()
        pgcluster.psql(
            f"UPDATE trading.bots SET link_group_id = '{group}' WHERE id IN ({seed.USER_BOT}, {seed.ADMIN_BOT}); "
            "INSERT INTO trading.bots (id, user_id, account_id, name, description, strategy_type, "
            "strategy_config, product_id, product_ids, split_budget_across_pairs, budget_percentage, "
            "exchange_type, market_type, check_interval_seconds, bot_rebalancer_enabled, "
            "bot_rebalancer_target_pct, is_active, reserved_btc_balance, reserved_usd_balance, "
            "created_at, updated_at, link_group_id) "
            f"SELECT {sibling_id}, user_id, {seed.INACTIVE_ACCOUNT}, 'Linked sibling', description, strategy_type, "
            "strategy_config, product_id, product_ids, split_budget_across_pairs, budget_percentage, "
            "exchange_type, market_type, check_interval_seconds, bot_rebalancer_enabled, "
            "bot_rebalancer_target_pct, false, 0, 25, created_at, updated_at, link_group_id "
            f"FROM trading.bots WHERE id = {seed.USER_BOT}; "
            "INSERT INTO trading.bot_products (bot_id, product_id) VALUES "
            f"({seed.USER_BOT}, 'BTC-USD'), ({seed.USER_BOT}, 'ETH-USD'), "
            f"({sibling_id}, 'ETH-USD'), ({sibling_id}, 'BTC-USD');",
            pair.run_db,
        )
        if drift == "products":
            # Drift the sibling's SELECTED pair set (product_ids is the
            # authoritative set since v5.0.9; junction rows alone no longer
            # count as drift), keeping its junction rows in step.
            pgcluster.psql(
                f"UPDATE trading.bots SET product_ids = '[\"ETH-USD\", \"SOL-USD\"]' "
                f"WHERE id = {sibling_id}; "
                f"UPDATE trading.bot_products SET product_id = 'SOL-USD' "
                f"WHERE bot_id = {sibling_id} AND product_id = 'BTC-USD'",
                pair.run_db,
            )
        elif drift == "chain":
            pgcluster.psql(f"UPDATE trading.bots SET chain_id = 1 WHERE id = {sibling_id}", pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_linked_bots)
    return group, drift is None


@pytest.mark.covers(LIST, GET_ONE)
@pytest.mark.parametrize("linked_bots", [None, "products", "chain"], indirect=True,
                         ids=["in-sync", "product-drift", "chain-drift"])
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.OTHER_ID], ids=["owner", "shadow"])
def test_link_metadata_is_owner_scoped(pair, linked_bots, user_id):
    group, in_sync = linked_bots
    token = seed.token(user_id)
    listing = pair.call("GET", "/api/bots/", token=token, params={"account_id": seed.USER_ACCOUNT}).assert_same()
    detail = pair.call("GET", f"/api/bots/{seed.USER_BOT}", token=token).assert_same()
    assert listing.rs.status == detail.rs.status == 200
    assert list(_by_id(listing.rs.json)) == [seed.USER_BOT]
    for body in (listing.rs.json[0], detail.rs.json):
        assert body["link_group_id"] == group
        assert body["linked_account_ids"] == [seed.USER_ACCOUNT, seed.INACTIVE_ACCOUNT]
        assert body["in_sync"] is in_sync


@pytest.mark.covers(LIST)
def test_list_requires_auth(pair):
    pair.call("GET", "/api/bots/").assert_same()


# ---------------------------------------------------------------------------
# POST /api/bots/ (create)
# ---------------------------------------------------------------------------

@pytest.mark.covers(CREATE)
def test_create_happy(pair):
    pair.call("POST", "/api/bots/", token=seed.token(seed.USER_ID),
              json_body=valid_create(),
              tables=BOT_TABLES, ignore_columns=BOT_VOLATILE,
              ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CREATE)
def test_create_reveals_webhook_only_on_issuance(pair):
    body = valid_create("Hook Bot")
    body["webhook_enabled"] = True
    pair.call("POST", "/api/bots/", token=seed.token(seed.USER_ID),
              json_body=body,
              tables=BOT_TABLES, ignore_columns=BOT_VOLATILE,
              ignore=TS_IGNORE | {"webhook_token"}).assert_same()


@pytest.mark.covers(CREATE)
def test_create_admin_no_account(pair):
    body = valid_create("Admin Bot")
    del body["account_id"]
    pair.call("POST", "/api/bots/", token=seed.token(seed.ADMIN_ID),
              json_body=body,
              tables=BOT_TABLES, ignore_columns=BOT_VOLATILE,
              ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    {"name": "User DCA", "account_id": seed.USER_ACCOUNT,
     "strategy_type": "indicator_based", "strategy_config": {}},
    {"name": "Nope Bot", "strategy_type": "nope", "strategy_config": {}},
    {"name": "Mix Bot", "strategy_type": "indicator_based",
     "strategy_config": {}, "product_ids": ["ETH-USD", "ETH-BTC"]},
    {"name": "Cat Bot", "strategy_type": "indicator_based",
     "strategy_config": {"allowed_categories": ["APROVED"]}},
    {"name": "Bound Bot", "strategy_type": "indicator_based",
     "strategy_config": {"base_order_percentage": -5}},
    {"name": "Bi Bot", "account_id": seed.USER_ACCOUNT,
     "strategy_type": "indicator_based",
     "strategy_config": {"enable_bidirectional": True}},
    {"name": "Bi Sum Bot", "account_id": seed.USER_ACCOUNT,
     "strategy_type": "indicator_based",
     "strategy_config": {"enable_bidirectional": True,
                         "long_budget_percentage": 30.0,
                         "short_budget_percentage": 50.0}},
    {"name": "Grid Bot", "strategy_type": "grid_trading",
     "strategy_config": {"range_mode": "manual"}},
])
def test_create_rejections(pair, body):
    pair.call("POST", "/api/bots/", token=seed.token(seed.USER_ID),
              json_body=body).assert_same()


@pytest.mark.covers(CREATE)
def test_create_shadow_cannot_use_account(pair):
    pair.call("POST", "/api/bots/", token=seed.token(seed.OTHER_ID),
              json_body=valid_create("Shadow Bot")).assert_same()


@pytest.mark.covers(CREATE)
@pytest.mark.parametrize("body", [
    None,
    {},
    {"name": "x"},
    {"name": "x", "strategy_type": "indicator_based",
     "strategy_config": {}, "budget_percentage": -1},
    {"name": "x", "strategy_type": "indicator_based",
     "strategy_config": {}, "reserved_btc_balance": "lots"},
    {"name": "x", "strategy_type": "indicator_based",
     "strategy_config": {}, "product_ids": "ETH-USD"},
])
def test_create_validation_errors(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", "/api/bots/", token=seed.token(seed.USER_ID),
              **kw).assert_same()


@pytest.mark.covers(CREATE)
def test_create_requires_auth(pair):
    pair.call("POST", "/api/bots/", json_body=valid_create()).assert_same()


# ---------------------------------------------------------------------------
# GET /api/bots/{bot_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(GET_ONE)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.USER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.USER_BOT_NO_ACCOUNT),
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.EXPIRED_MEMBER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.ADMIN_BOT),
    (seed.ADMIN_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
])
def test_get_one(pair, user_id, bot_id):
    pair.call("GET", f"/api/bots/{bot_id}",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(GET_ONE)
@pytest.mark.parametrize("bot_id", ["abc", "1;DROP", "9999999999999999999999"])
def test_get_one_bad_id(pair, bot_id):
    pair.call("GET", f"/api/bots/{bot_id}",
              token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers(GET_ONE)
def test_get_one_requires_auth(pair):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}").assert_same()


# ---------------------------------------------------------------------------
# PUT /api/bots/{bot_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(UPDATE)
def test_update_writes_through(pair):
    pair.call("PUT", f"/api/bots/{seed.USER_BOT}",
              token=seed.token(seed.USER_ID),
              json_body={"description": "parity edit", "budget_percentage": 25.0},
              tables=BOT_TABLES,
              ignore_columns=BOT_VOLATILE,
              ignore={"updated_at"}).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("body", [
    {"name": "Orphan"},
    {"strategy_config": {"base_order_percentage": -5}},
    {"strategy_config": {"allowed_categories": ["NOPE"]}},
    {"product_ids": ["ETH-USD", "ETH-BTC"]},
    {"product_id": "ETH-BTC"},
])
def test_update_rejections(pair, body):
    # ignore updated_at: bodies that pass validation write on both sides
    # seconds apart, so exact equality is impossible (see BOT_VOLATILE note).
    pair.call("PUT", f"/api/bots/{seed.USER_BOT}",
              token=seed.token(seed.USER_ID),
              json_body=body, ignore={"updated_at"}).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("user_id,bot_id,body", [
    (seed.OTHER_ID, seed.USER_BOT, {"description": "x"}),
    (seed.USER_ID, 999, {"description": "x"}),
    (seed.USER_ID, seed.ADMIN_BOT, {"description": "x"}),
    (seed.ADMIN_ID, seed.USER_BOT, {"description": "x"}),
])
def test_update_access(pair, user_id, bot_id, body):
    pair.call("PUT", f"/api/bots/{bot_id}", token=seed.token(user_id),
              json_body=body).assert_same()


@pytest.mark.covers(UPDATE)
@pytest.mark.parametrize("body", [
    None,
    {"budget_percentage": -2},
    {"reserved_usd_balance": "many"},
])
def test_update_validation_errors(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("PUT", f"/api/bots/{seed.USER_BOT}",
              token=seed.token(seed.USER_ID), **kw).assert_same()


@pytest.mark.covers(UPDATE)
def test_update_requires_auth(pair):
    pair.call("PUT", f"/api/bots/{seed.USER_BOT}",
              json_body={"description": "x"}).assert_same()


# ---------------------------------------------------------------------------
# DELETE /api/bots/{bot_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(DELETE)
def test_delete_orphan(pair):
    pair.call("DELETE", f"/api/bots/{seed.USER_BOT_NO_ACCOUNT}",
              token=seed.token(seed.ADMIN_ID),
              tables=[*BOT_TABLES, "trading.positions"]).assert_same()


@pytest.mark.covers(DELETE)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.ADMIN_ID, seed.USER_BOT),
    (seed.USER_ID, seed.USER_BOT),
    (seed.OTHER_ID, seed.USER_BOT_NO_ACCOUNT),
    (seed.ADMIN_ID, 999),
])
def test_delete_guards(pair, user_id, bot_id):
    pair.call("DELETE", f"/api/bots/{bot_id}",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(DELETE)
def test_delete_requires_auth(pair):
    pair.call("DELETE", f"/api/bots/{seed.USER_BOT_NO_ACCOUNT}").assert_same()


# ---------------------------------------------------------------------------
# DELETE with deal-exchange history -> 409, before any side effect
# ---------------------------------------------------------------------------

EX_LENDER_BOT = 1020
EX_BORROWER_BOT = 1022
_EX_T0 = "2026-09-01 12:00:00"

_EX_BOT_COLUMNS = (
    "id, user_id, name, account_id, description, strategy_type, "
    "strategy_config, product_id, product_ids, split_budget_across_pairs, "
    "budget_percentage, exchange_type, market_type, check_interval_seconds, "
    "bot_rebalancer_enabled, bot_rebalancer_target_pct, is_active, "
    "reserved_btc_balance, reserved_usd_balance, created_at, updated_at"
)


def _ex_clone_bot_sql(new_id, name, target_pct, max_deals):
    return (
        f"INSERT INTO trading.bots ({_EX_BOT_COLUMNS}) "
        f"SELECT {new_id}, user_id, '{name}', account_id, description, "
        f"strategy_type, strategy_config, 'BTC-USD', '[\"BTC-USD\"]', "
        f"split_budget_across_pairs, budget_percentage, exchange_type, "
        f"market_type, check_interval_seconds, true, {target_pct}, false, "
        f"reserved_btc_balance, reserved_usd_balance, created_at, updated_at "
        f"FROM trading.bots WHERE id = {seed.ADMIN_BOT}; "
        f"UPDATE trading.bots SET strategy_config = "
        f"'{{\"max_concurrent_deals\": {max_deals}}}' WHERE id = {new_id}; "
        f"INSERT INTO trading.bot_products (bot_id, product_id) "
        f"VALUES ({new_id}, 'BTC-USD');"
    )


def _ex_history_sql(with_reversal):
    # The history lives on ADMIN-owned bots in the admin account: DELETE
    # requires the bots:delete permission (admin token) and the bot write
    # filter only reaches the caller's own bots, so user-owned clones
    # would stop at 403/404 before ever reaching the history guard.
    group = (
        "(SELECT id FROM trading.bot_rebalancer_groups "
        f"WHERE account_id = {seed.ADMIN_ACCOUNT} AND base_currency = 'USD')"
    )
    sql = (
        "INSERT INTO trading.bot_rebalancer_groups "
        "(account_id, base_currency, max_total_pct, "
        "overweight_tolerance_pct, enabled, deal_exchange_enabled) VALUES "
        f"({seed.ADMIN_ACCOUNT}, 'USD', 100.0, 5.0, true, true); "
        + _ex_clone_bot_sql(EX_LENDER_BOT, "Delete Guard Lender", 10.0, 5)
        + _ex_clone_bot_sql(EX_BORROWER_BOT, "Delete Guard Borrower", 40.0, 10)
        + "INSERT INTO trading.deal_exchange_events "
          "(id, account_id, group_id, cycle_key, kind, borrower_bot_id, "
          "borrower_points, dust_after, reverses_event_id, created_at) VALUES "
          f"(1, {seed.ADMIN_ACCOUNT}, {group}, 'c1', 'borrow', {EX_BORROWER_BOT}, "
          f"4, NULL, NULL, '{_EX_T0}'); "
          "INSERT INTO trading.deal_exchange_legs "
          "(id, event_id, lender_bot_id, slots, points, dust_spent, "
          "dust_created, created_at) VALUES "
          f"(1, 1, {EX_LENDER_BOT}, 2, 4, 0, 0, '{_EX_T0}');"
    )
    if with_reversal:
        sql += (
            "INSERT INTO trading.deal_exchange_events "
            "(id, account_id, group_id, cycle_key, kind, borrower_bot_id, "
            "borrower_points, dust_after, reverses_event_id, created_at) VALUES "
            f"(2, {seed.ADMIN_ACCOUNT}, {group}, 'c2', 'giveback_reversal', "
            f"{EX_BORROWER_BOT}, 4, NULL, 1, '{_EX_T0}'); "
            "INSERT INTO trading.deal_exchange_legs "
            "(id, event_id, lender_bot_id, slots, points, dust_spent, "
            "dust_created, created_at) VALUES "
            f"(2, 2, {EX_LENDER_BOT}, 2, 4, 0, 0, '{_EX_T0}');"
        )
    return sql


def _exchange_history_fixture(pair, monkeypatch, with_reversal):
    reset = pair.reset

    def reset_with_history():
        reset()
        pgcluster.psql(_ex_history_sql(with_reversal), pair.run_db)

    monkeypatch.setattr(pair, "reset", reset_with_history)
    return pair


@pytest.fixture
def exchange_borrow(pair, monkeypatch):
    """A live (unreversed) borrow: borrower 1022, lender 1020."""
    return _exchange_history_fixture(pair, monkeypatch, with_reversal=False)


@pytest.fixture
def exchange_borrow_reversed(pair, monkeypatch):
    """The same borrow fully given back — the ledger rows survive."""
    return _exchange_history_fixture(pair, monkeypatch, with_reversal=True)


@pytest.mark.covers(DELETE)
def test_delete_borrower_with_exchange_history_conflicts(exchange_borrow):
    pair = exchange_borrow
    result = pair.call("DELETE", f"/api/bots/{EX_BORROWER_BOT}",
                       token=seed.token(seed.ADMIN_ID), tables=BOT_TABLES)
    result.assert_same()
    assert result.py.status == 409


@pytest.mark.covers(DELETE)
def test_delete_lender_with_exchange_history_conflicts(exchange_borrow):
    pair = exchange_borrow
    result = pair.call("DELETE", f"/api/bots/{EX_LENDER_BOT}",
                       token=seed.token(seed.ADMIN_ID), tables=BOT_TABLES)
    result.assert_same()
    assert result.py.status == 409


@pytest.mark.covers(DELETE)
def test_delete_borrower_with_reversed_history_conflicts(exchange_borrow_reversed):
    pair = exchange_borrow_reversed
    result = pair.call("DELETE", f"/api/bots/{EX_BORROWER_BOT}",
                       token=seed.token(seed.ADMIN_ID), tables=BOT_TABLES)
    result.assert_same()
    assert result.py.status == 409


# ---------------------------------------------------------------------------
# POST /api/bots/{bot_id}/clone and copy-to-account
# ---------------------------------------------------------------------------

@pytest.mark.covers(CLONE)
def test_clone(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/clone",
              token=seed.token(seed.USER_ID),
              tables=BOT_TABLES, ignore_columns=BOT_VOLATILE,
              ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(CLONE)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
    (seed.USER_ID, seed.ADMIN_BOT),
])
def test_clone_access(pair, user_id, bot_id):
    pair.call("POST", f"/api/bots/{bot_id}/clone",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(CLONE)
def test_clone_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/clone").assert_same()


@pytest.mark.covers(COPY_TO)
def test_copy_to_account(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/copy-to-account",
              token=seed.token(seed.USER_ID),
              params={"target_account_id": seed.USER_ACCOUNT},
              tables=BOT_TABLES, ignore_columns=BOT_VOLATILE,
              ignore=TS_IGNORE).assert_same()


@pytest.mark.covers(COPY_TO)
@pytest.mark.parametrize("params", [
    {"target_account_id": 999},
    {"target_account_id": seed.ADMIN_ACCOUNT},
    {},
    {"target_account_id": "x"},
])
def test_copy_to_account_guards(pair, params):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/copy-to-account",
              token=seed.token(seed.USER_ID),
              params=params or None).assert_same()


@pytest.mark.covers(COPY_TO)
@pytest.mark.parametrize("user_id", [seed.OTHER_ID, seed.EXPIRED_MEMBER_ID])
def test_copy_to_account_access(pair, user_id):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/copy-to-account",
              token=seed.token(user_id),
              params={"target_account_id": seed.USER_ACCOUNT}).assert_same()


@pytest.mark.covers(COPY_TO)
def test_copy_to_account_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/copy-to-account",
              params={"target_account_id": seed.USER_ACCOUNT}).assert_same()


# ---------------------------------------------------------------------------
# GET /api/bots/{bot_id}/stats
# ---------------------------------------------------------------------------

@pytest.mark.covers(STATS)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.USER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.USER_BOT_NO_ACCOUNT),
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.EXPIRED_MEMBER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.ADMIN_BOT),
    (seed.ADMIN_ID, seed.ADMIN_BOT),
    (seed.USER_ID, 999),
])
def test_stats(pair, user_id, bot_id):
    pair.call("GET", f"/api/bots/{bot_id}/stats",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(STATS)
def test_stats_requires_auth(pair):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/stats").assert_same()


# ---------------------------------------------------------------------------
# start / stop / force-run
# ---------------------------------------------------------------------------

@pytest.mark.covers(START)
def test_start(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/start",
              token=seed.token(seed.USER_ID),
              tables=["trading.bots"],
              ignore_columns=BOT_VOLATILE).assert_same()


@pytest.mark.covers(START)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
    (seed.USER_ID, seed.ADMIN_BOT),
])
def test_start_access(pair, user_id, bot_id):
    pair.call("POST", f"/api/bots/{bot_id}/start",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(START)
def test_start_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/start").assert_same()


@pytest.mark.covers(STOP)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.USER_ID, seed.USER_BOT),
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
])
def test_stop(pair, user_id, bot_id):
    pair.call("POST", f"/api/bots/{bot_id}/stop",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(STOP)
def test_stop_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/stop").assert_same()


@pytest.mark.covers(FORCE)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.USER_ID, seed.USER_BOT),
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
])
def test_force_run(pair, user_id, bot_id):
    pair.call("POST", f"/api/bots/{bot_id}/force-run",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(FORCE)
def test_force_run_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/force-run").assert_same()


# ---------------------------------------------------------------------------
# cancel-all-positions / sell-all-positions
# ---------------------------------------------------------------------------

@pytest.mark.covers(CANCEL_ALL)
def test_cancel_all(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/cancel-all-positions",
              token=seed.token(seed.USER_ID),
              params={"confirm": "true"},
              tables=["trading.positions"],
              ignore_columns=["trading.positions.closed_at"]).assert_same()


@pytest.mark.covers(CANCEL_ALL)
@pytest.mark.parametrize("user_id,bot_id,params", [
    (seed.USER_ID, seed.USER_BOT, None),
    (seed.USER_ID, seed.USER_BOT, {"confirm": "false"}),
    (seed.USER_ID, seed.USER_BOT, {"confirm": "bogus"}),
    (seed.USER_ID, seed.USER_BOT_NO_ACCOUNT, {"confirm": "true"}),
    (seed.OTHER_ID, seed.USER_BOT, {"confirm": "true"}),
    (seed.USER_ID, 999, {"confirm": "true"}),
])
def test_cancel_all_guards(pair, user_id, bot_id, params):
    pair.call("POST", f"/api/bots/{bot_id}/cancel-all-positions",
              token=seed.token(user_id), params=params).assert_same()


@pytest.mark.covers(CANCEL_ALL)
def test_cancel_all_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/cancel-all-positions",
              params={"confirm": "true"}).assert_same()


@pytest.mark.covers(SELL_ALL)
@pytest.mark.parametrize("user_id,bot_id,params", [
    (seed.USER_ID, seed.USER_BOT, {"confirm": "true"}),
    (seed.USER_ID, seed.USER_BOT, None),
    (seed.USER_ID, seed.USER_BOT_NO_ACCOUNT, {"confirm": "true"}),
    (seed.OTHER_ID, seed.USER_BOT, {"confirm": "true"}),
    (seed.USER_ID, 999, {"confirm": "true"}),
    (seed.ADMIN_ID, seed.ADMIN_BOT, {"confirm": "true"}),
])
def test_sell_all(pair, user_id, bot_id, params):
    pair.call("POST", f"/api/bots/{bot_id}/sell-all-positions",
              token=seed.token(user_id), params=params).assert_same()


@pytest.mark.covers(SELL_ALL)
def test_sell_all_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/sell-all-positions",
              params={"confirm": "true"}).assert_same()


# ---------------------------------------------------------------------------
# webhook tokens
# ---------------------------------------------------------------------------

@pytest.mark.covers(WH_POST)
def test_webhook_regenerate(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/webhook-token",
              token=seed.token(seed.USER_ID),
              tables=["trading.bots"],
              ignore_columns=BOT_VOLATILE,
              ignore={"updated_at", "webhook_token"}).assert_same()


@pytest.mark.covers(WH_POST)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
])
def test_webhook_regenerate_access(pair, user_id, bot_id):
    pair.call("POST", f"/api/bots/{bot_id}/webhook-token",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(WH_DEL)
def test_webhook_revoke(pair):
    pair.call("DELETE", f"/api/bots/{seed.USER_BOT}/webhook-token",
              token=seed.token(seed.USER_ID),
              tables=["trading.bots"],
              ignore_columns=BOT_VOLATILE,
              ignore={"updated_at"}).assert_same()


@pytest.mark.covers(WH_DEL)
def test_webhook_revoke_missing(pair):
    pair.call("DELETE", f"/api/bots/{seed.USER_BOT_NO_ACCOUNT}/webhook-token",
              token=seed.token(seed.ADMIN_ID)).assert_same()


@pytest.mark.covers(WH_POST)
def test_webhook_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/webhook-token").assert_same()


@pytest.mark.covers(WH_DEL)
def test_webhook_delete_requires_auth(pair):
    pair.call("DELETE", f"/api/bots/{seed.USER_BOT}/webhook-token").assert_same()


# ---------------------------------------------------------------------------
# POST /api/bots/{bot_id}/logs (AI logs; GET covered by test_bot_logs.py)
# ---------------------------------------------------------------------------

@pytest.mark.covers(AI_POST)
def test_ai_log_create(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/logs",
              token=seed.token(seed.USER_ID),
              json_body={"thinking": "parity", "decision": "hold",
                         "confidence": 42.5, "current_price": 2500.0,
                         "position_status": "none",
                         "context": {"rsi": 41.2}},
              tables=["system.ai_bot_logs"],
              ignore_columns=["system.ai_bot_logs.timestamp"],
              ignore={"timestamp"}).assert_same()


@pytest.mark.covers(AI_POST)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
    (seed.USER_ID, seed.ADMIN_BOT),
])
def test_ai_log_create_access(pair, user_id, bot_id):
    res = pair.call("POST", f"/api/bots/{bot_id}/logs",
                    token=seed.token(user_id),
                    json_body={"thinking": "t", "decision": "d"})
    res.assert_same()


@pytest.mark.covers(AI_POST)
@pytest.mark.parametrize("body", [
    None,
    {},
    {"thinking": "t"},
    {"thinking": "t", "decision": "d", "confidence": "high"},
])
def test_ai_log_create_validation(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/logs",
              token=seed.token(seed.USER_ID), **kw).assert_same()


@pytest.mark.covers(AI_POST)
def test_ai_log_create_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/logs",
              json_body={"thinking": "t", "decision": "d"}).assert_same()


# ---------------------------------------------------------------------------
# decision logs
# ---------------------------------------------------------------------------

@pytest.mark.covers(DECISION)
@pytest.mark.parametrize("params", [
    None,
    {"limit": 2},
    {"product_id": "ETH-USD"},
    {"product_id": "BTC-USD"},
    {"since": "2026-09-02T00:00:00"},
    {"limit": 1, "offset": 3},
])
def test_decision_logs(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/decision-logs",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(DECISION)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.EXPIRED_MEMBER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.ADMIN_BOT),
    (seed.USER_ID, 999),
])
def test_decision_logs_access(pair, user_id, bot_id):
    pair.call("GET", f"/api/bots/{bot_id}/decision-logs",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(DECISION)
@pytest.mark.parametrize("params", [
    {"limit": 0},
    {"since": "yesterday"},
])
def test_decision_logs_validation(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/decision-logs",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(DECISION)
def test_decision_logs_requires_auth(pair):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/decision-logs").assert_same()


# ---------------------------------------------------------------------------
# indicator logs + summary + scan-telemetry
# ---------------------------------------------------------------------------

@pytest.mark.covers(IND)
@pytest.mark.parametrize("params", [
    None,
    {"limit": 10},
    {"product_id": "ETH-USD"},
    {"phase": "base_order"},
    {"conditions_met": "true"},
    {"since": "2026-09-01T00:00:00"},
])
def test_indicator_logs(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/indicator-logs",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(IND)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.ADMIN_BOT),
    (seed.USER_ID, 999),
])
def test_indicator_logs_access(pair, user_id, bot_id):
    pair.call("GET", f"/api/bots/{bot_id}/indicator-logs",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(IND)
@pytest.mark.parametrize("params", [
    {"limit": 0},
    {"conditions_met": "maybe"},
])
def test_indicator_logs_validation(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/indicator-logs",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(IND)
def test_indicator_logs_requires_auth(pair):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/indicator-logs").assert_same()


@pytest.mark.covers(SUMMARY)
@pytest.mark.parametrize("params", [
    None,
    {"product_id": "ETH-USD"},
    {"hours": 1},
])
def test_indicator_summary(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/indicator-logs/summary",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(SUMMARY)
def test_indicator_summary_access(pair):
    pair.call("GET", f"/api/bots/{seed.ADMIN_BOT}/indicator-logs/summary",
              token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers(TELEMETRY)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.USER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.USER_BOT_NO_ACCOUNT),
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, seed.ADMIN_BOT),
    (seed.USER_ID, 999),
])
def test_scan_telemetry(pair, user_id, bot_id):
    pair.call("GET", f"/api/bots/{bot_id}/indicator-logs/scan-telemetry",
              token=seed.token(user_id)).assert_same()


@pytest.mark.covers(TELEMETRY)
def test_scan_telemetry_requires_auth(pair):
    pair.call("GET",
              f"/api/bots/{seed.USER_BOT}/indicator-logs/scan-telemetry").assert_same()


# ---------------------------------------------------------------------------
# scanner logs
# ---------------------------------------------------------------------------

@pytest.mark.covers(SCAN_POST)
def test_scanner_log_create(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/scanner-logs",
              token=seed.token(seed.USER_ID),
              json_body={"product_id": "ETH-USD", "scan_type": "volume_check",
                         "decision": "passed", "reason": "parity",
                         "current_price": 2500.0, "volume_ratio": 1.5,
                         "pattern_data": {"v": [1, 2]}},
              tables=["system.scanner_logs"],
              ignore_columns=["system.scanner_logs.timestamp"],
              ignore={"timestamp"}).assert_same()


@pytest.mark.covers(SCAN_POST)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
])
def test_scanner_log_create_access(pair, user_id, bot_id):
    res = pair.call("POST", f"/api/bots/{bot_id}/scanner-logs",
                    token=seed.token(user_id),
                    json_body={"product_id": "ETH-USD", "scan_type": "s",
                               "decision": "d", "reason": "r"})
    res.assert_same()


@pytest.mark.covers(SCAN_POST)
@pytest.mark.parametrize("body", [
    None,
    {},
    {"product_id": "ETH-USD"},
])
def test_scanner_log_create_validation(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/scanner-logs",
              token=seed.token(seed.USER_ID), **kw).assert_same()


@pytest.mark.covers(SCAN_GET)
@pytest.mark.parametrize("params", [
    None,
    {"limit": 5},
    {"product_id": "ETH-USD"},
    {"scan_type": "volume_check"},
    {"decision": "passed"},
    {"since": "2026-09-01T00:00:00"},
])
def test_scanner_log_list(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/scanner-logs",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(SCAN_GET)
def test_scanner_log_list_access(pair):
    pair.call("GET", f"/api/bots/{seed.ADMIN_BOT}/scanner-logs",
              token=seed.token(seed.USER_ID)).assert_same()


@pytest.mark.covers(SCAN_GET)
@pytest.mark.parametrize("params", [
    {"limit": 0},
    {"since": "yesterday"},
])
def test_scanner_log_list_validation(pair, params):
    pair.call("GET", f"/api/bots/{seed.USER_BOT}/scanner-logs",
              token=seed.token(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(SCAN_DEL)
@pytest.mark.parametrize("params", [None, {"older_than_hours": 1}])
def test_scanner_log_clear(pair, params):
    pair.call("DELETE", f"/api/bots/{seed.USER_BOT}/scanner-logs",
              token=seed.token(seed.USER_ID),
              params=params,
              tables=["system.scanner_logs"]).assert_same()


@pytest.mark.covers(SCAN_DEL)
@pytest.mark.parametrize("user_id,bot_id", [
    (seed.OTHER_ID, seed.USER_BOT),
    (seed.USER_ID, 999),
])
def test_scanner_log_clear_access(pair, user_id, bot_id):
    res = pair.call("DELETE", f"/api/bots/{bot_id}/scanner-logs",
                    token=seed.token(user_id))
    res.assert_same()


@pytest.mark.covers(SCAN_POST)
def test_scanner_requires_auth(pair):
    pair.call("POST", f"/api/bots/{seed.USER_BOT}/scanner-logs",
              json_body={"product_id": "p", "scan_type": "s",
                         "decision": "d", "reason": "r"}).assert_same()


# ---------------------------------------------------------------------------
# validate-config / get-worst-case-minimum
# ---------------------------------------------------------------------------

@pytest.mark.covers(VALIDATE)
@pytest.mark.parametrize("user_id,body", [
    (seed.USER_ID, {"product_ids": ["ETH-USD"], "strategy_config": {}}),
    (seed.USER_ID, {"product_ids": ["ETH-USD"], "strategy_config": {},
                    "quote_balance": 100.0}),
    (seed.OTHER_ID, {"product_ids": ["ETH-USD"], "strategy_config": {}}),
    (seed.ADMIN_ID, {"product_ids": ["ETH-USD"], "strategy_config": {}}),
    (seed.ADMIN_ID, {"product_ids": ["ETH-USD"], "strategy_config": {},
                     "quote_balance": 100.0}),
])
def test_validate_config(pair, user_id, body):
    pair.call("POST", "/api/bots/validate-config",
              token=seed.token(user_id),
              json_body=body).assert_same()


@pytest.mark.covers(VALIDATE)
@pytest.mark.parametrize("body", [
    None,
    {},
    {"product_ids": [], "strategy_config": {}},
])
def test_validate_config_validation(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", "/api/bots/validate-config",
              token=seed.token(seed.USER_ID), **kw).assert_same()


@pytest.mark.covers(VALIDATE)
def test_validate_config_requires_auth(pair):
    pair.call("POST", "/api/bots/validate-config",
              json_body={"product_ids": ["ETH-USD"],
                         "strategy_config": {}}).assert_same()


@pytest.mark.covers(VALIDATE)
@pytest.mark.parametrize("strategy_config", [
    {"max_safety_orders": "three"},
    {"grace_safety_orders": "lots"},
    {"max_safety_orders": "3.5"},
    {"max_safety_orders": -1},
    {"grace_safety_orders": -2},
])
def test_validate_config_malformed_counts(pair, strategy_config):
    # Drift 06e62f7: malformed counts are a 400 naming
    # SO_PREVIEW_INVALID_CONFIG, never silently ignored. ADMIN owns the seed
    # paper account, so the request reaches the counts guard (USER_ID would
    # 400 on the missing client on both sides — a vacuous pass).
    result = pair.call("POST", "/api/bots/validate-config",
                       token=seed.token(seed.ADMIN_ID),
                       json_body={"product_ids": ["ETH-USD"],
                                  "strategy_config": strategy_config,
                                  "quote_balance": 100.0})
    result.assert_same()
    # Vacuity guard: Python must take the counts-400 path, not an earlier one.
    assert result.py.status == 400
    assert "SO_PREVIEW_INVALID_CONFIG" in json.dumps(result.py.json)


@pytest.mark.covers(WORST)
@pytest.mark.parametrize("user_id", [seed.USER_ID, seed.OTHER_ID, seed.ADMIN_ID])
def test_worst_case_minimum(pair, user_id):
    pair.call("POST", "/api/bots/get-worst-case-minimum",
              token=seed.token(user_id),
              json_body={"product_ids": ["ETH-USD", "BTC-USD"],
                         "strategy_config": {}}).assert_same()


@pytest.mark.covers(WORST)
def test_worst_case_minimum_requires_auth(pair):
    pair.call("POST", "/api/bots/get-worst-case-minimum",
              json_body={"product_ids": ["ETH-USD"],
                         "strategy_config": {}}).assert_same()


# ---------------------------------------------------------------------------
# rebalancer
# ---------------------------------------------------------------------------

@pytest.mark.covers(REBAL_GET)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.OTHER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.USER_ID, {"account_id": 999}),
    (seed.ADMIN_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.USER_ID, {}),
    (seed.USER_ID, {"account_id": "x"}),
])
def test_rebalancer_get(pair, user_id, params):
    pair.call("GET", "/api/bots/rebalancer", token=seed.token(user_id),
              params=params or None).assert_same()


@pytest.mark.covers(REBAL_GET)
def test_rebalancer_get_requires_auth(pair):
    pair.call("GET", "/api/bots/rebalancer",
              params={"account_id": seed.USER_ACCOUNT}).assert_same()


@pytest.mark.covers(REBAL_GET)
def test_rebalancer_get_serves_stored_dynamic_max(pair):
    # Seed stamps a computed pass status on the USD group (see seed.py):
    # both GETs must serve those stored values, not cold defaults.
    result = pair.call("GET", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
                       params={"account_id": seed.USER_ACCOUNT})
    result.assert_same()
    for side in (result.py.json, result.rs.json):
        groups = {g["base_currency"]: g for g in side}
        usd = groups["USD"]
        assert usd["effective_max_pct"] == pytest.approx(95.5)
        assert usd["stress"] == pytest.approx(0.25)
        assert usd["calm_streak"] == 2
        assert usd["dynamic_max_state"] == "tightening"


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save(pair):
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 100.0,
                         "bots": [{"bot_id": seed.USER_BOT, "enabled": True,
                                   "target_pct": 50.0}]},
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save_dynamic_max(pair):
    # Dynamic max fields (migration 109) must persist identically on both
    # backends — T-rust-rebalancer-dynamic-max: the Rust PUT used to drop
    # them, so a later Rust-served GET lost the toggle.
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 120.0,
                         "max_floor_pct": 50.0,
                         "dynamic_max_enabled": True,
                         "dynamic_max_suggest_only": False,
                         "bots": [{"bot_id": seed.USER_BOT, "enabled": True,
                                   "target_pct": 50.0}]},
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()
    # Fresh currency exercises the INSERT branch (dynamic columns written on
    # insert with model defaults for anything omitted).
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "EUR", "max_total_pct": 110.0,
                         "max_floor_pct": 60.0,
                         "dynamic_max_enabled": True,
                         "bots": [{"bot_id": seed.USER_BOT, "enabled": True,
                                   "target_pct": 40.0}]},
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save_deal_exchange(pair):
    # Deal-exchange flag (migration 121, Step 1f) must persist identically
    # on both backends — the Rust PUT used to drop it, so the (Rust-served)
    # GET always reported the group as off after a successful save.
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 100.0,
                         "deal_exchange_enabled": True,
                         "bots": [{"bot_id": seed.USER_BOT, "enabled": True,
                                   "target_pct": 50.0}]},
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()
    # Fresh currency exercises the INSERT branch (flag written on insert).
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "EUR", "max_total_pct": 110.0,
                         "deal_exchange_enabled": True,
                         "bots": [{"bot_id": seed.USER_BOT, "enabled": True,
                                   "target_pct": 40.0}]},
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()


@pytest.mark.covers(REBAL_PUT)
@pytest.mark.parametrize("body", [
    {"account_id": seed.USER_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 100.0, "max_floor_pct": 0,
     "bots": []},
    {"account_id": seed.USER_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 100.0, "max_floor_pct": 120.0,
     "bots": []},
    # Fresh currency exercises the INSERT branch floor validation.
    {"account_id": seed.USER_ACCOUNT, "base_currency": "EUR",
     "max_total_pct": 100.0, "max_floor_pct": 0,
     "bots": []},
])
def test_rebalancer_save_dynamic_max_rejections(pair, body):
    # Floor validation mirrors Python verbatim (range, then <= ceiling).
    # tables= proves atomicity parity: Python rolls rejected requests back,
    # so the Rust side must leave the tables untouched too.
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body=body,
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()


@pytest.mark.covers(REBAL_PUT)
@pytest.mark.parametrize("body", [
    {"account_id": seed.USER_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 100.0,
     "bots": [{"bot_id": seed.USER_BOT, "enabled": True,
               "target_pct": 90.0},
              {"bot_id": seed.USER_BOT_NO_ACCOUNT, "enabled": True,
               "target_pct": 20.0}]},
    {"account_id": seed.USER_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 0,
     "bots": []},
    {"account_id": seed.USER_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 100.0, "adaptive_intensity": "extreme",
     "bots": []},
    {"account_id": seed.USER_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 100.0,
     "bots": [{"bot_id": 999, "enabled": True, "target_pct": 10.0}]},
    {"account_id": seed.ADMIN_ACCOUNT, "base_currency": "USD",
     "max_total_pct": 100.0, "bots": []},
])
def test_rebalancer_save_rejections(pair, body):
    # tables= pins atomicity parity too: several of these bodies write the
    # group row before rejecting (400/403), and Python rolls that back.
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body=body,
              tables=["trading.bot_rebalancer_groups", "trading.bots"],
              ignore_columns=["trading.bot_rebalancer_groups.created_at",
                              *BOT_VOLATILE]).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save_forbidden(pair):
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.OTHER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 100.0,
                         "bots": []}).assert_rbac_gap(RBAC_GAP)


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save_requires_auth(pair):
    pair.call("PUT", "/api/bots/rebalancer",
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 100.0,
                         "bots": []}).assert_same()


# ---------------------------------------------------------------------------
# Bots stats parity (live-smoke stub closure)
#
# The Rust list/detail/stats/telemetry handlers used to return stub zeros
# (and null telemetry) where Python returns real data. These scenarios pin
# the real values. `seed.STAT_BOT` (aged, stored running seconds, mixed
# closed positions, reserved budget) rides the admin's paper account so the
# list takes the full-enrichment path offline; `seed.STAT_BOT_EMPTY` has no
# positions (neg-zero guard).
# ---------------------------------------------------------------------------

@pytest.mark.covers(LIST)
def test_list_stats_block_enriched(pair):
    r = pair.call("GET", "/api/bots/", token=seed.token(seed.ADMIN_ID),
                  ignore=STAT_IGNORE).assert_same()
    py = _by_id(r.py.json)
    rs = _by_id(r.rs.json)
    b = py[seed.STAT_BOT]
    # Vacuity guards: Python took the full-enrichment path (counts-only
    # would report bare zeros here).
    assert b["total_positions_count"] == 4
    assert b["open_positions_count"] == 1
    assert b["closed_positions_count"] == 3
    assert b["closed_today_count"] == 0
    assert b["total_pnl_usd"] == 13.0
    assert b["aggregate_running_days"] == 3.0
    assert b["win_rate"] == 50.0
    assert b["budget_utilization_percentage"] == 3.0
    assert b["insufficient_funds"] is False
    assert b["budget_data_available"] is True
    assert b["calendar_days"] > 100
    # Deterministic fields (exact on both sides via assert_same); pinned.
    assert rs[seed.STAT_BOT]["total_pnl_btc"] == b["total_pnl_btc"]
    assert b["total_pnl_btc"] == 5 / 61000 - 2 / 60800 + 10 / 60000
    assert rs[seed.STAT_BOT]["total_pnl_percentage"] == b["total_pnl_percentage"]
    assert b["total_pnl_percentage"] == 13 / 170 * 100
    assert rs[seed.STAT_BOT]["avg_daily_pnl_usd_active"] == b["avg_daily_pnl_usd_active"]
    assert b["avg_daily_pnl_usd_active"] == 13 / 3
    # The empty bot stays exactly zero (never -0.0; see the raw guard below).
    # Only its calendar days are wall-clock (no positions, never started).
    e = rs[seed.STAT_BOT_EMPTY]
    assert e["total_pnl_usd"] == 0.0 and e["total_pnl_btc"] == 0.0
    assert e["aggregate_running_days"] == 0.0
    assert e["trades_per_day"] == 0.0
    assert e["total_positions_count"] == 0
    # Wall-clock fields: approximate on both sides.
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    cal = (now - STAT_CREATED).total_seconds() / 86400
    empty_cal = (now - STAT_EMPTY_CREATED).total_seconds() / 86400
    for body in (r.py.json, r.rs.json):
        x = _by_id(body)[seed.STAT_BOT]
        assert x["calendar_days"] == pytest.approx(cal, abs=0.05)
        assert x["trades_per_day"] == pytest.approx(3 / cal, rel=0.02)
        assert x["avg_daily_pnl_usd"] == pytest.approx(13.0 / cal, rel=0.02)
        assert x["avg_daily_pnl_btc"] == pytest.approx(x["total_pnl_btc"] / cal, rel=0.02)
        assert _by_id(body)[seed.STAT_BOT_EMPTY]["calendar_days"] == pytest.approx(
            empty_cal, abs=0.05)
    # Python serializes zero floats as 0.0, never -0.0; the port must too.
    assert "-0.0" not in r.rs.body.decode()


@pytest.mark.covers(LIST)
def test_list_stats_timeframed(pair):
    r = pair.call("GET", "/api/bots/", token=seed.token(seed.ADMIN_ID),
                  params={"projection_timeframe": "7d"},
                  ignore={"*.calendar_days", "*.trades_per_day"}).assert_same()
    # All closes are older than 7d, so the recent window is empty (exact 0.0)
    # while all-time totals stay real: proves the timeframe was applied.
    b = _by_id(r.py.json)[seed.STAT_BOT]
    assert b["avg_daily_pnl_usd"] == 0.0
    assert b["avg_daily_pnl_btc"] == 0.0
    assert b["total_pnl_usd"] == 13.0
    assert b["avg_daily_pnl_usd_active"] == 0.0
    assert "-0.0" not in r.rs.body.decode()


@pytest.mark.covers(GET_ONE)
@pytest.mark.parametrize("bot_id", [seed.STAT_BOT, seed.STAT_BOT_EMPTY])
def test_get_one_stats_bare(pair, bot_id):
    # Python leaves detail unenriched (bare schema defaults); the port
    # mirrors the bare shape rather than inventing values.
    r = pair.call("GET", f"/api/bots/{bot_id}",
                  token=seed.token(seed.ADMIN_ID)).assert_same()
    assert r.py.json["aggregate_running_days"] == 0.0
    assert r.py.json["calendar_days"] == 0.0
    assert r.py.json["total_pnl_usd"] == 0.0
    assert "-0.0" not in r.rs.body.decode()


@pytest.mark.covers(STATS)
@pytest.mark.parametrize("bot_id", [seed.STAT_BOT, seed.STAT_BOT_EMPTY])
def test_stats_seeded(pair, bot_id):
    r = pair.call("GET", f"/api/bots/{bot_id}/stats",
                  token=seed.token(seed.ADMIN_ID)).assert_same()
    if bot_id == seed.STAT_BOT:
        # Vacuity guards: real DB-backed computation, not fallbacks.
        assert r.py.json["total_positions"] == 4
        assert r.py.json["open_positions"] == 1
        assert r.py.json["closed_positions"] == 3
        assert r.py.json["max_concurrent_deals"] == 2
        assert r.py.json["total_profit_quote"] == 13.0
        assert r.py.json["total_profit_btc"] == 13.0
        assert r.py.json["quote_currency"] == "USD"
        assert r.py.json["win_rate"] == 50.0
        assert r.py.json["insufficient_funds"] is False
        # Paper accounts resolve a real aggregate even in /stats (spent
        # fallback offline): the open 30.0 against the 1000.0 reserve.
        assert r.py.json["budget_utilization_percentage"] == 3.0
    else:
        assert r.py.json["total_positions"] == 0
        assert r.py.json["total_profit_quote"] == 0.0
    assert "-0.0" not in r.rs.body.decode()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def telemetry_redis():
    """Throwaway redis-server both backends read scan telemetry from."""
    import redis as redis_lib

    port = _free_port()
    proc = subprocess.Popen(
        ["redis-server", "--port", str(port), "--bind", "127.0.0.1",
         "--save", "", "--appendonly", "no", "--daemonize", "no"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"redis://127.0.0.1:{port}/0"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            if redis_lib.Redis.from_url(url, socket_timeout=1).ping():
                break
        except Exception:
            time.sleep(0.1)
    else:
        proc.terminate()
        raise RuntimeError("throwaway redis-server did not start")
    yield url
    proc.terminate()
    proc.wait(timeout=10)


@pytest.fixture(scope="module")
def telemetry_pair(telemetry_redis, database, py_app, rust_binary):
    """Pair whose backends both point at the throwaway redis.

    The session harness is hermetic (REDIS_URL unreachable on purpose), so
    telemetry would read null on both sides without this: a null-vs-null
    pass that diverges live. Here the payload is seeded through Python's
    own key helper, Python reads it via a patched client, and a second
    Rust server starts with REDIS_URL pointed at the same instance.
    """
    import redis.asyncio as aioredis

    import pgcluster
    from conftest import RUN_DB, SEED_DB
    from harness import Pair

    from app.services.bot_scan_telemetry import _telemetry_key
    import app.services.bot_scan_telemetry as tel_mod

    payload = {"account_id": seed.ADMIN_ACCOUNT, "bot_id": seed.STAT_BOT,
               "configured_pairs": 2, "eligible_pairs": 2, "selected_pairs": 1,
               "completed_pairs": 1, "timed_out_pairs": 0, "error_pairs": 0,
               "not_completed_pairs": 0, "deferred_pairs": 0,
               "started_at": "2026-09-20T10:00:00+00:00",
               "finished_at": "2026-09-20T10:05:00+00:00"}
    # Seed with a sync client (no event loop); serve reads through one async
    # client created lazily inside the pair's loop.
    import redis as redis_lib

    sync_client = redis_lib.Redis.from_url(telemetry_redis, decode_responses=True)
    sync_client.set(_telemetry_key(seed.ADMIN_ACCOUNT, seed.STAT_BOT), json.dumps(payload))
    sync_client.close()

    holder = {}
    orig_get_redis = tel_mod.get_redis

    async def fake_get_redis():
        if "client" not in holder:
            holder["client"] = aioredis.from_url(telemetry_redis, decode_responses=True)
        return holder["client"]

    tel_mod.get_redis = fake_get_redis

    import os

    import conftest as conftest_mod

    port = _free_port()
    env = {**os.environ, **conftest_mod.PARITY_ENV,
           "DATABASE_URL": pgcluster.url(RUN_DB),
           "REDIS_URL": telemetry_redis,
           "ZENITH_RS_PORT": str(port),
           "ZENITH_ENV_FILE": "/nonexistent/.env",
           "ZENITH_REPO_ROOT": str(conftest_mod.ROOT),
           "RUST_LOG": "warn"}
    proc = subprocess.Popen([str(rust_binary)], env=env)
    base = f"http://127.0.0.1:{port}"
    import httpx

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        proc.kill()
        raise RuntimeError("telemetry rust server did not become healthy")
    p = Pair(py_app, base, run_db=RUN_DB, seed_db=SEED_DB)
    yield p
    tel_mod.get_redis = orig_get_redis
    if "client" in holder:
        p.loop.run_until_complete(holder["client"].aclose())
    p.rust.close()
    p.loop.run_until_complete(p.loop.shutdown_asyncgens())
    p.loop.close()
    proc.terminate()
    proc.wait(timeout=10)


@pytest.mark.covers(TELEMETRY)
def test_scan_telemetry_present(telemetry_pair):
    r = telemetry_pair.call(
        "GET", f"/api/bots/{seed.STAT_BOT}/indicator-logs/scan-telemetry",
        token=seed.token(seed.ADMIN_ID)).assert_same()
    # Vacuity guards: the Redis payload came through (not a null-vs-null pass).
    assert r.py.json["configured_pairs"] == 2
    assert r.py.json["completed_pairs"] == 1
    assert r.py.json["finished_at"] == "2026-09-20T10:05:00+00:00"
    assert r.py.json["entry_engine"] == "rest"
    assert r.py.json["observation_engine"] is None
    assert r.py.json["position_engine"] == "rest"
    assert r.py.json["stream"] is None


@pytest.mark.covers(TELEMETRY)
def test_scan_telemetry_absent(telemetry_pair):
    # No payload seeded for the empty bot: null on both sides, even with a
    # working redis behind them.
    r = telemetry_pair.call(
        "GET", f"/api/bots/{seed.STAT_BOT_EMPTY}/indicator-logs/scan-telemetry",
        token=seed.token(seed.ADMIN_ID)).assert_same()
    assert r.py.json is None
    assert r.rs.json is None
