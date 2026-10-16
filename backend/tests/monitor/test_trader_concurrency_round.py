"""Trader round-time vs stale budget (T-trader-stale part 2).

Prod shape: 30 bots x ~13 pairs. Before the pool-derived widths, the
trader-role 2x2 clamp serialized a full round into ~40min vs 60/180s
check intervals (stale = 5x interval). Widths now come from the
unclamped formula in app/server_resources.py (6x3 at pg_max=100);
this test pins the round estimate against that formula. Scope: the
fits-budget claim below holds at pg_max=100 for 180s-interval bots
only (budget 900s) — at pg_max=25 the same math gives ~1280s, and
60s-interval bots budget only 300s.
"""

import importlib
import math

import pytest

from app.constants import BOT_CYCLE_STALE_INTERVAL_MULTIPLIER

N_BOTS = 30
PAIRS_PER_BOT = 13
# Slow-bot check interval: 3-min-candle bots re-check every 180s
# (app/utils/candle_utils.py calculate_bot_check_interval; e.g. 3-min RSI).
SLOW_CHECK_INTERVAL_S = 180
# Pre-fix clamp widths removed by ab3077582 (see app/server_resources.py
# comment: "the old trader 2x2 clamp ... into 105 waves"). Kept as names
# so the per-pair cost derivation below stays linked to its source.
PRE_FIX_BOT_WIDTH = 2
PRE_FIX_PAIR_WIDTH = 2
# Single ~40min full round observed under the pre-fix 2x2 clamp, first
# recorded in ab3077582. Anecdote (n=1), not telemetry: post-fix prod
# bot_cycles last_duration_s (app/services/loop_health.py snapshot,
# per-bot wall time recorded in app/monitor/bot_runner.py record_cycle)
# spans a wide band, so this cost is an upper-bound-style planning value.
OBSERVED_ROUND_S = 2400
# All-in per-pair cost back-solved from the observation over the pre-fix
# wave count ceil(30/2) * ceil(13/2) = 105 pair waves (REST fetch +
# indicators + amortized per-bot setup/AI): 2400/105 ~= 22.86s.
PER_PAIR_COST_S = OBSERVED_ROUND_S / (
    math.ceil(N_BOTS / PRE_FIX_BOT_WIDTH) * math.ceil(PAIRS_PER_BOT / PRE_FIX_PAIR_WIDTH)
)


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


def test_round_cost_derivation_is_cited_and_wave_linked(monkeypatch):
    """PER_PAIR_COST_S must back-solve from named, cited inputs and the
    wave counts must match the unclamped formula in server_resources.py."""
    import tests.monitor.test_trader_concurrency_round as t
    old_waves = math.ceil(t.N_BOTS / t.PRE_FIX_BOT_WIDTH) * math.ceil(t.PAIRS_PER_BOT / t.PRE_FIX_PAIR_WIDTH)
    assert old_waves == 105
    assert t.PER_PAIR_COST_S == pytest.approx(t.OBSERVED_ROUND_S / old_waves)
    plan = _trader_plan(monkeypatch, 100)
    assert (plan.bot_concurrency_max, plan.pair_concurrency_max) == (6, 3)
    new_waves = math.ceil(t.N_BOTS / plan.bot_concurrency_max) * math.ceil(
        t.PAIRS_PER_BOT / plan.pair_concurrency_max
    )
    assert new_waves == 25
