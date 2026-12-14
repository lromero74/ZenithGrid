"""The ONLY routes this package can reach.

Every entry in READ_ROUTES is a GET route that exists in the app's route ledger
(parity/route_ledger.json); tests/test_client_readonly.py proves that against the ledger file.
The two POST routes the client may use are login and refresh, nothing else.
"""

from __future__ import annotations

# Accounts and portfolio
ACCOUNTS = "/api/accounts"
ACCOUNT = "/api/accounts/{account_id}"
ACCOUNT_PORTFOLIO = "/api/accounts/{account_id}/portfolio"
ACCOUNT_BALANCES = "/api/account/balances"
ACCOUNT_AGGREGATE_VALUE = "/api/account/aggregate-value"
ACCOUNT_VALUE_HISTORY = "/api/account-value/history"

# Positions (deals) and profit
POSITIONS = "/api/positions/"
POSITION = "/api/positions/{position_id}"
POSITION_TRADES = "/api/positions/{position_id}/trades"
POSITIONS_PAGE_SUMMARY = "/api/positions/page-summary"
POSITIONS_REALIZED_PNL = "/api/positions/realized-pnl"
POSITIONS_COMPLETED_STATS = "/api/positions/completed/stats"

# Bots
BOTS = "/api/bots/"
BOT = "/api/bots/{bot_id}"
BOT_STATS = "/api/bots/{bot_id}/stats"
BOT_DECISION_LOGS = "/api/bots/{bot_id}/decision-logs"
BOT_SYNC_PREVIEW = "/api/bots/{bot_id}/sync-preview"

# Reports
REPORTS_GOALS = "/api/reports/goals"
REPORTS_SCHEDULES = "/api/reports/schedules"
REPORTS_HISTORY = "/api/reports/history"

# Settings, system, market
SETTINGS = "/api/settings"
HEALTH = "/api/health"
MARKET_STREAM_HEALTH = "/api/market-stream/health"
MARKET_STREAM_WARMUP = "/api/market-stream/warmup"
PRICES_BATCH = "/api/prices/batch"

# Identity (used internally to key the cache per user; not exposed as a tool)
AUTH_ME = "/api/auth/me"

READ_ROUTES: frozenset[str] = frozenset(
    {
        ACCOUNTS,
        ACCOUNT,
        ACCOUNT_PORTFOLIO,
        ACCOUNT_BALANCES,
        ACCOUNT_AGGREGATE_VALUE,
        ACCOUNT_VALUE_HISTORY,
        POSITIONS,
        POSITION,
        POSITION_TRADES,
        POSITIONS_PAGE_SUMMARY,
        POSITIONS_REALIZED_PNL,
        POSITIONS_COMPLETED_STATS,
        BOTS,
        BOT,
        BOT_STATS,
        BOT_DECISION_LOGS,
        BOT_SYNC_PREVIEW,
        REPORTS_GOALS,
        REPORTS_SCHEDULES,
        REPORTS_HISTORY,
        SETTINGS,
        HEALTH,
        MARKET_STREAM_HEALTH,
        MARKET_STREAM_WARMUP,
        PRICES_BATCH,
        AUTH_ME,
    }
)

# The single non-GET exception: obtaining/renewing a token. Never reachable through the public request path.
AUTH_LOGIN = "/api/auth/login"
AUTH_REFRESH = "/api/auth/refresh"
AUTH_POST_ROUTES: frozenset[str] = frozenset({AUTH_LOGIN, AUTH_REFRESH})
