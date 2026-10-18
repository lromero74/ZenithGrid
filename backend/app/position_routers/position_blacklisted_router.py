"""Blacklisted open positions read route (Python-owned).

GET /api/positions/blacklisted/by-account is served by Python in prod: the
two-segment path is chosen so the nginx Rust map's GET /api/positions/[^/]+
catch-all does not capture it (positions list/detail themselves are
Rust-served), exactly like the exit-progress by-account route.
"""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.database import get_db
from app.models import Account, Position, User
from app.services.account.account_access import accessible_account_ids
from app.services.coin_category_filter import (
    effective_blacklist_entries,
    get_account_exchange,
    is_liquidation_eligible,
)

router = APIRouter()


class BlacklistedPositionsResponse(BaseModel):
    position_ids: List[int]


def _base_symbol(product_id: str) -> str:
    return (product_id or "").split("-")[0].upper()


@router.get("/blacklisted/by-account", response_model=BlacklistedPositionsResponse)
async def get_blacklisted_positions_by_account(
    account_id: int = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Ids of open positions of one account whose coin is liquidation-eligible.

    Open long positions (scoped strictly by ``Position.account_id``, never
    ``user_id``) whose base coin's effective blacklist row for the account
    owner is a true blacklist (see ``is_liquidation_eligible``) — i.e. the
    positions auto-liquidation would close. The account must be accessible
    to the caller, checked exactly like the exit-progress by-account route.
    """
    user_account_ids = await accessible_account_ids(db, current_user.id)
    if account_id not in user_account_ids:
        raise HTTPException(status_code=404, detail="Account not found")
    account = (
        await db.execute(select(Account).where(Account.id == account_id))
    ).scalars().first()
    if account is None:
        raise HTTPException(status_code=404, detail="Account not found")
    query = select(Position.id, Position.product_id).where(
        Position.account_id == account_id,
        Position.status == "open",
        Position.direction != "short",
    )
    rows = (await db.execute(query)).all()
    if not rows:
        return BlacklistedPositionsResponse(position_ids=[])
    exchange_name = await get_account_exchange(db, account_id)
    entries = await effective_blacklist_entries(
        db,
        {_base_symbol(product_id) for _id, product_id in rows},
        account.user_id,
        exchange_name,
    )
    eligible = [
        pid
        for pid, product_id in rows
        if (row := entries.get(_base_symbol(product_id))) is not None
        and is_liquidation_eligible(row)
    ]
    return BlacklistedPositionsResponse(position_ids=eligible)
