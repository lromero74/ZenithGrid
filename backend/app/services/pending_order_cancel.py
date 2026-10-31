"""Best-effort cancel of open pending limit orders on the exchange.

Single helper for stop-bot, cancel-all, panic sell/cancel, and account reset
so we never delete or abandon DB ``PendingOrder`` rows while the exchange order
is still live.
"""
from __future__ import annotations

import asyncio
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


async def cancel_exchange_order_id(
    exchange: Any, order_id: Optional[str], *, max_retries: int = 2,
) -> bool:
    """Best-effort cancel of a single exchange order id. Returns True if cancel ran.

    Retries a few times on failure so a single blip does not leave live makers.
    """
    if not order_id or exchange is None:
        return False
    if not hasattr(exchange, "cancel_order"):
        return False
    last_err: Optional[Exception] = None
    for attempt in range(max(1, max_retries)):
        try:
            await exchange.cancel_order(order_id)
            return True
        except Exception as e:
            last_err = e
            if attempt + 1 < max_retries:
                logger.warning(
                    "cancel_order(%s) attempt %s/%s failed: %s — retrying",
                    order_id, attempt + 1, max_retries, e,
                )
    logger.warning(
        "cancel_order(%s) failed after %s attempt(s): %s",
        order_id, max_retries, last_err,
    )
    return False


_TERMINAL_ORDER_STATUSES = frozenset({
    "CANCELLED", "CANCELED", "FILLED", "EXPIRED", "FAILED", "DONE", "SETTLED",
})
_OPEN_ORDER_STATUSES = frozenset({
    "OPEN", "PENDING", "ACTIVE", "NEW", "PARTIALLY_FILLED", "PARTIAL", "QUEUED",
})


async def _order_terminal_state(exchange: Any, order_id: str) -> Optional[bool]:
    """Exchange order terminal state when knowable.

    Returns:
        True  — order is terminal (cancelled/filled/…)
        False — order is still open on the exchange
        None  — cannot determine (no get_order, error, empty/unknown status)
    """
    if exchange is None or not hasattr(exchange, "get_order"):
        return None
    get_order = getattr(exchange, "get_order", None)
    if get_order is None or not callable(get_order):
        return None
    try:
        details = await get_order(order_id)
    except Exception:
        return None
    if not details or not isinstance(details, dict):
        return None
    status = str(details.get("status", "") or "").upper().strip()
    if not status:
        return None
    if status in _TERMINAL_ORDER_STATUSES:
        return True
    if status in _OPEN_ORDER_STATUSES:
        return False
    return None


async def _order_confirmed_terminal(exchange: Any, order_id: str) -> bool:
    """True if exchange reports the order already terminal (cancel not needed)."""
    return await _order_terminal_state(exchange, order_id) is True


async def _poll_order_until_terminal(
    exchange: Any,
    order_id: str,
    *,
    attempts: int = 3,
    delay_seconds: float = 0.35,
) -> Optional[bool]:
    """Brief poll after cancel_order for exchange status lag.

    Returns True if terminal, False if still open after attempts, None if
    status cannot be determined.
    """
    last: Optional[bool] = None
    for i in range(max(1, attempts)):
        if i > 0:
            await asyncio.sleep(delay_seconds)
        last = await _order_terminal_state(exchange, order_id)
        if last is True:
            return True
        if last is None:
            # Unknown — stop polling; caller may trust cancel_ok
            return None
    return last


def _is_ladder_row(order: Any) -> bool:
    return str(getattr(order, "trade_type", "") or "").startswith("ladder_step")


