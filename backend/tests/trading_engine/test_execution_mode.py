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
