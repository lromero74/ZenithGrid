"""Delist/collapse-risk advisory gate for new-position buys.

Split out of ``buy_decision`` to keep that module under the file-size cap.

The gate is ADVISORY: any error means no block, so a collapse-check outage can
never stop a bot from trading. Fail-open warnings are throttled so a persistent
failure does not flood the log once per pair per cycle.
"""

import logging
import time
from typing import Optional

from app.services.delist_risk.collapse_store import get_new_deal_block
from app.trading_engine.trade_context import TradeContext

logger = logging.getLogger(__name__)

_COLLAPSE_WARN_INTERVAL = 600.0
_collapse_warn_last: Optional[float] = None


_COLLAPSE_WARN_INTERVAL = 600.0
_collapse_warn_last: Optional[float] = None


def _reset_collapse_warn() -> None:
    global _collapse_warn_last
    _collapse_warn_last = None


async def _safe_new_deal_block(ctx: TradeContext):
    """Collapse-risk gate that fails open: any error means no block (advisory only)."""
    global _collapse_warn_last
    try:
        return await get_new_deal_block(ctx.db, ctx.product_id.split("-")[0])
    except Exception as exc:  # noqa: BLE001 - advisory gate must never break the buy path
        now = time.monotonic()
        if _collapse_warn_last is None or now - _collapse_warn_last >= _COLLAPSE_WARN_INTERVAL:
            _collapse_warn_last = now
            logger.warning("Collapse-risk gate failed open (%s: %s); suppressing repeats for %ds",
                           type(exc).__name__, exc, int(_COLLAPSE_WARN_INTERVAL))
        return None
