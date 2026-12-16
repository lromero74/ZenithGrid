"""Bot link/sync router — manual cross-account bot config sync.

Split from bot_crud_router (file-size cap): link, sync, preview, and unlink
endpoints plus their request schemas and the link-response serializer.
CRUD, clone, copy, and stats stay in bot_crud_router.
"""

from typing import Dict, List, Literal, Optional

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user, require_permission, Perm
from app.bot_routers.bot_crud_router import sanitize_bot_response
from app.database import get_db
from app.models import Account, Bot, BotProduct, User
from app.services.account.account_access import manager_accounts_filter
from app.services.bots.bot_access import accessible_bot_filter, bot_write_filter
from app.services.bots.bot_link_service import (
    bot_sync_diff,
    bots_in_sync_map,
    clone_bot_to_account as clone_bot_to_link_account,
    resolve_bot_sync_targets,
    sync_bot_config,
    unlink_bot as unlink_bot_service,
)
from app.services.reports.report_link_service import (
    account_display_name,
    ensure_live_ack_for_accounts,
    get_linked_accounts_map,
)
from app.bot_routers.schemas import BotResponse

logger = logging.getLogger(__name__)
router = APIRouter()


class BotLinkRequest(BaseModel):
    target_account_id: int
    acknowledge_live_risk: bool = False


class BotSyncRequest(BaseModel):
    target_bot_id: Optional[int] = None
    target_account_id: Optional[int] = None
    acknowledge_live_risk: bool = False
    scope: Literal["all", "definition", "items"] = "all"


async def _bot_link_response(
    db: AsyncSession, bot: Bot, *, reveal_secret: bool = False,
    synced_bot_ids: Optional[List[int]] = None,
) -> dict:
    """Serialize a bot with its manual-sync link status (link group + drift)."""
    response = BotResponse.model_validate(bot)
    response.link_group_id = bot.link_group_id
    response.linked_account_ids = (
        await get_linked_accounts_map(db, Bot, [bot])
    ).get(bot.id, [])
    response.in_sync = (await bots_in_sync_map(db, [bot])).get(bot.id, True)
    sanitize_bot_response(response, bot, reveal_secret=reveal_secret)
    data = response.model_dump(mode="json")
    if synced_bot_ids is not None:
        data["synced_bot_ids"] = synced_bot_ids
    return data


@router.post("/{bot_id}/link-to-account", status_code=201)
async def link_bot_to_account(
    bot_id: int,
    body: BotLinkRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
):
    """Create a linked config twin of a bot on another account.

    The twin starts stopped with zero reserved balances, copies strategy,
    parameters, pairs, and budget settings, and shares the source's
    link_group_id for later manual sync. Sync toward a non-paper (live)
    account requires acknowledge_live_risk=true.
    """
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    source_bot = result.scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    account_query = select(Account).where(
        Account.id == body.target_account_id,
        manager_accounts_filter(current_user.id),
    )
    account_result = await db.execute(account_query)
    target_account = account_result.scalars().first()
    if not target_account:
        raise HTTPException(status_code=404, detail="Target account not found or not accessible")
    if source_bot.account_id is not None and target_account.id == source_bot.account_id:
        raise HTTPException(
            status_code=400, detail="Target account must be different from source account"
        )
    if not target_account.is_active:
        raise HTTPException(status_code=400, detail="Target account is inactive")
    await ensure_live_ack_for_accounts([target_account], body.acknowledge_live_risk)

    write_uid = target_account.user_id if target_account.user_id is not None else current_user.id
    new_bot = await clone_bot_to_link_account(
        db, source_bot, target_account, write_uid, link=True,
    )
    await db.commit()
    await db.refresh(new_bot)

    logger.info(f"Linked bot {bot_id} to account {target_account.id} as bot {new_bot.id}")
    return await _bot_link_response(db, new_bot, reveal_secret=True)


