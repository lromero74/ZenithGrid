"""Warn about open Coinbase positions whose product can no longer be traded."""

import logging
from typing import List

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import Account, Position, User
from app.services.account.account_access import manager_account_ids
from app.trading_engine import restricted_pairs

logger = logging.getLogger(__name__)
router = APIRouter(tags=["positions"])


class UntradablePosition(BaseModel):
    position_id: int
    product_id: str
    reason: str


@router.get("/api/untradable-positions", response_model=List[UntradablePosition])
async def get_untradable_positions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return owned/manager-accessible open positions Coinbase cannot trade.

    The cached public catalog is authoritative only when it returned a
    non-empty result. Missing/error data fails open, so a Coinbase outage
    never labels an otherwise tradable position as untradable.
    """
    account_ids = await manager_account_ids(db, current_user.id)
    if not account_ids:
        return []

    query = select(Position, Account.type, Account.exchange).join(
        Account, Account.id == Position.account_id,
    ).where(
        Position.account_id.in_(account_ids),
        Position.status == "open",
    )
    position_rows = (await db.execute(query)).all()
    if not position_rows:
        return []

    coinbase_positions = []
    for position, account_type, account_exchange in position_rows:
        if not position.product_id or not position.account_id:
            continue
        # Paper CEX accounts mirror Coinbase markets. Scope from this joined
        # account row: the fallback exchange helper maps NULL to Coinbase and
        # would incorrectly include DEX accounts (as well as issuing N+1 reads).
        if str(account_type or "").strip().lower() != "cex":
            continue
        exchange = str(account_exchange or "").strip().lower()
        if exchange in ("", "coinbase", "paper"):
            coinbase_positions.append(position)
    if not coinbase_positions:
        return []

    try:
        products = await restricted_pairs.list_products()
    except Exception as exc:
        logger.debug("Untradable-position check skipped (catalog unavailable): %s", exc)
        return []
    if not products:
        return []

    catalog = {}
    for product in products:
        if not isinstance(product, dict):
            continue
        product_id = str(product.get("product_id") or "").strip().upper()
        if product_id:
            catalog[product_id] = product
    if not catalog:
        return []

    result = []
    for position in coinbase_positions:
        product_id = str(position.product_id).strip()
        product = catalog.get(product_id.upper())
        if product is None:
            reason = f"Coinbase no longer lists {product_id}."
        else:
            status = str(product.get("status") or "").strip()
            disabled_flags = [
                flag for flag in ("cancel_only", "view_only", "trading_disabled")
                if product.get(flag) is True
            ]
            if status.lower() != "online":
                reason = f"Coinbase product status is {status or 'unknown'}."
            elif disabled_flags:
                reason = f"Coinbase product is restricted: {', '.join(disabled_flags)}."
            else:
                continue
        result.append({"position_id": position.id, "product_id": product_id, "reason": reason})
    return result
