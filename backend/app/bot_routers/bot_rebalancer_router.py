"""
Bot Budget Rebalancer Router

GET  /api/bots/rebalancer?account_id=...
    Returns all currency groups for the account, each with participating bots.
    Per group: the deal_exchange_enabled flag. Per bot: the deal-exchange
    derived figures (net borrowed slots, effective % with its derivation
    inputs, dust) from the ONE derivation in
    app.services.rebalance.deal_exchange — identity values when the bot has
    no exchange activity, null when a figure cannot be computed.

GET  /api/bots/rebalancer/ledger?account_id=...&group_id=...&limit=&offset=
    Paginated deal-exchange ledger (events with legs), newest first,
    account_id-scoped. Born dual-stack with the Rust mirror in
    backend-rs/src/routes/bots.rs (Step 1d) so the audit panel reads the
    same shape whichever stack serves it.

PUT  /api/bots/rebalancer
    Saves the rebalancer state: updates group settings + each bot's
    rebalancer fields only. Never writes budget_percentage (user config).
"""

import logging
from collections import defaultdict
from fractions import Fraction
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.auth.dependencies import get_current_user, Perm, require_permission
from app.bot_routers.schemas import BotResponse, BotRebalancerSaveRequest
from app.bot_routers.bot_crud_router import sanitize_bot_response
from app.database import get_db
from app.models import Account, Bot, User
from app.models.trading import BotRebalancerGroup
from app.models.trading_activity import DealExchangeEvent
from app.services.rebalance.adaptive_budgets import ADAPTIVE_INTENSITIES
from app.services.rebalance.deal_exchange import Participant
from app.services.rebalance.deal_exchange_db import _exact, load_derived_state
from app.services.rebalance.dynamic_max import resolve_visible_dynamic_max_status
from app.services.rebalance.rebalancer_gates import is_rebalancer_gated, is_rebalancer_bot_overweight
from app.services.rebalance.soft_block_weights import get_effective_rebalancer_weights
from app.services.account.account_access import accessible_accounts_filter
from app.trading_engine.soft_ceiling_config import get_configured_max_concurrent_deals

logger = logging.getLogger(__name__)

router = APIRouter(tags=["bot-rebalancer"])


def _configured_max_deals(bot: Bot) -> Optional[int]:
    """The bot's configured max concurrent deals, or None if unreadable."""
    try:
        return get_configured_max_concurrent_deals(bot.strategy_config or {})
    except Exception:
        return None


def _exchange_participant(bot: Bot) -> Participant:
    """Derivation inputs for one bot: configured target % + configured max.

    The target goes through str(float(...)) exactly like the counting
    resolver, so the GET's effective % and the engine's counting basis are
    the same number. Open deals do not affect the slot derivation.
    """
    target = bot.bot_rebalancer_target_pct
    return Participant(
        bot_id=bot.id,
        target_pct=Fraction(str(float(target))) if target is not None else Fraction(0),
        max_deals=_configured_max_deals(bot) or 1,
        open_deals=0,
    )


async def _load_exchange_states(
    db: AsyncSession, account_id: int, group: Optional[BotRebalancerGroup],
    currency_bots: List[Bot],
) -> Optional[Dict[int, Any]]:
    """Derived exchange state per bot for one group, or None.

    None means "not computable" (no group row to scope the ledger read, or
    the read failed): callers serve identity values only when there is no
    group at all, and nulls when a group exists but its derivation failed —
    never a fabricated number (synthesis §9).
    """
    if group is None:
        return {}
    try:
        participants = [_exchange_participant(b) for b in currency_bots]
        return await load_derived_state(db, account_id, group.id, participants)
    except Exception as exc:
        logger.warning(
            "Deal-exchange derivation failed for account %s group %s: %s",
            account_id, group.id, exc,
        )
        return None