async def _book_ladder_fills(
    db: AsyncSession, exchange: Any, order: Any, siblings: Sequence[Any] = (),
) -> bool:
    """Book any fill of a limit-ladder step (fills are real sells, never to be lost on cancel).

    Reads the live order and runs the ladder reconcile, which books only the delta over what the
    row already holds, so it is safe to call before AND after the cancel. Failures are logged,
    never raised (a failed read must not block the cancel; the monitor reconciles open rows), and
    the session is rolled back so half-applied booking state can never be flushed by a later commit.
    Returns False only when it had to roll back (the caller must re-apply its own unflushed edits).

    Commit contract: ``reconcile_ladder_order`` COMMITS, which commits the whole session including
    the caller's earlier uncommitted work (a success is durable, SAVEPOINT or not). A failure
    before the commit undoes only the booking (SAVEPOINT). If the commit itself fails the DB
    discards the entire transaction, the caller's uncommitted work included; this function still
    returns False without raising and the row stays open for the monitor. Callers that must not
    lose edits should commit them before cancelling (the cancel is a commit point anyway).
    """
    get_order = getattr(exchange, "get_order", None)
    if not callable(get_order):
        return True
    try:
        data = await get_order(order.order_id)
    except Exception as e:  # nothing was touched: no rollback, the cancel (and the monitor) carry on
        logger.error("cancel_pending: reading ladder order %s failed: %s", order.order_id, e, exc_info=True)
        return True
    if not isinstance(data, dict) or not data:
        return True
    position = None
    order_id = order.order_id  # read before a savepoint rollback expires the instance
    try:
        # local import: trading_engine sits above services; ladder_exit imports services — keep deferred
        from app.trading_engine.ladder_exit import reconcile_ladder_order
        position = await db.get(Position, order.position_id)
        if position is not None:
            # SAVEPOINT: a failure undoes only this booking, never the caller's other uncommitted work
            # (manual, not ``async with``: the booking commits itself, which a context manager forbids)
            savepoint = await db.begin_nested()
            try:
                await reconcile_ladder_order(db, exchange, position, order, data)
            except BaseException:
                if savepoint.is_active:
                    await savepoint.rollback()
                raise
        return True
    except Exception as e:
        logger.error("cancel_pending: booking ladder fills for %s failed: %s", order_id, e, exc_info=True)
        await _rollback_and_reload(db, order, position, *[o for o in siblings if o is not order])
        return False


async def _rollback_and_reload(db: AsyncSession, *objs: Any) -> None:
    """After a failed booking (its SAVEPOINT already rolled back), reload the objects the caller holds.

    Only the booking's own writes were undone, so the caller's other pending changes survive.
    """
    try:
        for obj in objs:
            if obj is not None:
                await db.refresh(obj)
    except Exception as e:
        logger.error("cancel_pending: rollback after failed ladder booking failed: %s", e, exc_info=True)


