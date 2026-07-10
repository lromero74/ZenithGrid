"""
Trading Router - Manual trading operations

Handles user-initiated buy/sell orders for portfolio management.
Business logic lives in services/manual_trade_service.py; this router is
validation + HTTP error translation only.
"""

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.exceptions import AppError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import User
from app.auth.dependencies import require_permission, Perm
from app.services.manual_trade_service import execute_market_sell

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
        return await execute_market_sell(
            db, current_user,
            product_id=request.product_id,
            size=request.size,
            account_id=request.account_id,
        )
    except (HTTPException, AppError):
        raise
    except Exception as e:
        logger.error(f"Market sell failed for {request.product_id}: {e}")
        raise HTTPException(
            status_code=500,
            detail="Failed to execute market sell. Please try again.",
        )
