"""
Limit-sell (close) execution for the trading engine.

Extracted from sell_executor.py (same pattern as sell_executor_short.py):
placing the resting limit close, the maker-only post_only variant, and the
profit gate that approves falling back to a market order when the limit
placement fails. One-way dependency: sell_executor imports from this module.
"""

from app.utils.timeutil import utcnow
import logging
import math
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.exchange_clients.base import ExchangeClient
from app.trading_engine.execution_mode import passive_limit_price
from app.models import Bot, PendingOrder, Position
from app.product_precision import ensure_product_precision, get_base_precision
from app.services.pnl_service import fee_adjusted_tp_floor
from app.trading_engine.cancel_safe import run_order_finalize
from app.trading_client import TradingClient

logger = logging.getLogger(__name__)


async def _try_limit_sell(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    current_price: float,
    signal_data: Optional[Dict[str, Any]],
    post_only: bool = False,
) -> Tuple[bool, Optional[Tuple[None, float, float]]]:
    """
    Attempt to place a limit sell order.

    Plain limit posts at the mark (mid); post_only_limit joins the best ask so
    the order is maker-only (Coinbase rejects a cross), guaranteeing the maker
    fee. On post_only with no ask available the position is left open to retry —
    it never falls back to a taker/market cross.

    Gets the ticker to calculate the mark price (mid between bid/ask) and
    places a limit sell order. If successful, returns early result. If the
    limit order placement fails, returns False so the caller can attempt
    a market order fallback.

    Args:
        db: Database session
        exchange: Exchange client instance
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair
        position: Current position to close
        current_price: Current market price (fallback)
        signal_data: Optional signal metadata

    Returns:
        Tuple of (handled, result). If handled is True, result contains the
        return value (None, 0.0, 0.0). If handled is False, result is None
        and the caller should fall back to market order.
    """
    try:
        # Get ticker to calculate mark price
        ticker = await exchange.get_ticker(product_id)
        best_bid = float(
            ticker.get("best_bid", 0) or ticker.get("bid", 0)
        )
        best_ask = float(
            ticker.get("best_ask", 0) or ticker.get("ask", 0)
        )

        # Post-only joins the ask (maker-only); plain limit uses the mark (mid).
        if post_only:
            limit_price = passive_limit_price("SELL", ticker)
            if limit_price is None:
                logger.warning(
                    f"  post_only_limit: no ask available for {product_id}; holding, will retry next cycle"
                )
                return True, (None, 0.0, 0.0)
        elif best_bid > 0 and best_ask > 0:
            limit_price = (best_bid + best_ask) / 2
        else:
            # Fallback to current price if bid/ask not available
            limit_price = current_price

        # Use full position amount (execute_limit_sell will handle precision rounding)
        base_amount = position.total_base_acquired

        logger.info(
            f"  Placing {'POST-ONLY ' if post_only else ''}LIMIT close order @ {limit_price:.8f} "
            f"({'ask' if post_only else 'mark price'})"
        )

        # Place limit order and return - position stays open until filled
        # Limit order placed; fill tracking handled by limit_order_monitor service
        await execute_limit_sell(
            db=db,
            exchange=exchange,
            trading_client=trading_client,
            bot=bot,
            product_id=product_id,
            position=position,
            base_amount=base_amount,
            limit_price=limit_price,
            signal_data=signal_data,
            post_only=post_only,
        )

        # Return None trade since order is pending
        # Actual Trade record will be created when limit order fills
        return True, (None, 0.0, 0.0)

    except Exception as e:
        logger.warning(f"Failed to place limit close order: {e}. Checking if market order is viable...")
        return False, None


