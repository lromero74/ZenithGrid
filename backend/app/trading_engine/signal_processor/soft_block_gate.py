"""Soft-block-losers gate for new-position buys.

Split out of ``buy_decision`` to keep that module under the file-size cap.

The gate is ADVISORY (fail open): any lookup error means no block, so a
soft-block outage can never stop a bot from trading.
"""

import logging
from typing import Optional

from app.models import Position
from app.trading_engine.trade_context import TradeContext

logger = logging.getLogger(__name__)


async def _evaluate_soft_block(
    ctx: TradeContext, position: Optional[Position],
) -> Optional[str]:
    """Refuse new positions on the account's bottom-N realized-PnL pairs.

    Returns the user-facing block reason, or None when the deal may proceed.
    DCA/adds to open positions (position is not None) are exempt, as are
    accounts with no config, a disabled switch, or N=0.
    """
    if position is not None:
        return None
    account_id = ctx.bot.account_id
    if account_id is None:
        return None
    from app.services.soft_block_service import get_soft_blocked_pairs

    try:
        blocked = await get_soft_blocked_pairs(ctx.db, account_id)
    except Exception as exc:
        # Fail open like the collapse gate: a soft-block lookup error must
        # never halt trading; the pair simply stays eligible this cycle.
        logger.warning("Soft-block lookup failed open for account %s: %s", account_id, exc)
        return None
    entry = blocked.get(ctx.product_id)
    if entry is None:
        return None
    reason = (
        f"{ctx.product_id} is soft-blocked: ranked #{entry['rank']} loser by 30d realized PnL "
        f"({entry['pnl_usd']:+.2f} USD) on this account; new deals only (open deals unaffected)"
    )
    logger.debug(f"Should buy: FALSE - {reason}")
    logger.info(f"  🚫 soft-block (loser): {reason}")
    return reason