def _exchange_fields(bot: Bot, state: Any, computable: bool) -> Dict[str, Any]:
    """The per-bot deal-exchange response fields for one derived state.

    `state` is the bot's DerivedState (identity when it has no ledger
    activity). With computable=False every derived figure is null.
    """
    configured_max = _configured_max_deals(bot)
    target = bot.bot_rebalancer_target_pct
    if not computable:
        return {
            "configured_max_deals": configured_max,
            "effective_max_deals": None,
            "deal_exchange_net_slots": None,
            "deal_exchange_points_gained": None,
            "deal_exchange_points_surrendered": None,
            "deal_exchange_dust_balance": None,
            "deal_exchange_effective_pct": None,
        }
    if state is None:  # no group row: identity by definition
        net_slots, gained, surrendered, dust = 0, 0.0, 0.0, 0.0
        effective_pct = float(target) if target is not None else None
    else:
        net_slots = state.net_borrowed_slots
        gained = float(state.points_gained)
        surrendered = float(state.points_surrendered)
        dust = float(state.dust_balance)
        # Without a configured target there is no basis for an effective %:
        # null ("not computable"), never a fabricated number.
        effective_pct = float(state.effective_pct) if target is not None else None
    return {
        "configured_max_deals": configured_max,
        "effective_max_deals": (
            max(0, configured_max + net_slots) if configured_max is not None else None
        ),
        "deal_exchange_net_slots": net_slots,
        "deal_exchange_points_gained": gained,
        "deal_exchange_points_surrendered": surrendered,
        "deal_exchange_dust_balance": dust,
        "deal_exchange_effective_pct": effective_pct,
    }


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
        # Deal-exchange derived figures for this group (Step 1d): one
        # derivation over the group's scoped ledger; identity for bots
        # with no exchange activity, nulls if the derivation failed.
        exchange_states = await _load_exchange_states(db, account_id, group, currency_bots)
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
            state = exchange_states.get(b.id) if exchange_states is not None else None
            dumped.update(_exchange_fields(b, state, exchange_states is not None))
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
            "deal_exchange_enabled": bool(getattr(group, "deal_exchange_enabled", False)) if group else False,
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


@router.get("/rebalancer/ledger")
async def get_deal_exchange_ledger(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    group_id: Optional[int] = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> Dict[str, Any]:
    """
    Paginated deal-exchange ledger for one account, newest first.

    Every query is scoped by account_id in the query itself (hard repo
    rule): another account's events never load, even when their group_id
    points at this account's group. Events carry their lender legs; the
    Step 1e audit panel consumes this shape.
    """
    acc_q = await db.execute(
        select(Account).where(
            Account.id == account_id,
            accessible_accounts_filter(current_user.id),
        )
    )
    if not acc_q.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Account not found")

    filters = [DealExchangeEvent.account_id == account_id]
    if group_id is not None:
        filters.append(DealExchangeEvent.group_id == group_id)

    total = await db.scalar(
        select(func.count()).select_from(DealExchangeEvent).where(*filters)
    )
    rows_q = await db.execute(
        select(DealExchangeEvent, BotRebalancerGroup.base_currency)
        .outerjoin(
            BotRebalancerGroup,
            (BotRebalancerGroup.id == DealExchangeEvent.group_id)
            & (BotRebalancerGroup.account_id == DealExchangeEvent.account_id),
        )
        .options(selectinload(DealExchangeEvent.legs))
        .where(*filters)
        .order_by(DealExchangeEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    events = []
    for event, base_currency in rows_q.all():
        events.append({
            "id": event.id,
            "group_id": event.group_id,
            "base_currency": base_currency,
            "kind": event.kind,
            "cycle_key": event.cycle_key,
            "borrower_bot_id": event.borrower_bot_id,
            # Exact value (Q6): the *_frac column when present, so the
            # audit panel reconciles with the derived figures; the
            # float conversion happens only here, at the response edge.
            "borrower_points": float(_exact(event.borrower_points_frac, event.borrower_points)),
            "dust_after": float(event.dust_after) if event.dust_after is not None else None,
            "reverses_event_id": event.reverses_event_id,
            "created_at": event.created_at.isoformat() if event.created_at else None,
            "legs": [
                {
                    "lender_bot_id": leg.lender_bot_id,
                    "slots": leg.slots,
                    "points": float(_exact(leg.points_frac, leg.points)),
                    "dust_spent": float(_exact(leg.dust_spent_frac, leg.dust_spent)),
                    "dust_created": float(_exact(leg.dust_created_frac, leg.dust_created)),
                }
                for leg in event.legs
            ],
        })
    return {"events": events, "total": int(total or 0), "limit": limit, "offset": offset}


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
    - Never writes budget_percentage: that is user-owned bot config, for
      participating and opted-out bots alike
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
    if payload.deal_exchange_enabled is not None:
        group.deal_exchange_enabled = payload.deal_exchange_enabled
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

        # Apply slot updates: rebalancer fields only. budget_percentage is
        # user-owned bot config and is never assigned here.
        for slot in payload.bots:
            bot = bots_by_id[slot.bot_id]
            bot.bot_rebalancer_enabled = slot.enabled
            bot.bot_rebalancer_target_pct = slot.target_pct

    await db.commit()
    return {"ok": True}
