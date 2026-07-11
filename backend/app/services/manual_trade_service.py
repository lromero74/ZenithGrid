"""
Manual trading operations — service layer.

Business logic for user-initiated market orders, extracted from
routers/trading_router.py (dedup sweep finding #16) so the router stays a
thin validation + HTTP layer. Raises HTTPException directly (same pattern
as report_access / session_service).
"""

import logging
from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account, User
from app.services.account.account_access import manager_account_ids
from app.services.exchange_service import get_exchange_client_for_account
from app.trading_engine.order_submit import extract_order_id

logger = logging.getLogger(__name__)


async def execute_market_sell(
    db: AsyncSession,
    current_user: User,
    *,
    product_id: str,
    size: float,
    account_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Execute a user-initiated market sell on the resolved trading account.

    Resolves the target account (owner-or-manager when account_id is named,
    owner default otherwise), clamps the size to the live exchange balance,
    submits the market order, and returns the fill summary dict.
    """
    # Resolve the target trading account. Real-money sell, so scope tightly:
    #  - explicit account_id widens to accounts the caller owns OR manages
    #    (matches cancel/force-close/add-funds on shared accounts);
    #  - the no-account_id convenience default stays owner-only — a manager
    #    has no "default" among accounts they don't own and must name one.
    manager_ids = await manager_account_ids(db, current_user.id)
    query = select(Account).where(
        Account.id.in_(manager_ids),
        Account.is_active.is_(True),
        Account.type == 'cex'
    )

    if account_id is not None:
        query = query.where(Account.id == account_id)
    else:
        query = query.where(
            Account.user_id == current_user.id,
            Account.is_default.is_(True),
        )

    result = await db.execute(query)
    account = result.scalar_one_or_none()

    if not account:
        raise HTTPException(
            status_code=404,
            detail="No active trading account found. "
                   "Please configure your exchange account in Settings."
        )

    # Get exchange client
    exchange = await get_exchange_client_for_account(db, account.id)
    if not exchange:
        raise HTTPException(
            status_code=500,
            detail="Failed to connect to exchange"
        )

    # Validate product ID format
    if '-' not in product_id:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid product_id format: {product_id}. "
                   "Expected format: BASE-QUOTE (e.g., UNI-USD)"
        )

    base_asset = product_id.split('-')[0]

    # Validate size
    if size <= 0:
        raise HTTPException(
            status_code=400,
            detail="Size must be greater than 0"
        )

    logger.info(
        f"User {current_user.email} executing market sell: "
        f"{size} {base_asset} on {product_id}"
    )

    # Fetch the actual tradeable balance — the frontend sends the
    # portfolio-reported available amount, which may not match the
    # exchange's internal hold/available tracking. Use the shared clamp
    # (with haircut) so we never oversize the order.
    from app.product_precision import get_base_precision
    from app.trading_engine.sell_executor import clamp_sell_base_amount

    clamped = False
    try:
        try:
            balance_info = await exchange.get_balance(base_asset, force_fresh=True)
        except TypeError:
            balance_info = await exchange.get_balance(base_asset)
        coinbase_available = float(
            balance_info.get("available", balance_info.get("balance", 0)) or 0
        )
        if coinbase_available <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"No available {base_asset} balance to sell "
                       f"(exchange reports {coinbase_available} available)"
            )
        precision = get_base_precision(product_id)
        sell_size, clamped = clamp_sell_base_amount(
            size, coinbase_available, precision,
        )
        if sell_size <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"Available {base_asset} balance too small to sell "
                       f"after precision/haircut (available={coinbase_available})",
            )
        logger.info(
            f"  Sell size: requested={size}, "
            f"available={coinbase_available}, using={sell_size}, clamped={clamped}"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"Could not fetch {base_asset} balance from exchange: {e}")
        sell_size = size  # fall back to requested amount
        clamped = False

    # Execute market sell order
    # side must be uppercase per Coinbase API, size must be string
    order = await exchange.create_market_order(
        product_id=product_id,
        side="SELL",
        size=str(sell_size),
    )

    # Coinbase nests order details inside success_response
    success_response = order.get('success_response', {})
    error_response = order.get('error_response', {})
    order_id_result = extract_order_id(order)

    if not order_id_result:
        error_msg = (
            error_response.get('message')
            or error_response.get('error')
            or error_response.get('preview_failure_reason')
            or "Order rejected by exchange"
        )
        raise HTTPException(status_code=400, detail=error_msg)

    logger.info(f"Market sell executed: order_id={order_id_result}")

    return {
        "success": True,
        "order_id": order_id_result,
        "product_id": product_id,
        "side": "SELL",
        "size": sell_size,
        "requested_size": size,
        "clamped": clamped,
        "filled_size": success_response.get('filled_size', 0),
        "filled_value": success_response.get('filled_value', 0),
        "average_filled_price": success_response.get('average_filled_price', 0),
        "status": success_response.get('status', 'unknown'),
    }
