"""
Limit-order snapshot cycle + orphan sweep.

The session-scoped monitoring path: snapshot pending limit orders in a short
read session, poll the exchange in parallel without holding a DB session,
then apply each result in its own short write session (via LimitOrderMonitor).
Also the periodic orphaned pending-order sweep.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import ORDER_STATUS_POLL_CONCURRENCY
from app.exchange_clients.base import ExchangeClient
from app.models import PendingOrder, Position
from app.performance_metrics import record_server_timing
from app.services.exchange_paper import exchange_is_paper
from app.services.exchange_service import get_exchange_client_for_account
from app.services.monitors.limit_order_monitor import LimitOrderMonitor

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingLimitOrderSnapshot:
    position_id: int
    account_id: int
    order_id: str
    base_amount: Optional[float]
    limit_price: Optional[float]


async def _snapshot_pending_limit_orders(db: AsyncSession) -> list[PendingLimitOrderSnapshot]:
    result = await db.execute(
        select(
            Position.id,
            Position.account_id,
            Position.limit_close_order_id,
            PendingOrder.base_amount,
            PendingOrder.limit_price,
        )
        .join(
            PendingOrder,
            (PendingOrder.order_id == Position.limit_close_order_id)
            & (PendingOrder.position_id == Position.id),
        )
        .where(
            Position.closing_via_limit.is_(True),
            Position.limit_close_order_id.isnot(None),
            Position.status == "open",
        )
    )
    snapshots: list[PendingLimitOrderSnapshot] = []
    for position_id, account_id, order_id, base_amount, limit_price in result.all():
        if account_id and order_id:
            snapshots.append(PendingLimitOrderSnapshot(
                position_id=position_id,
                account_id=account_id,
                order_id=order_id,
                base_amount=base_amount,
                limit_price=limit_price,
            ))
    return snapshots


async def _poll_limit_order_without_db(exchange: ExchangeClient, snapshot: PendingLimitOrderSnapshot) -> Optional[dict]:
    if snapshot.order_id.startswith("paper-"):
        fill_size = snapshot.base_amount or 0.0
        fill_value = (snapshot.limit_price or 0.0) * fill_size
        return {
            "status": "FILLED",
            "filled_size": str(fill_size),
            "filled_value": str(fill_value),
        }
    return await exchange.get_order(snapshot.order_id)


async def _apply_polled_limit_order(
    session_maker,
    snapshot: PendingLimitOrderSnapshot,
    exchange: ExchangeClient,
    order_data: Optional[dict],
) -> None:
    async with session_maker() as db:
        result = await db.execute(
            select(Position).where(
                Position.id == snapshot.position_id,
                Position.status == "open",
                Position.limit_close_order_id == snapshot.order_id,
            )
        )
        position = result.scalar_one_or_none()
        if not position:
            logger.info(
                "Position %s no longer needs limit-order monitoring; skipping %s",
                snapshot.position_id, snapshot.order_id,
            )
            return
        apply_exchange = exchange
        if await exchange_is_paper(exchange):
            refreshed = await get_exchange_client_for_account(db, snapshot.account_id)
            if refreshed:
                apply_exchange = refreshed
        monitor = LimitOrderMonitor(db, apply_exchange)
        await monitor.check_single_position_limit_order(position, pre_fetched_order_data=order_data)


async def _check_all_pending_limit_orders_scoped(session_maker) -> None:
    cycle_started = time.perf_counter()
    async with session_maker() as db:
        snapshots = await _snapshot_pending_limit_orders(db)

    snapshots_by_account: Dict[int, list[PendingLimitOrderSnapshot]] = {}
    for snapshot in snapshots:
        snapshots_by_account.setdefault(snapshot.account_id, []).append(snapshot)

    poll_ms_total = 0.0
    apply_ms_total = 0.0
    n_orders = len(snapshots)

    for account_id, account_snapshots in snapshots_by_account.items():
        async with session_maker() as db:
            exchange = await get_exchange_client_for_account(db, account_id)
        if not exchange:
            logger.warning(
                f"No exchange client for account {account_id}; "
                f"skipping {len(account_snapshots)} pending limit order(s) this cycle"
            )
            continue

        # Parallel exchange polls (bounded); sequential DB apply for session safety.
        sem = asyncio.Semaphore(ORDER_STATUS_POLL_CONCURRENCY)

        async def _poll_one(snapshot: PendingLimitOrderSnapshot):
            async with sem:
                return snapshot, await _poll_limit_order_without_db(exchange, snapshot)

        poll_started = time.perf_counter()
        poll_results = await asyncio.gather(
            *(_poll_one(s) for s in account_snapshots),
            return_exceptions=True,
        )
        poll_ms_total += (time.perf_counter() - poll_started) * 1000.0

        apply_started = time.perf_counter()
        for item in poll_results:
            if isinstance(item, BaseException):
                logger.error(
                    "Error polling limit order for account %s: %s",
                    account_id, item, exc_info=item,
                )
                continue
            snapshot, order_data = item
            try:
                await _apply_polled_limit_order(session_maker, snapshot, exchange, order_data)
            except Exception as e:
                logger.error(
                    "Error checking limit order %s for position %s: %s",
                    snapshot.order_id, snapshot.position_id, e, exc_info=True,
                )
        apply_ms_total += (time.perf_counter() - apply_started) * 1000.0

    if n_orders:
        cycle_ms = (time.perf_counter() - cycle_started) * 1000.0
        logger.info(
            "Limit-order monitor cycle: n_orders=%s poll_ms=%.1f apply_ms=%.1f total_ms=%.1f",
            n_orders, poll_ms_total, apply_ms_total, cycle_ms,
        )
        # Non-HTTP sample: method label MONITOR (not an HTTP verb).
        record_server_timing("MONITOR", "limit_order_cycle", cycle_ms)


async def check_all_pending_limit_orders(db: Optional[AsyncSession] = None, *, session_maker=None) -> None:
    """Check every position with a pending limit close order.

    Always uses the session-scoped read → parallel poll → sequential apply
    path. Production passes ``session_maker`` (or neither arg). A bare ``db``
    is wrapped with BoundSessionMaker for tests / rare injectors — there is
    no separate serial legacy loop.
    """
    if session_maker is None:
        if db is not None:
            from app.services.session_maker_mixin import BoundSessionMaker
            session_maker = BoundSessionMaker(db)
        else:
            from app.database import async_session_maker
            session_maker = async_session_maker
    await _check_all_pending_limit_orders_scoped(session_maker)


async def sweep_orphaned_pending_orders(db: AsyncSession) -> int:
    """Clean up pending_order records whose positions are already closed/cancelled.

    These are data hygiene issues — the position was closed by another path
    (market sell, manual close, etc.) but the pending_order record was never
    updated. Without cleanup they accumulate and cause confusion.

    Returns the number of records cleaned up.
    """
    try:
        stmt = (
            select(PendingOrder, Position.status)
            .join(Position, PendingOrder.position_id == Position.id)
            .where(
                PendingOrder.status.in_(["pending", "partially_filled"]),
                Position.status.in_(["closed", "cancelled"])
            )
        )
        result = await db.execute(stmt)
        rows = result.all()

        count = 0
        for po, pos_status in rows:
            logger.warning(
                f"Sweeping orphaned pending order {po.id} "
                f"(order: {po.order_id}, position: {po.position_id}, "
                f"position status: {pos_status})"
            )
            po.status = "orphaned"
            count += 1

        if count > 0:
            await db.commit()
            logger.info(f"Swept {count} orphaned pending order(s)")

        return count
    except Exception as e:
        logger.error(f"Error sweeping orphaned pending orders: {e}")
        return 0
