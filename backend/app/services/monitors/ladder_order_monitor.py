"""Limit-ladder fill monitor — reconciles resting ``ladder_step_N`` sell orders.

Same snapshot -> parallel poll -> short write session shape as the limit-close and
safety-order cycles (it reuses their snapshot dataclass and exchange poller); the booking
itself is ``trading_engine.ladder_exit.reconcile_ladder_order`` -> ``sell_bookkeeping``.
Kept separate from ``limit_order_snapshot`` because that cycle is keyed by the single
``Position.limit_close_order_id``, which a multi-order ladder cannot use.
"""

import asyncio
import logging
from typing import Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import ORDER_STATUS_POLL_CONCURRENCY
from app.models import PendingOrder, Position
from app.services.exchange_paper import exchange_is_paper
from app.services.exchange_service import get_exchange_client_for_account
from app.services.monitors.limit_order_snapshot import (
    PendingLimitOrderSnapshot,
    _poll_limit_order_without_db,
)
from app.trading_engine.ladder_exit import (
    OPEN_STATUSES, _is_ladder, cancel_leftover_ladder_steps, reconcile_ladder_order,
)

logger = logging.getLogger(__name__)


async def _snapshot_ladder_orders(db: AsyncSession) -> list[PendingLimitOrderSnapshot]:
    result = await db.execute(
        select(Position.id, Position.account_id, PendingOrder.order_id,
               PendingOrder.base_amount, PendingOrder.limit_price)
        .join(PendingOrder, PendingOrder.position_id == Position.id)
        .where(_is_ladder(), PendingOrder.status.in_(OPEN_STATUSES), Position.status == "open")
    )
    return [
        PendingLimitOrderSnapshot(position_id=pid, account_id=acct, order_id=oid,
                                  base_amount=base, limit_price=price)
        for pid, acct, oid, base, price in result.all() if acct and oid
    ]


async def _apply_polled_ladder_order(session_maker, snapshot, exchange, order_data: Optional[dict]) -> None:
    async with session_maker() as db:
        row = (await db.execute(
            select(PendingOrder, Position)
            .join(Position, PendingOrder.position_id == Position.id)
            .where(PendingOrder.order_id == snapshot.order_id,
                   PendingOrder.status.in_(OPEN_STATUSES),
                   Position.id == snapshot.position_id, Position.status == "open")
        )).first()
        if not row:
            logger.info("Ladder order %s no longer needs monitoring; skipping", snapshot.order_id)
            return
        pending, position = row
        apply_exchange = exchange
        if await exchange_is_paper(exchange):
            refreshed = await get_exchange_client_for_account(db, snapshot.account_id)
            if refreshed:
                apply_exchange = refreshed
        await reconcile_ladder_order(db, apply_exchange, position, pending, order_data or {})
        if position.status == "closed":
            await cancel_leftover_ladder_steps(db, apply_exchange, position)


async def _sweep_orphaned_steps(session_maker) -> None:
    """Cancel resting ladder steps whose position is no longer open (closed/cancelled by any path)."""
    async with session_maker() as db:
        rows = (await db.execute(
            select(Position.id, Position.account_id)
            .join(PendingOrder, PendingOrder.position_id == Position.id)
            .where(_is_ladder(), PendingOrder.status.in_(OPEN_STATUSES), Position.status != "open")
            .distinct()
        )).all()
    for position_id, account_id in rows:
        try:
            async with session_maker() as db:
                exchange = await get_exchange_client_for_account(db, account_id) if account_id else None
                position = await db.get(Position, position_id)
                if exchange is None or position is None:
                    logger.warning("Ladder sweep: no exchange/position for closed position %s", position_id)
                    continue
                logger.warning("Ladder sweep: position %s is %s but has resting ladder steps; cancelling",
                               position_id, position.status)
                await cancel_leftover_ladder_steps(db, exchange, position)
        except Exception as e:
            logger.error("Ladder sweep failed for position %s: %s", position_id, e, exc_info=True)


async def check_all_pending_ladder_orders(*, session_maker=None) -> None:
    """Reconcile every resting ladder step (one exchange client per account)."""
    if session_maker is None:
        from app.database import async_session_maker as session_maker
    async with session_maker() as db:
        snapshots = await _snapshot_ladder_orders(db)
    by_account: Dict[int, list[PendingLimitOrderSnapshot]] = {}
    for snap in snapshots:
        by_account.setdefault(snap.account_id, []).append(snap)
    for account_id, account_snaps in by_account.items():
        async with session_maker() as db:
            exchange = await get_exchange_client_for_account(db, account_id)
        if not exchange:
            logger.warning("No exchange client for account %s; skipping %d ladder order(s)",
                           account_id, len(account_snaps))
            continue
        sem = asyncio.Semaphore(ORDER_STATUS_POLL_CONCURRENCY)

        async def _poll(snap):
            async with sem:
                return snap, await _poll_limit_order_without_db(exchange, snap)

        for item in await asyncio.gather(*(_poll(s) for s in account_snaps), return_exceptions=True):
            if isinstance(item, BaseException):
                logger.error("Error polling ladder order for account %s: %s", account_id, item, exc_info=item)
                continue
            snap, order_data = item
            if not order_data:
                continue
            try:
                await _apply_polled_ladder_order(session_maker, snap, exchange, order_data)
            except Exception as e:
                logger.error("Error reconciling ladder order %s (position %s): %s",
                             snap.order_id, snap.position_id, e, exc_info=True)
    await _sweep_orphaned_steps(session_maker)
