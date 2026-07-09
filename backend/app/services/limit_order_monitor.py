"""
Limit Order Monitoring Service

Monitors pending limit orders and updates positions when they fill.
Runs as a background task to check order status periodically.

Exchange-agnostic: works with any ExchangeClient implementation
(Coinbase, ByBit, MT5, PropGuard wrapper).
"""

import asyncio
import logging
import time
from app.utils.timeutil import utcnow
from dataclasses import dataclass
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import ORDER_STATUS_POLL_CONCURRENCY
from app.exchange_clients.base import ExchangeClient
from app.models import PendingOrder, Position, Trade
from app.performance_metrics import record_server_timing
from app.trading_engine.execution_mode import passive_limit_price
from app.services.pnl_service import calculate_realized_spot_profit
from app.services.exit_provenance import record_exit_provenance
from app.services.exchange_service import get_exchange_client_for_account
from app.services.websocket_manager import OrderFillEvent
from app.services.broadcast_backend import broadcast_backend

logger = logging.getLogger(__name__)
_PREFETCH_NOT_PROVIDED = object()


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
        is_paper = False
        if hasattr(exchange, "is_paper_trading") and callable(exchange.is_paper_trading):
            is_paper = exchange.is_paper_trading() is True
        if is_paper:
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
        record_server_timing("BG", "limit_order_monitor", cycle_ms)


async def check_all_pending_limit_orders(db: Optional[AsyncSession] = None, *, session_maker=None) -> None:
    """Check every position with a pending limit close order.

    Groups positions by account so the exchange client is resolved once per
    account instead of once per position.
    """
    if session_maker is not None:
        await _check_all_pending_limit_orders_scoped(session_maker)
        return
    if db is None:
        from app.database import async_session_maker
        await _check_all_pending_limit_orders_scoped(async_session_maker)
        return

    result = await db.execute(
        select(Position).where(
            Position.closing_via_limit.is_(True),
            Position.limit_close_order_id.isnot(None),
            Position.status == "open",
        )
    )
    positions = result.scalars().all()

    positions_by_account: Dict[int, list] = {}
    for position in positions:
        if position.account_id:
            positions_by_account.setdefault(position.account_id, []).append(position)

    for account_id, account_positions in positions_by_account.items():
        exchange = await get_exchange_client_for_account(db, account_id)
        if not exchange:
            logger.warning(
                f"No exchange client for account {account_id}; "
                f"skipping {len(account_positions)} pending limit order(s) this cycle"
            )
            continue
        monitor = LimitOrderMonitor(db, exchange)
        for position in account_positions:
            await monitor.check_single_position_limit_order(position)


