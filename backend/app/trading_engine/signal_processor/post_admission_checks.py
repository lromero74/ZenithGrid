"""Post-admission buy checks that run after a ceiling slot has been claimed.

Split out of buy_decision so the whole post-admission region lives in one place
and the caller's try/except-release guard covers all of it. If a check here is
added without a release on its rejection path, the bot's max concurrent deals
ratchets down one slot per rejected cycle.
"""
from __future__ import annotations

import logging
from typing import Optional, Tuple

from app.trading_engine.position_manager import get_deal_cooldown_remaining
from app.trading_engine.trade_context import TradeContext

from .buy_ceiling_reservation import _release_ceiling_reservation

logger = logging.getLogger(__name__)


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
