"""
Shared primitives for market/limit order submission.

The buy/sell/short/close-short submit paths legitimately differ in error
handling and bookkeeping (commit_on_error semantics, history logging), so
they are NOT collapsed into one wrapper — only the verbatim-identical
response-parsing pieces live here (dedup sweep finding #2).
"""

from typing import Optional

from app.models import PendingOrder
from app.utils.timeutil import utcnow


def propguard_block_reason(order_response: dict) -> Optional[str]:
    """Return the PropGuard block message when the response was blocked, else None.

    The single implementation of the ``blocked_by == "propguard"`` gate that
    every order-submission path must check before parsing the response.
    """
    if order_response.get("blocked_by") == "propguard":
        return f"PropGuard blocked: {order_response.get('error', 'Safety check failed')}"
    return None


def extract_order_id(order_response: object) -> str:
    """Extract the order id from a successful exchange response.

    The single authoritative implementation every submission path must
    use: checks ``success_response.order_id`` first, then the top-level
    ``order_id`` some adapters use. Returns "" when absent or when the
    response is not a dict (caller raises).
    """
    if not isinstance(order_response, dict):
        return ""
    success_response = order_response.get("success_response", {}) or {}
    if not isinstance(success_response, dict):
        success_response = {}
    return success_response.get("order_id", "") or order_response.get("order_id", "")


def build_pending_order(
    *,
    position,
    bot,
    order_id: str,
    product_id: str,
    side: str,
    limit_price: float,
    quote_amount: float,
    base_amount: float,
    trade_type: str,
    is_post_only: bool = False,
) -> PendingOrder:
    """Construct the PendingOrder row for a freshly placed resting limit order.

    Single construction site for the common fields (order_type=LIMIT,
    status=pending, created_at=now) shared by limit buy, limit close, and
    short limit-safety placement.
    """
    return PendingOrder(
        position_id=position.id,
        bot_id=bot.id,
        order_id=order_id,
        product_id=product_id,
        side=side,
        order_type="LIMIT",
        limit_price=limit_price,
        quote_amount=quote_amount,
        base_amount=base_amount,
        trade_type=trade_type,
        status="pending",
        created_at=utcnow(),
        is_post_only=is_post_only,
    )
