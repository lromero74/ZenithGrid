"""Parity: positions detail routes (app/position_routers/* under /api/positions).

Covers every unported /api/positions route: detail, trades, AI logs/opinions,
P&L timeseries, completed stats, realized PnL, actions (cancel,
force-close, settings, resize, add-funds, notes), limit-close flows, ticker,
slippage-check, execution-mode, and panic-sell.

GET /api/positions/page-summary moved to Rust (T-rust-account-reads-b) and is
covered in test_positions_page_summary.py.

Offline notes (parity blocks network, seed accounts carry no API keys):
- Exchange-backed reads/writes degrade exactly like Python with no client
  (503 "Could not create exchange client...").
- Paper-account happy paths that need a live price feed are not covered;
  validation/error paths are.
- Panic-sell cancel runs synchronously on both backends (Python's
  BackgroundTasks complete inside the ASGI request cycle), so the immediate
  response plus resulting DB state are compared.
"""

import pytest

import pgcluster
import seed

GET_ONE = "GET /api/positions/{position_id}"
TRADES = "GET /api/positions/{position_id}/trades"
AI_LOGS = "GET /api/positions/{position_id}/ai-logs"
AI_OPINION = "GET /api/positions/{position_id}/ai-opinion"
AI_OPINIONS = "GET /api/positions/ai-opinions"
PNL_TS = "GET /api/positions/pnl-timeseries"
STATS = "GET /api/positions/completed/stats"
REALIZED = "GET /api/positions/realized-pnl"
CANCEL = "POST /api/positions/{position_id}/cancel"
FORCE = "POST /api/positions/{position_id}/force-close"
SETTINGS = "PATCH /api/positions/{position_id}/settings"
RESIZE = "POST /api/positions/{position_id}/resize-budget"
RESIZE_ALL = "POST /api/positions/resize-all-budgets"
ADD_FUNDS = "POST /api/positions/{position_id}/add-funds"
NOTES = "PATCH /api/positions/{position_id}/notes"
LIMIT_CLOSE = "POST /api/positions/{position_id}/limit-close"
TICKER = "GET /api/positions/{position_id}/ticker"
SLIP = "GET /api/positions/{position_id}/slippage-check"
CANCEL_LIMIT = "POST /api/positions/{position_id}/cancel-limit-close"
EXEC_MODE = "POST /api/positions/{position_id}/execution-mode"
UPDATE_LIMIT = "POST /api/positions/{position_id}/update-limit-close"
PANIC = "POST /api/positions/panic-sell"
PANIC_MFA = "POST /api/positions/panic-sell-send-mfa"
PANIC_STATUS = "GET /api/positions/panic-sell-status/{task_id}"

POS_TABLES = ["trading.positions"]
POS_TRADE_TABLES = ["trading.positions", "trading.trades"]
POS_TS = {"closed_at", "created_at", "updated_at"}


def tok(uid):
    return seed.token(uid)


