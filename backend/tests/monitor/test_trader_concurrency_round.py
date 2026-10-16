"""Trader round-time vs stale budget (T-trader-stale part 2).

Prod shape: 30 bots x ~13 pairs. Pair-eval timeouts are gone but bots
still read stale because the trader-role 2x2 clamp serializes a full
round into ~40min vs 60/180s check intervals (stale = 5x interval).
"""

import importlib
import math

from app.constants import BOT_CYCLE_STALE_INTERVAL_MULTIPLIER

N_BOTS = 30
PAIRS_PER_BOT = 13
SLOW_CHECK_INTERVAL_S = 180
# Prod-implied all-in per-pair cost: ~2400s observed rounds at 2x2 over
# ceil(30/2) * ceil(13/2) = 105 pair waves (REST fetch + indicators +
# amortized per-bot setup/AI).
PER_PAIR_COST_S = 2400 / (math.ceil(N_BOTS / 2) * math.ceil(PAIRS_PER_BOT / 2))


def trader_round_seconds(n_bots, pairs, bot_width, pair_width, per_pair_cost):
    """Worst-case full-round seconds when all bots are due at once."""
    return (
        math.ceil(n_bots / bot_width)
        * math.ceil(pairs / pair_width)
        * per_pair_cost
    )


def _trader_plan(monkeypatch, pg_max):
    monkeypatch.setenv("PROCESS_ROLE", "trader")
    import app.server_resources as sr
    importlib.reload(sr)
    monkeypatch.setattr(sr, "_get_pg_max_connections", lambda: pg_max)
    return sr.ResourcePlan()


def test_trader_round_fits_stale_budget(monkeypatch):
    plan = _trader_plan(monkeypatch, 100)
    round_s = trader_round_seconds(
        N_BOTS, PAIRS_PER_BOT,
        plan.bot_concurrency_max, plan.pair_concurrency_max,
        PER_PAIR_COST_S,
    )
    assert round_s <= SLOW_CHECK_INTERVAL_S * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER


def test_trader_concurrency_fits_pool_budget(monkeypatch):
    for pg_max in (25, 100, 200):
        plan = _trader_plan(monkeypatch, pg_max)
        assert plan.bot_concurrency_max * (1 + plan.pair_concurrency_max) <= plan.monitor_slots
