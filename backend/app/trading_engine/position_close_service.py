"""Close an open position at market through the one force-close code path.

Shared by the manual force-close endpoint and the blacklisted-coin auto
liquidation job so both cancel resting orders, stamp ``exit_reason`` and
force a market sell identically (routers/monitors depend on this service,
never the reverse).
"""

import logging
from typing import Any, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot, Position
from app.trading_engine.ladder_exit import (
    cancel_steps_if_position_closed, exit_size_override, last_position_trade, prepare_market_exit,
)
from app.trading_engine.trading_engine_v2 import StrategyTradingEngine

logger = logging.getLogger(__name__)


async def close_position_at_market(
    db: AsyncSession,
    exchange: Any,
    position: Position,
    bot: Bot,
    exit_reason: str,
    current_price: Optional[float] = None,
) -> Tuple[Any, float, float]:
    """Cancel resting orders and force-market-sell ``position``.

    Returns ``(trade, profit_quote, profit_percentage)`` exactly as
    ``execute_sell`` does. ``trade`` is None when no fill was booked; a
    position that was closed as dust (nothing sellable) also has a None trade
    but ``position.status == "closed"`` -- use :func:`is_closed_as_dust`.
    When booked ladder fills already closed the position, the last fill's Trade and the
    position's real P&L are returned and nothing is sold; when a ladder step could not be
    cancelled only the unreserved base is sold (none -> ``(None, 0.0, 0.0)``, position stays open).
    Exceptions from the exchange propagate to the caller.
    """
    from app.strategies import StrategyRegistry

    if current_price is None:
        current_price = await exchange.get_current_price(position.product_id)

    strategy = StrategyRegistry.get_strategy(bot.strategy_type, bot.strategy_config)

    # Cancel resting limits (limit close + ladder, booking ladder fills) before the market close.
    closed, free_base = await prepare_market_exit(db, exchange, position)
    if closed:
        # ladder fills booked during the cancel closed it: nothing left to market-sell
        trade = await last_position_trade(db, position)
        return trade, position.profit_quote or 0.0, position.profit_percentage or 0.0
    if free_base <= 0:
        logger.error(
            "close_position_at_market: position %s held - ladder step cancel failed, all base still resting",
            position.id,
        )
        return None, 0.0, 0.0
    override = exit_size_override(position, free_base)
    signal_data = {"_base_amount_override": override} if override is not None else None

    # Stamp the reason BEFORE execute_sell so it is included in the commit.
    position.exit_reason = exit_reason

    # Force market so limit/post-only TP and mid limit-close states do not
    # skip or re-rest maker orders.
    engine = StrategyTradingEngine(
        db=db, exchange=exchange, bot=bot, strategy=strategy, product_id=position.product_id,
    )
    result = await engine.execute_sell(
        position=position,
        current_price=current_price,
        signal_data=signal_data,
        force_market=True,
    )
    await cancel_steps_if_position_closed(db, exchange, position)
    return result


def is_closed_as_dust(trade: Any, position: Position) -> bool:
    """True when execute_sell booked no fill but closed the position as dust."""
    return trade is None and position.status == "closed"