class LimitOrderMonitor:
    """Monitors limit orders and processes fills"""

    def __init__(self, db: AsyncSession, exchange: ExchangeClient):
        self.db = db
        self.exchange = exchange
        # Bot display names looked up for fill notifications — cached for the
        # life of this monitor (one cycle) so repeated fills don't re-query.
        self._bot_name_cache: Dict[int, Optional[str]] = {}

    async def _get_bot_name(self, bot_id: Optional[int]) -> Optional[str]:
        """Bot display name for notifications, cached per monitor instance."""
        if not bot_id:
            return None
        if bot_id not in self._bot_name_cache:
            from app.models import Bot
            result = await self.db.execute(select(Bot.name).where(Bot.id == bot_id))
            self._bot_name_cache[bot_id] = result.scalars().first()
        return self._bot_name_cache[bot_id]

    async def check_single_position_limit_order(
        self, position: Position, pre_fetched_order_data: Any = _PREFETCH_NOT_PROVIDED,
    ):
        """Check a single position's limit order status"""
        try:
            if not position.limit_close_order_id:
                logger.warning(f"Position {position.id} marked as closing_via_limit but has no order ID")
                return

            # Get the pending order record
            pending_order_query = select(PendingOrder).where(PendingOrder.order_id == position.limit_close_order_id)
            pending_order_result = await self.db.execute(pending_order_query)
            pending_order = pending_order_result.scalars().first()

            if not pending_order:
                logger.warning(
                    f"No pending order found for position {position.id}, order ID {position.limit_close_order_id}"
                )
                return

            # Paper orders are always immediately filled — auto-resolve them
            # PaperTradingClient.create_limit_order() delegates to create_market_order()
            # which fills instantly. If a paper order is still "pending", it's a phantom record.
            if position.limit_close_order_id.startswith("paper-"):
                fill_size = pending_order.base_amount or position.total_base_acquired
                fill_value = pending_order.limit_price * fill_size
                logger.info(
                    f"Position {position.id}: Auto-resolving paper order "
                    f"{position.limit_close_order_id} as filled "
                    f"({fill_size} @ {pending_order.limit_price:.8f})"
                )
                synthetic_order_data = {
                    "status": "FILLED",
                    "filled_size": str(fill_size),
                    "filled_value": str(fill_value),
                }
                await self._process_order_completion(position, pending_order, synthetic_order_data, "FILLED")
                return

            # Fetch order status from exchange unless the session-scoped monitor
            # already polled it outside the DB transaction.
            if pre_fetched_order_data is _PREFETCH_NOT_PROVIDED:
                order_data = await self.exchange.get_order(position.limit_close_order_id)
            else:
                order_data = pre_fetched_order_data

            if not order_data:
                logger.warning(f"Could not fetch order data for {position.limit_close_order_id}")
                return

            order_status = order_data.get("status", "UNKNOWN").upper()
            logger.info(f"Position {position.id} limit order {position.limit_close_order_id} status: {order_status}")

            # Handle different order statuses
            if order_status in ["FILLED", "CANCELLED", "EXPIRED", "FAILED"]:
                await self._process_order_completion(position, pending_order, order_data, order_status)
            elif order_status in ["OPEN", "PENDING"]:
                # Check for partial fills
                await self._process_partial_fills(position, pending_order, order_data)

                # Check if order has been pending too long and should fallback to bid
                await self._check_bid_fallback(position, pending_order, order_data)
            else:
                logger.warning(
                    f"Position {position.id}: Unrecognized order status '{order_status}' "
                    f"for order {position.limit_close_order_id}"
                )

        except Exception as e:
            logger.error(f"Error checking limit order for position {position.id}: {e}")

    async def _process_partial_fills(self, position: Position, pending_order: PendingOrder, order_data: dict):
        """Process partial fills for a limit order"""
        try:
            # Extract fill information from order data
            filled_size = float(order_data.get("filled_size") or 0)
            filled_value = float(order_data.get("filled_value") or 0)

            if filled_size > 0:
                # Check if there are NEW fills since last check
                previous_filled = pending_order.filled_base_amount or 0
                new_fill_size = filled_size - previous_filled

                if new_fill_size > 0:
                    # Calculate new fill value (proportional to new fill size)
                    avg_fill_price = filled_value / filled_size if filled_size > 0 else 0
                    new_fill_value = new_fill_size * avg_fill_price
                    total_fees = float(order_data.get("total_fees", 0) or 0)
                    new_fill_fee = total_fees * (new_fill_value / filled_value) if filled_value > 0 else 0.0

                    logger.info(
                        f"Position {position.id} NEW partial fill detected: "
                        f"{new_fill_size} @ {avg_fill_price} BTC "
                        f"(total filled: {filled_size}/{pending_order.base_amount})"
                    )

                    # Create sell trade for the NEW partial fill
                    trade = Trade(
                        position_id=position.id,
                        timestamp=utcnow(),
                        side="sell",
                        quote_amount=new_fill_value,
                        base_amount=new_fill_size,
                        price=avg_fill_price,
                        trade_type="limit_close_partial",
                        order_id=position.limit_close_order_id,
                        fee_quote=new_fill_fee,
                    )
                    self.db.add(trade)

                    # Fetch bot name for notification (cached per monitor)
                    bot_name = await self._get_bot_name(position.bot_id)

                    # Broadcast partial fill notification
                    is_paper = (hasattr(self.exchange, 'is_paper_trading')
                                and callable(self.exchange.is_paper_trading)
                                and self.exchange.is_paper_trading())
                    await broadcast_backend.broadcast_order_fill(OrderFillEvent(
                        fill_type="partial_fill",
                        product_id=position.product_id,
                        bot_name=bot_name,
                        base_amount=new_fill_size,
                        quote_amount=new_fill_value,
                        price=avg_fill_price,
                        position_id=position.id,
                        user_id=position.user_id,
                        is_paper_trading=is_paper,
                    ))

                    # Publish domain event (best-effort)
                    try:
                        from app.event_bus import event_bus, ORDER_FILLED, OrderFilledPayload
                        await event_bus.publish(ORDER_FILLED, OrderFilledPayload(
                            position_id=position.id,
                            user_id=position.user_id,
                            product_id=position.product_id,
                            fill_type="partial_fill",
                            quote_amount=new_fill_value,
                            base_amount=new_fill_size,
                            price=avg_fill_price,
                            is_paper_trading=is_paper,
                        ))
                    except Exception as _eb_err:
                        logger.warning(f"Event bus publish failed (non-critical): {_eb_err}")

                    # Update position totals (reduce remaining base, add quote received)
                    if not position.total_quote_received:
                        position.total_quote_received = 0
                    position.total_quote_received += new_fill_value
                    position.exit_fees_quote = (position.exit_fees_quote or 0.0) + new_fill_fee

                    # Recalculate profit based on what's been sold so far
                    position.profit_quote, position.profit_percentage = calculate_realized_spot_profit(
                        position.total_quote_spent, position.total_quote_received,
                        position.entry_fees_quote or 0.0, position.exit_fees_quote or 0.0,
                    )

                # Update pending order with current fill information
                pending_order.filled_base_amount = filled_size
                pending_order.filled_quote_amount = filled_value
                pending_order.remaining_base_amount = pending_order.base_amount - filled_size
                pending_order.filled_price = filled_value / filled_size if filled_size > 0 else 0

                # Update status to partially_filled if not fully filled
                if filled_size < pending_order.base_amount:
                    pending_order.status = "partially_filled"
                    logger.info(
                        f"Position {position.id} partial fill status: "
                        f"{filled_size}/{pending_order.base_amount} filled, "
                        f"{pending_order.remaining_base_amount} remaining"
                    )

                await self.db.commit()

        except Exception as e:
            logger.error(f"Error processing partial fills for position {position.id}: {e}", exc_info=True)
            await self.db.rollback()
            # Re-raise so the caller knows the partial fill wasn't recorded.
            # Without this, the same partial fill is detected again next cycle
            # (pending_order.filled_base_amount wasn't updated), potentially
            # creating a duplicate trade record.
            raise

    async def _check_post_only_reprice(self, position: Position, pending_order: PendingOrder, order_data: dict):
        """Reprice a stale post-only close order at the NEW touch (best ask).

        Post-only orders are maker-guaranteed and never cross to the taker side.
        When one sits unfilled past ``post_only_timeout_seconds`` we cancel-and-
        replace it at the current best ask (still maker), up to
        ``post_only_max_reprices`` chases — after that it's left resting rather
        than crossing. Repricing is skipped if the new ask no longer clears the
        profit floor (so we never chase profit away) or if partially filled.
        """
        try:
            from app.models import Bot
            from sqlalchemy import select

            bot = (await self.db.execute(select(Bot).where(Bot.id == position.bot_id))).scalars().first()
            bot_config = (bot.strategy_config if bot else {}) or {}
            position_config = position.strategy_config_snapshot or {}

            if not bot_config.get("limit_order_fallback_enabled", True):
                return

            timeout_seconds = bot_config.get("post_only_timeout_seconds", 45)
            max_reprices = bot_config.get("post_only_max_reprices", 5)

            # Never disturb a partially-filled order.
            if float(order_data.get("filled_size") or 0) > 0:
                return

            time_elapsed = (utcnow() - pending_order.created_at).total_seconds()
            if time_elapsed < timeout_seconds:
                return

            if (pending_order.reprice_count or 0) >= max_reprices:
                logger.info(
                    f"Position {position.id}: post-only reprice cap ({max_reprices}) reached "
                    f"- leaving order resting (never crossing to taker)"
                )
                return

            # New touch: a close (SELL) rests at the best ask.
            ticker = await self.exchange.get_ticker(position.product_id)
            new_price = passive_limit_price("SELL", ticker)
            if new_price is None:
                logger.warning(f"Position {position.id}: no ask for post-only reprice; will retry")
                return

            # Don't churn if the touch hasn't moved.
            if abs(new_price - (pending_order.limit_price or 0)) < 1e-12:
                return

            # Don't chase profit away: only reprice if the new ask still clears the floor.
            min_profit_pct = position_config.get("min_profit_for_conditions")
            if min_profit_pct is None:
                min_profit_pct = position_config.get(
                    "take_profit_percentage", bot_config.get("min_profit_threshold_pct", 0.5)
                )
            spent = position.total_quote_spent or 0
            profit_pct = ((position.total_base_acquired * new_price - spent) / spent * 100) if spent > 0 else 0
            if profit_pct < min_profit_pct:
                logger.info(
                    f"Position {position.id}: new ask {new_price:.8f} profit {profit_pct:.2f}% "
                    f"< floor {min_profit_pct}% - leaving post-only order resting"
                )
                return

            from app.product_precision import format_quote_amount_for_product
            formatted = format_quote_amount_for_product(new_price, position.product_id)
            try:
                edit_result = await self.exchange.edit_order(order_id=pending_order.order_id, price=formatted)
                if edit_result.get("error_response"):
                    raise Exception(edit_result["error_response"].get("message", "edit failed"))
            except Exception as edit_err:
                # edit_order can't be used (e.g. would cross); log and retry next cycle.
                logger.warning(f"Position {position.id}: post-only reprice edit failed: {edit_err}")
                return

            pending_order.limit_price = new_price
            pending_order.reprice_count = (pending_order.reprice_count or 0) + 1
            pending_order.created_at = utcnow()  # restart the timeout window
            await self.db.commit()
            logger.info(
                f"🔁 Position {position.id}: post-only close repriced to ask {new_price:.8f} "
                f"(chase {pending_order.reprice_count}/{max_reprices}, still maker)"
            )
        except Exception as e:
            logger.error(f"Position {position.id}: post-only reprice error: {e}")

    async def _check_bid_fallback(self, position: Position, pending_order: PendingOrder, order_data: dict):
        """
        Check if limit order has been pending too long and should fall back to bid price

        If order has been open for > 60 seconds without filling, cancel and replace
        at bid price (more aggressive) if bid still meets profit threshold.

        IMPORTANT: Manual orders (is_manual=True) are NEVER auto-adjusted.
        User's GTC/GTD preference must be honored.
        """
        try:
            # CRITICAL: Skip bid fallback for manual orders
            # Manual orders are placed by user through UI - respect their time_in_force choice
            if pending_order.is_manual:
                logger.debug(
                    f"Position {position.id}: Skipping bid fallback for manual order "
                    f"(time_in_force={pending_order.time_in_force})"
                )
                return
            # Post-only orders MUST NOT fall back to the bid (that crosses ->
            # taker, defeating the maker guarantee). Reprice at the new touch.
            if pending_order.is_post_only:
                await self._check_post_only_reprice(position, pending_order, order_data)
                return
            # Get bot configuration for timeout and profit threshold
            from app.models import Bot
            from sqlalchemy import select

            bot_query = select(Bot).where(Bot.id == position.bot_id)
            bot_result = await self.db.execute(bot_query)
            bot = bot_result.scalars().first()

            if not bot:
                return

            # Get config parameters - use POSITION's frozen config for profit threshold
            bot_config = bot.strategy_config or {}
            position_config = position.strategy_config_snapshot or {}

            fallback_enabled = bot_config.get("limit_order_fallback_enabled", True)
            timeout_seconds = bot_config.get("limit_order_timeout_seconds", 60)

            # Use take_profit_percentage as the profit floor for limit order fallback
            # Legacy: also check min_profit_for_conditions for old configs
            min_profit_threshold_pct = position_config.get("min_profit_for_conditions")
            if min_profit_threshold_pct is None:
                min_profit_threshold_pct = position_config.get(
                    "take_profit_percentage",
                    bot_config.get("min_profit_threshold_pct", 0.5)
                )

            if not fallback_enabled:
                return

            # Check if order has been pending long enough
            time_elapsed = (utcnow() - pending_order.created_at).total_seconds()
            if time_elapsed < timeout_seconds:
                return  # Not yet time to fallback

            # Check if already partially filled (don't adjust if partially filled)
            filled_size = float(order_data.get("filled_size") or 0)
            if filled_size > 0:
                logger.info(f"Position {position.id}: Order partially filled ({filled_size}), skipping bid fallback")
                return

            logger.info(
                f"⏰ Position {position.id}: Limit order pending for {time_elapsed:.0f}s "
                f"(threshold: {timeout_seconds}s) - checking bid price..."
            )

            # Get current ticker for bid price
            ticker = await self.exchange.get_ticker(position.product_id)
            best_bid = float(ticker.get("best_bid", 0))

            if best_bid <= 0:
                logger.warning(f"Position {position.id}: No valid bid price available")
                return

            # Calculate profit at bid price
            btc_received_at_bid = position.total_base_acquired * best_bid
            btc_profit = btc_received_at_bid - position.total_quote_spent
            profit_pct = (btc_profit / position.total_quote_spent) * 100 if position.total_quote_spent > 0 else 0

            logger.info(
                f"📊 Position {position.id}: Current bid: {best_bid:.8f} "
                f"(profit: {profit_pct:.2f}% vs threshold: {min_profit_threshold_pct}%)"
            )

            # Check if bid price still meets profit threshold
            if profit_pct < min_profit_threshold_pct:
                logger.info(
                    f"⏳ Position {position.id}: Bid price profit ({profit_pct:.2f}%) "
                    f"below threshold ({min_profit_threshold_pct}%) - keeping mark order"
                )
                return

            # Profit threshold met - adjust limit order price to bid
            logger.info(
                f"🔄 Position {position.id}: Adjusting limit order price "
                f"from {pending_order.limit_price:.8f} to bid {best_bid:.8f}"
            )

            try:
                # Format bid price with product-specific precision
                from app.product_precision import format_quote_amount_for_product
                formatted_bid = format_quote_amount_for_product(best_bid, position.product_id)

                try:
                    # Try native edit_order API (atomic, preserves queue position)
                    edit_result = await self.exchange.edit_order(
                        order_id=pending_order.order_id,
                        price=formatted_bid
                    )

                    # Check if edit was successful
                    if edit_result.get("error_response"):
                        error_response = edit_result.get("error_response", {})
                        error_msg = error_response.get("message", "Unknown error")
                        raise Exception(f"Edit order failed: {error_msg}")

                    logger.info(
                        f"✅ Position {position.id}: Order price edited to bid "
                        f"{best_bid:.8f} (Order ID: {pending_order.order_id})"
                    )

                    # Update pending order with new price (same order_id)
                    pending_order.limit_price = best_bid
                    pending_order.created_at = utcnow()
                    await self.db.commit()

                except NotImplementedError:
                    # Exchange doesn't support edit — cancel + new order
                    logger.info(
                        f"Position {position.id}: Exchange doesn't support "
                        f"edit_order, using cancel+replace"
                    )
                    await self._cancel_and_replace_order(
                        position, pending_order, formatted_bid, best_bid
                    )

                logger.info(
                    f"🎉 Position {position.id}: Successfully adjusted to "
                    f"bid price - should fill quickly"
                )

            except Exception as e:
                logger.error(f"❌ Position {position.id}: Failed to adjust limit order: {e}")
                logger.warning(
                    f"⚠️ Position {position.id}: Order remains at original price {pending_order.limit_price:.8f}"
                )
                # Order is still valid at original price, so don't mark as failed
                # Just log the error and continue monitoring
                await self.db.rollback()
                return

        except Exception as e:
            logger.error(f"Error in bid fallback check for position {position.id}: {e}")

    async def _cancel_and_replace_order(
        self,
        position: Position,
        pending_order: PendingOrder,
        formatted_bid: str,
        best_bid: float,
    ):
        """Cancel existing order and place a new one at the bid price.

        Used as fallback when the exchange doesn't support edit_order().

        Handles edge cases:
        - If the cancelled order filled between our last check and
          cancel, we detect it and skip replacement.
        - If the replacement order fails, we clear closing_via_limit
          so the position returns to normal monitoring on the next
          cycle (or after restart).
        - Uses pending_order remaining amount, not position total,
          to handle partially-filled orders correctly.
        """
        old_order_id = pending_order.order_id

        # Cancel the old order. Coinbase cancel goes through the batch endpoint and
        # returns {"results": [{"order_id": ..., "success": bool}]} — there is NO
        # top-level "success" key, so the old `.get("success")` check was always False
        # and every reprice-to-bid raised "Cancel failed". Read the per-order result.
        cancel_result = await self.exchange.cancel_order(old_order_id)
        results = cancel_result.get("results") if isinstance(cancel_result, dict) else None
        if results is not None:
            cancelled_ok = bool(results and results[0].get("success", False))
        else:  # tolerate clients that already normalize to a top-level success
            cancelled_ok = bool(isinstance(cancel_result, dict) and cancel_result.get("success", False))
        if not cancelled_ok:
            raise Exception(f"Cancel failed: {cancel_result}")

        # Check if the cancelled order filled between our last check
        # and the cancel. This prevents double-selling.
        try:
            cancelled_order = await self.exchange.get_order(old_order_id)
            if cancelled_order:
                filled_size = float(
                    cancelled_order.get("filled_size", "0")
                )
                if filled_size > 0:
                    status = cancelled_order.get("status", "")
                    if status == "FILLED":
                        logger.info(
                            f"Position {position.id}: Cancelled order "
                            f"was actually FILLED — processing as fill"
                        )
                        await self._process_order_completion(
                            position, pending_order,
                            cancelled_order, "FILLED"
                        )
                        return
                    # Partial fill on cancel — update pending_order
                    # and use remaining amount for replacement
                    filled_value = float(
                        cancelled_order.get("filled_value", "0")
                    )
                    avg_price = (
                        filled_value / filled_size
                        if filled_size > 0 else 0
                    )
                    await self._process_partial_fills(
                        position, pending_order, cancelled_order
                    )
                    logger.info(
                        f"Position {position.id}: Cancelled order had "
                        f"partial fill: {filled_size} @ {avg_price:.8f}"
                    )
        except Exception as e:
            # Fail CLOSED: if we can't check whether the cancelled order filled,
            # abort the replacement rather than risk a double-sell.
            # The position's closing_via_limit flag stays set, so the next
            # monitoring cycle will re-check and reconcile.
            logger.warning(
                f"Position {position.id}: Could not check "
                f"cancelled order fill state — aborting replacement to "
                f"prevent potential double-sell: {e}"
            )
            return

        # Use remaining amount (handles partial fills correctly)
        remaining = pending_order.remaining_base_amount
        if remaining is None or remaining <= 0:
            remaining = pending_order.base_amount or (
                position.total_base_acquired
            )

        # Place new limit sell at bid price
        try:
            new_order_resp = await self.exchange.create_limit_order(
                product_id=position.product_id,
                side="SELL",
                limit_price=float(formatted_bid),
                size=str(remaining),
            )
        except Exception as replace_err:
            # Replacement failed — clear closing flags so the
            # position re-enters normal monitoring.  On restart,
            # startup_reconciliation will find it has no order_id
            # and will leave it as a normal open position.
            logger.error(
                f"Position {position.id}: Replacement order "
                f"failed: {replace_err} — clearing limit close "
                f"flags for re-evaluation"
            )
            position.closing_via_limit = False
            position.limit_close_order_id = None
            pending_order.status = "canceled"
            pending_order.canceled_at = utcnow()
            await self.db.commit()
            raise

        # Extract new order_id
        success_resp = new_order_resp.get("success_response", {})
        new_order_id = (
            success_resp.get("order_id", "")
            or new_order_resp.get("order_id", "")
        )

        if not new_order_id:
            # No order_id — same recovery as replacement failure
            position.closing_via_limit = False
            position.limit_close_order_id = None
            pending_order.status = "canceled"
            pending_order.canceled_at = utcnow()
            await self.db.commit()
            raise Exception("No order_id in replacement order response")

        # Update tracking
        pending_order.order_id = new_order_id
        pending_order.limit_price = best_bid
        pending_order.created_at = utcnow()
        pending_order.status = "pending"
        position.limit_close_order_id = new_order_id

        await self.db.commit()
        logger.info(
            f"✅ Position {position.id}: Replaced order with "
            f"new order {new_order_id} @ {best_bid:.8f} "
            f"(size: {remaining})"
        )

    async def _process_order_completion(
        self, position: Position, pending_order: PendingOrder, order_data: dict, order_status: str
    ):
        """Process completed (filled/cancelled/expired) limit order"""
        try:
            if order_status == "FILLED":
                # Order fully filled - close the position
                filled_size = float(order_data.get("filled_size") or 0)
                filled_value = float(order_data.get("filled_value") or 0)
                total_fees = float(order_data.get("total_fees", 0) or 0)
                avg_fill_price = filled_value / filled_size if filled_size > 0 else 0

                logger.info(f"Position {position.id} limit order FILLED at avg price {avg_fill_price}")

                # Check if there are NEW fills since last partial fill check
                previous_filled = pending_order.filled_base_amount or 0
                new_fill_size = filled_size - previous_filled

                if new_fill_size > 0:
                    # There's a final partial fill that hasn't been recorded yet
                    new_fill_value = new_fill_size * avg_fill_price
                    recorded_exit_fees = position.exit_fees_quote or 0.0
                    new_fill_fee = max(0.0, total_fees - recorded_exit_fees)

                    logger.info(
                        f"Position {position.id} FINAL fill: {new_fill_size} @ {avg_fill_price} BTC "
                        f"(completing full {filled_size})"
                    )

                    # Create sell trade for the final partial fill
                    trade = Trade(
                        position_id=position.id,
                        timestamp=utcnow(),
                        side="sell",
                        quote_amount=new_fill_value,
                        base_amount=new_fill_size,
                        price=avg_fill_price,
                        trade_type="limit_close_final",
                        order_id=position.limit_close_order_id,
                        fee_quote=new_fill_fee,
                    )
                    self.db.add(trade)

                    # Update position totals with final fill
                    if not position.total_quote_received:
                        position.total_quote_received = 0
                    position.total_quote_received += new_fill_value
                    position.exit_fees_quote = recorded_exit_fees + new_fill_fee

                # Close the position
                position.status = "closed"
                position.closed_at = utcnow()
                position.sell_price = avg_fill_price
                record_exit_provenance(
                    position,
                    position.exit_reason or "Limit take profit order filled",
                    pending_order.order_id,
                )

                # Use accumulated total_quote_received (includes partial fills)
                # If no partial fills occurred, this will be set to filled_value
                if not position.total_quote_received:
                    position.total_quote_received = filled_value

                position.profit_quote, position.profit_percentage = calculate_realized_spot_profit(
                    position.total_quote_spent, position.total_quote_received,
                    position.entry_fees_quote or 0.0, position.exit_fees_quote or 0.0,
                )

                # Calculate USD profit. BTC-quoted pairs convert via the BTC/USD
                # rate; USD/USDC-quoted pairs are already USD. Without the else,
                # USD/USDC limit-closes left profit_usd=None and were invisible to
                # win-rate stats (which count profit_usd is not None and > 0).
                quote_currency = position.get_quote_currency()
                if quote_currency == "BTC":
                    btc_usd_price = await self.exchange.get_btc_usd_price()
                    position.btc_usd_price_at_close = btc_usd_price
                    position.profit_usd = position.profit_quote * btc_usd_price
                else:
                    position.profit_usd = position.profit_quote

                # Update pending order
                pending_order.status = "filled"
                pending_order.filled_at = utcnow()
                pending_order.filled_base_amount = filled_size
                pending_order.filled_quote_amount = filled_value
                pending_order.filled_price = avg_fill_price
                pending_order.remaining_base_amount = 0

                # Clear limit close flags
                position.closing_via_limit = False
                position.limit_close_order_id = None

                # Return reserved balance to bot if position has a bot
                bot_name = None
                if position.bot_id:
                    from app.models import Bot

                    bot_query = select(Bot).where(Bot.id == position.bot_id)
                    bot_result = await self.db.execute(bot_query)
                    bot = bot_result.scalars().first()

                    if bot:
                        bot_name = bot.name
                        quote_currency = position.get_quote_currency()
                        if quote_currency == "BTC":
                            bot.reserved_btc_balance = max(0, bot.reserved_btc_balance - position.initial_quote_balance)
                        else:
                            bot.reserved_usd_balance = max(0, bot.reserved_usd_balance - position.initial_quote_balance)

                await self.db.commit()
                logger.info(f"Position {position.id} closed successfully via limit order")

                # Broadcast sell order fill notification
                is_paper = (hasattr(self.exchange, 'is_paper_trading')
                            and callable(self.exchange.is_paper_trading)
                            and self.exchange.is_paper_trading())
                await broadcast_backend.broadcast_order_fill(OrderFillEvent(
                    fill_type="sell_order",
                    product_id=position.product_id,
                    bot_name=bot_name,
                    base_amount=filled_size,
                    quote_amount=filled_value,
                    price=avg_fill_price,
                    position_id=position.id,
                    profit=position.profit_quote,
                    profit_percentage=position.profit_percentage,
                    user_id=position.user_id,
                    is_paper_trading=is_paper,
                    exit_source=position.exit_source,
                    exit_trigger_reason=position.exit_trigger_reason,
                    exit_process_role=position.exit_process_role,
                    exit_hostname=position.exit_hostname,
                    exit_order_id=position.exit_order_id,
                    unexpected_exit=getattr(position, "exit_was_unexpected", False),
                ))

                # Publish domain event (best-effort)
                try:
                    from app.event_bus import (
                        event_bus, ORDER_FILLED, OrderFilledPayload,
                        POSITION_CLOSED, PositionClosedPayload,
                    )
                    await event_bus.publish(ORDER_FILLED, OrderFilledPayload(
                        position_id=position.id,
                        user_id=position.user_id,
                        product_id=position.product_id,
                        fill_type="sell_order",
                        quote_amount=filled_value,
                        base_amount=filled_size,
                        price=avg_fill_price,
                        profit=position.profit_quote,
                        profit_percentage=position.profit_percentage,
                        is_paper_trading=is_paper,
                    ))
                    await event_bus.publish(POSITION_CLOSED, PositionClosedPayload(
                        position_id=position.id,
                        user_id=position.user_id,
                        product_id=position.product_id,
                        bot_id=position.bot_id,
                        profit_quote=position.profit_quote,
                        profit_percentage=position.profit_percentage,
                    ))
                except Exception as _eb_err:
                    logger.warning(f"Event bus publish failed (non-critical): {_eb_err}")

            elif order_status in ["CANCELLED", "EXPIRED", "FAILED"]:
                # Order cancelled/expired - reset position flags
                logger.info(f"Position {position.id} limit order {order_status}")

                # Canonical PendingOrder spelling is American "canceled" (model comment).
                pending_order.status = (
                    "canceled" if order_status == "CANCELLED" else order_status.lower()
                )
                if order_status == "CANCELLED":
                    pending_order.canceled_at = utcnow()

                position.closing_via_limit = False
                position.limit_close_order_id = None

                await self.db.commit()

        except Exception as e:
            logger.error(f"Error processing order completion for position {position.id}: {e}", exc_info=True)
            await self.db.rollback()
            # Re-raise so the caller knows the fill wasn't processed.
            # The position stays open, but the exchange already sold the coins —
            # startup_reconciliation will catch this on restart.  Without
            # re-raising, the caller silently moves on and the discrepancy
            # goes undetected.
            raise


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
