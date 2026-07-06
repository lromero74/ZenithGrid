"""Fee-tier summary for exchange accounts.

Surfaces the account's trailing 30-day volume and current maker/taker fee tier
(from Coinbase's `transaction_summary`) so the UI can show it next to bots —
the fee tier drives the fee-adjusted take-profit floor, so it should be visible.

Coinbase recalculates the tier hourly and rate-limits the endpoint, so results
are cached per account for an hour.
"""
import logging
import time
from typing import Any, Dict, Optional

from app.models import Account
from app.services.exchange_service import get_coinbase_for_account

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 3600
# account_id -> (expires_at_monotonic, data)
_cache: Dict[int, tuple] = {}


def _normalize(res: Dict[str, Any]) -> Dict[str, Any]:
    """Reduce Coinbase's transaction_summary payload to the fields the UI needs."""
    fee_tier = res.get("fee_tier") or {}
    return {
        "available": True,
        "volume_30d": float(res.get("total_volume") or 0.0),
        "fees_30d": float(res.get("total_fees") or 0.0),
        "tier": fee_tier.get("pricing_tier"),
        "maker_rate": float(fee_tier.get("maker_fee_rate") or 0.0),
        "taker_rate": float(fee_tier.get("taker_fee_rate") or 0.0),
    }


def clear_fee_summary_cache(account_id: Optional[int] = None) -> None:
    """Drop cached fee summaries (all, or one account)."""
    if account_id is None:
        _cache.clear()
    else:
        _cache.pop(account_id, None)


async def get_fee_summary_for_account(
    account: Account, *, force_fresh: bool = False, _now=time.monotonic,
) -> Dict[str, Any]:
    """Return {available, volume_30d, fees_30d, tier, maker_rate, taker_rate}.

    Only live Coinbase CEX accounts have a Coinbase fee tier; anything else
    returns ``{"available": False, "reason": ...}``. Cached for an hour.
    """
    if account.type != "cex" or account.exchange != "coinbase" or getattr(account, "is_paper_trading", False):
        return {"available": False, "reason": "Fee tier is only available for live Coinbase accounts"}

    now = _now()
    if not force_fresh:
        cached = _cache.get(account.id)
        if cached and cached[0] > now:
            return cached[1]

    adapter = await get_coinbase_for_account(account)
    client = getattr(adapter, "_client", adapter)
    res = await client.get_transaction_summary()
    data = _normalize(res)
    _cache[account.id] = (now + _CACHE_TTL_SECONDS, data)
    return data
