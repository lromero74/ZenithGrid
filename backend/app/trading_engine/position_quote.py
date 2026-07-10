"""Direction-aware "deployed quote" for a position — single source of truth.

A long position accumulates the quote it spent in ``total_quote_spent``; a short
accumulates the quote it received in ``short_total_sold_quote`` (its
``total_quote_spent`` stays 0). Budget/remainder math must pick the right field per
direction — otherwise a short's deployed capital reads as 0 and the budget gate
over-allocates. The SQL aggregate in ``signal_processor/_shared`` mirrors this with a
CASE expression, kept honest by ``tests/trading_engine/test_position_quote.py``.

See CLAUDE.md rule 13 (one source of truth for every financial calculation).
"""
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def deployed_quote(position: Any) -> float:
    """Quote actually deployed into ``position``, direction-aware (shorts use
    ``short_total_sold_quote``, longs use ``total_quote_spent``)."""
    if getattr(position, "direction", "long") == "short":
        return float(getattr(position, "short_total_sold_quote", 0.0) or 0.0)
    return float(getattr(position, "total_quote_spent", 0.0) or 0.0)


async def compute_budget_utilization(exchange, bot: Any, open_positions) -> Optional[float]:
    """Percent of the bot's reserved capital deployed into open positions — the
    single utilization formula behind the bot-rebalancer overweight gate.

    Reserved uses the same SSOT as the rest of the app (budget_percentage ×
    aggregate via get_reserved_balance), falling back to the legacy reserved_*
    columns when the aggregate is unavailable. Returns None when reserved is
    unknown/zero — callers must soft fail-open (do not gate) on None.
    """
    quote = bot.get_quote_currency() if hasattr(bot, "get_quote_currency") else "USD"
    reserved = None
    try:
        if exchange is not None and hasattr(exchange, "calculate_market_budget"):
            aggregate = await exchange.calculate_market_budget(quote)
            if hasattr(bot, "get_reserved_balance"):
                reserved = bot.get_reserved_balance(aggregate)
            else:
                bot_pct = float(getattr(bot, "budget_percentage", 0) or 0)
                if bot_pct > 0 and aggregate is not None:
                    reserved = float(aggregate) * (bot_pct / 100.0)
        if reserved is None or float(reserved or 0) <= 0:
            # Fallback to legacy columns when aggregate unavailable
            col = (
                (bot.reserved_btc_balance or 0.0)
                if quote == "BTC"
                else (bot.reserved_usd_balance or 0.0)
            )
            if col and float(col) > 0:
                reserved = float(col)
    except Exception as e:
        logger.warning(
            "Bot rebalancer: could not compute reserved for %s: %s",
            bot.name, e,
        )
        reserved = None

    if reserved is not None and float(reserved) > 0:
        total_spent = sum(deployed_quote(p) for p in open_positions)
        return (total_spent / float(reserved)) * 100.0
    return None
