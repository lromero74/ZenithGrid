"""Best-effort cancel of open pending limit orders on the exchange.

Single helper for stop-bot, cancel-all, panic sell/cancel, and account reset
so we never delete or abandon DB ``PendingOrder`` rows while the exchange order
is still live.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot, PendingOrder, Position
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

_OPEN_STATUSES = ("pending", "partially_filled")


async def _load_open_pending_orders(
    db: AsyncSession,
    *,
    bot_id: Optional[int] = None,
    account_id: Optional[int] = None,
    position_ids: Optional[Sequence[int]] = None,
) -> List[PendingOrder]:
    """Load open pending orders scoped by bot, account, and/or position ids."""
    query = select(PendingOrder).where(PendingOrder.status.in_(_OPEN_STATUSES))

    if position_ids is not None:
        ids = list(position_ids)
        if not ids:
            return []
        query = query.where(PendingOrder.position_id.in_(ids))
    elif bot_id is not None:
        query = query.where(PendingOrder.bot_id == bot_id)
    elif account_id is not None:
        bot_ids = select(Bot.id).where(Bot.account_id == account_id)
        pos_ids = select(Position.id).where(Position.account_id == account_id)
        query = query.where(
            (PendingOrder.bot_id.in_(bot_ids)) | (PendingOrder.position_id.in_(pos_ids))
        )
    else:
        raise ValueError("bot_id, account_id, or position_ids is required")

    result = await db.execute(query)
    return list(result.scalars().all())


async def cancel_exchange_order_id(exchange: Any, order_id: Optional[str]) -> bool:
    """Best-effort cancel of a single exchange order id. Returns True if cancel ran."""
    if not order_id or exchange is None:
        return False
    if not hasattr(exchange, "cancel_order"):
        return False
    try:
        await exchange.cancel_order(order_id)
        return True
    except Exception as e:
        logger.warning("cancel_order(%s) failed (best-effort): %s", order_id, e)
        return False


async def cancel_pending_orders_on_exchange(
    db: AsyncSession,
    exchange: Any,
    *,
    bot_id: Optional[int] = None,
    account_id: Optional[int] = None,
    position_ids: Optional[Sequence[int]] = None,
    mark_cancelled: bool = True,
) -> Dict[str, int]:
    """Cancel open pending orders on the exchange and optionally mark them cancelled.

    Does not invent fills. Best-effort: exchange failures are logged and counted
    but do not raise. Returns ``{"attempted": N, "cancelled": N, "failed": N}``.
    """
    orders = await _load_open_pending_orders(
        db, bot_id=bot_id, account_id=account_id, position_ids=position_ids,
    )
    attempted = 0
    cancelled = 0
    failed = 0
    now = utcnow()

    for order in orders:
        order_id = getattr(order, "order_id", None)
        if not order_id:
            continue
        attempted += 1
        ok = await cancel_exchange_order_id(exchange, order_id)
        if ok:
            cancelled += 1
            if mark_cancelled:
                order.status = "canceled"
                order.canceled_at = now
        else:
            failed += 1
            # Still mark cancelled in DB so monitors stop tracking, but leave a
            # trail that the exchange cancel may have failed.
            if mark_cancelled:
                order.status = "canceled"
                order.canceled_at = now

    if attempted:
        await db.flush()
        logger.info(
            "cancel_pending_orders_on_exchange: attempted=%s cancelled=%s failed=%s "
            "(bot_id=%s account_id=%s position_ids=%s)",
            attempted, cancelled, failed, bot_id, account_id,
            list(position_ids) if position_ids is not None else None,
        )

    return {"attempted": attempted, "cancelled": cancelled, "failed": failed}


async def cancel_position_limit_close(
    exchange: Any,
    position: Position,
) -> bool:
    """Cancel a position's resting limit-close order and clear DB flags.

    Call this before force-market selling so the resting maker order cannot race.
    """
    order_id = getattr(position, "limit_close_order_id", None)
    was_closing = bool(getattr(position, "closing_via_limit", False))
    cancelled = False
    if was_closing and order_id:
        cancelled = await cancel_exchange_order_id(exchange, order_id)
    position.closing_via_limit = False
    position.limit_close_order_id = None
    return cancelled
