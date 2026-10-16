"""Soft-block v1.1: zero-weight redistribution for the Bot Budget Rebalancer.

When soft-block is enabled (N>0), bots whose pairs are all soft-blocked get
ZERO weight and their share redistributes pro-rata across unblocked bots, so
no capital sits dead on pairs the v1 gate refuses to open. N=0/off (or no
config row) is an exact no-op: effective weights equal the stored targets.

Reversibility is structural: targets are never mutated here — effective
weights are recomputed from targets every call, so unblocking restores the
exact prior weights. A bot counts as blocked only when it has at least one
configured pair and ALL of them are blocked; partially-blocked bots keep
trading their open pairs, and pair-less bots fail open (never stranded).
"""

import logging
from typing import Dict, Mapping, Set

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


def apply_soft_block_redistribution(
    targets: Mapping[int, float],
    blocked_ids: Set[int],
) -> Dict[int, float]:
    """Zero blocked ids, scale survivors pro-rata to preserve the total.

    No blocked ids among the targets, or no survivors at all (everything
    blocked — the v1 gate stops new deals anyway), returns the targets
    unchanged. A single survivor takes the full total exactly.
    """
    relevant = set(blocked_ids) & set(targets)
    if not relevant:
        return dict(targets)
    survivors = [bid for bid in targets if bid not in relevant]
    if not survivors:
        return dict(targets)
    total = sum(targets.values())
    if len(survivors) == 1:
        return {bid: (total if bid in survivors else 0.0) for bid in targets}
    survivor_total = sum(targets[bid] for bid in survivors)
    if survivor_total <= 0:
        return dict(targets)
    scale = total / survivor_total
    return {
        bid: (targets[bid] * scale if bid in survivors else 0.0)
        for bid in targets
    }


def _bot_trading_pairs(bot: object) -> list:
    get_pairs = getattr(bot, "get_trading_pairs", None)
    if callable(get_pairs):
        try:
            return [p for p in get_pairs() or [] if p]
        except Exception:
            return []
    return []


async def get_effective_rebalancer_weights(
    db: AsyncSession, account_id: int, base_currency: str,
) -> Dict[int, Dict[str, object]]:
    """Effective rebalancer weights for one (account, currency) group.

    Reads the SAME per-account blocked set (same 60s cache) as the v1 buy
    gate via ``get_soft_blocked_pairs``; scoped strictly to ``account_id``.
    Returns {bot_id: {target_pct, effective_pct, soft_blocked}} over
    rebalancer-enabled, non-grid bots whose quote matches ``base_currency``.
    Off (no config / disabled / N=0) yields effective == target exactly.
    """
    from app.models import Bot
    from app.services.soft_block_service import get_soft_blocked_pairs

    bots_q = await db.execute(
        select(Bot).where(
            Bot.account_id == account_id,
            Bot.bot_rebalancer_enabled.is_(True),
            Bot.bot_rebalancer_target_pct > 0,
        )
    )
    participants = [
        b for b in bots_q.scalars().all()
        if getattr(b, "strategy_type", None) != "grid"
        and callable(getattr(b, "get_quote_currency", None))
        and b.get_quote_currency() == base_currency
    ]
    targets = {b.id: float(b.bot_rebalancer_target_pct) for b in participants}
    if not targets:
        return {}
    try:
        blocked_pairs = await get_soft_blocked_pairs(db, account_id)
    except Exception as exc:
        logger.warning(
            "Soft-block redistribution failed open for account %s: %s", account_id, exc,
        )
        blocked_pairs = {}
    blocked_ids = {
        b.id for b in participants
        if (pairs := _bot_trading_pairs(b)) and all(p in blocked_pairs for p in pairs)
    }
    effective = apply_soft_block_redistribution(targets, blocked_ids)
    return {
        bid: {
            "target_pct": targets[bid],
            "effective_pct": effective[bid],
            "soft_blocked": bid in blocked_ids,
        }
        for bid in targets
    }
