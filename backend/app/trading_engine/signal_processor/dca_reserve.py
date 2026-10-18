"""DCA reserve fence: open deals' remaining planned safety orders outrank NEW entries.

After a withdrawal every bot's percentage budget shrinks, so quote cash can be
scarcer than the sum of (planned ladders still to fill + a new base order).
Safety orders on existing deals take priority: a NEW base order is refused unless
available quote - reserve >= the base order. Exits and DCA never enter here.
The remaining-ladder figure is max_quote_allowed - deployed (the same remainder
_calculate_budget uses for a deal's own DCA); grace SOs are not reserved because
a deal's max_quote_allowed only grows just-in-time once it enters grace.
"""
import logging
from typing import Iterable, Optional

from sqlalchemy import select

from app.currency_utils import get_quote_currency
from app.models import Position
from app.trading_engine.position_quote import deployed_quote

logger = logging.getLogger(__name__)


def compute_dca_reserve(positions: Iterable, quote_currency: str) -> float:
    """Quote still needed by these positions' planned ladders (never negative)."""
    total = 0.0
    for pos in positions:
        if get_quote_currency(pos.product_id or "") != quote_currency:
            continue
        total += max(0.0, float(pos.max_quote_allowed or 0.0) - deployed_quote(pos))
    return total


async def dca_reserve_block(ctx, quote_amount: float) -> Optional[str]:
    """Reason to refuse a NEW base order of ``quote_amount``, or None to allow.

    Scoped strictly by the bot's account_id. Fails open when the balance cannot
    be read: the fail-closed TOCTOU guard at execution time still applies.
    """
    account_id = getattr(ctx.bot, "account_id", None)
    if account_id is None or quote_amount <= 0:
        return None
    quote_currency = get_quote_currency(ctx.product_id)
    result = await ctx.db.execute(
        select(Position).where(Position.account_id == account_id, Position.status == "open")
    )
    reserve = compute_dca_reserve(result.scalars().all(), quote_currency)
    if reserve <= 0:
        return None
    try:
        info = await ctx.exchange.get_balance(quote_currency)
        available = float(info.get("available", 0))
    except Exception as exc:
        logger.warning("DCA reserve gate skipped for %s: balance unreadable (%s)", ctx.product_id, exc)
        return None
    if available - reserve >= quote_amount:
        return None
    reason = (
        f"DCA reserve: open deals' remaining safety orders need {reserve:.8f} {quote_currency}"
        f" of {available:.8f} available; new base order {quote_amount:.8f} deferred"
    )
    logger.info(f"  ⏸ {ctx.product_id} blocked: {reason}")
    return reason
