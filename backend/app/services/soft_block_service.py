"""Soft-block losers: bottom-N pairs by 30d realized USD PnL, per account.

Fixed-N only (no percentile), no hysteresis, exact-N with deterministic
tiebreak (symbol asc). Scope is STRICTLY (account_id, product_id): pairs with
zero closes in-window are unranked and never blocked.
"""

import time
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Position, SoftBlockConfig
from app.utils.timeutil import utcnow

SOFT_BLOCK_WINDOW_DAYS = 30

SOFT_BLOCK_CACHE_TTL_SECONDS = 60.0

# account_id -> (monotonic timestamp, blocked snapshot). Successes only:
# lookup errors propagate to the caller (the buy gate fails open) and never
# populate the cache.
_soft_block_cache: Dict[int, Tuple[float, Dict[str, Dict[str, Any]]]] = {}


def clear_soft_block_cache(account_id: Optional[int] = None) -> None:
    """Drop cached blocked sets (one account, or all when omitted)."""
    if account_id is None:
        _soft_block_cache.clear()
    else:
        _soft_block_cache.pop(account_id, None)


def _cached_blocked(account_id: int) -> Optional[Dict[str, Dict[str, Any]]]:
    entry = _soft_block_cache.get(account_id)
    if entry is None:
        return None
    stored_at, blocked = entry
    if time.monotonic() - stored_at >= SOFT_BLOCK_CACHE_TTL_SECONDS:
        _soft_block_cache.pop(account_id, None)
        return None
    return {product_id: dict(info) for product_id, info in blocked.items()}


async def get_soft_block_config(db: AsyncSession, account_id: int) -> Optional[SoftBlockConfig]:
    """Return the account's soft-block config row, or None when never set."""
    result = await db.execute(
        select(SoftBlockConfig).where(SoftBlockConfig.account_id == account_id)
    )
    return result.scalars().first()


async def set_soft_block_config(
    db: AsyncSession, account_id: int, enabled: bool, n: int,
) -> SoftBlockConfig:
    """Upsert the account's soft-block config. N=0/off is first-class."""
    if n is None or int(n) < 0:
        raise ValueError("n must be >= 0")
    n = int(n)
    cfg = await get_soft_block_config(db, account_id)
    if cfg is None:
        cfg = SoftBlockConfig(account_id=account_id, enabled=bool(enabled), n=n)
        db.add(cfg)
    else:
        cfg.enabled = bool(enabled)
        cfg.n = n
    await db.flush()
    clear_soft_block_cache(account_id)
    return cfg


async def get_pair_rankings(db: AsyncSession, account_id: int) -> List[Dict[str, Any]]:
    """Rank in-window pairs worst-first: [{product_id, pnl_usd, rank}].

    Same SUM(profit USD) GROUP BY product_id expression as the realized-pnl
    endpoint, with a fixed 30d rolling window on closed_at. Rank 1 is the
    worst loser; equal PnL breaks by symbol ascending so the order is
    deterministic. Pairs with zero closes in-window never appear.
    """
    cutoff = utcnow() - timedelta(days=SOFT_BLOCK_WINDOW_DAYS)
    pnl = func.coalesce(func.sum(Position.profit_usd), 0.0).label("pnl_usd")
    result = await db.execute(
        select(Position.product_id, pnl)
        .where(
            Position.status == "closed",
            Position.closed_at.isnot(None),
            Position.closed_at >= cutoff,
            Position.account_id == account_id,
        )
        .group_by(Position.product_id)
    )
    rows = [(row[0], float(row[1] or 0.0)) for row in result.all() if row[0]]
    rows.sort(key=lambda r: (r[1], r[0]))
    return [
        {"product_id": product_id, "pnl_usd": pnl_usd, "rank": i}
        for i, (product_id, pnl_usd) in enumerate(rows, start=1)
    ]


async def get_soft_blocked_pairs(db: AsyncSession, account_id: int) -> Dict[str, Dict[str, Any]]:
    """Bottom-N ranked pairs for a configured account: {product_id: {pnl_usd, rank}}.

    Empty when no config row exists, when disabled, or when N=0 (off).
    Successful lookups are cached per account for SOFT_BLOCK_CACHE_TTL_SECONDS;
    lookup errors propagate (the buy gate fails open) and are never cached.
    """
    cached = _cached_blocked(account_id)
    if cached is not None:
        return cached
    cfg = await get_soft_block_config(db, account_id)
    if cfg is None or not cfg.enabled or not cfg.n or int(cfg.n) <= 0:
        blocked: Dict[str, Dict[str, Any]] = {}
    else:
        rankings = await get_pair_rankings(db, account_id)
        top = rankings[:int(cfg.n)]
        blocked = {
            row["product_id"]: {"pnl_usd": row["pnl_usd"], "rank": row["rank"]}
            for row in top
        }
    _soft_block_cache[account_id] = (time.monotonic(), blocked)
    return {product_id: dict(info) for product_id, info in blocked.items()}