def _remark_canceled(marked: Sequence[Any], now: Any) -> None:
    for o in marked:
        o.status, o.canceled_at = "canceled", now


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

    Only marks DB status ``canceled`` when the exchange cancel succeeds **or**
    the order is already terminal on the exchange. Failed cancels leave the row
    in an open status so safety/limit monitors keep reconciling live makers.

    Returns ``{"attempted": N, "cancelled": N, "failed": N}``.

    Commit contract: booking a ladder step's fill commits the session (see ``_book_ladder_fills``),
    so any caller edits pending at that point are committed with it - or, if that commit fails,
    discarded with it. Commit your own edits BEFORE calling this when losing them would matter.
    """
    orders = await _load_open_pending_orders(
        db, bot_id=bot_id, account_id=account_id, position_ids=position_ids,
    )
    attempted = 0
    cancelled = 0
    failed = 0
    now = utcnow()
    marked: List[Any] = []  # rows marked canceled this call (unflushed; a booking rollback would drop them)

    for order in orders:
        order_id = getattr(order, "order_id", None)
        if not order_id:
            continue
        attempted += 1
        ladder = _is_ladder_row(order)
        if ladder:
            if not await _book_ladder_fills(db, exchange, order, orders):  # fill-before-cancel
                _remark_canceled(marked, now)
            if order.status not in _OPEN_STATUSES:
                cancelled += 1  # fully filled (or already terminal): nothing left to cancel
                continue
        cancel_ok = await cancel_exchange_order_id(exchange, order_id)
        # Confirm via get_order when available:
        # - terminal → success (even if cancel API failed — already gone)
        # - still open after cancel → brief poll (exchange lag), then leave pending
        # - unknown / no get_order → trust cancel_order return
        terminal = await _order_terminal_state(exchange, order_id)
        if terminal is not True and cancel_ok and hasattr(exchange, "get_order"):
            terminal = await _poll_order_until_terminal(exchange, order_id)
        if terminal is True:
            ok = True
        elif terminal is False:
            ok = False
            if cancel_ok:
                logger.info(
                    "cancel_pending: cancel accepted for %s but get_order still "
                    "open after poll — leaving status=%s for monitor reconcile",
                    order_id, getattr(order, "status", None),
                )
        else:
            ok = cancel_ok
        if ladder and ok:
            if not await _book_ladder_fills(db, exchange, order, orders):  # a fill may have landed mid-cancel
                _remark_canceled(marked, now)
                ok = False  # unbooked fill: keep the row open so the monitor books it, never mark it canceled
        if ok:
            cancelled += 1
            if mark_cancelled and order.status in _OPEN_STATUSES:
                order.status = "canceled"
                order.canceled_at = now
                marked.append(order)
        else:
            failed += 1
            # Leave status pending/partially_filled so monitors still track a
            # live exchange order. Marking canceled here would orphan fills.
            logger.warning(
                "cancel_pending: exchange cancel not confirmed for %s — leaving status=%s",
                order_id, getattr(order, "status", None),
            )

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


async def clear_limit_closes_for_bot(
    db: AsyncSession,
    exchange: Any,
    bot_id: int,
) -> int:
    """Cancel and clear Position limit-close flags for open positions on a bot.

    ``cancel_pending_orders_on_exchange`` only touches PendingOrder rows; limit
    TP closes also set ``closing_via_limit`` / ``limit_close_order_id`` which
    must be cleared so the signal path does not hold forever after stop.
    """
    result = await db.execute(
        select(Position).where(
            Position.bot_id == bot_id,
            Position.status == "open",
            Position.closing_via_limit.is_(True),
        )
    )
    positions = list(result.scalars().all())
    cleared = 0
    for pos in positions:
        try:
            await cancel_position_limit_close(exchange, pos)
            cleared += 1
        except Exception as e:
            logger.warning(
                "clear_limit_closes_for_bot: position %s failed: %s", pos.id, e,
            )
            # Always clear flags so sells are not blocked on a dead limit-close
            pos.closing_via_limit = False
            pos.limit_close_order_id = None
            cleared += 1
    if cleared:
        await db.flush()
    return cleared


async def cancel_pending_for_bots(
    db: AsyncSession,
    bots: Sequence[Any],
) -> Dict[str, int]:
    """Best-effort cancel resting orders for a list of bots (one client per account).

    Used when bots are deactivated by seasonality, delist monitor, panic stop,
    etc. so ``is_active=False`` does not leave live maker orders on the exchange.
    Also clears position limit-close flags for each bot.
    """
    # local import: breaks cycle with app.services.exchange_service — do NOT lift to top-level
    from app.services.exchange_service import get_exchange_client_for_account

    totals = {"attempted": 0, "cancelled": 0, "failed": 0, "bots": 0, "limit_closes": 0}
    by_account: Dict[Any, List[Any]] = {}
    for bot in bots:
        account_id = getattr(bot, "account_id", None)
        if account_id is None:
            continue
        by_account.setdefault(account_id, []).append(bot)

    for account_id, account_bots in by_account.items():
        try:
            exchange = await get_exchange_client_for_account(db, account_id)
        except Exception as e:
            logger.warning(
                "cancel_pending_for_bots: no exchange for account %s: %s",
                account_id, e,
            )
            continue
        if exchange is None:
            logger.warning(
                "cancel_pending_for_bots: exchange client missing for account %s",
                account_id,
            )
            continue
        for bot in account_bots:
            bot_id = getattr(bot, "id", None)
            if bot_id is None:
                continue
            try:
                result = await cancel_pending_orders_on_exchange(
                    db, exchange, bot_id=bot_id, mark_cancelled=True,
                )
                totals["attempted"] += result.get("attempted", 0)
                totals["cancelled"] += result.get("cancelled", 0)
                totals["failed"] += result.get("failed", 0)
                totals["limit_closes"] += await clear_limit_closes_for_bot(
                    db, exchange, bot_id,
                )
                totals["bots"] += 1
            except Exception as e:
                logger.warning(
                    "cancel_pending_for_bots: bot %s failed: %s", bot_id, e,
                )
    return totals
