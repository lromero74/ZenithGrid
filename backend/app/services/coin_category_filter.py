"""Authoritative per-user coin-category filtering for trading pairs."""

import logging
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import DELIST_RISK_CATEGORY

logger = logging.getLogger(__name__)


async def filter_pairs_by_allowed_categories(
    db: AsyncSession,
    trading_pairs: List[str],
    allowed_categories: Optional[List[str]] = None,
    user_id: Optional[int] = None,
) -> List[str]:
    """Return pairs whose effective global/per-user category is allowed."""
    if not allowed_categories:
        return trading_pairs

    from app.models import BlacklistedCoin

    base_currencies = set()
    pair_to_base = {}
    for pair in trading_pairs:
        if "-" in pair:
            base = pair.split("-")[0]
            base_currencies.add(base.upper())
            pair_to_base[pair] = base.upper()

    query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol.in_(base_currencies),
        BlacklistedCoin.user_id.is_(None),
    )
    result = await db.execute(query)
    blacklist_entries = result.scalars().all()

    def _category_from_reason(reason: str) -> str:
        if reason.startswith("[APPROVED]"):
            return "APPROVED"
        if reason.startswith("[BORDERLINE]"):
            return "BORDERLINE"
        if reason.startswith("[QUESTIONABLE]"):
            return "QUESTIONABLE"
        if reason.startswith("[MEME]"):
            return "MEME"
        if reason.startswith(f"[{DELIST_RISK_CATEGORY}]"):
            return DELIST_RISK_CATEGORY
        return "BLACKLISTED"

    currency_categories = {
        entry.symbol: _category_from_reason(entry.reason or "")
        for entry in blacklist_entries
    }

    if user_id is not None:
        override_query = select(BlacklistedCoin).where(
            BlacklistedCoin.symbol.in_(base_currencies),
            BlacklistedCoin.user_id == user_id,
        )
        override_result = await db.execute(override_query)
        for entry in override_result.scalars().all():
            currency_categories[entry.symbol] = _category_from_reason(entry.reason or "")

    normalized_allowed = {str(category).upper() for category in allowed_categories}
    filtered_pairs = []
    for pair in trading_pairs:
        base = pair_to_base.get(pair)
        if not base:
            continue
        category = currency_categories.get(base, "BLACKLISTED")
        if category in normalized_allowed:
            filtered_pairs.append(pair)
        else:
            logger.debug("  Filtered out %s: %s is %s, not in allowed %s", pair, base, category, allowed_categories)

    if len(filtered_pairs) < len(trading_pairs):
        logger.info(
            "  Category filter: %d pairs -> %d pairs (allowed: %s)",
            len(trading_pairs), len(filtered_pairs), ", ".join(allowed_categories),
        )
    return filtered_pairs
