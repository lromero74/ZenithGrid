"""Parity: analytics batch (routers/strategies_router.py + signals/trades feeds
in routers/system_router.py).

Covers 4 routes: GET /api/strategies/, GET /api/strategies/{strategy_id},
GET /api/signals, GET /api/trades.

The strategy catalog is a generated snapshot of the Python
StrategyRegistry (backend-rs/src/routes/strategy_definitions.json) — these
scenarios compare it against the live registry, so registry drift fails
here instead of shipping stale data.

The other 9 batch routes stay python-side (ledger PYTHON_ONLY, enforced by
test_ledger.py::test_client_dependent_routes_stay_python_side):
- POST /api/backtesting/run, /run-bull-flag-perps, /optimize need a live
  signed exchange client for candles (no network in parity or Rust).
- POST /api/performance/client, GET /api/performance/summary and
  /api/performance/capacity read in-process Python aggregates/pool state
  with no Rust counterpart.
- POST /api/seasonality writes settings and manages bots.
- GET /api/seasonality and GET /api/seasonality/check-bot LEFT this set
  with T-rust-seasonality-ro (parity/test_seasonality_ro.py proves the Rust
  port against the Python original).
"""

import pytest

import seed

STRAT_LIST = "GET /api/strategies/"
STRAT_ONE = "GET /api/strategies/{strategy_id}"
SIGNALS = "GET /api/signals"

USER = seed.token(seed.USER_ID)
ADMIN = seed.token(seed.ADMIN_ID)
OTHER = seed.token(seed.OTHER_ID)  # shadow on account 1 — sees user signals
INACTIVE = seed.token(seed.INACTIVE_ID)  # account 3 — sees no signals


# ---------------------------------------------------------------------------
# GET /api/strategies/
# ---------------------------------------------------------------------------

@pytest.mark.covers(STRAT_LIST)
@pytest.mark.parametrize("token", [USER, ADMIN, OTHER], ids=["user", "admin", "other"])
def test_strategy_list(pair, token):
    pair.call("GET", "/api/strategies/", token=token).assert_same()


@pytest.mark.covers(STRAT_LIST)
def test_strategy_list_requires_auth(pair):
    pair.call("GET", "/api/strategies/").assert_same()


# ---------------------------------------------------------------------------
# GET /api/strategies/{strategy_id}
# ---------------------------------------------------------------------------

@pytest.mark.covers(STRAT_ONE)
@pytest.mark.parametrize("strategy_id", [
    "indicator_based", "grid_trading", "spatial_arbitrage",
    "triangular_arbitrage", "statistical_arbitrage", "market_making",
    "dsl_trading", "ai_team",
])
def test_strategy_detail(pair, strategy_id):
    pair.call("GET", f"/api/strategies/{strategy_id}", token=USER).assert_same()


@pytest.mark.covers(STRAT_ONE)
@pytest.mark.parametrize("strategy_id", [
    "nope", "Indicator_Based", "INDICATOR_BASED", " grid_trading", "x" * 200,
])
def test_strategy_detail_missing(pair, strategy_id):
    # Unknown ids 404; the lookup is case-sensitive like the Python dict.
    pair.call("GET", f"/api/strategies/{strategy_id}", token=USER).assert_same()


@pytest.mark.covers(STRAT_ONE)
def test_strategy_detail_requires_auth(pair):
    pair.call("GET", "/api/strategies/indicator_based").assert_same()


# ---------------------------------------------------------------------------
# GET /api/signals
# ---------------------------------------------------------------------------

@pytest.mark.covers(SIGNALS)
@pytest.mark.parametrize("token,params", [
    (USER, None),  # account 1: ids 5,3,2,1 newest-first (6 is orphan)
    (ADMIN, None),  # account 2 only: id 4
    (OTHER, None),  # shadow on account 1: same as USER
    (INACTIVE, None),  # account 3: []
    (USER, {"limit": 2}),
    (USER, {"limit": 1}),
    (USER, {"limit": 1000}),
    (USER, {"limit": 0}),
    (USER, {"limit": 1001}),
    (USER, {"limit": "x"}),
], ids=["user", "admin", "other", "inactive", "user-limit-2",
        "user-limit-1", "user-limit-1000", "user-limit-0", "user-limit-1001",
        "user-limit-x"])
def test_signals(pair, token, params):
    pair.call("GET", "/api/signals", token=token, params=params).assert_same()


@pytest.mark.covers(SIGNALS)
def test_signals_requires_auth(pair):
    pair.call("GET", "/api/signals").assert_same()


# ---------------------------------------------------------------------------
# GET /api/trades
# ---------------------------------------------------------------------------
# Same scoping shape as signals (accessible accounts -> positions in those
# accounts, timestamp DESC, limit 1..=1000 default 100). Seed trades: ids
# 1,2 (pos 101), 3 (pos 102), 4,5 (pos 103) on account 1; id 6 on account 2.
# USER/OTHER see [3,2,1,5,4] newest-first, ADMIN sees [6], INACTIVE sees [].

TRADES = "GET /api/trades"


@pytest.mark.covers(TRADES)
@pytest.mark.parametrize("token,params", [
    (USER, None),  # account 1: ids 3,2,1,5,4 newest-first
    (ADMIN, None),  # account 2 only: id 6
    (OTHER, None),  # shadow on account 1: same as USER
    (INACTIVE, None),  # account 3: []
    (USER, {"limit": 2}),  # newest two: ids 3,2
    (USER, {"limit": 1}),
    (USER, {"limit": 1000}),
    (USER, {"limit": 0}),
    (USER, {"limit": 1001}),
    (USER, {"limit": "x"}),
], ids=["user", "admin", "other", "inactive", "user-limit-2",
        "user-limit-1", "user-limit-1000", "user-limit-0", "user-limit-1001",
        "user-limit-x"])
def test_trades(pair, token, params):
    pair.call("GET", "/api/trades", token=token, params=params).assert_same()


@pytest.mark.covers(TRADES)
def test_trades_requires_auth(pair):
    pair.call("GET", "/api/trades").assert_same()
