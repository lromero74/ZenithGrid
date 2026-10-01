"""Restricted-pair guard: skip books the venue has wound down.

A book in limit-only / cancel-only mode (or with trading disabled) rejects
market orders with a 400, while the signal keeps firing every cycle. Without
this guard each cycle writes another failed deal row (prod: 10 XSGD-USDC
failed rows in 20 minutes on 2026-10-01, all bot 41 retrying a limit-only
book every ~2 minutes).

Two layers, both fail-safe:
1. Pre-trade skip: before an initial buy, consult the cached product
   catalog (1h TTL via public_market_data.list_products) and hold pairs
   whose flags say restricted or whose book is not online. No position
   row is created, so no failed row accrues.
2. Park on rejection: the first "limit only mode" rejection parks the pair
   for PARK_SECONDS, so even a stale catalog (or a failed catalog fetch)
   cannot retry every cycle. Repeats re-park, which is the backoff.

Cross-account rule: the park and the catalog lookup are keyed by
(venue, product_id) — a limit-only book on Coinbase must never block the
same-named product on another exchange's account. Paper accounts trade
Coinbase prices (simulated fills), so the guard applies to them too:
paper mirrors live.

Missing catalog data (unknown pair, fetch outage, non-Coinbase venue)
fails OPEN — never block trading on absent information (same precedent
as the delist-risk metrics).
"""

import logging
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from app.coinbase_api.public_market_data import list_products
from app.services.coin_category_filter import get_account_exchange
from app.services.delist_risk.metrics import RESTRICTED_BOOK_FLAGS

logger = logging.getLogger(__name__)

# Book flags that mean "market orders will be rejected": the shared
# delist-risk list (single source of truth) plus trading_disabled.
RESTRICTED_FLAGS = tuple(RESTRICTED_BOOK_FLAGS) + ("trading_disabled",)

# The catalog consulted here is Coinbase's — only this venue is guarded.
COINBASE_VENUE = "coinbase"

# Pair park after a venue rejection (hours, not minutes: outlasts the 1h
# product-catalog TTL so a stale cache cannot retry every cycle).
PARK_SECONDS = 6 * 3600

# Cap on stored error-body text (bodies are error JSON, no secrets).
MAX_ERROR_BODY_CHARS = 500

_ParkKey = Tuple[str, str]

_PARKED_UNTIL: Dict[_ParkKey, datetime] = {}
_PARK_REASON: Dict[_ParkKey, str] = {}


async def venue_for_bot(db, bot) -> str:
    """Venue key for a bot, from its account ROW via ``account_id``.

    Never touches ``bot.account``: that lazy relationship raises in async
    code, and swallowing the error would silently scope every bot to
    Coinbase — the cross-account contamination this guard prevents.
    Unknown or missing accounts fail toward the Coinbase venue (today's
    only fully-wired venue); see ``get_account_exchange`` (cached).
    """
    try:
        account_id = getattr(bot, "account_id", None)
    except Exception:
        account_id = None
    return await get_account_exchange(db, account_id)


def _park_key(exchange: str, product_id: str) -> _ParkKey:
    return ((exchange or COINBASE_VENUE).strip().lower() or COINBASE_VENUE, product_id.upper())


def park_remaining(
    product_id: str, now: Optional[datetime] = None, exchange: str = COINBASE_VENUE,
) -> Optional[timedelta]:
    """Remaining park time, or None when the pair is not (or no longer) parked."""
    from app.utils.timeutil import utcnow

    key = _park_key(exchange, product_id)
    until = _PARKED_UNTIL.get(key)
    if until is None:
        return None
    remaining = until - (now or utcnow())
    if remaining.total_seconds() <= 0:
        _PARKED_UNTIL.pop(key, None)
        _PARK_REASON.pop(key, None)
        return None
    return remaining


def park_pair(product_id: str, reason: str, exchange: str = COINBASE_VENUE) -> None:
    """Park a pair after a venue rejection; repeats extend the cooldown."""
    from app.utils.timeutil import utcnow

    key = _park_key(exchange, product_id)
    _PARKED_UNTIL[key] = utcnow() + timedelta(seconds=PARK_SECONDS)
    _PARK_REASON[key] = reason
    logger.warning(
        "Pair %s parked for %sh on %s: %s", product_id, PARK_SECONDS // 3600, key[0], reason,
    )


async def check_pair_tradable(
    product_id: str, exchange: str = COINBASE_VENUE,
) -> Optional[str]:
    """Return a hold reason when the pair must be skipped, else None.

    Parked pairs stay skipped for the cooldown even if the catalog looks
    clean. Restricted catalog flags (or a non-online book status) skip the
    pair. Anything unknown — catalog outage, unknown pair, non-Coinbase
    venue — fails open (returns None).
    """
    venue = (exchange or COINBASE_VENUE).strip().lower() or COINBASE_VENUE
    remaining = park_remaining(product_id, exchange=venue)
    if remaining is not None:
        reason = _PARK_REASON.get(_park_key(venue, product_id), "venue rejection")
        minutes = int(remaining.total_seconds() // 60)
        return f"Pair {product_id} parked after {reason} ({minutes}m left)"
    if venue != COINBASE_VENUE:
        # No catalog for other venues: fail open, never block.
        return None
    try:
        products = await list_products()
    except Exception as exc:
        logger.debug("Restricted-pair check skipped (catalog unavailable): %s", exc)
        return None
    for product in products or []:
        try:
            if str(product.get("product_id") or "").upper() != product_id.upper():
                continue
        except Exception:
            continue
        for flag in RESTRICTED_FLAGS:
            if product.get(flag):
                return f"Pair {product_id} is {flag} on Coinbase (no market orders)"
        try:
            status = product.get("status")
        except Exception:
            status = None
        if status is not None and str(status).strip().lower() not in ("online", ""):
            return f"Pair {product_id} is {status} on Coinbase (no market orders)"
        return None
    return None


def _response_body(exc: Exception) -> str:
    """Best-effort response body from an HTTP error (empty when absent)."""
    resp = getattr(exc, "response", None)
    if resp is None:
        return ""
    try:
        return (resp.text or "")[:MAX_ERROR_BODY_CHARS]
    except Exception:
        return ""


def is_limit_only_rejection(exc: Exception) -> bool:
    """Whether the error is a venue limit-only rejection (message or body)."""
    return "limit only" in (f"{exc} {_response_body(exc)}").lower()


def exchange_error_text(exc: Exception) -> str:
    """Exception text plus the real exchange body, so fail rows keep it.

    Stored fail rows used to carry only httpx's generic "400 Bad Request"
    line while the telling body ("Orderbook is in limit only mode") stayed
    in the logs. Bodies are error JSON — no secrets.
    """
    base = f"{exc}"
    body = _response_body(exc)
    if body and body not in base:
        return f"{base} | coinbase: {body}"
    return base
