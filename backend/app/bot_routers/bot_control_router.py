"""
Bot Control Router

Handles bot activation, deactivation, and force-run operations.
Respects seasonality restrictions when enabled.
"""

import asyncio
from app.utils.timeutil import utcnow
from app.bot_routers._shared import bot_write_filter
import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Bot, Position, Settings, User
from app.auth.dependencies import require_permission, Perm
from app.services.season_detector import get_seasonality_status

logger = logging.getLogger(__name__)
router = APIRouter()


async def check_seasonality_allows_bot(db: AsyncSession, bot: Bot) -> tuple[bool, str | None]:
    """
    Check if seasonality restrictions allow this bot to be enabled.

    Returns (allowed, reason) tuple.
    """
    # Check if seasonality is enabled
    result = await db.execute(select(Settings).where(Settings.key == "seasonality_enabled"))
    setting = result.scalars().first()
    enabled = setting and setting.value == "true"

    if not enabled:
        return True, None

    # Grid bots are exempt from seasonality restrictions
    if bot.strategy_type == "grid_trading":
        return True, None

    # Get current seasonality status
    status = await get_seasonality_status()
    quote_currency = bot.get_quote_currency()

    if quote_currency == "BTC" and not status.btc_bots_allowed:
        mode_str = status.mode.replace('_', '-')
        return False, f"BTC bots blocked during {mode_str} mode ({status.season_info.name})"

    if quote_currency == "USD" and not status.usd_bots_allowed:
        mode_str = status.mode.replace('_', '-')
        return False, f"USD bots blocked during {mode_str} mode ({status.season_info.name})"

    return True, None


