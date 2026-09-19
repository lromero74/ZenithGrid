"""Single source of truth for placing a limit SELL that closes a position.

Used by both the manual limit-close endpoint and the market-close auto-fallback
that kicks in when a market is in Coinbase "limit-only mode" (ahead of a
delisting/suspension), where market orders are rejected.
"""
import logging
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import order_validation
from app.exchange_clients.base import ExchangeClient
from app.models import PendingOrder, Position
from app.trading_engine.order_submit import extract_order_id

logger = logging.getLogger(__name__)


async def place_limit_close(
    db: AsyncSession,
    exchange: ExchangeClient,
    position: Position,
    limit_price: float,
    *,
    time_in_force: str = "gtc",
    end_time: Optional[datetime] = None,
    is_manual: bool = True,
) -> str:
    """Place a limit SELL for the full position and record a PendingOrder.

    Rounds the size down to the product's base increment (avoids
    INSUFFICIENT_FUND), submits the order via the POSITION's exchange client,
    records a `limit_close` PendingOrder, and marks the position
    `closing_via_limit`. Does NOT commit — the caller owns the transaction.

    Args:
        limit_price: the sell price. For a manual close this is the user's price;
            for the auto-fallback it's the best bid (a marketable limit that
            crosses and fills like a market would, but is accepted in limit-only
            mode).
        is_manual: True = the limit-order monitor will NOT auto-reprice it
            (honor the user's price). False = the monitor may chase the bid to
            ensure the close completes (used by the force-close fallback).

    Returns the exchange order_id. Raises ValueError if the exchange rejects it.
    """
    minimums = await order_validation.get_product_minimums(exchange, position.product_id)
    base_increment = Decimal(minimums.get("base_increment", "0.00000001"))
    total_base = Decimal(str(position.total_base_acquired))
    rounded_size = (total_base // base_increment) * base_increment
    size_to_sell = str(float(rounded_size))

    order_result = await exchange.create_limit_order(
        product_id=position.product_id,
        side="SELL",
        limit_price=limit_price,
        size=size_to_sell,
        time_in_force=time_in_force,
        end_time=end_time,
    )

    order_id = extract_order_id(order_result)
    if not order_id:
        err = order_result.get("error_response", {}) or {}
        raise ValueError(err.get("message") or err.get("error") or "Failed to create limit order")

    db.add(PendingOrder(
        position_id=position.id,
        bot_id=position.bot_id,
        order_id=order_id,
        product_id=position.product_id,
        side="SELL",
        order_type="LIMIT",
        limit_price=limit_price,
        quote_amount=0.0,
        base_amount=position.total_base_acquired,
        trade_type="limit_close",
        status="pending",
        remaining_base_amount=position.total_base_acquired,
        fills=[],
        time_in_force=time_in_force,
        end_time=end_time,
        is_manual=is_manual,
    ))
    position.closing_via_limit = True
    position.limit_close_order_id = order_id
    logger.info(
        f"Position {position.id}: limit close placed @ {limit_price} "
        f"(size={size_to_sell}, order_id={order_id}, manual={is_manual})"
    )
    return order_id
