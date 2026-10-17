"""Shared entry-gate checks: conditions that must hold before a NEW base order.

Each gate here is referenced by the conditions contract
(backend/tests/contract/test_conditions_contract.py) and enforced in the
entry funnel (``signal_processor.buy_decision``) plus every independent
entry path. Gates fail CLOSED: when the underlying data is unavailable the
entry is blocked with an explicit reason rather than waved through.
"""

import logging
from typing import Any, Dict, Tuple

logger = logging.getLogger(__name__)


async def check_min_daily_volume(
    exchange: Any, product_id: str, threshold: float
) -> Tuple[bool, str]:
    """Return (blocked, reason) for the minimum-daily-volume gate.

    A non-positive threshold disables the gate. Stats come from the
    product endpoint (24h volume, base units, cached upstream). A stats
    failure blocks the entry fail-closed: an unmeasurable condition must
    not read as satisfied.
    """
    if not threshold or threshold <= 0:
        return False, ""
    try:
        stats: Dict[str, Any] = await exchange.get_product_stats(product_id)
    except Exception as exc:
        reason = f"{product_id} volume stats unavailable ({exc}); entry blocked"
        logger.warning("  🚫 %s", reason)
        return True, reason
    volume = stats.get("volume_24h", 0.0) or 0.0
    try:
        volume = float(volume)
    except (TypeError, ValueError):
        reason = f"{product_id} volume stats unreadable ({volume!r}); entry blocked"
        logger.warning("  🚫 %s", reason)
        return True, reason
    if volume < threshold:
        reason = (
            f"{product_id} 24h volume {volume:.2f} below minimum {threshold:.2f}; "
            "no new base order"
        )
        logger.info("  ⏭️  %s", reason)
        return True, reason
    return False, ""