@router.post("/{bot_id}/sync-to-linked")
async def sync_bot_to_linked(
    bot_id: int,
    body: BotSyncRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
):
    """Manually push this bot's config to linked siblings (config only, never trades).

    Default: every sibling in the link group. Narrow with target_bot_id or
    target_account_id. Scope is "all" (default) or "definition" (identical:
    the bot config has no separate item set); "items" is rejected with 400.
    Sync toward a non-paper (live) account requires acknowledge_live_risk=true.
    Enabled/paused state, positions, orders, balances, and runtime fields are
    never touched.
    """
    if body.scope == "items":
        raise HTTPException(
            status_code=400,
            detail="Bots have no items to sync: scope must be 'all' or 'definition'",
        )
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    source_bot = result.scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    targets = await resolve_bot_sync_targets(
        db,
        current_user,
        source_bot,
        target_bot_id=body.target_bot_id,
        target_account_id=body.target_account_id,
        acknowledge_live_risk=body.acknowledge_live_risk,
    )
    synced = await sync_bot_config(db, source_bot, [t.id for t in targets], scope=body.scope)
    await db.commit()
    await db.refresh(source_bot)
    return await _bot_link_response(
        db, source_bot, synced_bot_ids=[s.id for s in synced],
    )


@router.get("/{bot_id}/sync-preview")
async def bot_sync_preview(
    bot_id: int,
    target_bot_id: Optional[int] = Query(
        None, description="Preview only this sibling (default: all siblings in the link group)",
    ),
    scope: Literal["all", "definition", "items"] = Query(
        "all", description="Preview the whole config or definition only (bots have no items)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Read-only preview of what POST sync-to-linked would change per sibling.

    Compares the same config lists the sync copies (never a second
    allowlist) and reports field diffs plus added/removed trading pairs,
    keyed by sibling bot ID. Values are JSON-safe primitives. Performs no
    writes. Scope "items" is rejected with 400: the bot config has no
    separate item set, so pairs ride with the definition.
    """
    if scope == "items":
        raise HTTPException(
            status_code=400,
            detail="Bots have no items to sync: scope must be 'all' or 'definition'",
        )
    query = select(Bot).where(Bot.id == bot_id, await accessible_bot_filter(db, current_user.id))
    source_bot = (await db.execute(query)).scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")
    if not source_bot.link_group_id:
        raise HTTPException(status_code=400, detail="Bot is not linked to any group")
    sib_res = await db.execute(
        select(Bot).where(
            Bot.link_group_id == source_bot.link_group_id,
            Bot.user_id == source_bot.user_id,
            Bot.id != source_bot.id,
            # Read-scoped rows, not group-membership rows: a sibling on an
            # account the viewer cannot read must not appear in the preview
            # (the sync path already resolves targets through the write
            # filter; preview is a read and uses the read filter).
            await accessible_bot_filter(db, current_user.id),
        )
    )
    siblings = list(sib_res.scalars().all())
    if target_bot_id is not None:
        siblings = [s for s in siblings if s.id == target_bot_id]
        if not siblings:
            raise HTTPException(
                status_code=404, detail="Target bot not found in this link group",
            )
    prod_res = await db.execute(
        select(BotProduct.bot_id, BotProduct.product_id).where(
            BotProduct.bot_id.in_([source_bot.id] + [s.id for s in siblings]),
            BotProduct.deselected.is_(False),
        )
    )
    products_by_bot: Dict[int, List[str]] = {}
    for row_bot_id, product_id in prod_res.fetchall():
        products_by_bot.setdefault(row_bot_id, []).append(product_id)
    source_products = products_by_bot.get(source_bot.id, [])
    acct_ids = {s.account_id for s in siblings if s.account_id is not None}
    names: Dict[int, str] = {}
    if acct_ids:
        acc_res = await db.execute(
            select(Account.id, Account.name).where(Account.id.in_(acct_ids))
        )
        names = {row[0]: row[1] for row in acc_res.fetchall()}
    return {
        s.id: bot_sync_diff(
            source_bot, s, source_products, products_by_bot.get(s.id, []), scope=scope,
            sibling_account_name=account_display_name(s.account_id, names),
        )
        for s in siblings
    }


@router.post("/{bot_id}/unlink")
async def unlink_bot_endpoint(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
):
    """Detach a bot from its link group (siblings are untouched)."""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    source_bot = result.scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    await unlink_bot_service(db, source_bot)
    await db.commit()
    await db.refresh(source_bot)
    return await _bot_link_response(db, source_bot)
