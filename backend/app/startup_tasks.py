"""
Background startup tasks — monitor loops and event-bus wiring, launched from main.py lifespan.
"""

import asyncio
from app.utils.timeutil import utcnow
import logging
from app.utils.db_corruption import is_db_corruption_error
from app.services.monitors.limit_order_monitor import LimitOrderMonitor

logger = logging.getLogger(__name__)


# Background task for limit order monitoring
# Now works with per-position exchange clients from accounts
async def run_limit_order_monitor():
    """Background task that monitors pending limit orders"""
    from sqlalchemy import select

    from app.database import async_session_maker
    from app.models import Position
    from app.services.exchange_service import get_exchange_client_for_account
    from app.services.monitors.limit_order_snapshot import (
        check_all_pending_limit_orders,
        sweep_orphaned_pending_orders,
    )
    from app.services.monitors.ladder_order_monitor import check_all_pending_ladder_orders
    from app.services.monitors.safety_order_monitor import check_all_pending_safety_orders

    # Run startup reconciliation once
    logger.info("Running startup reconciliation for limit orders...")
    try:
        async with async_session_maker() as db:
            # Check ALL positions with limit_close_order_id (regardless of closing_via_limit flag)
            # This catches orphaned orders where the flag wasn't set
            result = await db.execute(
                select(Position).where(
                    Position.status == "open",
                    Position.limit_close_order_id.isnot(None)
                )
            )
            positions = result.scalars().all()

            if positions:
                logger.info(f"Found {len(positions)} positions with limit order IDs - checking each...")

                for position in positions:
                    # Ensure closing_via_limit flag is set (fix orphaned orders)
                    if not position.closing_via_limit:
                        logger.warning(
                            f"Position {position.id} has order ID but closing_via_limit is False - fixing..."
                        )
                        position.closing_via_limit = True

                    # Get exchange client and check order status
                    if position.account_id:
                        exchange = await get_exchange_client_for_account(db, position.account_id)
                        if exchange:
                            monitor = LimitOrderMonitor(db, exchange)
                            await monitor.check_single_position_limit_order(position)

                await db.commit()
                logger.info(f"Startup reconciliation complete: Checked {len(positions)} orders")
            else:
                logger.info("No pending limit orders to check")

            # Fix orphaned positions: closing_via_limit=True but no order ID
            # This can happen if a cancel+replace failed midway before restart
            orphaned = await db.execute(
                select(Position).where(
                    Position.status == "open",
                    Position.closing_via_limit.is_(True),
                    Position.limit_close_order_id.is_(None)
                )
            )
            orphaned_positions = orphaned.scalars().all()
            if orphaned_positions:
                logger.warning(
                    f"Found {len(orphaned_positions)} orphaned positions "
                    f"(closing_via_limit=True but no order ID) - clearing flags..."
                )
                for pos in orphaned_positions:
                    pos.closing_via_limit = False
                    logger.info(f"Fixed position {pos.id}: cleared closing_via_limit")
                await db.commit()
    except Exception as e:
        logger.error(f"Error in startup reconciliation: {e}", exc_info=True)

    # Main monitoring loop
    sweep_counter = 0
    SWEEP_INTERVAL = 30  # Every 30 iterations (5 minutes at 10s interval)

    while True:
        try:
            # These monitors snapshot DB IDs, close the read transaction, poll
            # the exchange, then reopen a short write session to apply changes.
            await check_all_pending_limit_orders(session_maker=async_session_maker)

            # Reconcile filled limit DCA *safety* orders as ADDs to their
            # positions (long BUY adds + short SELL adds). Distinct from the
            # close monitor above — must never close a position.
            await check_all_pending_safety_orders(session_maker=async_session_maker)

            # Opt-in thin-book limit ladders: book each filled ladder step as a
            # partial_sell (final fill closes the position).
            await check_all_pending_ladder_orders(session_maker=async_session_maker)

            # Periodic orphaned record sweep (every ~5 minutes)
            sweep_counter += 1
            if sweep_counter >= SWEEP_INTERVAL:
                sweep_counter = 0
                async with async_session_maker() as db:
                    await sweep_orphaned_pending_orders(db)
        except Exception as e:
            if is_db_corruption_error(e):
                logger.warning(f"Database corruption in limit order monitor loop; retrying next cycle: {e}")
            else:
                logger.error(f"Error in limit order monitor loop: {e}", exc_info=True)

        # Check every 10 seconds
        await asyncio.sleep(10)


