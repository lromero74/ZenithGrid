"""Authoritative per-user coin-category filtering for trading pairs."""

import logging
import time
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import DELIST_RISK_CATEGORY

logger = logging.getLogger(__name__)

# Short-TTL cache of account exchange names to avoid a DB hit per bot cycle.
_account_exchange_cache: Dict[int, Tuple[str, float]] = {}
_ACCOUNT_EXCHANGE_CACHE_TTL = 60  # seconds


def reset_account_exchange_cache() -> None:
    """Forget cached account exchanges (tests)."""
    _account_exchange_cache.clear()


async def get_account_exchange(db: AsyncSession, account_id: Optional[int]) -> str:
    """Return the exchange name for an account, defaulting to coinbase.

    Delist-risk and delisted rows are exchange-scoped; this is how a caller
    learns which scope applies. Unknown accounts and lookup failures fail
    toward "coinbase" (today's only wired exchange).
    """
    if account_id is None:
        return "coinbase"
    cached = _account_exchange_cache.get(account_id)
    if cached is not None:
        exchange, ts = cached
        if time.monotonic() - ts < _ACCOUNT_EXCHANGE_CACHE_TTL:
            return exchange
    try:
        from app.models import Account

        result = await db.execute(select(Account.exchange).where(Account.id == account_id))
        name = result.scalars().first()
        exchange = str(name).strip().lower() if name else "coinbase"
        if not exchange:
            exchange = "coinbase"
    except Exception as e:
        logger.debug("Account exchange lookup failed for %s: %s", account_id, e)
        exchange = "coinbase"
    _account_exchange_cache[account_id] = (exchange, time.monotonic())
    return exchange


def _row_applies_to_exchange(row_exchange: object, exchange: str) -> bool:
    """Whether a BlacklistedCoin row applies to an exchange view.

    NULL (and any non-string, e.g. test doubles) means every exchange;
    a stored string scopes the row to that exchange only.
    """
    if row_exchange is None:
        return True
    if not isinstance(row_exchange, str) or not row_exchange.strip():
        return True
    return row_exchange.strip().lower() == exchange.strip().lower()


async def filter_pairs_by_allowed_categories(
    db: AsyncSession,
    trading_pairs: List[str],
    allowed_categories: Optional[List[str]] = None,
    user_id: Optional[int] = None,
    exchange: str = "coinbase",
) -> List[str]:
    """Return pairs whose effective global/per-user category is allowed.

    Delist-risk and delisted rows are exchange-scoped: a row applies when its
    exchange is NULL (human bans, legacy rows) or matches ``exchange``.
    Delisted on Coinbase is still tradeable on Binance and vice versa.
    """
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
        if _row_applies_to_exchange(getattr(entry, "exchange", None), exchange)
    }

    if user_id is not None:
        override_query = select(BlacklistedCoin).where(
            BlacklistedCoin.symbol.in_(base_currencies),
            BlacklistedCoin.user_id == user_id,
        )
        override_result = await db.execute(override_query)
        for entry in override_result.scalars().all():
            if _row_applies_to_exchange(getattr(entry, "exchange", None), exchange):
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
