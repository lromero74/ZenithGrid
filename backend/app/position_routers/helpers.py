"""
Shared helpers for position routers.

Functions used by multiple position sub-routers live here to avoid
cross-router imports.
"""

from typing import Optional

from sqlalchemy import inspect as sa_inspect

from app.models import Bot, Position
from app.services.pnl_service import resolve_take_profit_mode, tp_min_profit_price
from app.trading_engine.position_manager import (
    calculate_expected_position_budget,
    calculate_max_deal_cost,
)


def compute_resize_budget(position: Position, bot: Optional[Bot], base_order_size: Optional[float] = None) -> float:
    """Compute the true max deal cost for a position from its config and trades."""
    config = position.strategy_config_snapshot or (bot.strategy_config if bot else {}) or {}

    # Try calculate_expected_position_budget first (works for fixed order configs)
    expected = calculate_expected_position_budget(config, 0)
    if expected > 0:
        return expected

    # List views can pass the first-buy quote amount directly and avoid loading trades.
    if base_order_size is None:
        base_order_size = 0.0

    # Fallback: derive from position's first buy trade — but only when the
    # relationship is already loaded. This helper runs inside async endpoints
    # (open-positions list, resize actions) where a lazy load raises
    # MissingGreenlet and would fail the entire request: one pending-entry
    # deal zeroed the whole positions page. The list view already passes the
    # first-buy quote amount, so skipping unloaded trades loses nothing there.
    position_trades = []
    if base_order_size <= 0 and "trades" not in sa_inspect(position).unloaded:
        position_trades = position.trades or []
    if base_order_size <= 0 and position_trades:
        buy_trades = sorted(
            [t for t in position_trades if t.side == "buy"],
            key=lambda t: t.timestamp,
        )
        if buy_trades:
            base_order_size = buy_trades[0].quote_amount or 0.0

    # If still no base order size, try config values
    if base_order_size <= 0:
        base_order_size = config.get("base_order_btc", 0.0) or config.get("base_order_fixed", 0.0)

    if base_order_size <= 0:
        return 0.0

    return calculate_max_deal_cost(config, base_order_size)


def live_strategy_config(position: Position, bot: Optional[Bot]) -> dict:
    """The config the engine reads for a deal: the bot's live config, else the snapshot."""
    return (bot.strategy_config if bot else None) or position.strategy_config_snapshot or {}


def compute_tp_min_profit_price(position: Position, bot: Optional[Bot]) -> Optional[float]:
    """Net-of-fees take-profit threshold price for an open long, or None.

    Reads the same config the sell gate reads (the bot's live strategy_config, else the
    position's snapshot) and the gate's own fee floor via ``tp_min_profit_price``.
    """
    config = live_strategy_config(position, bot)
    target = config.get("take_profit_percentage")
    if target is None and resolve_take_profit_mode(config) == "minimum":
        target = 3.0  # the gate's own default for minimum mode
    return tp_min_profit_price(position, target)