# Background task for order reconciliation
async def run_order_reconciliation_monitor():
    """Background task that auto-fixes positions with missing fill data.

    Runs immediately on startup (catch crash-orphaned orders), then
    checks every 60 seconds.
    """
    from sqlalchemy import select

    from app.database import async_session_maker
    from app.models import Position
    from app.services.exchange_service import get_exchange_client_for_account
    from app.services.monitors.order_reconciliation_monitor import OrderReconciliationMonitor

    first_run = True
    while True:
        try:
            if first_run:
                logger.info("Running startup reconciliation for orphaned orders...")

            async with async_session_maker() as db:
                # Get positions that might need reconciliation (open positions)
                result = await db.execute(
                    select(Position).where(Position.status == "open")
                )
                positions = result.scalars().all()

                # Group by account_id to minimize exchange client creation
                positions_by_account = {}
                for pos in positions:
                    account_id = pos.account_id or 0
                    if account_id not in positions_by_account:
                        positions_by_account[account_id] = []
                    positions_by_account[account_id].append(pos)

                for account_id, account_positions in positions_by_account.items():
                    if account_id > 0:
                        exchange = await get_exchange_client_for_account(db, account_id)
                        if exchange:
                            monitor = OrderReconciliationMonitor(db, exchange, account_id=account_id)
                            await monitor.check_and_fix_orphaned_positions()

            if first_run:
                logger.info("Startup order reconciliation complete")
                first_run = False

        except Exception as e:
            if is_db_corruption_error(e):
                logger.warning(f"Database corruption in order reconciliation monitor loop; retrying next cycle: {e}")
            else:
                logger.error(f"Error in order reconciliation monitor loop: {e}", exc_info=True)
                if first_run:
                    logger.error(f"Startup order reconciliation error: {e}", exc_info=True)
            first_run = False

        # Check every 60 seconds (less frequent than limit orders)
        await asyncio.sleep(60)


# Background task for detecting missing orders
async def run_missing_order_detector():
    """Background task that detects orders on exchanges not recorded in our DB"""
    from sqlalchemy import select

    from app.database import async_session_maker
    from app.models import Account
    from app.services.exchange_service import get_exchange_client_for_account
    from app.services.monitors.order_reconciliation_monitor import MissingOrderDetector

    # Wait 2 minutes after startup before first check
    await asyncio.sleep(120)

    while True:
        try:
            async with async_session_maker() as db:
                # Check all active accounts (not just account_id=1)
                result = await db.execute(
                    select(Account).where(Account.is_active.is_(True))
                )
                accounts = result.scalars().all()

                for account in accounts:
                    try:
                        exchange = await get_exchange_client_for_account(
                            db, account.id
                        )
                        if exchange:
                            detector = MissingOrderDetector(db, exchange, account_id=account.id)
                            await detector.check_for_missing_orders()
                    except Exception as e:
                        logger.error(
                            f"Error checking missing orders for account "
                            f"{account.id}: {e}"
                        )
        except Exception as e:
            if is_db_corruption_error(e):
                logger.warning(f"Database corruption in missing order detector loop; retrying next cycle: {e}")
            else:
                logger.error(f"Error in missing order detector loop: {e}", exc_info=True)

        # Check every 5 minutes
        await asyncio.sleep(300)


def _wire_event_bus_subscribers() -> None:
    """Register event bus subscribers. Called once from startup_event().

    All handlers run fire-and-forget (see InProcessEventBus.publish).
    Handler exceptions are caught by the bus — polling fallback ensures correctness.
    """
    from app.event_bus import (
        event_bus, ORDER_FILLED, BOT_STARTED, BOT_STOPPED, POSITION_CLOSED,
        POSITION_OPENED,
    )
    from app.indicators.ai_opinion_logger import on_position_closed
    from app.services.telegram_service import (
        notify_order_filled, notify_position_opened,
        notify_position_closed, notify_bot_started, notify_bot_stopped,
    )
    from app.monitor.scheduler import scheduler as _scheduler

    async def _on_order_filled(payload) -> None:
        """Trigger auto-buy and rebalance monitors immediately after any fill.

        Uses APScheduler job.modify(next_run_time=now) to fire the jobs at the
        next scheduler tick rather than calling run_once() directly. This preserves
        max_instances=1 + coalesce=True protection against concurrent runs.
        """
        for job_id in ("auto_buy_monitor", "rebalance_monitor"):
            try:
                job = _scheduler.get_job(job_id)
                if job:
                    job.modify(next_run_time=utcnow())
            except Exception:
                pass  # Graceful degradation — periodic polling still runs

    async def _on_bot_event(payload) -> None:
        logger.info("Bot event: %s bot_id=%s", type(payload).__name__, payload.bot_id)

    event_bus.subscribe(ORDER_FILLED, _on_order_filled)
    event_bus.subscribe(ORDER_FILLED, notify_order_filled)
    event_bus.subscribe(BOT_STARTED, _on_bot_event)
    event_bus.subscribe(BOT_STARTED, notify_bot_started)
    event_bus.subscribe(BOT_STOPPED, _on_bot_event)
    event_bus.subscribe(BOT_STOPPED, notify_bot_stopped)
    event_bus.subscribe(POSITION_CLOSED, on_position_closed)
    event_bus.subscribe(POSITION_CLOSED, notify_position_closed)
    event_bus.subscribe(POSITION_OPENED, notify_position_opened)

    logger.info(
        "Event bus: subscribers wired "
        "(order.filled → auto_buy + rebalance + telegram, "
        "position.closed → ai_opinion_log + telegram, "
        "position.opened → telegram, "
        "bot.started/stopped → telegram)"
    )