# ---------------------------------------------------------------------------
# GET /api/positions/{position_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(GET_ONE)
@pytest.mark.parametrize("pid", [101, 102, 103, 104, 106, 107])
def test_detail_user(pair, pid):
    pair.call("GET", f"/api/positions/{pid}", token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(GET_ONE)
def test_detail_exposes_tp_condition_armed(pair):
    """The UI take-profit glow reads this flag: armed (101) and unarmed (102)
    must both match Python, and the armed one must actually surface as true."""
    armed = pair.call("GET", "/api/positions/101", token=tok(seed.USER_ID))
    armed.assert_same()
    assert armed.rs.json["tp_condition_armed"] is True
    pair.call("GET", "/api/positions/102", token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(GET_ONE)
@pytest.mark.parametrize("uid,pid", [
    (seed.ADMIN_ID, 105),
    (seed.OTHER_ID, 101),     # shadow membership: readable
    (seed.OTHER_ID, 105),     # nothing shared -> 404
    (seed.ADMIN_ID, 101),     # not accessible -> 404
    (seed.USER_ID, 999),
    (seed.USER_ID, 10**20),   # huge id: no row, not a 422
])
def test_detail_access(pair, uid, pid):
    pair.call("GET", f"/api/positions/{pid}", token=tok(uid)).assert_same()


@pytest.mark.covers(GET_ONE)
@pytest.mark.parametrize("pid", ["x", "1.5", ""])
def test_detail_bad_id(pair, pid):
    pair.call("GET", f"/api/positions/{pid}", token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(GET_ONE)
def test_detail_requires_auth(pair):
    pair.call("GET", "/api/positions/101").assert_same()


# ---------------------------------------------------------------------------
# GET /api/positions/{position_id}/trades
# ---------------------------------------------------------------------------

@pytest.mark.covers(TRADES)
@pytest.mark.parametrize("pid", [101, 102, 103, 104])
def test_trades(pair, pid):
    pair.call("GET", f"/api/positions/{pid}/trades",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(TRADES)
@pytest.mark.parametrize("uid,pid", [
    (seed.OTHER_ID, 101),
    (seed.ADMIN_ID, 101),
    (seed.USER_ID, 999),
])
def test_trades_access(pair, uid, pid):
    pair.call("GET", f"/api/positions/{pid}/trades", token=tok(uid)).assert_same()


@pytest.mark.covers(TRADES)
def test_trades_requires_auth(pair):
    pair.call("GET", "/api/positions/101/trades").assert_same()


# ---------------------------------------------------------------------------
# GET /api/positions/{position_id}/ai-logs
# ---------------------------------------------------------------------------

@pytest.mark.covers(AI_LOGS)
@pytest.mark.parametrize("pid,params", [
    (101, None),
    (101, {"include_before_open": False}),
    (101, {"include_before_open": "false"}),
    (102, None),
    (104, None),
])
def test_ai_logs(pair, pid, params):
    pair.call("GET", f"/api/positions/{pid}/ai-logs", token=tok(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(AI_LOGS)
@pytest.mark.parametrize("params", [{"include_before_open": "bogus"}])
def test_ai_logs_validation(pair, params):
    pair.call("GET", "/api/positions/101/ai-logs", token=tok(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(AI_LOGS)
def test_ai_logs_not_found(pair):
    pair.call("GET", "/api/positions/999/ai-logs",
              token=tok(seed.USER_ID)).assert_same()


# ---------------------------------------------------------------------------
# GET /api/positions/{position_id}/ai-opinion + batch ai-opinions
# ---------------------------------------------------------------------------

@pytest.mark.covers(AI_OPINION)
@pytest.mark.parametrize("pid", [101, 103])
def test_ai_opinion_empty(pair, pid):
    pair.call("GET", f"/api/positions/{pid}/ai-opinion",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(AI_OPINION)
def test_ai_opinion_not_found(pair):
    pair.call("GET", "/api/positions/999/ai-opinion",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(AI_OPINIONS)
def test_ai_opinions_batch(pair):
    pair.call("GET", "/api/positions/ai-opinions", token=tok(seed.USER_ID),
              params=[("position_ids", "101"), ("position_ids", "102"),
                      ("position_ids", "101")]).assert_same()


@pytest.mark.covers(AI_OPINIONS)
def test_ai_opinions_drops_unauthorized(pair):
    pair.call("GET", "/api/positions/ai-opinions", token=tok(seed.USER_ID),
              params=[("position_ids", "101"), ("position_ids", "105"),
                      ("position_ids", "999")]).assert_same()


@pytest.mark.covers(AI_OPINIONS)
def test_ai_opinions_all_unauthorized(pair):
    pair.call("GET", "/api/positions/ai-opinions", token=tok(seed.OTHER_ID),
              params=[("position_ids", "105")]).assert_same()


@pytest.mark.covers(AI_OPINIONS)
@pytest.mark.parametrize("params", [
    None,
    [("position_ids", "x")],
    [("position_ids", "101"), ("position_ids", "y")],
])
def test_ai_opinions_validation(pair, params):
    pair.call("GET", "/api/positions/ai-opinions", token=tok(seed.USER_ID),
              params=params).assert_same()


@pytest.mark.covers(AI_OPINIONS)
def test_ai_opinions_too_many(pair):
    params = [("position_ids", str(i)) for i in range(1, 202)]
    pair.call("GET", "/api/positions/ai-opinions", token=tok(seed.USER_ID),
              params=params).assert_same()


# ---------------------------------------------------------------------------
# GET /api/positions/pnl-timeseries
# ---------------------------------------------------------------------------

@pytest.mark.covers(PNL_TS)
@pytest.mark.parametrize("uid,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.USER_ID, {"account_id": 999}),   # pinned foreign: empty shape
    (seed.OTHER_ID, None),                 # owns nothing: early shape
    (seed.ADMIN_ID, None),
])
def test_pnl_timeseries(pair, uid, params):
    pair.call("GET", "/api/positions/pnl-timeseries", token=tok(uid),
              params=params).assert_same()


@pytest.mark.covers(PNL_TS)
def test_pnl_timeseries_requires_auth(pair):
    pair.call("GET", "/api/positions/pnl-timeseries").assert_same()


# ---------------------------------------------------------------------------
# GET /api/positions/completed/stats
# ---------------------------------------------------------------------------

@pytest.mark.covers(STATS)
@pytest.mark.parametrize("uid,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.OTHER_ID, None),
    (seed.ADMIN_ID, None),
])
def test_completed_stats(pair, uid, params):
    pair.call("GET", "/api/positions/completed/stats", token=tok(uid),
              params=params).assert_same()


@pytest.mark.covers(STATS)
@pytest.mark.parametrize("params", [
    {"account_id": 999},
    {"account_id": seed.ADMIN_ACCOUNT},
])
def test_completed_stats_forbidden_pin(pair, params):
    pair.call("GET", "/api/positions/completed/stats", token=tok(seed.USER_ID),
              params=params).assert_same()


# ---------------------------------------------------------------------------
# GET /api/positions/realized-pnl
# ---------------------------------------------------------------------------

@pytest.mark.covers(REALIZED)
@pytest.mark.parametrize("uid,params", [
    (seed.USER_ID, None),
    (seed.USER_ID, {"account_id": seed.USER_ACCOUNT}),
    (seed.OTHER_ID, None),
    (seed.USER_ID, {"account_id": 999}),
])
def test_realized_pnl(pair, uid, params):
    pair.call("GET", "/api/positions/realized-pnl", token=tok(uid),
              params=params).assert_same()


@pytest.mark.covers(REALIZED)
def test_realized_pnl_by_pair_requires_account(pair):
    res = pair.call("GET", "/api/positions/realized-pnl", token=tok(seed.USER_ID),
                    params={"by_pair": 1})
    res.assert_same()
    assert res.py.status == 400
    assert res.py.json["detail"] == "account_id is required with by_pair=1"


@pytest.mark.covers(REALIZED)
def test_realized_pnl_by_pair(pair):
    res = pair.call("GET", "/api/positions/realized-pnl", token=tok(seed.USER_ID),
                    params={"account_id": seed.USER_ACCOUNT, "by_pair": 1})
    res.assert_same()
    body = res.py.json
    assert body["account_id"] == seed.USER_ACCOUNT
    assert body["enabled"] is True
    assert body["n"] == 2
    assert body["window_days"] == 30
    assert body["pairs"] == [
        {"product_id": "ETH-USD", "pnl_usd": -50.13, "rank": 1, "blocked": True},
        {"product_id": "BTC-USD", "pnl_usd": -5.0, "rank": 2, "blocked": True},
        {"product_id": "SOL-USD", "pnl_usd": -5.0, "rank": 3, "blocked": False},
        {"product_id": "XRP-USD", "pnl_usd": 0.0, "rank": 4, "blocked": False},
        {"product_id": "DOGE-USD", "pnl_usd": 20.46, "rank": 5, "blocked": False},
    ]


@pytest.mark.covers(REALIZED)
def test_realized_pnl_by_pair_no_config(pair):
    """No soft-block config row (admin account, only stale closes): disabled,
    n=0, empty pairs — nothing is ever blocked."""
    res = pair.call("GET", "/api/positions/realized-pnl", token=tok(seed.ADMIN_ID),
                    params={"account_id": seed.ADMIN_ACCOUNT, "by_pair": 1})
    res.assert_same()
    assert res.py.json == {
        "account_id": seed.ADMIN_ACCOUNT,
        "enabled": False,
        "n": 0,
        "window_days": 30,
        "pairs": [],
    }


# ---------------------------------------------------------------------------
# POST /api/positions/{position_id}/cancel
# ---------------------------------------------------------------------------

@pytest.mark.covers(CANCEL)
@pytest.mark.parametrize("pid", [101, 102, 106])
def test_cancel(pair, pid):
    pair.call("POST", f"/api/positions/{pid}/cancel", token=tok(seed.USER_ID),
              tables=POS_TABLES, ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(CANCEL)
@pytest.mark.parametrize("uid,pid", [
    (seed.USER_ID, 103),    # closed -> 400
    (seed.USER_ID, 999),
    (seed.OTHER_ID, 101),   # readable but not writable
    (seed.ADMIN_ID, 105),   # own open position
])
def test_cancel_access(pair, uid, pid):
    pair.call("POST", f"/api/positions/{pid}/cancel", token=tok(uid),
              tables=POS_TABLES, ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(CANCEL)
def test_cancel_requires_auth(pair):
    pair.call("POST", "/api/positions/101/cancel").assert_same()


# ---------------------------------------------------------------------------
# POST /api/positions/{position_id}/force-close
# ---------------------------------------------------------------------------

@pytest.mark.covers(FORCE)
@pytest.mark.parametrize("pid,params", [
    (101, None),
    (101, {"skip_slippage_guard": True}),
    (104, None),    # no bot -> 404 before exchange
    (103, None),    # closed -> 400
    (999, None),
])
def test_force_close(pair, pid, params):
    pair.call("POST", f"/api/positions/{pid}/force-close", token=tok(seed.USER_ID),
              params=params, tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(FORCE)
def test_force_close_bad_flag(pair):
    pair.call("POST", "/api/positions/101/force-close", token=tok(seed.USER_ID),
              params={"skip_slippage_guard": "bogus"}).assert_same()


# ---------------------------------------------------------------------------
# PATCH /api/positions/{position_id}/settings
# ---------------------------------------------------------------------------

@pytest.mark.covers(SETTINGS)
def test_settings_partial(pair):
    pair.call("PATCH", "/api/positions/101/settings", token=tok(seed.USER_ID),
              json_body={"take_profit_percentage": 3.5, "trailing_take_profit": True},
              tables=POS_TABLES, ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_resize_recommends_without_changing_the_budget(pair, monkeypatch):
    reset = pair.reset

    def reset_with_other_account_position():
        reset()
        pgcluster.psql(
            f"UPDATE trading.positions SET account_id = {seed.INACTIVE_ACCOUNT}, bot_id = NULL "
            f"WHERE id = 106 AND account_id = {seed.USER_ACCOUNT}", pair.run_db,
        )

    monkeypatch.setattr(pair, "reset", reset_with_other_account_position)
    result = pair.call(
        "PATCH", "/api/positions/102/settings", token=tok(seed.USER_ID),
        json_body={"max_safety_orders": 5}, tables=POS_TABLES, ignore_columns=POS_TS,
    ).assert_same()
    assert result.rs.json["budget_recommendation"] == {"old_budget": 200.0, "recommended_budget": 70.0}
    assert "budget_resized" not in result.rs.json
    positions = {row["id"]: row for row in result.rs_db["trading.positions"]}
    assert positions[102]["max_quote_allowed"] == 200.0
    assert positions[106]["account_id"] == seed.INACTIVE_ACCOUNT
    assert positions[106]["max_quote_allowed"] == 30.0
    assert positions[105]["account_id"] == seed.ADMIN_ACCOUNT
    assert positions[105]["max_quote_allowed"] == 500.0


@pytest.mark.covers(SETTINGS)
@pytest.mark.parametrize("uid,pid,body", [
    (seed.USER_ID, 101, {}),
    (seed.USER_ID, 103, {"take_profit_percentage": 1.0}),
    (seed.USER_ID, 999, {"take_profit_percentage": 1.0}),
    (seed.USER_ID, 101, {"take_profit_percentage": "x"}),
    (seed.USER_ID, 101, {"max_safety_orders": "many"}),
    (seed.USER_ID, 101, {"stop_loss_enabled": "maybe"}),
    (seed.OTHER_ID, 101, {"take_profit_percentage": 1.0}),
])
def test_settings_errors(pair, uid, pid, body):
    pair.call("PATCH", f"/api/positions/{pid}/settings", token=tok(uid),
              json_body=body, tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_add_grace(pair):
    pair.call("PATCH", "/api/positions/102/settings", token=tok(seed.USER_ID),
              json_body={"add_grace_orders": 2}, tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(SETTINGS)
@pytest.mark.parametrize("body", [
    {"add_grace_orders": 0},
    {"add_grace_orders": 2, "max_safety_orders": 6},
    {"add_grace_orders": 100},
])
def test_settings_add_grace_errors(pair, body):
    pair.call("PATCH", "/api/positions/102/settings", token=tok(seed.USER_ID),
              json_body=body, tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(SETTINGS)
def test_settings_no_body(pair):
    pair.call("PATCH", "/api/positions/101/settings",
              token=tok(seed.USER_ID)).assert_same()


# ---------------------------------------------------------------------------
# POST /api/positions/{position_id}/resize-budget + resize-all-budgets
# ---------------------------------------------------------------------------

@pytest.mark.covers(RESIZE)
@pytest.mark.parametrize("pid", [101, 102, 104, 103, 999])
def test_resize_budget(pair, pid):
    pair.call("POST", f"/api/positions/{pid}/resize-budget",
              token=tok(seed.USER_ID), tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(RESIZE_ALL)
@pytest.mark.parametrize("params", [
    None,
    {"account_id": seed.USER_ACCOUNT},
    {"account_id": 999},
    {"account_id": "x"},
])
def test_resize_all(pair, params):
    pair.call("POST", "/api/positions/resize-all-budgets", token=tok(seed.USER_ID),
              params=params, tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


# ---------------------------------------------------------------------------
# POST /api/positions/{position_id}/add-funds
# ---------------------------------------------------------------------------

@pytest.mark.covers(ADD_FUNDS)
@pytest.mark.parametrize("pid,body", [
    (101, {"btc_amount": 1000.0}),   # exceeds max -> 400
    (101, {"btc_amount": 1.0}),      # within max -> 503 no client
    (104, {"btc_amount": 1.0}),      # within max, no bot -> 503 first
    (103, {"btc_amount": 1.0}),      # closed -> 400
    (999, {"btc_amount": 1.0}),
])
def test_add_funds(pair, pid, body):
    pair.call("POST", f"/api/positions/{pid}/add-funds", token=tok(seed.USER_ID),
              json_body=body, tables=POS_TRADE_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(ADD_FUNDS)
@pytest.mark.parametrize("body", [{}, {"btc_amount": "lots"}, None])
def test_add_funds_validation(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", "/api/positions/101/add-funds", token=tok(seed.USER_ID),
              tables=POS_TRADE_TABLES, ignore_columns=POS_TS, **kw).assert_same()


# ---------------------------------------------------------------------------
# PATCH /api/positions/{position_id}/notes
# ---------------------------------------------------------------------------

@pytest.mark.covers(NOTES)
def test_notes(pair):
    pair.call("PATCH", "/api/positions/101/notes", token=tok(seed.USER_ID),
              json_body={"notes": "parity note <b>safe</b>"},
              tables=POS_TABLES, ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(NOTES)
@pytest.mark.parametrize("uid,pid,body", [
    (seed.USER_ID, 999, {"notes": "x"}),
    (seed.OTHER_ID, 101, {"notes": "x"}),
    (seed.USER_ID, 101, {}),
    (seed.USER_ID, 101, {"notes": 5}),
])
def test_notes_errors(pair, uid, pid, body):
    pair.call("PATCH", f"/api/positions/{pid}/notes", token=tok(uid),
              json_body=body, tables=POS_TABLES,
              ignore_columns=POS_TS).assert_same()


@pytest.mark.covers(NOTES)
def test_notes_no_body(pair):
    pair.call("PATCH", "/api/positions/101/notes",
              token=tok(seed.USER_ID)).assert_same()


# ---------------------------------------------------------------------------
# Limit-close flows
# ---------------------------------------------------------------------------

@pytest.mark.covers(LIMIT_CLOSE)
@pytest.mark.parametrize("pid,body", [
    (102, {"limit_price": 70000.0}),
    (102, {"limit_price": 70000.0, "time_in_force": "gtd"}),  # missing end_time
    (101, {"limit_price": 2600.0}),   # already closing
    (103, {"limit_price": 170.0}),    # closed
    (999, {"limit_price": 1.0}),
])
def test_limit_close(pair, pid, body):
    pair.call("POST", f"/api/positions/{pid}/limit-close", token=tok(seed.USER_ID),
              json_body=body, tables=["trading.positions", "trading.pending_orders"],
              ignore_columns=POS_TS | {"canceled_at"}).assert_same()


@pytest.mark.covers(LIMIT_CLOSE)
@pytest.mark.parametrize("body", [{}, {"limit_price": "high"}, None])
def test_limit_close_validation(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", "/api/positions/102/limit-close", token=tok(seed.USER_ID),
              tables=["trading.positions", "trading.pending_orders"],
              ignore_columns=POS_TS | {"canceled_at"}, **kw).assert_same()


@pytest.mark.covers(TICKER)
@pytest.mark.parametrize("pid", [101, 104, 103, 999])
def test_ticker(pair, pid):
    pair.call("GET", f"/api/positions/{pid}/ticker",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(SLIP)
@pytest.mark.parametrize("pid", [101, 103, 999])
def test_slippage(pair, pid):
    pair.call("GET", f"/api/positions/{pid}/slippage-check",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(CANCEL_LIMIT)
@pytest.mark.parametrize("pid", [101, 102, 999])
def test_cancel_limit_close(pair, pid):
    pair.call("POST", f"/api/positions/{pid}/cancel-limit-close",
              token=tok(seed.USER_ID),
              tables=["trading.positions", "trading.pending_orders"],
              ignore_columns=POS_TS | {"canceled_at"}).assert_same()


@pytest.mark.covers(EXEC_MODE)
@pytest.mark.parametrize("pid,body", [
    (101, {"mode": "market"}),        # clears resting limit-close
    (102, {"mode": "post_only_limit"}),
    (102, {"mode": None}),
    (102, {}),                        # absent mode clears override
    (101, {"mode": "bogus"}),
    (999, {"mode": "market"}),
])
def test_execution_mode(pair, pid, body):
    pair.call("POST", f"/api/positions/{pid}/execution-mode",
              token=tok(seed.USER_ID), json_body=body,
              tables=["trading.positions", "trading.pending_orders"],
              ignore_columns=POS_TS | {"canceled_at"}).assert_same()


@pytest.mark.covers(EXEC_MODE)
def test_execution_mode_no_body(pair):
    pair.call("POST", "/api/positions/101/execution-mode",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(UPDATE_LIMIT)
@pytest.mark.parametrize("pid,body", [
    (101, {"new_limit_price": 2700.0}),
    (102, {"new_limit_price": 2700.0}),   # no pending limit-close
    (999, {"new_limit_price": 2700.0}),
])
def test_update_limit_close(pair, pid, body):
    pair.call("POST", f"/api/positions/{pid}/update-limit-close",
              token=tok(seed.USER_ID), json_body=body,
              tables=["trading.positions", "trading.pending_orders"],
              ignore_columns=POS_TS | {"canceled_at"}).assert_same()


@pytest.mark.covers(UPDATE_LIMIT)
@pytest.mark.parametrize("body", [{}, {"new_limit_price": "high"}, None])
def test_update_limit_validation(pair, body):
    kw = {} if body is None else {"json_body": body}
    pair.call("POST", "/api/positions/101/update-limit-close",
              token=tok(seed.USER_ID),
              tables=["trading.positions", "trading.pending_orders"],
              ignore_columns=POS_TS | {"canceled_at"}, **kw).assert_same()


# ---------------------------------------------------------------------------
# Panic sell
# ---------------------------------------------------------------------------

@pytest.mark.covers(PANIC_MFA)
@pytest.mark.parametrize("uid", [seed.USER_ID, seed.ADMIN_ID])
def test_panic_send_mfa(pair, uid):
    pair.call("POST", "/api/positions/panic-sell-send-mfa",
              token=tok(uid)).assert_same()


@pytest.mark.covers(PANIC)
def test_panic_cancel(pair):
    pair.call("POST", "/api/positions/panic-sell", token=tok(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT, "action": "cancel",
                         "confirm": True},
              tables=["trading.bots", "trading.positions", "trading.accounts"],
              ignore_columns=POS_TS | {"updated_at", "created_at"},
              ignore={"task_id", "status_url",
                      "started_at", "completed_at"}).assert_same()


@pytest.mark.covers(PANIC)
def test_panic_sell_no_client(pair):
    pair.call("POST", "/api/positions/panic-sell", token=tok(seed.USER_ID),
              json_body={"account_id": seed.USER_ACCOUNT, "action": "sell",
                         "confirm": True},
              tables=["trading.bots", "trading.positions", "trading.accounts"],
              ignore_columns=POS_TS | {"updated_at", "created_at"},
              ignore={"task_id", "status_url", "conversion_task_id",
                      "conversion_status_url", "started_at",
                      "completed_at"}).assert_same()


@pytest.mark.covers(PANIC)
@pytest.mark.parametrize("body", [
    {"account_id": seed.USER_ACCOUNT, "action": "cancel"},  # confirm false
    {"account_id": seed.USER_ACCOUNT, "action": "cancel", "confirm": True,
     "target_currency": "DOGE"},
    {"account_id": 999, "action": "cancel", "confirm": True},
    {"account_id": seed.ADMIN_ACCOUNT, "action": "cancel", "confirm": True},
    {"action": "cancel", "confirm": True},
    {"account_id": seed.USER_ACCOUNT, "action": "nuke", "confirm": True},
    {"account_id": seed.USER_ACCOUNT, "action": "cancel", "confirm": "yes"},
    {"account_id": "x", "action": "cancel", "confirm": True},
])
def test_panic_validation(pair, body):
    pair.call("POST", "/api/positions/panic-sell", token=tok(seed.USER_ID),
              json_body=body,
              tables=["trading.bots", "trading.positions", "trading.accounts"],
              ignore_columns=POS_TS | {"updated_at", "created_at"},
              ignore={"task_id", "status_url", "started_at",
                      "completed_at"}).assert_same()


@pytest.mark.covers(PANIC)
def test_panic_no_body(pair):
    pair.call("POST", "/api/positions/panic-sell",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(PANIC_STATUS)
def test_panic_status_unknown(pair):
    pair.call("GET", "/api/positions/panic-sell-status/does-not-exist",
              token=tok(seed.USER_ID)).assert_same()


@pytest.mark.covers(PANIC_STATUS)
def test_panic_status_requires_auth(pair):
    pair.call("GET", "/api/positions/panic-sell-status/does-not-exist").assert_same()
