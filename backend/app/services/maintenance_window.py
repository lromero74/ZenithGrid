"""Detect exchange-wide Coinbase maintenance from the public product catalog.

A maintenance window takes essentially every product offline at once, while
ordinary delistings and partial catalog glitches touch a handful. The signal
is therefore the offline share of the whole catalog, gated on a minimum
catalog size, and it fails open (no maintenance state) whenever the catalog
is unavailable, matching the untradable-positions doctrine.

The catalog read reuses the valuation product list (60-second cache of the
same upstream products endpoint) so detection lags an episode by about a
minute instead of the listings cache's hour.
"""

import logging
import threading
from datetime import datetime
from typing import Optional

from app.coinbase_api import public_market_data
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

MIN_CATALOG_PRODUCTS = 100
OFFLINE_SHARE_THRESHOLD = 0.5

_state_lock = threading.Lock()
_episode_started_at: Optional[datetime] = None


def catalog_shows_maintenance(products) -> bool:
    """True when an overwhelming share of a full-size catalog is not online."""
    if not products or len(products) < MIN_CATALOG_PRODUCTS:
        return False
    offline = sum(
        1
        for product in products
        if isinstance(product, dict)
        and str(product.get("status") or "").strip().lower() != "online"
    )
    return offline / len(products) >= OFFLINE_SHARE_THRESHOLD


async def maintenance_status() -> dict:
    """Current maintenance state: {"active": bool, "started_at": iso | None}.

    `started_at` identifies the episode: it is set on the first poll that
    sees the window, kept stable for the episode's whole life, and cleared
    once a successful catalog read shows the window over. A failed read
    reports inactive but keeps the marker, so a transient catalog failure
    cannot end an episode and restart it (a new episode id) on recovery.
    """
    global _episode_started_at
    try:
        products = await public_market_data.list_products_for_valuation()
    except Exception as exc:
        logger.debug("Maintenance check skipped (catalog unavailable): %s", exc)
        return {"active": False, "started_at": None}
    active = catalog_shows_maintenance(products)
    with _state_lock:
        if active and _episode_started_at is None:
            _episode_started_at = utcnow()
        elif not active:
            _episode_started_at = None
        started_at = _episode_started_at
    return {
        "active": active,
        "started_at": started_at.isoformat() if started_at is not None else None,
    }
