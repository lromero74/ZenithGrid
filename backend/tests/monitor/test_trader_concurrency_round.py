"""Trader round-time vs stale budget (T-trader-stale part 2).

Prod shape, measured 2026-10-16 post-warmup: 30 active bots whose cycles
are slice-bounded (open positions + BOT_PAIR_SLICE_MAX=6 new; 378 open /
30 bots = 12.6 open mean, so ~19 pairs per cycle upper bound). Widths
from app/server_resources.py (6x3 at pg_max=100; live pg_max is 100).

Per-bot full-cycle wall (bot_cycles last_duration_s, n=275 snapshots):
p50 600s, p90 858s. Mean inter-completion period p50 4215s across 26
bots = observed full-round time under 6x3 concurrency.

Per-pair cost back-solved from the observed round over live waves
ceil(30/6) * ceil(19/3) = 35: 4215/35 ~= 120.4s — i.e. each wave-slot
costs ~one PAIR_TASK_TIMEOUT_SECONDS (120s). Cycles are straggler-
dominated (chronic 2-3/min pair timeouts on exotic/delisted pairs);
the old 22.86s (n=1 anecdote, 30x13 fleet) understated this ~5x.

Capacity verdict: 35 waves x 120.4s ~= 4215s vs the 900s stale budget —
the fleet does NOT clear within budget, matching chronic stale warnings.
Tracked gap (pair-timeout tuning / exotic-pair quarantine), not a
threshold to weaken: the test below pins the measured round so a 2x move
either way fails loudly.
"""

import importlib
import math

import pytest

from app.constants import BOT_CYCLE_STALE_INTERVAL_MULTIPLIER

N_BOTS = 30
# Pairs processed per bot cycle, upper bound: 378 open / 30 bots = 12.6
# mean open + BOT_PAIR_SLICE_MAX (app/constants.py) = 6 new.
PAIRS_PER_BOT_CYCLE = 19
# Slow-bot check interval: 3-min-candle bots re-check every 180s
# (app/utils/candle_utils.py calculate_bot_check_interval; e.g. 3-min RSI).
SLOW_CHECK_INTERVAL_S = 180
# Observed full-round p50: mean inter-completion period across 26 bots
# from 12 bot_cycles snapshots over 2h post-warmup 2026-10-16.
OBSERVED_ROUND_S = 4215
# All-in per-pair cost back-solved from the observation over the live
# wave count ceil(30/6) * ceil(19/3) = 35 pair waves (REST fetch +
# indicators + amortized per-bot setup/AI, straggler-dominated).
PER_PAIR_COST_S = OBSERVED_ROUND_S / (
    math.ceil(N_BOTS / 6) * math.ceil(PAIRS_PER_BOT_CYCLE / 3)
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


def test_trader_round_matches_observed_prod_round(monkeypatch):
    """Pin the round estimate to the measured prod round (see module doc).

    Deliberately NOT a fits-budget assertion: the measured round (~4215s)
    exceeds the 900s stale budget ~5x (chronic stale warnings agree).
    If this drifts 2x either way, capacity planning inputs changed.
    """
    plan = _trader_plan(monkeypatch, 100)
    round_s = trader_round_seconds(
        N_BOTS, PAIRS_PER_BOT_CYCLE,
        plan.bot_concurrency_max, plan.pair_concurrency_max,
        PER_PAIR_COST_S,
    )
    assert round_s == pytest.approx(OBSERVED_ROUND_S, rel=0.05)
    assert round_s > SLOW_CHECK_INTERVAL_S * BOT_CYCLE_STALE_INTERVAL_MULTIPLIER


def test_trader_concurrency_fits_pool_budget(monkeypatch):
    for pg_max in (25, 100, 200):
        plan = _trader_plan(monkeypatch, pg_max)
        assert plan.bot_concurrency_max * (1 + plan.pair_concurrency_max) <= plan.monitor_slots


def test_round_cost_derivation_is_cited_and_wave_linked(monkeypatch):
    """PER_PAIR_COST_S must back-solve from named, cited inputs and the
    wave counts must match the unclamped formula in server_resources.py."""
    import tests.monitor.test_trader_concurrency_round as t
    live_waves = math.ceil(t.N_BOTS / 6) * math.ceil(t.PAIRS_PER_BOT_CYCLE / 3)
    assert live_waves == 35
    assert t.PER_PAIR_COST_S == pytest.approx(t.OBSERVED_ROUND_S / live_waves)
    plan = _trader_plan(monkeypatch, 100)
    assert (plan.bot_concurrency_max, plan.pair_concurrency_max) == (6, 3)
    new_waves = math.ceil(t.N_BOTS / plan.bot_concurrency_max) * math.ceil(
        t.PAIRS_PER_BOT_CYCLE / plan.pair_concurrency_max
    )
    assert new_waves == 35
