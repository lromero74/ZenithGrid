"""Post-admission buy checks that run after a ceiling slot has been claimed.

Split out of buy_decision so the whole post-admission region lives in one place
and the caller's try/except-release guard covers all of it. If a check here is
added without a release on its rejection path, the bot's max concurrent deals
ratchets down one slot per rejected cycle.
"""
from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Dict, Optional, Tuple

from app.services.order_validation import get_product_minimums
from app.trading_engine.position_manager import get_deal_cooldown_remaining
from app.trading_engine.trade_context import TradeContext

from .buy_ceiling_reservation import _release_ceiling_reservation

logger = logging.getLogger(__name__)

# --- Sellable minimum -------------------------------------------------------
# The exchange applies the same quote_min_size to SELLS as to BUYS. A buy that
# merely clears the buy minimum can still leave a position worth less than the
# sell minimum: the fee comes out of the quote and base floors to
# base_increment (bot 42, AERO-USDC: $1.023 -> $0.936 of base, below the $1
# sell floor, so take-profit could never sell the dust). Buys are therefore
# sized so the *post-fee, post-floor* position still clears the sell minimum
# with SELLABLE_SAFETY_BUFFER to spare (price can drift down before the sell).
SELLABLE_SAFETY_BUFFER = 0.15
# Assumed taker fee for the floor (Coinbase low-volume taker is 0.6%; set above
# observed so a rounding/tier difference never makes the floor too low).
SELLABLE_ASSUMED_FEE_RATE = 0.012


def min_sellable_quote(
    quote_min_size: float, base_min_size: float, base_increment: float,
    quote_increment: float, price: float,
    fee_rate: float = SELLABLE_ASSUMED_FEE_RATE,
    safety_buffer: float = SELLABLE_SAFETY_BUFFER,
) -> float:
    """Smallest quote buy whose resulting position is still sellable.

    Position base = ceil-to-increment of quote * (1 - fee) / price. Requires
    base * price * (1 - safety_buffer) >= max(quote_min_size, base_min_size * price).
    Returns 0.0 when inputs are unusable (caller then applies no floor).
    """
    if price <= 0 or not 0 <= fee_rate < 1 or not 0 <= safety_buffer < 1:
        return 0.0
    p, fee, buf = Decimal(str(price)), Decimal(str(fee_rate)), Decimal(str(safety_buffer))
    needed = max(Decimal(str(quote_min_size)), Decimal(str(base_min_size)) * p)
    if needed <= 0:
        return 0.0
    base_needed = needed / (Decimal(1) - buf) / p
    inc = Decimal(str(base_increment))
    if inc > 0:
        base_needed = ((base_needed / inc).to_integral_value(rounding="ROUND_CEILING")) * inc
    quote = base_needed * p / (Decimal(1) - fee)
    q_inc = Decimal(str(quote_increment))
    if q_inc > 0:
        quote = ((quote / q_inc).to_integral_value(rounding="ROUND_CEILING")) * q_inc
    return float(quote)


async def apply_sellable_floor(
    exchange, product_id: str, price: float, quote_amount: float, budget_available: float,
) -> Tuple[Optional[float], Optional[str]]:
    """Raise a too-small buy to the sellable floor, or refuse it.

    Returns (amount, None) when the amount is fine / was rounded up within
    budget_available, or (None, reason) when the floor exceeds the budget.
    Fails open (amount unchanged) if product minimums can't be read: the
    ordinary buy-minimum check still runs after this.
    """
    if not quote_amount or quote_amount <= 0:
        return quote_amount, None
    try:
        mins = await get_product_minimums(exchange, product_id)
        floor = min_sellable_quote(
            float(mins["quote_min_size"]), float(mins["base_min_size"]),
            float(mins["base_increment"]), float(mins["quote_increment"]), price,
        )
    except Exception as exc:
        logger.warning("Sellable floor unavailable for %s: %s", product_id, exc)
        return quote_amount, None
    if floor <= 0 or quote_amount >= floor:
        return quote_amount, None
    if floor <= budget_available:
        logger.info(
            "  Order raised to sellable minimum for %s: %.8f -> %.8f", product_id, quote_amount, floor,
        )
        return floor, None
    return None, (
        f"order below sellable minimum: needs ${floor:.2f}, budget allows ${budget_available:.2f}"
    )


async def _enforce_sellable_floor(
    ctx: TradeContext, quote_amount: float, quote_balance: float,
    signal_data: Dict[str, Any],
) -> Tuple[float, Optional[Dict[str, Any]]]:
    """Raise a base/safety/grace buy to the sellable floor, or hold.

    A buy that clears only the BUY minimum can leave a position worth less than
    the SELL minimum after fee + base_increment flooring (take-profit could never
    sell it). Rounds up when the remaining budget (quote_balance) allows, else
    holds with a clear reason. Spot longs only. Returns (quote_amount, hold_result).
    """
    if (
        signal_data.get("direction", "long") == "short"
        or getattr(ctx.bot, "market_type", "spot") == "perps"
    ):
        return quote_amount, None
    amount, reason = await apply_sellable_floor(
        ctx.exchange, ctx.product_id, ctx.current_price, quote_amount, quote_balance,
    )
    if reason is None:
        return amount, None
    logger.warning("  🚫 %s", reason)
    return quote_amount, {
        "action": "hold",
        "reason": reason[0].upper() + reason[1:],
        "signal": signal_data,
    }


async def _run_post_admission_checks(
    ctx: TradeContext,
    db,
    bot,
    strategy,
    product_id: str,
    aggregate_value: Optional[float],
    open_positions_count: Optional[int],
) -> Tuple[bool, str, Optional[int]]:
    """Checks that run AFTER the ceiling slot has been claimed.

    Split out of _run_new_position_preflight so the whole post-admission region
    sits inside one try/except-release in the caller.
    """
    deal_cooldown = strategy.config.get("deal_cooldown_seconds", 0) or 0
    if deal_cooldown > 0:
        remaining = await get_deal_cooldown_remaining(db, bot, product_id, deal_cooldown)
        if remaining > 0:
            _release_ceiling_reservation()
            reason = f"Deal cooldown active for {product_id} ({int(remaining)}s remaining)"
            logger.debug(f"Should buy: FALSE - {reason}")
            logger.info(f"  ⏳ {reason}")
            return True, reason, open_positions_count

    # Speculative bucket hard cap (account-level).
    # Speculative-tagged bots (strategy_config["is_speculative"] == "true") opt
    # into a shared cost-basis envelope capped by Account.speculative_allocation_pct.
    # See PRPs/high-risk-doubling-preset.md §Recommended Design §6.
    if bot.strategy_config and str(bot.strategy_config.get("is_speculative", "")).lower() == "true":
        from app.services.speculative.speculative_bucket_service import validate_speculative_entry
        intended_cost_basis = float(strategy.config.get("base_order_size", 0.0) or 0.0)
        # The preflight runs before the quote-conversion step, so no price
        # overrides are passed here. The bucket's deployed side converts
        # non-USD cost basis properly (with a best-effort live price
        # lookup); the intended size is still compared as USD — fine for
        # the USD-biased speculative preset.
        allowed, spec_reason = await validate_speculative_entry(
            db, bot,
            intended_cost_basis_usd=intended_cost_basis,
            aggregate_usd_value=aggregate_value or 0.0,
        )
        if not allowed:
            _release_ceiling_reservation()
            logger.debug(f"Should buy: FALSE - {spec_reason}")
            logger.info(f"  🚫 {spec_reason}")
            return True, spec_reason, open_positions_count

    return False, "", open_positions_count
