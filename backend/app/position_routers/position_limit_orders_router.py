"""
Position Limit Orders Router

Handles all limit order operations for positions:
- Create limit close order
- Get ticker (bid/ask/mark)
- Check slippage
- Cancel limit close
- Update limit close price
"""

import logging
from app.utils.timeutil import utcnow

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import PendingOrder, Position, User
from app.position_routers.schemas import (
    ExecutionModeRequest,
    LimitCloseRequest,
    UpdateLimitCloseRequest,
)
from app.auth.dependencies import get_current_user, require_permission, Perm
from app.trading_engine.execution_mode import MARKET, POST_ONLY_LIMIT
from app.services.account_access import manager_account_ids
from app.services.exchange_service import get_exchange_client_for_account

logger = logging.getLogger(__name__)
router = APIRouter()


async def _get_user_position(db: AsyncSession, position_id: int, user_id: int) -> Position:
    """Fetch a position the user can write to (owned + manager membership), or raise 404."""
    user_account_ids = await manager_account_ids(db, user_id)

    if not user_account_ids:
        raise HTTPException(status_code=404, detail="Position not found")

    query = select(Position).where(
        Position.id == position_id,
        Position.account_id.in_(user_account_ids),
    )
    result = await db.execute(query)
    position = result.scalars().first()
    if not position:
        raise HTTPException(status_code=404, detail="Position not found")
    return position


async def _exchange_for_position(db: AsyncSession, position: Position):
    """Resolve the exchange client for the account that OWNS this position.

    Must be used instead of the per-caller `get_coinbase` dependency for any
    endpoint that mutates a position on behalf of a shared-account manager.
    The manager's default CEX credentials are NOT where the position's
    orders live; routing orders there would place sells against the wrong
    broker's funds. Ships with v2.166.5 security patch.
    """
    exchange = await get_exchange_client_for_account(db, position.account_id)
    if not exchange:
        raise HTTPException(
            status_code=503,
            detail="Could not create exchange client for this position's account.",
        )
    return exchange


