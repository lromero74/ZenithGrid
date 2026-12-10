"""Bot authorization predicates — single source of truth for bot access filters.

Used to gate bot read/write paths in the bot routers and the manual-sync
service. Lives in services (below the router layer) so services may import
it without creating an upward layering edge (routers -> services is allowed;
services -> routers is not). Previously lived in
``app.bot_routers._shared`` (CLAUDE.md rule 14).
"""

from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot
from app.services.account.account_access import accessible_account_ids, manager_account_ids


async def bot_write_filter(db: AsyncSession, current_user_id: int):
    """SQLAlchemy filter clause for bots the user may WRITE — ones they own OR
    manage (manager membership on the account).

    Single source of truth for the bot-write authorization predicate, used to
    gate start/stop/edit/clone/delete. Previously duplicated across
    bot_control_router and bot_crud_router (CLAUDE.md rule 14).
    """
    mgr_ids = await manager_account_ids(db, current_user_id)
    return or_(Bot.user_id == current_user_id, Bot.account_id.in_(mgr_ids))


async def accessible_bot_filter(db: AsyncSession, current_user_id: int):
    """Filter for bots the user can read (owner, observer, or manager)."""
    acc_ids = await accessible_account_ids(db, current_user_id)
    return or_(Bot.user_id == current_user_id, Bot.account_id.in_(acc_ids))
