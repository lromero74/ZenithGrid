"""
Close-short execution for the trading engine.

Extracted from buy_executor.py (same pattern as sell_executor_short.py):
buying back the base to CLOSE a SHORT position — fill reconciliation, trade
booking + position close, and the best-effort post-close notifications.
One-way dependency: this module never imports from buy_executor.
"""

import asyncio
from app.utils.timeutil import utcnow
import logging
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.currency_utils import get_quote_currency
from app.exchange_clients.base import ExchangeClient
from app.models import Bot, Position, Trade
from app.services.exchange_paper import exchange_is_paper
from app.services.exit_provenance import record_exit_provenance
from app.services.pnl_service import calculate_realized_short_profit
from app.services.shutdown_manager import shutdown_manager
from app.services.websocket_manager import OrderFillEvent
from app.services.broadcast_backend import broadcast_backend
from app.trading_client import TradingClient
from app.trading_engine.cancel_safe import run_order_finalize
from app.trading_engine.fill_reconciler import _TERMINAL_ORDER_STATUSES
from app.trading_engine.order_logger import log_order_to_history, OrderLogEntry

logger = logging.getLogger(__name__)


async def _reconcile_close_short_fill(
    trading_client: TradingClient,
    order_id: str,
) -> tuple:
    """
    Fetch actual fill data for a close-short buy order with retry logic.

    Args:
        trading_client: TradingClient instance
        order_id: The exchange order ID to check

    Returns:
        Tuple of (filled_size, average_filled_price)

    Raises:
        ValueError: If fill data cannot be fetched after all retries
    """
    logger.info(f"Fetching order details for close-short order_id: {order_id}")
    max_retries = 10
    retry_delay = 3.0
    filled_size = None
    average_filled_price = None

    for attempt in range(max_retries):
        try:
            order_details = await trading_client.get_order(order_id)
            filled_size = float(order_details.get("filled_size", 0))
            average_filled_price = float(order_details.get("average_filled_price", 0))
            filled_value = float(order_details.get("filled_value", 0) or 0)
            fee_quote = float(order_details.get("total_fees", 0) or 0)
            status = str(order_details.get("status", "")).upper()
            # Accept the fill ONLY once the order is terminal — otherwise a buy-back
            # caught mid-fill records a partial and books the short closed while the
            # rest keeps filling (the v3.11.6 mid-fill bug, on the short side).
            # Clients with no status field (paper/some adapters) are treated terminal.
            order_is_terminal = (not status) or (status in _TERMINAL_ORDER_STATUSES)

            if filled_size > 0 and average_filled_price > 0 and order_is_terminal:
                logger.info(f"Order filled: {filled_size:.8f} BTC @ ${average_filled_price:.8f}")
                quote_spent = filled_value if filled_value > 0 else filled_size * average_filled_price
                return filled_size, quote_spent, average_filled_price, fee_quote

            if attempt < max_retries - 1:
                logger.warning(
                    f"Order {order_id} not fully filled yet "
                    f"(attempt {attempt + 1}/{max_retries}), retrying in {retry_delay}s..."
                )
                await asyncio.sleep(retry_delay)

        except Exception as e:
            logger.error(
                f"Error fetching order details (attempt {attempt + 1}/{max_retries}): {e}"
            )
            if attempt < max_retries - 1:
                await asyncio.sleep(retry_delay)

    raise ValueError(f"Failed to fetch fill data for order {order_id} after {max_retries} attempts")


async def _create_close_short_trade_record(
    db: AsyncSession,
    exchange: ExchangeClient,
    position: Position,
    product_id: str,
    order_id: str,
    filled_size: float,
    quote_spent: float,
    average_filled_price: float,
    fee_quote: float,
    signal_data: Optional[Dict[str, Any]] = None,
) -> tuple:
    """
    Create Trade record, compute short profit, and close position.

    Args:
        db: Database session
        exchange: Exchange client instance (for BTC/USD price)
        position: Current short position to close
        product_id: Trading pair
        order_id: Exchange order ID
        filled_size: Actual base currency bought back
        average_filled_price: Actual average fill price

    Returns:
        Tuple of (trade, profit_quote, profit_percentage)
    """
    quote_currency = get_quote_currency(product_id)

    usd_spent_to_close = quote_spent
    usd_received_from_short = position.short_total_sold_quote or 0.0
    exit_fees_quote = (position.exit_fees_quote or 0.0) + fee_quote
    profit_quote, profit_percentage = calculate_realized_short_profit(
        usd_received_from_short, usd_spent_to_close,
        position.entry_fees_quote or 0.0, exit_fees_quote,
    )

    logger.info(
        f"  SHORT CLOSED: Sold @ avg ${position.short_average_sell_price:.2f}, "
        f"bought back @ ${average_filled_price:.2f}"
    )
    logger.info(f"  P&L: ${profit_quote:.2f} ({profit_percentage:.2f}%)")

    # Get BTC/USD price for USD profit tracking
    try:
        btc_usd_price_at_close = await exchange.get_btc_usd_price()
        if quote_currency == "BTC":
            profit_usd = profit_quote * btc_usd_price_at_close
        else:
            profit_usd = profit_quote
    except Exception:
        logger.warning("Close-short: failed to fetch BTC/USD for profit_usd", exc_info=True)
        btc_usd_price_at_close = None
        profit_usd = profit_quote if quote_currency == "USD" else None

    trade = Trade(
        position_id=position.id,
        timestamp=utcnow(),
        side="buy",
        base_amount=filled_size,
        quote_amount=usd_spent_to_close,
        price=average_filled_price,
        trade_type="close_short",
        order_id=order_id,
        fee_quote=fee_quote,
    )

    db.add(trade)

    position.status = "closed"
    position.closed_at = utcnow()
    position.profit_quote = profit_quote
    position.profit_percentage = profit_percentage
    position.profit_usd = profit_usd
    position.exit_fees_quote = exit_fees_quote
    trigger_reason = (signal_data or {}).get("exit_trigger_reason") or position.exit_reason or "Automated exit"
    trade.trigger_reason = trigger_reason
    record_exit_provenance(position, trigger_reason, order_id)

    await db.commit()
    await db.refresh(trade)

    return trade, profit_quote, profit_percentage