@router.post("/{bot_id}/start")
async def start_bot(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Activate a bot to start trading (respects seasonality restrictions)"""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    if bot.is_active:
        return {"message": f"Bot '{bot.name}' is already active"}

    # Check seasonality restrictions
    allowed, reason = await check_seasonality_allows_bot(db, bot)
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail=f"Cannot start bot: {reason}. Disable seasonality tracking to override."
        )

    now = utcnow()
    bot.is_active = True
    bot.last_started_at = now
    bot.updated_at = now

    await db.commit()

    # Publish domain event (best-effort)
    try:
        from app.event_bus import event_bus, BOT_STARTED, BotStartedPayload
        await event_bus.publish(BOT_STARTED, BotStartedPayload(
            bot_id=bot.id, user_id=current_user.id,
        ))
    except Exception as e:
        logger.warning(f"Event bus publish failed (non-critical): {e}")

    return {"message": f"Bot '{bot.name}' started successfully"}


@router.post("/{bot_id}/stop")
async def stop_bot(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Deactivate a bot to stop trading"""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    if not bot.is_active:
        return {"message": f"Bot '{bot.name}' is already inactive"}

    now = utcnow()
    # Accumulate time from the current run session before clearing last_started_at
    if bot.last_started_at is not None:
        elapsed = (now - bot.last_started_at).total_seconds()
        bot.total_running_seconds = (bot.total_running_seconds or 0.0) + elapsed
        bot.last_started_at = None

    bot.is_active = False
    bot.updated_at = now

    # Cancel resting limit/post-only orders so they do not keep filling while
    # the bot is stopped (DB alone would leave live exchange orders orphaned).
    try:
        from app.services.exchange_service import get_exchange_client_for_account
        from app.services.pending_order_cancel import cancel_pending_orders_on_exchange
        exchange = await get_exchange_client_for_account(db, bot.account_id)
        if exchange is not None:
            await cancel_pending_orders_on_exchange(
                db, exchange, bot_id=bot.id, mark_cancelled=True,
            )
    except Exception as e:
        logger.warning(
            "stop_bot: failed to cancel pending orders for bot %s: %s", bot_id, e,
        )

    await db.commit()

    # Publish domain event (best-effort)
    try:
        from app.event_bus import event_bus, BOT_STOPPED, BotStoppedPayload
        await event_bus.publish(BOT_STOPPED, BotStoppedPayload(
            bot_id=bot.id, user_id=current_user.id,
        ))
    except Exception as e:
        logger.warning(f"Event bus publish failed (non-critical): {e}")

    return {"message": f"Bot '{bot.name}' stopped successfully"}


@router.post("/{bot_id}/force-run")
async def force_run_bot(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Force bot to run immediately on next monitor cycle"""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    if not bot.is_active:
        raise HTTPException(status_code=400, detail="Cannot force run an inactive bot. Start the bot first.")

    # Get bot's check interval (default to 300 seconds if not set)
    check_interval = getattr(bot, "check_interval_seconds", 300) or 300

    # Set last_signal_check to a time that's past the interval
    # This ensures the bot will be processed on the next monitor cycle
    force_time = utcnow() - timedelta(seconds=check_interval + 60)
    bot.last_signal_check = force_time
    bot.updated_at = utcnow()

    await db.commit()

    logger.info(
        f"🚀 Force run triggered for bot '{bot.name}' (ID: {bot_id}). Will execute on next monitor cycle (~10 seconds)."
    )

    return {
        "message": f"Bot '{bot.name}' will run on next monitor cycle",
        "note": "Bot will execute within ~10 seconds",
    }


@router.post("/{bot_id}/cancel-all-positions")
async def cancel_all_positions(
    bot_id: int,
    confirm: bool = Query(False, description="Must be true to execute"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Cancel all open positions for a bot without selling"""
    if not confirm:
        raise HTTPException(status_code=400, detail="Must confirm with confirm=true")

    # Get bot — accessible to owner and managers
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Get all open positions for this bot
    positions_query = select(Position).where(
        Position.bot_id == bot_id,
        Position.status == "open"
    )
    positions_result = await db.execute(positions_query)
    positions = positions_result.scalars().all()

    if not positions:
        raise HTTPException(status_code=400, detail="No open positions to cancel")

    # Cancel resting exchange orders for these positions first (best-effort).
    try:
        from app.services.exchange_service import get_exchange_client_for_account
        from app.services.pending_order_cancel import (
            cancel_pending_orders_on_exchange,
            cancel_position_limit_close,
        )
        exchange = await get_exchange_client_for_account(db, bot.account_id)
        if exchange is not None:
            await cancel_pending_orders_on_exchange(
                db, exchange,
                position_ids=[p.id for p in positions],
                mark_cancelled=True,
            )
            for position in positions:
                await cancel_position_limit_close(exchange, position)
    except Exception as e:
        logger.warning(
            "cancel_all_positions: exchange cancel failed for bot %s: %s", bot_id, e,
        )

    # Cancel each position in the DB (does not sell holdings)
    cancelled_count = 0
    failed_count = 0
    errors = []

    for position in positions:
        try:
            position.status = "cancelled"
            position.closed_at = utcnow()
            cancelled_count += 1
        except Exception as e:
            failed_count += 1
            errors.append(f"{position.product_id} (#{position.id}): {str(e)}")

    await db.commit()

    logger.info(f"Cancelled {cancelled_count} positions for bot '{bot.name}' (ID: {bot_id})")

    return {
        "message": f"Cancelled {cancelled_count} position(s)",
        "cancelled_count": cancelled_count,
        "failed_count": failed_count,
        "errors": errors
    }


@router.post("/{bot_id}/sell-all-positions")
async def sell_all_positions(
    bot_id: int,
    confirm: bool = Query(False, description="Must be true to execute"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Sell all open positions for a bot at market price (realize P&L)"""
    if not confirm:
        raise HTTPException(status_code=400, detail="Must confirm with confirm=true")

    # Get bot — accessible to owner and managers
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Get exchange client for this bot's account
    from app.services.exchange_service import get_exchange_client_for_account
    from app.strategies import StrategyRegistry
    from app.trading_engine_v2 import StrategyTradingEngine

    exchange = await get_exchange_client_for_account(db, bot.account_id)
    if not exchange:
        raise HTTPException(
            status_code=400,
            detail=f"No exchange client for account {bot.account_id}"
        )
    strategy = StrategyRegistry.get_strategy(bot.strategy_type, bot.strategy_config)

    # Get all open positions for this bot
    positions_query = select(Position).where(
        Position.bot_id == bot_id,
        Position.status == "open"
    )
    positions_result = await db.execute(positions_query)
    positions = positions_result.scalars().all()

    if not positions:
        raise HTTPException(status_code=400, detail="No open positions to sell")

    # Prefetch all prices in parallel (deduplicated by product_id)
    unique_products = list({p.product_id for p in positions})

    async def _get_price(product_id: str):
        try:
            price = await exchange.get_current_price(product_id)
            return (product_id, price)
        except Exception:
            return (product_id, None)

    price_results = await asyncio.gather(*[_get_price(pid) for pid in unique_products])
    price_map = {pid: price for pid, price in price_results if price is not None}

    # Cancel resting entry/exit limits before market-selling so they cannot
    # race the market order (parity with panic sell / v3.33.1).
    from app.services.pending_order_cancel import (
        cancel_pending_orders_on_exchange,
        cancel_position_limit_close,
    )
    pos_ids = [p.id for p in positions]
    try:
        await cancel_pending_orders_on_exchange(
            db, exchange, position_ids=pos_ids, mark_cancelled=True,
        )
    except Exception as e:
        logger.warning("sell_all: cancel pending orders failed for bot %s: %s", bot_id, e)

    # Sell each position using prefetched prices
    sold_count = 0
    failed_count = 0
    total_profit_quote = 0.0
    errors = []

    for position in positions:
        try:
            current_price = price_map.get(position.product_id)
            if current_price is None:
                raise ValueError(f"Could not fetch price for {position.product_id}")

            await cancel_position_limit_close(exchange, position)

            # Force market so limit/post-only TP configs and mid limit-close
            # states do not skip or re-rest maker orders.
            engine = StrategyTradingEngine(
                db=db, exchange=exchange, bot=bot, strategy=strategy, product_id=position.product_id
            )
            trade, profit_quote, profit_pct = await engine.execute_sell(
                position=position,
                current_price=current_price,
                signal_data=None,
                force_market=True,
            )

            sold_count += 1
            total_profit_quote += profit_quote

        except Exception as e:
            failed_count += 1
            errors.append(f"{position.product_id} (#{position.id}): {str(e)}")

    logger.warning(
        f"🚨 SELL ALL executed for bot '{bot.name}': "
        f"{sold_count} sold, {failed_count} failed, "
        f"total profit: {total_profit_quote:.8f}"
    )

    return {
        "message": f"Sold {sold_count} position(s)",
        "sold_count": sold_count,
        "failed_count": failed_count,
        "total_profit_quote": total_profit_quote,
        "errors": errors
    }
