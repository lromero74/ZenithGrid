"""Account setting: auto-liquidate open positions in blacklisted coins.

Python-owned (the suffix matches no Rust-served account route). Account-level,
not exchange-level: the blacklist verdict applies to any coin.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Perm, get_current_user, require_permission
from app.database import get_db
from app.models import Account, User
from app.services.account.account_access import accessible_accounts_filter

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


class BlacklistLiquidationSettings(BaseModel):
    auto_liquidate_blacklisted: bool


def _response(account: Account) -> dict:
    return {"auto_liquidate_blacklisted": bool(account.auto_liquidate_blacklisted)}


@router.get("/{account_id}/blacklist-liquidation-settings")
async def get_blacklist_liquidation_settings(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Read the toggle (owner or any active member of the account)."""
    result = await db.execute(
        select(Account).where(Account.id == account_id, accessible_accounts_filter(current_user.id))
    )
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")
    return _response(account)


@router.put("/{account_id}/blacklist-liquidation-settings")
async def update_blacklist_liquidation_settings(
    account_id: int,
    settings: BlacklistLiquidationSettings,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.ACCOUNTS_WRITE)),
):
    """Set the toggle (account owner with accounts:write)."""
    result = await db.execute(
        select(Account).where(Account.id == account_id, Account.user_id == current_user.id)
    )
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not found")
    account.auto_liquidate_blacklisted = settings.auto_liquidate_blacklisted
    await db.commit()
    return _response(account)