async def _validate_market_fallback(
    position: Position,
    current_price: float,
    config: Dict,
) -> bool:
    """
    Validate that profit is sufficient before falling back to a market order.

    When a limit sell order fails, this checks whether the current profit
    still meets the minimum take_profit_percentage threshold. If profit has
    dropped below the target, the sell is aborted to prevent selling below
    the desired profit level.

    Args:
        position: Current position
        current_price: Current market price
        config: Strategy config snapshot

    Returns:
        True if market fallback is approved (profit sufficient), False to abort.
    """
    current_value = position.total_base_acquired * current_price
    profit_amount = current_value - position.total_quote_spent
    profit_pct = (profit_amount / position.total_quote_spent * 100) if position.total_quote_spent > 0 else 0.0

    # Get minimum profit threshold from config, raised so the configured target is
    # honored NET of round-trip fees (gross profit_pct never subtracted them).
    min_profit = fee_adjusted_tp_floor(position, config.get("take_profit_percentage", 3.0))

    if profit_pct < min_profit:
        logger.warning(
            f"Aborting market order fallback - current profit {profit_pct:.2f}% is below "
            f"minimum target {min_profit:.2f}%. Will retry on next check cycle."
        )
        return False

    logger.info(
        f"Market order fallback approved - current profit {profit_pct:.2f}% >= "
        f"minimum {min_profit:.2f}%. Proceeding with market order."
    )
    return True


async def execute_limit_sell(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    base_amount: float,
    limit_price: float,
    signal_data: Optional[Dict[str, Any]] = None,
    post_only: bool = False,
) -> PendingOrder:
    """
    Place a limit sell order to close position and track it in pending_orders table

    Args:
        db: Database session
        exchange: Exchange client instance (CEX or DEX)
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair (e.g., 'ETH-BTC')
        position: Current position to close
        base_amount: Amount of base currency to sell
        limit_price: Target price for the limit order (mark price)
        signal_data: Optional signal metadata

    Returns:
        PendingOrder record
    """
    # Ensure precision data is cached for this product (fetches from API if missing)
    await ensure_product_precision(product_id)

    # Round base_amount down to proper precision (floor to avoid INSUFFICIENT_FUND)
    precision = get_base_precision(product_id)
    base_amount_rounded = math.floor(base_amount * (10 ** precision)) / (10 ** precision)

    logger.info(
        f"Limit sell precision: raw={base_amount:.8f}, "
        f"precision={precision} decimals, rounded_down={base_amount_rounded:.8f}"
    )

    # Calculate expected quote amount at limit price
    expected_quote_amount = base_amount_rounded * limit_price

    async def _finalize_limit_sell() -> PendingOrder:
        """Place → record PendingOrder + closing flags → commit. Cancel-safe:
        a watchdog cancellation between placement and commit must not leave a
        live close order with no DB tracking."""
        try:
            order_response = await trading_client.sell_limit(
                product_id=product_id, limit_price=limit_price, base_amount=base_amount_rounded,
                post_only=post_only,
            )

            # Check for PropGuard safety block
            if order_response.get("blocked_by") == "propguard":
                raise ValueError(
                    f"PropGuard blocked: {order_response.get('error', 'Safety check failed')}"
                )

            success_response = order_response.get("success_response", {})
            order_id = success_response.get("order_id", "")

            if not order_id:
                raise ValueError("No order_id returned from exchange")

        except Exception as e:
            logger.error(f"Error placing limit sell order: {e}")
            raise

        # Create PendingOrder record
        record = PendingOrder(
            position_id=position.id,
            bot_id=bot.id,
            order_id=order_id,
            product_id=product_id,
            side="SELL",
            order_type="LIMIT",
            limit_price=limit_price,
            quote_amount=expected_quote_amount,
            base_amount=base_amount,
            trade_type="limit_close",
            status="pending",
            created_at=utcnow(),
            is_post_only=post_only,
        )

        db.add(record)

        # Mark position as closing via limit
        position.closing_via_limit = True
        position.limit_close_order_id = order_id

        await db.commit()
        await db.refresh(record)

        # Get base currency name from product_id
        base_currency = product_id.split("-")[0]
        logger.info(
            f"Placed limit sell order: {base_amount:.8f} {base_currency} @ {limit_price:.8f} (Order ID: {order_id})"
        )
        return record

    return await run_order_finalize(
        _finalize_limit_sell(), label=f"limit sell {product_id} (position {position.id})",
    )
