"""Tests for the authoritative execution-mode resolver + passive pricing.

These two functions are the single source of truth for (a) which execution type
a given leg of a deal uses (per-deal override wins over the frozen bot snapshot)
and (b) the maker-side "join the touch" price for post-only limit orders.
"""
import types

import pytest

from app.trading_engine.execution_mode import (
    MARKET,
    POST_ONLY_LIMIT,
    passive_limit_price,
    resolve_execution_type,
    strategy_needs_live_spread,
)


def _pos(override=None):
    return types.SimpleNamespace(execution_override=override)


# ---- resolve_execution_type -------------------------------------------------

def test_override_wins_over_snapshot():
    """Happy path: a per-deal override takes precedence over the bot snapshot."""
    cfg = {"take_profit_order_type": "market"}
    assert resolve_execution_type(_pos(POST_ONLY_LIMIT), cfg, "take_profit_order_type") == POST_ONLY_LIMIT
    assert resolve_execution_type(_pos(MARKET), cfg, "base_execution_type") == MARKET


def test_null_override_falls_back_to_snapshot():
    """Edge: no override → use the snapshot's per-leg value."""
    cfg = {"base_execution_type": "limit", "take_profit_order_type": "market"}
    assert resolve_execution_type(_pos(None), cfg, "base_execution_type") == "limit"
    assert resolve_execution_type(_pos(None), cfg, "take_profit_order_type") == "market"


def test_missing_snapshot_key_defaults_to_market():
    """Failure/default: unknown leg or empty config → market (safe, taker, immediate)."""
    assert resolve_execution_type(_pos(None), {}, "dca_execution_type") == MARKET
    assert resolve_execution_type(_pos(None), None, "base_execution_type") == MARKET


def test_unrecognized_override_is_ignored():
    """Defensive: a junk override value must not be honored — fall back to snapshot."""
    cfg = {"take_profit_order_type": "limit"}
    assert resolve_execution_type(_pos("garbage"), cfg, "take_profit_order_type") == "limit"


# ---- passive_limit_price (JOIN THE TOUCH) -----------------------------------

def test_buy_joins_the_bid():
    assert passive_limit_price("BUY", {"best_bid": "100.5", "best_ask": "101.0"}) == pytest.approx(100.5)


def test_sell_joins_the_ask():
    assert passive_limit_price("SELL", {"best_bid": "100.5", "best_ask": "101.0"}) == pytest.approx(101.0)


def test_falls_back_to_bid_ask_aliases():
    assert passive_limit_price("BUY", {"bid": "100.5"}) == pytest.approx(100.5)
    assert passive_limit_price("SELL", {"ask": "101.0"}) == pytest.approx(101.0)


def test_missing_side_price_returns_none():
    """Failure: no usable touch price → None (caller must skip, never guess)."""
    assert passive_limit_price("BUY", {"best_ask": "101.0"}) is None
    assert passive_limit_price("SELL", {"best_bid": "100.5"}) is None
    assert passive_limit_price("BUY", {}) is None


class TestMidPrice:
    """mid_price() — the single mark-price implementation."""

    def test_mid_of_best_bid_ask(self):
        from app.trading_engine.execution_mode import mid_price
        assert mid_price({"best_bid": "100", "best_ask": "102"}) == pytest.approx(101.0)

    def test_falls_back_to_bid_ask_keys(self):
        from app.trading_engine.execution_mode import mid_price
        assert mid_price({"bid": 10.0, "ask": 12.0}) == pytest.approx(11.0)

    def test_missing_side_returns_none(self):
        from app.trading_engine.execution_mode import mid_price
        assert mid_price({"best_bid": "100"}) is None
        assert mid_price({}) is None


class TestTickerSpreadPct:
    """ticker_spread_pct() — the single live-spread implementation."""

    def test_spread_percentage(self):
        from app.trading_engine.execution_mode import ticker_spread_pct
        # bid 99, ask 101 → mid 100, spread 2%
        assert ticker_spread_pct({"best_bid": "99", "best_ask": "101"}) == pytest.approx(2.0)

    def test_missing_data_returns_none(self):
        from app.trading_engine.execution_mode import ticker_spread_pct
        assert ticker_spread_pct({"best_bid": "0", "best_ask": "101"}) is None


class TestStrategyNeedsLiveSpread:
    """strategy_needs_live_spread() — avoid needless live ticker fetches."""

    def test_market_making_strategies_always_need_spread(self):
        assert strategy_needs_live_spread("market_making", None) is True
        assert strategy_needs_live_spread("spatial_arbitrage", {}) is True

    def test_spread_condition_in_config_triggers_live_spread(self):
        config = {
            "base_order_conditions": [
                {"type": "rsi", "timeframe": "FIVE_MINUTE"},
                {"type": "spread_pct", "operator": "less_than", "value": 1.0},
            ]
        }
        assert strategy_needs_live_spread("macd_dca", config) is True

    def test_plain_candle_strategy_does_not_need_spread(self):
        config = {
            "base_order_conditions": [
                {"type": "rsi", "timeframe": "FIVE_MINUTE"},
            ],
            "take_profit_conditions": [],
        }
        assert strategy_needs_live_spread("macd_dca", config) is False
