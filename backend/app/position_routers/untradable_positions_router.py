"""Warn about open Coinbase positions whose product can no longer be traded."""

import logging
import threading
from collections import OrderedDict
from time import monotonic
from typing import List, Tuple

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.coinbase_api import public_market_data
from app.database import get_db
from app.models import Account, Position, User
from app.services.account.account_access import manager_account_ids
from app.trading_engine import restricted_pairs

logger = logging.getLogger(__name__)
router = APIRouter(tags=["positions"])
_ABSENT_PRODUCT_VERIFY_LIMIT = 20
_ABSENT_PRODUCT_ALIVE_TTL_SECONDS = 300
_ABSENT_PRODUCT_UNKNOWN_TTL_SECONDS = 60
_ABSENT_PRODUCT_CACHE_LIMIT = 512
_catalog_absent_product_verdicts: OrderedDict[str, Tuple[str, float]] = OrderedDict()
_catalog_absent_cache_lock = threading.Lock()


class UntradablePosition(BaseModel):
    position_id: int
    product_id: str
    reason: str
    # "dead" only when Coinbase proved the product retired; a catalog-listed
    # bad status or restricted flag is "paused" (the market may resume, e.g.
    # after a maintenance window). Default keeps older payloads alarm-shaped.
    kind: str = "dead"


@router.get("/api/untradable-positions", response_model=List[UntradablePosition])
async def get_untradable_positions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return owned/manager-accessible open positions Coinbase cannot trade.

    The cached public catalog is authoritative only when it returned a
    non-empty result. Missing/error data fails open, so a Coinbase outage
    never labels an otherwise tradable position as untradable.

    A Coinbase re-list may remain flagged for at most the shared
    dead-product-cache TTL of one hour.
    """
    account_ids = await manager_account_ids(db, current_user.id)
    if not account_ids:
        return []

    query = select(Position, Account.type, Account.exchange).join(
        Account, Account.id == Position.account_id,
    ).where(
        Position.account_id.in_(account_ids),
        Position.status == "open",
    ).order_by(Position.id)
    position_rows = (await db.execute(query)).all()
    if not position_rows:
        return []

    coinbase_positions = []
    for position, account_type, account_exchange in position_rows:
        if not position.product_id or not position.account_id:
            continue
        # Paper CEX accounts mirror Coinbase markets. Scope from this joined
        # account row: the fallback exchange helper maps NULL to Coinbase and
        # would incorrectly include DEX accounts (as well as issuing N+1 reads).
        if str(account_type or "").strip().lower() != "cex":
            continue
        exchange = str(account_exchange or "").strip().lower()
        if exchange in ("", "coinbase", "paper"):
            coinbase_positions.append(position)
    if not coinbase_positions:
        return []

    try:
        products = await restricted_pairs.list_products()
    except Exception as exc:
        logger.debug("Untradable-position check skipped (catalog unavailable): %s", exc)
        return []
    if not products:
        return []

    catalog = {}
    for product in products:
        if not isinstance(product, dict):
            continue
        product_id = str(product.get("product_id") or "").strip().upper()
        if product_id:
            catalog[product_id] = product
    if not catalog:
        return []

    # Entry checks in restricted_pairs.check_pair_tradable fail open when a
    # product is absent from the cached catalog. This exit-awareness endpoint
    # verifies only absent held products against Coinbase's product endpoint,
    # reusing its shared dead-product cache and classifier. It flags them only
    # when the classifier proves they are dead; unknown answers fail open.
    # Alive and inconclusive results use a bounded process-wide cache because
    # catalog data is public.
    absent_ids = list(dict.fromkeys(
        str(position.product_id).strip()
        for position in coinbase_positions
        if str(position.product_id).strip().upper() not in catalog
    ))
    verified_dead = {}
    new_verifications = 0
    for product_id in absent_ids:
        cache_key = product_id.upper()
        dead_kind = public_market_data.is_product_dead(product_id)
        if dead_kind:
            verified_dead[cache_key] = (
                f"Coinbase confirmed {product_id} is no longer available ({dead_kind})."
            )
            continue
        now = monotonic()
        with _catalog_absent_cache_lock:
            for cached_key, (_, expires_at) in list(_catalog_absent_product_verdicts.items()):
                if expires_at <= now:
                    _catalog_absent_product_verdicts.pop(cached_key, None)
            cached_verdict = _catalog_absent_product_verdicts.get(cache_key)
            if cached_verdict is not None and cached_verdict[1] > now:
                _catalog_absent_product_verdicts.move_to_end(cache_key)
                continue
        if new_verifications >= _ABSENT_PRODUCT_VERIFY_LIMIT:
            continue
        new_verifications += 1
        try:
            await public_market_data.get_product(product_id)
        except Exception:
            dead_kind = public_market_data.is_product_dead(product_id)
            if dead_kind:
                verified_dead[product_id.upper()] = (
                    f"Coinbase confirmed {product_id} is no longer available ({dead_kind})."
                )
                continue
            verdict = "unknown"
            ttl = _ABSENT_PRODUCT_UNKNOWN_TTL_SECONDS
        else:
            verdict = "alive"
            ttl = _ABSENT_PRODUCT_ALIVE_TTL_SECONDS
        with _catalog_absent_cache_lock:
            _catalog_absent_product_verdicts[cache_key] = (verdict, monotonic() + ttl)
            _catalog_absent_product_verdicts.move_to_end(cache_key)
            while len(_catalog_absent_product_verdicts) > _ABSENT_PRODUCT_CACHE_LIMIT:
                _catalog_absent_product_verdicts.popitem(last=False)

    result = []
    for position in coinbase_positions:
        product_id = str(position.product_id).strip()
        product = catalog.get(product_id.upper())
        if product is None:
            reason = verified_dead.get(product_id.upper())
            if reason is None:
                continue
            kind = "dead"
        else:
            status = str(product.get("status") or "").strip()
            disabled_flags = [
                flag for flag in ("cancel_only", "view_only", "trading_disabled")
                if product.get(flag) is True
            ]
            if status.lower() != "online":
                reason = f"Coinbase product status is {status or 'unknown'}."
            elif disabled_flags:
                reason = f"Coinbase product is restricted: {', '.join(disabled_flags)}."
            else:
                continue
            kind = "paused"
        result.append({
            "position_id": position.id, "product_id": product_id,
            "reason": reason, "kind": kind,
        })
    return result
