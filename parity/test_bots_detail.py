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
  (fully populated) rows via clone/copy/create responses.
"""

import pytest

import seed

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
    pair.call("GET", "/api/bots/", token=seed.token(user_id)).assert_same()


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
    pair.call("PUT", f"/api/bots/{seed.USER_BOT}",
              token=seed.token(seed.USER_ID),
              json_body=body).assert_same()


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
    pair.call("POST", f"/api/bots/{bot_id}/logs",
              token=seed.token(user_id),
              json_body={"thinking": "t", "decision": "d"}).assert_same()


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
    pair.call("POST", f"/api/bots/{bot_id}/scanner-logs",
              token=seed.token(user_id),
              json_body={"product_id": "ETH-USD", "scan_type": "s",
                         "decision": "d", "reason": "r"}).assert_same()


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
    pair.call("DELETE", f"/api/bots/{bot_id}/scanner-logs",
              token=seed.token(user_id)).assert_same()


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
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.USER_ID),
              json_body=body).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save_forbidden(pair):
    pair.call("PUT", "/api/bots/rebalancer", token=seed.token(seed.OTHER_ID),
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 100.0,
                         "bots": []}).assert_same()


@pytest.mark.covers(REBAL_PUT)
def test_rebalancer_save_requires_auth(pair):
    pair.call("PUT", "/api/bots/rebalancer",
              json_body={"account_id": seed.USER_ACCOUNT,
                         "base_currency": "USD", "max_total_pct": 100.0,
                         "bots": []}).assert_same()