async def _post_close_short_operations(
    db: AsyncSession,
    exchange: ExchangeClient,
    bot: Bot,
    product_id: str,
    position: Position,
    order_id: str,
    filled_size: float,
    usd_spent_to_close: float,
    average_filled_price: float,
    profit_quote: float,
    profit_percentage: float,
) -> None:
    """
    Non-critical post-close-short operations: logging, WebSocket, event bus.

    All operations are best-effort and will not raise exceptions if they fail.

    Args:
        db: Database session
        exchange: Exchange client instance
        bot: Bot instance
        product_id: Trading pair
        position: Current position
        order_id: Exchange order ID
        filled_size: Actual base currency bought back
        usd_spent_to_close: Actual quote currency spent
        average_filled_price: Actual average fill price
        profit_quote: Profit in quote currency
        profit_percentage: Profit percentage
    """
    # Log to order history (best-effort)
    try:
        await log_order_to_history(
            db=db, bot=bot, position=position,
            entry=OrderLogEntry(
                product_id=product_id, side="BUY", order_type="MARKET",
                trade_type="close_short", quote_amount=usd_spent_to_close,
                price=average_filled_price, status="success",
                order_id=order_id, base_amount=filled_size,
            ),
        )
    except Exception as e:
        logger.warning(f"Failed to log close-short to history: {e}")

    # Broadcast short close notification via WebSocket (best-effort)
    try:
        is_paper = await exchange_is_paper(exchange)
        await broadcast_backend.broadcast_order_fill(OrderFillEvent(
            fill_type="close_short",
            product_id=product_id,
            bot_name=bot.name,
            base_amount=filled_size,
            quote_amount=usd_spent_to_close,
            price=average_filled_price,
            position_id=position.id,
            profit=profit_quote,
            profit_percentage=profit_percentage,
            user_id=position.user_id,
            is_paper_trading=is_paper,
            exit_source=position.exit_source,
            exit_trigger_reason=position.exit_trigger_reason,
            exit_process_role=position.exit_process_role,
            exit_hostname=position.exit_hostname,
            exit_order_id=position.exit_order_id,
            unexpected_exit=getattr(position, "exit_was_unexpected", False),
        ))
    except Exception as e:
        logger.warning(f"Failed to broadcast short close WebSocket notification: {e}")

    # Publish domain event (best-effort)
    try:
        from app.event_bus import (
            event_bus, ORDER_FILLED, OrderFilledPayload,
            POSITION_CLOSED, PositionClosedPayload,
        )
        await event_bus.publish(ORDER_FILLED, OrderFilledPayload(
            position_id=position.id,
            user_id=position.user_id,
            product_id=product_id,
            fill_type="close_short",
            quote_amount=usd_spent_to_close,
            base_amount=filled_size,
            price=average_filled_price,
            profit=profit_quote,
            profit_percentage=profit_percentage,
            is_paper_trading=is_paper,
        ))
        await event_bus.publish(POSITION_CLOSED, PositionClosedPayload(
            position_id=position.id,
            user_id=position.user_id,
            product_id=product_id,
            bot_id=bot.id,
            profit_quote=profit_quote,
            profit_percentage=profit_percentage,
        ))
    except Exception as e:
        logger.warning(f"Event bus publish failed (non-critical): {e}")


