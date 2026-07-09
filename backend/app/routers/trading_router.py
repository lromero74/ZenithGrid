"""
Trading Router - Manual trading operations

Handles user-initiated buy/sell orders for portfolio management.
"""

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.exceptions import AppError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Account, User
from app.auth.dependencies import require_permission, Perm
from app.services.account_access import manager_account_ids
from app.services.exchange_service import get_exchange_client_for_account

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/trading", tags=["trading"])


class MarketSellRequest(BaseModel):
    product_id: str  # e.g., "UNI-USD", "ETH-BTC"
    size: float  # Amount of base asset to sell
    account_id: int | None = None  # Optional: specify which account to use


@router.post("/market-sell")
async def market_sell(
    request: MarketSellRequest,
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """
    Execute a market sell order.

    Sells the specified amount of base asset at current market price.
    Guaranteed to fill (market order).
    """
    try:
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

        if request.account_id is not None:
            query = query.where(Account.id == request.account_id)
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
        if '-' not in request.product_id:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid product_id format: {request.product_id}. "
                       "Expected format: BASE-QUOTE (e.g., UNI-USD)"
            )

        base_asset = request.product_id.split('-')[0]

        # Validate size
        if request.size <= 0:
            raise HTTPException(
                status_code=400,
                detail="Size must be greater than 0"
            )

        logger.info(
            f"User {current_user.email} executing market sell: "
            f"{request.size} {base_asset} on {request.product_id}"
        )

        # Fetch the actual tradeable balance from Coinbase — the frontend sends
        # the portfolio-reported available amount, which may not match Coinbase's
        # internal hold/available tracking (rounding, pending holds, etc).
        # Use the lesser of the requested size and the actual available balance.
        try:
            balance_info = await exchange.get_balance(base_asset)
            coinbase_available = float(balance_info.get("available", 0))
            if coinbase_available <= 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"No available {base_asset} balance to sell "
                           f"(Coinbase reports {coinbase_available} available)"
                )
            sell_size = min(request.size, coinbase_available)
            logger.info(
                f"  Sell size: requested={request.size}, "
                f"coinbase_available={coinbase_available}, using={sell_size}"
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Could not fetch {base_asset} balance from Coinbase: {e}")
            sell_size = request.size  # fall back to requested amount

        # Execute market sell order
        # side must be uppercase per Coinbase API, size must be string
        order = await exchange.create_market_order(
            product_id=request.product_id,
            side="SELL",
            size=str(sell_size),
        )

        # Coinbase nests order details inside success_response
        success_response = order.get('success_response', {})
        error_response = order.get('error_response', {})
        order_id = success_response.get('order_id', '') or order.get('order_id', '')

        if not order_id:
            error_msg = (
                error_response.get('message')
                or error_response.get('error')
                or error_response.get('preview_failure_reason')
                or "Order rejected by exchange"
            )
            raise HTTPException(status_code=400, detail=error_msg)

        logger.info(f"Market sell executed: order_id={order_id}")

        return {
            "success": True,
            "order_id": order_id,
            "product_id": request.product_id,
            "side": "SELL",
            "size": request.size,
            "filled_size": success_response.get('filled_size', 0),
            "filled_value": success_response.get('filled_value', 0),
            "average_filled_price": success_response.get('average_filled_price', 0),
            "status": success_response.get('status', 'unknown'),
        }

    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Market sell failed for {request.product_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to execute market sell. Please try again.",
        )
