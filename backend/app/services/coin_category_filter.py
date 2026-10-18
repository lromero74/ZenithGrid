"""Authoritative per-user coin-category filtering for trading pairs."""

import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants import VALID_CATEGORIES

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


def category_of(reason: Optional[str]) -> Optional[str]:
    """The [CATEGORY] prefix of a reason, or None if unprefixed/unknown.

    Single source of truth for parsing category prefixes (VALID_CATEGORIES
    order); every consumer uses this or :func:`category_from_reason`.
    """
    if not reason:
        return None
    for cat in VALID_CATEGORIES:
        if reason.startswith(f"[{cat}]"):
            return cat
    return None


def category_from_reason(reason: Optional[str]) -> str:
    """Effective category of a blacklist row: its prefix, else BLACKLISTED
    (no prefix / NULL reason = a human blacklist)."""
    return category_of(reason) or "BLACKLISTED"


def _is_exchange_stamped(row: Any) -> bool:
    value = getattr(row, "exchange", None)
    return isinstance(value, str) and bool(value.strip())


def _precedence(row: Any) -> tuple:
    # user override > exchange-stamped > global legacy; newest row breaks ties.
    return (getattr(row, "user_id", None) is not None, _is_exchange_stamped(row), getattr(row, "id", None) or 0)


def resolve_blacklist_entries(rows: Iterable[Any], exchange: str) -> Dict[str, Any]:
    """The one effective BlacklistedCoin row per symbol for an exchange view.

    Rows scoped to another exchange never apply. Among applicable rows the
    winner is chosen by explicit precedence (user override, then
    exchange-stamped, then global; newest breaks ties) -- never by query
    order, which PostgreSQL does not guarantee.
    """
    best: Dict[str, Any] = {}
    for row in rows:
        if not _row_applies_to_exchange(getattr(row, "exchange", None), exchange):
            continue
        current = best.get(row.symbol)
        if current is None or _precedence(row) > _precedence(current):
            best[row.symbol] = row
    return best


async def effective_blacklist_entries(
    db: AsyncSession,
    symbols: Iterable[str],
    user_id: Optional[int],
    exchange: str = "coinbase",
) -> Dict[str, Any]:
    """The effective BlacklistedCoin row per symbol for one user's view.

    Single lookup shared by the buy gate, the category filter and the
    blacklist auto-liquidation job: the user's own row beats a global row
    (so a personal [APPROVED] overrides a global blacklist), rows scoped to
    another exchange never apply. Symbols with no row are absent.
    """
    from sqlalchemy import or_

    from app.models import BlacklistedCoin

    wanted = {str(sym).upper() for sym in symbols}
    if not wanted:
        return {}
    owner_clause = BlacklistedCoin.user_id.is_(None)
    if user_id is not None:
        owner_clause = or_(owner_clause, BlacklistedCoin.user_id == user_id)
    result = await db.execute(
        select(BlacklistedCoin).where(BlacklistedCoin.symbol.in_(wanted), owner_clause)
    )
    return resolve_blacklist_entries(result.scalars().all(), exchange)


def is_liquidation_eligible(row: Any) -> bool:
    """Whether an effective blacklist row is a true blacklist (safe to auto-sell).

    Only a human/AI blacklist qualifies: NULL reason, ``[BLACKLISTED]`` or an
    unprefixed reason. [APPROVED]/[BORDERLINE]/[QUESTIONABLE]/[MEME] are
    tradeable categories and [DELIST_RISK] is classifier-owned, so none of
    those may ever trigger an automatic sale.
    """
    return category_from_reason(getattr(row, "reason", None)) == "BLACKLISTED"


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

    base_currencies = set()
    pair_to_base = {}
    for pair in trading_pairs:
        if "-" in pair:
            base = pair.split("-")[0]
            base_currencies.add(base.upper())
            pair_to_base[pair] = base.upper()

    entries = await effective_blacklist_entries(db, base_currencies, user_id, exchange)
    currency_categories = {symbol: category_from_reason(entry.reason) for symbol, entry in entries.items()}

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
