"""
Account access helpers — shared filter utilities for multi-user account access.

Provides SQLAlchemy filter clauses and helper functions that check both
account ownership and account membership (shared access), used across
routers and service functions.

Membership roles:
  manager  — read + write access: can start/stop bots, add bots, manage positions,
             view all data including operational settings (auto-buy, rebalance, dust sweep);
             cannot touch credentials or invite/remove members
  shadow   — read-only: balances, bots, positions, reports, logs, and operational settings
             (auto-buy thresholds, rebalance config, dust sweep config)
"""

from app.utils.timeutil import utcnow
from typing import List, Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account
from app.models.sharing import AccountMembership


def _active_membership_clauses(uid: int):
    """Returns the WHERE clauses that identify a non-expired membership for uid.

    Split out so accessible/manager filter builders can spread it with *clauses.
    """
    return (
        AccountMembership.user_id == uid,
        or_(
            AccountMembership.expires_at.is_(None),
            AccountMembership.expires_at > utcnow(),
        ),
    )


def accessible_accounts_filter(current_user_id: int):
    """
    SQLAlchemy filter clause matching all accounts a user can access (any role):
      1. Accounts they own
      2. Accounts they have an active (non-expired) membership on (observer OR manager)

    Suitable for read-only SELECT / WHERE clauses on the Account model.
    """
    return or_(
        Account.user_id == current_user_id,
        Account.id.in_(
            select(AccountMembership.account_id).where(*_active_membership_clauses(current_user_id))
        ),
    )


def manager_accounts_filter(current_user_id: int):
    """
    SQLAlchemy filter clause matching accounts the user can write to:
      1. Accounts they own
      2. Accounts where they have an active manager membership

    Suitable for mutating endpoints (bot start/stop/create, position actions).
    """
    return or_(
        Account.user_id == current_user_id,
        Account.id.in_(
            select(AccountMembership.account_id).where(
                *_active_membership_clauses(current_user_id),
                AccountMembership.role == 'manager',
            )
        ),
    )


async def accessible_account_ids(db: AsyncSession, current_user_id: int) -> List[int]:
    """
    Return all account IDs accessible to the user (any role: owner, manager, shadow).
    Used for read-only queries on bots, positions, logs, etc.

    Do **not** use this for “my wealth” / user-level portfolio totals — shared
    memberships (spouse observer/manager) are access grants, not co-ownership.
    Use :func:`owned_account_ids` for personal resource rollups.
    """
    result = await db.execute(
        select(Account.id).where(accessible_accounts_filter(current_user_id))
    )
    return [row[0] for row in result.fetchall()]


async def owned_account_ids(db: AsyncSession, current_user_id: int) -> List[int]:
    """Account IDs the user owns (Account.user_id == me).

    Use for user-level wealth, portfolio merge, and other personal resource
    totals. Shared membership accounts must stay out of these rollups so a
    spouse observing your account does not sum it into their own net worth.
    """
    result = await db.execute(
        select(Account.id).where(Account.user_id == current_user_id)
    )
    return [row[0] for row in result.fetchall()]


async def wealth_account_ids(
    db: AsyncSession,
    current_user_id: int,
    account_id: Optional[int] = None,
) -> List[int]:
    """Account IDs for personal wealth / P&L / unpinned list defaults.

    - **Pinned** ``account_id``: must be *accessible* (owner or member) so a
      spouse can view stats for the shared account they are looking at.
    - **Unpinned** (None): **owned only** — never membership accounts, so
      shared resources do not roll into “my” totals.

    Raises ``PermissionError`` if a pinned id is not accessible.
    """
    if account_id is not None:
        accessible = await accessible_account_ids(db, current_user_id)
        if account_id not in accessible:
            raise PermissionError(f"Account {account_id} is not accessible")
        return [account_id]
    return await owned_account_ids(db, current_user_id)


async def manager_account_ids(db: AsyncSession, current_user_id: int) -> List[int]:
    """
    Return account IDs the user can write to: accounts they own OR have manager membership on.
    Used to gate mutating bot/position endpoints for the manager role.
    """
    result = await db.execute(
        select(Account.id).where(manager_accounts_filter(current_user_id))
    )
    return [row[0] for row in result.fetchall()]
