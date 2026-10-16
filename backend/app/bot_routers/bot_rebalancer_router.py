"""
Bot Budget Rebalancer Router

GET  /api/bots/rebalancer?account_id=...
    Returns all currency groups for the account, each with participating bots.

PUT  /api/bots/rebalancer
    Saves the rebalancer state: updates group settings + writes budget_percentage
    to all participating bots.
"""

import logging
from collections import defaultdict
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user, Perm, require_permission
from app.bot_routers.schemas import BotResponse, BotRebalancerSaveRequest
from app.bot_routers.bot_crud_router import sanitize_bot_response
from app.database import get_db
from app.models import Account, Bot, User
from app.models.trading import BotRebalancerGroup
from app.services.rebalance.adaptive_budgets import ADAPTIVE_INTENSITIES
from app.services.rebalance.dynamic_max import resolve_visible_dynamic_max_status
from app.services.rebalance.rebalancer_gates import is_rebalancer_gated, is_rebalancer_bot_overweight
from app.services.rebalance.soft_block_weights import get_effective_rebalancer_weights
from app.services.account.account_access import accessible_accounts_filter

logger = logging.getLogger(__name__)

router = APIRouter(tags=["bot-rebalancer"])


@router.get("/rebalancer")
async def get_rebalancer_state(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    """
    Returns all bots for the account grouped by quote currency,
    with existing rebalancer group settings merged in.
    """
    # Verify account access (owner or manager member)
    acc_q = await db.execute(
        select(Account).where(
            Account.id == account_id,
            accessible_accounts_filter(current_user.id),
        )
    )
    if not acc_q.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Account not found")

    # Load all bots on this account (any member who can view the account can see them)
    bots_q = await db.execute(
        select(Bot).where(Bot.account_id == account_id)
    )
    bots = bots_q.scalars().all()

    # Load existing rebalancer groups for this account
    groups_q = await db.execute(
        select(BotRebalancerGroup).where(BotRebalancerGroup.account_id == account_id)
    )
    groups = {g.base_currency: g for g in groups_q.scalars().all()}

    # Group bots by quote currency
    by_currency: dict = defaultdict(list)
    for bot in bots:
        by_currency[bot.get_quote_currency()].append(bot)

    result = []
    for currency, currency_bots in sorted(by_currency.items()):
        group = groups.get(currency)
        # Soft-block v1.1: server-authoritative effective weights (zero-weight
        # redistribution). Never raises — fails open to target == effective.
        try:
            effective = await get_effective_rebalancer_weights(db, account_id, currency)
        except Exception as exc:
            logger.warning("Effective rebalancer weights failed open for account %s: %s", account_id, exc)
            effective = {}
        bot_list = []
        for b in currency_bots:
            bot_resp = BotResponse.model_validate(b)
            bot_resp.rebalancer_gated = is_rebalancer_gated(b.id)
            bot_resp.rebalancer_bot_overweight = is_rebalancer_bot_overweight(b.id)
            bot_resp.quote_currency = b.get_quote_currency()
            sanitize_bot_response(bot_resp, b, reveal_secret=False)
            dumped = bot_resp.model_dump()
            weights = effective.get(b.id)
            dumped["soft_blocked"] = bool(weights["soft_blocked"]) if weights else False
            dumped["effective_pct"] = float(weights["effective_pct"]) if weights else None
            bot_list.append(dumped)

        ceiling = group.max_total_pct if group else 100.0
        floor = getattr(group, "max_floor_pct", None) if group else None
        if not isinstance(floor, (int, float)) or isinstance(floor, bool) or floor <= 0:
            floor = ceiling
        suggest_raw = getattr(group, "dynamic_max_suggest_only", True) if group else True
        # Stored pass status when all five dm_* columns are non-NULL, else
        # today's cold defaults (exact same shape either way).
        status = resolve_visible_dynamic_max_status(
            group, account_id, currency, ceiling_pct=ceiling, floor_pct=floor,
        )
        result.append({
            "base_currency": currency,
            "max_total_pct": ceiling,
            "overweight_tolerance_pct": group.overweight_tolerance_pct if group else 5.0,
            "enabled": group.enabled if group else True,
            "adaptive_enabled": bool(getattr(group, "adaptive_enabled", False)) if group else False,
            "adaptive_intensity": (getattr(group, "adaptive_intensity", "medium") or "medium") if group else "medium",
            "max_floor_pct": floor,
            "dynamic_max_enabled": bool(getattr(group, "dynamic_max_enabled", False)) if group else False,
            "dynamic_max_suggest_only": True if suggest_raw is None else bool(suggest_raw),
            "effective_max_pct": status.effective_max_pct,
            "stress": status.stress,
            "calm_streak": status.calm_streak,
            "dynamic_max_state": status.state,
            "bots": bot_list,
        })
    return result


@router.put("/rebalancer")
async def save_rebalancer(
    payload: BotRebalancerSaveRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
) -> Dict[str, bool]:
    """
    Saves rebalancer settings for one currency group.
    - Upserts BotRebalancerGroup
    - For each bot slot: updates bot_rebalancer_enabled, bot_rebalancer_target_pct
    - For participating bots: writes budget_percentage = target_pct (write-through)
    - For opted-out bots: clears bot_rebalancer_enabled flag (does NOT touch budget_percentage)
    """
    # Verify account ownership
    acc_q = await db.execute(
        select(Account).where(
            Account.id == payload.account_id,
            Account.user_id == current_user.id,
        )
    )
    if not acc_q.scalar_one_or_none():
        raise HTTPException(status_code=403, detail="Not your account")

    if not (0 < payload.max_total_pct <= 300):
        raise HTTPException(
            status_code=400,
            detail="max_total_pct must be between 1 and 300",
        )

    # Validate sum of enabled-bot target_pcts <= max_total_pct
    enabled_slots = [s for s in payload.bots if s.enabled]
    total = sum(s.target_pct for s in enabled_slots)
    if total > payload.max_total_pct + 0.01:  # floating-point tolerance
        raise HTTPException(
            status_code=400,
            detail=(
                f"Total allocation {total:.1f}% exceeds max_total_pct "
                f"{payload.max_total_pct:.1f}%"
            ),
        )

    # Upsert BotRebalancerGroup
    groups_q = await db.execute(
        select(BotRebalancerGroup).where(
            BotRebalancerGroup.account_id == payload.account_id,
            BotRebalancerGroup.base_currency == payload.base_currency,
        )
    )
    group = groups_q.scalar_one_or_none()
    if group is None:
        group = BotRebalancerGroup(
            account_id=payload.account_id,
            base_currency=payload.base_currency,
        )
        db.add(group)
    group.max_total_pct = payload.max_total_pct
    group.overweight_tolerance_pct = payload.overweight_tolerance_pct
    group.enabled = True
    if payload.adaptive_enabled is not None:
        group.adaptive_enabled = payload.adaptive_enabled
    if payload.adaptive_intensity is not None:
        intensity = payload.adaptive_intensity.strip().lower()
        if intensity not in ADAPTIVE_INTENSITIES:
            raise HTTPException(
                status_code=400,
                detail=f"adaptive_intensity must be one of {', '.join(ADAPTIVE_INTENSITIES)}",
            )
        group.adaptive_intensity = intensity
    if payload.max_floor_pct is not None:
        if not (0 < payload.max_floor_pct <= 300):
            raise HTTPException(
                status_code=400,
                detail="max_floor_pct must be between 1 and 300",
            )
        if payload.max_floor_pct > payload.max_total_pct:
            raise HTTPException(
                status_code=400,
                detail="max_floor_pct must be less than or equal to max_total_pct",
            )
        group.max_floor_pct = payload.max_floor_pct
    if payload.dynamic_max_enabled is not None:
        group.dynamic_max_enabled = payload.dynamic_max_enabled
    if payload.dynamic_max_suggest_only is not None:
        group.dynamic_max_suggest_only = payload.dynamic_max_suggest_only

    # Verify all bot IDs belong to this account and current user
    bot_ids = [s.bot_id for s in payload.bots]
    if bot_ids:
        bots_q = await db.execute(
            select(Bot).where(
                Bot.id.in_(bot_ids),
                Bot.account_id == payload.account_id,
                Bot.user_id == current_user.id,
            )
        )
        bots_by_id = {b.id: b for b in bots_q.scalars().all()}
        if len(bots_by_id) != len(bot_ids):
            raise HTTPException(
                status_code=403,
                detail="One or more bots not found or not yours",
            )

        # Apply slot updates
        for slot in payload.bots:
            bot = bots_by_id[slot.bot_id]
            bot.bot_rebalancer_enabled = slot.enabled
            bot.bot_rebalancer_target_pct = slot.target_pct
            if slot.enabled:
                # Write-through: push the slider value into the bot's live budget
                bot.budget_percentage = slot.target_pct

    await db.commit()
    return {"ok": True}
