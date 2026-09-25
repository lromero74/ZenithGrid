"""Compatibility helpers for soft-ceiling bot settings."""

import logging
import math
from typing import Any, Dict, Sequence
from unittest.mock import Mock

logger = logging.getLogger(__name__)


def is_soft_ceiling_enabled(bot: Any) -> bool:
    """Return whether the bot's deal soft ceiling is enabled.

    Newer bots store this as a first-class column. Older snapshots/tests may
    still carry the flag in strategy_config, so keep both paths compatible.
    """
    column_value = getattr(bot, "enable_soft_ceiling", None)
    if column_value is not None and not isinstance(column_value, Mock):
        return bool(column_value)

    strategy_config = getattr(bot, "strategy_config", None) or {}
    return bool(strategy_config.get("enable_soft_ceiling", False))


def get_configured_max_concurrent_deals(strategy_config: Dict[str, Any]) -> int:
    """Return the effective configured max concurrent deals.

    Modern configs use ``max_concurrent_deals``. Legacy bull_flag / simple_dca
    configs used ``max_concurrent_positions``. Prefer the new key; fall back to
    the legacy key so the soft ceiling and the UI use the same raw max.
    """
    return int(
        strategy_config.get("max_concurrent_deals")
        or strategy_config.get("max_concurrent_positions")
        or 1
    )


async def largest_quote_minimum(exchange: Any, product_ids: Sequence[str]) -> float:
    """Largest exchange minimum order (quote) behind one soft-ceiling deal.

    Pairs sharing a quote currency are priced by the first pair of that quote
    (one lookup per quote, not per pair). Returns 0.0 when no minimum is known;
    callers choose their own fallback. This is the single "what a deal costs"
    sampling shared by the soft ceiling and the adaptive rebalancer.
    """
    from app.services.order_validation import get_product_minimums

    quote_currency_map: dict = {}  # quote_currency -> representative product_id
    for pid in product_ids:
        quote_ccy = pid.split("-")[1] if "-" in pid else "BTC"
        if quote_ccy not in quote_currency_map:
            quote_currency_map[quote_ccy] = pid

    max_min_quote = 0.0
    for quote_ccy, rep_pid in quote_currency_map.items():
        try:
            min_info = await get_product_minimums(exchange, rep_pid)
            min_quote = float(min_info.get("quote_min_size", 0.0001))
            if min_quote > max_min_quote:
                max_min_quote = min_quote
        except Exception as e:
            logger.warning(f"Failed to get minimums for {rep_pid} ({quote_ccy}) during soft ceiling calc: {e}")
    return max_min_quote


def soft_ceiling_max(total_budget: float, required_per_deal: float, user_max: int) -> int:
    """Deals a budget affords: floor(budget / deal cost), clamped to 1..user_max."""
    if total_budget <= 0 or required_per_deal <= 0:
        return 1
    soft_max = math.floor(total_budget / required_per_deal)
    return max(1, min(soft_max, user_max))
