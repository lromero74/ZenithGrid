"""Differential parity for the scattered batch.

Ported live-routable: GET /api/trades (pure DB listing scoped to the
caller's accessible accounts, ORDER BY timestamp DESC).

Stays python-side (PYTHON_ONLY in parity/ledger.py, no covers() mark):
- POST /api/automation/rules/{rule_id}/test — evaluate_rule executes live
  actions (sell_all_positions / cancel_open_orders) through a signed
  exchange client and mutates rule state.
- POST /api/blacklist/ai-review — run_weekly_review via the AI provider.
- POST /api/reports/preview — full synchronous generation pipeline
  (market data, HTML render, PDF, AI summary, email).
- POST /api/monitor/start|stop — in-process MultiBotMonitor singleton.
- POST /api/trading/market-sell — submits a real market order.
- POST /api/webhooks/tradingview — live exchange client + trading engine,
  plus process-local rate-limit state.
- WS /ws — in-process websocket manager.
- GET /{full_path:path} — serves frontend dist files from disk.
"""

import pytest

import seed

TRADES = "GET /api/trades"


def call(pair, path, user_id, params=None):
    return pair.call("GET", path, token=seed.token(user_id), params=params)


@pytest.mark.covers(TRADES)
@pytest.mark.parametrize("user_id,params", [
    (seed.USER_ID, None),                       # acct 1: 5 trades, ts DESC (id order differs)
    (seed.ADMIN_ID, None),                      # acct 2 only: trade 6
    (seed.OTHER_ID, None),                      # shadow on acct 1: same as user
    (seed.EXPIRED_MEMBER_ID, None),             # expired membership -> []
    (seed.USER_ID, {"limit": 2}),               # newest two first
    (seed.USER_ID, {"limit": 1}),
    (seed.USER_ID, {"limit": 1000}),
    (seed.USER_ID, {"limit": 0}),               # 422 both sides
    (seed.USER_ID, {"limit": 1001}),            # 422 both sides
    (seed.USER_ID, {"limit": "x"}),             # 422 both sides
])
def test_trades(pair, user_id, params):
    call(pair, "/api/trades", user_id, params).assert_same()


@pytest.mark.covers(TRADES)
def test_trades_requires_auth(pair):
    pair.call("GET", "/api/trades").assert_same()