async def execute_buy_close_short(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    current_price: float,
    signal_data: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[Trade], float, float]:
    """
    Execute a buy order to CLOSE a SHORT position (bidirectional DCA)

    Pipeline: validate → place order → reconcile fill → record trade → notify

    For short positions:
    - We sold BTC at short_average_sell_price
    - We need to buy it back now at current_price
    - Profit if current_price < short_average_sell_price (bought back cheaper)
    - Loss if current_price > short_average_sell_price (bought back more expensive)

    Args:
        db: Database session
        exchange: Exchange client instance (CEX or DEX)
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair (e.g., 'BTC-USD')
        position: Current short position to close
        current_price: Current market price
        signal_data: Optional signal metadata

    Returns:
        Tuple of (trade, profit_quote, profit_percentage)
    """
    # Check if shutdown is in progress - reject new orders
    if shutdown_manager.is_shutting_down:
        logger.warning(f"Rejecting close-short buy order for {product_id} - shutdown in progress")
        raise RuntimeError("Cannot place orders - shutdown in progress")

    # For short positions, we need to buy back the BTC we sold
    btc_to_buy_back = position.short_total_sold_base or 0.0

    if btc_to_buy_back <= 0:
        raise ValueError(
            f"Position #{position.id} has no BTC to buy back "
            f"(short_total_sold_base = {btc_to_buy_back})"
        )

    # Calculate how much USD we need to buy back the BTC
    quote_amount_needed = btc_to_buy_back * current_price

    logger.info(
        f"  CLOSING SHORT: Buying back {btc_to_buy_back:.8f} BTC "
        f"@ ${current_price:.2f} (need ${quote_amount_needed:.2f})"
    )

    # Check if we should use a limit order for closing
    config: Dict = position.strategy_config_snapshot or {}
    take_profit_order_type = config.get("take_profit_order_type", "limit")

    if take_profit_order_type in ("limit", "post_only_limit"):
        # Limit/post-only short close not implemented; bot create/update rejects
        # this config for new bots. Legacy configs still market-close intentionally.
        logger.warning(
            "  Limit/post-only close for shorts not implemented — using market order "
            "(legacy config; set take_profit_order_type=market to silence)"
        )

    # Place order on exchange
    logger.info(f"  Executing MARKET close (buy back) @ {current_price:.8f}")

    async def _finalize_close_short():
        """Submit → reconcile → record/close → commit. Cancel-safe: a pair/bot
        watchdog cancellation mid-span must not buy the coins back without
        booking the short closed."""
        await shutdown_manager.increment_in_flight()
        try:
            order_response = await trading_client.buy(product_id=product_id, quote_amount=quote_amount_needed)

            # Check for PropGuard safety block
            if order_response.get("blocked_by") == "propguard":
                raise ValueError(
                    f"PropGuard blocked: {order_response.get('error', 'Safety check failed')}"
                )

            success_response = order_response.get("success_response", {})
            error_response = order_response.get("error_response", {})
            order_id = success_response.get("order_id", "")

            if not order_id:
                logger.error(f"Exchange close-short buy failed - Full response: {order_response}")
                if error_response:
                    error_msg = error_response.get("message", "Unknown error")
                    error_details = error_response.get("error_details", "")
                    raise ValueError(f"Close-short buy failed: {error_msg}. Details: {error_details}")
                else:
                    raise ValueError(f"Close-short buy failed. Full response: {order_response}")

            # Reconcile fill data from exchange — kept INSIDE the in-flight barrier so a
            # shutdown can't fire between order placement and the position being booked
            # closed (which would strand the short open with no trade record).
            filled_size, usd_spent_to_close, average_filled_price, fee_quote = await _reconcile_close_short_fill(
                trading_client=trading_client,
                order_id=order_id,
            )

            # Refuse to book a phantom close on a zero/unconfirmed fill — defensive even
            # though _reconcile_close_short_fill raises on exhaustion (mirrors the
            # long-close sell_fill_is_complete guard).
            if filled_size <= 0 or usd_spent_to_close <= 0:
                raise ValueError(
                    f"Close-short fill unconfirmed for position #{position.id} "
                    f"(filled_size={filled_size}, usd_spent={usd_spent_to_close}) - not booking"
                )

            # Record trade and close position (inside the barrier; see above)
            booked, booked_profit, booked_pct = await _create_close_short_trade_record(
                db=db,
                exchange=exchange,
                position=position,
                product_id=product_id,
                order_id=order_id,
                filled_size=filled_size,
                quote_spent=usd_spent_to_close,
                average_filled_price=average_filled_price,
                fee_quote=fee_quote,
                signal_data=signal_data,
            )
            return (
                booked, booked_profit, booked_pct,
                order_id, filled_size, usd_spent_to_close, average_filled_price,
            )

        except Exception as e:
            logger.error(f"Error executing close-short buy order: {e}")
            raise
        finally:
            await shutdown_manager.decrement_in_flight()

    (
        trade, profit_quote, profit_percentage,
        order_id, filled_size, usd_spent_to_close, average_filled_price,
    ) = await run_order_finalize(
        _finalize_close_short(), label=f"close short {product_id} (position {position.id})",
    )

    # === NON-CRITICAL OPERATIONS BELOW ===
    await _post_close_short_operations(
        db=db,
        exchange=exchange,
        bot=bot,
        product_id=product_id,
        position=position,
        order_id=order_id,
        filled_size=filled_size,
        usd_spent_to_close=usd_spent_to_close,
        average_filled_price=average_filled_price,
        profit_quote=profit_quote,
        profit_percentage=profit_percentage,
    )

    logger.info(f"  SHORT POSITION CLOSED: Profit ${profit_quote:.2f} ({profit_percentage:.2f}%)")

    return trade, profit_quote, profit_percentage