@router.post("/{position_id}/limit-close")
async def limit_close_position(
    position_id: int,
    request: LimitCloseRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE)),
):
    """Close a position via limit order"""
    try:
        position = await _get_user_position(db, position_id, current_user.id)

        if position.status != "open":
            raise HTTPException(status_code=400, detail="Position is not open")

        if position.closing_via_limit:
            raise HTTPException(status_code=400, detail="Position already has a pending limit close order")

        # Resolve the exchange client FROM THE POSITION's account, not the
        # caller's default CEX. This is the security fix — see
        # _exchange_for_position docstring.
        exchange = await _exchange_for_position(db, position)

        # Round size to proper precision using product precision data
        from decimal import Decimal

        from app.order_validation import get_product_minimums

        minimums = await get_product_minimums(exchange, position.product_id)
        base_increment = Decimal(minimums.get('base_increment', '0.00000001'))
        total_base = Decimal(str(position.total_base_acquired))

        # Floor division to round down to nearest increment (avoid INSUFFICIENT_FUND)
        rounded_size = (total_base // base_increment) * base_increment
        size_to_sell = str(float(rounded_size))

        logger.info(
            f"Position {position_id} limit close: "
            f"raw size={position.total_base_acquired}, "
            f"base_increment={base_increment}, "
            f"rounded size={size_to_sell}"
        )

        # Validate GTD orders have end_time
        if request.time_in_force == "gtd" and not request.end_time:
            raise HTTPException(status_code=400, detail="end_time is required for GTD orders")

        # Create limit sell order via the POSITION's exchange client.
        order_result = await exchange.create_limit_order(
            product_id=position.product_id,
            side="SELL",
            limit_price=request.limit_price,
            size=size_to_sell,  # Sell entire position (rounded to valid precision)
            time_in_force=request.time_in_force,
            end_time=request.end_time,
        )

        # Log the full response for debugging
        logger.info(f"Coinbase create_limit_order response: {order_result}")

        # Extract order ID from response
        order_id = order_result.get("order_id") or order_result.get("success_response", {}).get("order_id")

        if not order_id:
            # Log the full error for debugging
            error_response = order_result.get("error_response", {})
            error_msg = error_response.get("message", "Unknown error")
            error_details = error_response.get("error_details", "")
            logger.error(
                f"Failed to create limit order for position {position_id}: "
                f"error={error_response.get('error')}, message={error_msg}, details={error_details}"
            )
            raise HTTPException(
                status_code=500,
                detail=f"Failed to create limit order: {error_msg}"
            )

        # Create PendingOrder record to track this limit sell
        # Manual limit close orders should not be auto-adjusted by the system
        pending_order = PendingOrder(
            position_id=position.id,
            bot_id=position.bot_id,
            order_id=order_id,
            product_id=position.product_id,
            side="SELL",
            order_type="LIMIT",
            limit_price=request.limit_price,
            quote_amount=0.0,  # Will be filled when order completes
            base_amount=position.total_base_acquired,
            trade_type="limit_close",
            status="pending",
            remaining_base_amount=position.total_base_acquired,
            fills=[],
            time_in_force=request.time_in_force,
            end_time=request.end_time,
            is_manual=True,  # Manual orders are NOT auto-adjusted to bid
        )
        db.add(pending_order)

        # Update position to indicate it's closing via limit
        position.closing_via_limit = True
        position.limit_close_order_id = order_id

        await db.commit()

        return {
            "message": "Limit close order placed successfully",
            "order_id": order_id,
            "limit_price": request.limit_price,
            "base_amount": position.total_base_acquired,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating limit close order for position {position_id}: {e}", exc_info=True)
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/{position_id}/ticker")
async def get_position_ticker(
    position_id: int, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get current bid/ask/mark prices for a position"""
    try:
        position = await _get_user_position(db, position_id, current_user.id)

        # Look up the account for this position's bot to get the right exchange client
        from app.models import Bot
        from app.services.exchange_service import get_exchange_client_for_account
        bot_result = await db.execute(select(Bot).where(Bot.id == position.bot_id))
        bot = bot_result.scalar_one_or_none()
        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found for position")

        exchange = await get_exchange_client_for_account(db, bot.account_id)
        if not exchange:
            raise HTTPException(status_code=503, detail="Could not create exchange client")

        # Get ticker data including bid/ask
        ticker = await exchange.get_ticker(position.product_id)

        best_bid = float(ticker.get("best_bid", 0))
        best_ask = float(ticker.get("best_ask", 0))
        mark_price = (best_bid + best_ask) / 2 if best_bid and best_ask else float(ticker.get("price", 0))

        return {
            "product_id": position.product_id,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mark_price": mark_price,
            "last_price": float(ticker.get("price", 0)),
        }

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/{position_id}/slippage-check")
async def check_market_close_slippage(
    position_id: int, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Check if closing at market would result in significant slippage"""
    try:
        position = await _get_user_position(db, position_id, current_user.id)

        if position.status != "open":
            raise HTTPException(status_code=400, detail="Position is not open")

        # Use the position's exchange so the slippage figures reflect
        # the broker where a real close order would actually route.
        exchange = await _exchange_for_position(db, position)
        ticker = await exchange.get_ticker(position.product_id)
        best_bid = float(ticker.get("best_bid", 0))
        best_ask = float(ticker.get("best_ask", 0))
        mark_price = (best_bid + best_ask) / 2 if best_bid and best_ask else float(ticker.get("price", 0))

        # Calculate expected profit at mark price
        current_value_at_mark = position.total_base_acquired * mark_price
        expected_profit_at_mark = current_value_at_mark - position.total_quote_spent

        # Calculate actual profit when selling at best bid (market sell)
        actual_value_at_bid = position.total_base_acquired * best_bid
        actual_profit_at_bid = actual_value_at_bid - position.total_quote_spent

        # Calculate slippage
        slippage_amount = expected_profit_at_mark - actual_profit_at_bid
        slippage_percentage = 0.0

        # Calculate slippage as % of expected profit (if profitable)
        if expected_profit_at_mark > 0:
            slippage_percentage = (slippage_amount / expected_profit_at_mark) * 100

        # Determine if warning should be shown (>25% slippage)
        show_warning = slippage_percentage > 25.0

        return {
            "product_id": position.product_id,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mark_price": mark_price,
            "expected_profit_at_mark": expected_profit_at_mark,
            "actual_profit_at_bid": actual_profit_at_bid,
            "slippage_amount": slippage_amount,
            "slippage_percentage": slippage_percentage,
            "show_warning": show_warning,
            "position_value_at_bid": actual_value_at_bid,
            "position_value_at_mark": current_value_at_mark,
        }

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/{position_id}/cancel-limit-close")
async def cancel_limit_close(
    position_id: int, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE))
):
    """Cancel a pending limit close order"""
    try:
        position = await _get_user_position(db, position_id, current_user.id)

        if not position.closing_via_limit:
            raise HTTPException(status_code=400, detail="Position does not have a pending limit close order")

        # Cancel via the POSITION's exchange client. A shared-account
        # manager's default CEX does not hold this order.
        exchange = await _exchange_for_position(db, position)
        await exchange.cancel_order(position.limit_close_order_id)

        # Update pending order status
        pending_order_query = select(PendingOrder).where(PendingOrder.order_id == position.limit_close_order_id)
        pending_order_result = await db.execute(pending_order_query)
        pending_order = pending_order_result.scalars().first()

        if pending_order:
            pending_order.status = "canceled"
            pending_order.canceled_at = utcnow()

        # Reset position limit close flags
        position.closing_via_limit = False
        position.limit_close_order_id = None

        await db.commit()

        return {"message": "Limit close order canceled successfully"}

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/{position_id}/execution-mode")
async def set_execution_mode(
    position_id: int,
    request: ExecutionModeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE)),
):
    """Toggle this ONE deal between market and post-only-limit execution.

    NULL clears the override (deal falls back to its bot's configured mode). If a
    live limit close order is resting, it's canceled so the next monitor cycle
    re-places it in the new mode. Scoped to the caller's accessible accounts.
    """
    try:
        mode = request.mode
        if mode not in (None, MARKET, POST_ONLY_LIMIT):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid mode '{mode}'. Use 'market', 'post_only_limit', or null.",
            )

        position = await _get_user_position(db, position_id, current_user.id)
        position.execution_override = mode

        canceled = False
        # If a limit close is resting, cancel it so the new mode re-places it.
        if position.closing_via_limit and position.limit_close_order_id:
            try:
                exchange = await _exchange_for_position(db, position)
                await exchange.cancel_order(position.limit_close_order_id)
            except Exception:
                logger.warning(
                    "Position %s: could not cancel resting order during mode switch; "
                    "the monitor will reconcile it", position_id
                )
            po = (await db.execute(
                select(PendingOrder).where(PendingOrder.order_id == position.limit_close_order_id)
            )).scalars().first()
            if po and po.status in ("pending", "partially_filled"):
                po.status = "canceled"
                po.canceled_at = utcnow()
            position.closing_via_limit = False
            position.limit_close_order_id = None
            canceled = True

        await db.commit()
        return {"position_id": position_id, "execution_override": mode, "canceled_resting_order": canceled}

    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/{position_id}/update-limit-close")
async def update_limit_close(
    position_id: int,
    request: UpdateLimitCloseRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE)),
):
    """Update the limit price for a pending limit close order using Coinbase's native Edit Order API"""
    try:
        position = await _get_user_position(db, position_id, current_user.id)

        if not position.closing_via_limit:
            raise HTTPException(status_code=400, detail="Position does not have a pending limit close order")

        # Get the pending order
        pending_order_query = select(PendingOrder).where(PendingOrder.order_id == position.limit_close_order_id)
        pending_order_result = await db.execute(pending_order_query)
        pending_order = pending_order_result.scalars().first()

        if not pending_order:
            raise HTTPException(status_code=404, detail="Pending order not found")

        # Format the new limit price with product-specific precision
        from app.product_precision import format_quote_amount_for_product
        formatted_price = format_quote_amount_for_product(request.new_limit_price, position.product_id)

        logger.info(
            f"Position {position_id} editing limit order: "
            f"order_id={position.limit_close_order_id}, "
            f"new_price={formatted_price}"
        )

        # Use the POSITION's exchange for the native Edit Order API so
        # the edit hits the broker that actually holds the open order.
        exchange = await _exchange_for_position(db, position)
        edit_result = await exchange.edit_order(
            order_id=position.limit_close_order_id,
            price=formatted_price
        )

        # Log the full response for debugging
        logger.info(f"Coinbase edit_order response: {edit_result}")

        # Check if edit was successful
        success_response = edit_result.get("success_response") or edit_result
        if not success_response or edit_result.get("error_response"):
            error_response = edit_result.get("error_response", {})
            error_msg = error_response.get("message", "Unknown error")
            logger.error(
                f"Failed to edit limit order for position {position_id}: "
                f"error={error_response.get('error')}, message={error_msg}"
            )
            raise HTTPException(
                status_code=500,
                detail=f"Failed to edit limit order: {error_msg}"
            )

        # Update pending order with new price (order ID stays the same)
        pending_order.limit_price = request.new_limit_price

        await db.commit()

        return {
            "message": "Limit close order updated successfully",
            "order_id": position.limit_close_order_id,  # Same order ID
            "new_limit_price": request.new_limit_price,
            "remaining_amount": pending_order.remaining_base_amount or position.total_base_acquired,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating limit close order for position {position_id}: {e}", exc_info=True)
        await db.rollback()
        raise HTTPException(status_code=500, detail="An internal error occurred")
