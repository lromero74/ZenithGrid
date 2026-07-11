"""Shared bot activate/deactivate helpers.

Single source of truth for start/stop side effects used by HTTP control,
Telegram, automation, and other callers so seasonality and runtime stats
cannot diverge between entry points.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot, Settings
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)


class BotStartBlocked(Exception):
    """Raised when a bot cannot be started (e.g. seasonality)."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


async def check_seasonality_allows_bot(
    db: AsyncSession, bot: Bot,
) -> Tuple[bool, Optional[str]]:
    """Return (allowed, reason) for starting this bot under seasonality rules."""
    result = await db.execute(select(Settings).where(Settings.key == "seasonality_enabled"))
    setting = result.scalars().first()
    enabled = setting and setting.value == "true"

    if not enabled:
        return True, None

    if bot.strategy_type == "grid_trading":
        return True, None

    from app.services.season_detector import get_seasonality_status

    status = await get_seasonality_status()
    quote_currency = bot.get_quote_currency()

    # local import: breaks cycle with app.services.seasonality_service — do NOT lift to top-level
    from app.services.seasonality_service import _quote_is_btc, _quote_is_usd_like

    if _quote_is_btc(quote_currency) and not status.btc_bots_allowed:
        mode_str = status.mode.replace("_", "-")
        return False, f"BTC bots blocked during {mode_str} mode ({status.season_info.name})"

    if _quote_is_usd_like(quote_currency) and not status.usd_bots_allowed:
        mode_str = status.mode.replace("_", "-")
        return False, (
            f"USD-side bots blocked during {mode_str} mode "
            f"({status.season_info.name})"
        )

    return True, None


async def activate_bot(db: AsyncSession, bot: Bot) -> None:
    """Mark bot active and set last_started_at, or raise BotStartBlocked.

    Does not commit — caller owns the transaction.
    """
    if bot.is_active:
        return

    allowed, reason = await check_seasonality_allows_bot(db, bot)
    if not allowed:
        raise BotStartBlocked(
            reason or "Blocked by seasonality",
        )

    now = utcnow()
    bot.is_active = True
    bot.last_started_at = now
    bot.updated_at = now
    # Manual or auto start clears seasonality pause so we don't double-apply.
    if hasattr(bot, "seasonality_paused"):
        bot.seasonality_paused = False


async def deactivate_bot(
    db: Optional[AsyncSession],
    bot: Bot,
    *,
    exchange: Any = None,
    cancel_orders: bool = True,
    resolve_exchange: bool = True,
    seasonality_pause: bool = False,
) -> None:
    """Deactivate bot, accumulate running time, optionally cancel resting orders.

    Does not commit — caller owns the transaction.
    ``db`` may be None when ``cancel_orders=False`` (runtime-only deactivate).

    When ``seasonality_pause=True``, sets ``bot.seasonality_paused`` so a later
    mode flip can re-enable this bot. Manual stops clear the flag so user intent
    is not overridden by seasonality re-enable.
    """
    now = utcnow()
    if bot.last_started_at is not None:
        elapsed = (now - bot.last_started_at).total_seconds()
        bot.total_running_seconds = (bot.total_running_seconds or 0.0) + elapsed
        bot.last_started_at = None

    bot.is_active = False
    bot.updated_at = now
    if hasattr(bot, "seasonality_paused"):
        bot.seasonality_paused = bool(seasonality_pause)

    if not cancel_orders:
        return

    if db is None:
        logger.warning(
            "deactivate_bot: cancel_orders=True but db is None for bot %s — skipping cancel",
            getattr(bot, "id", None),
        )
        return

    client = exchange
    if client is None and resolve_exchange and bot.account_id is not None:
        try:
            # local import: breaks cycle with app.services.exchange_service — do NOT lift to top-level
            from app.services.exchange_service import get_exchange_client_for_account
            client = await get_exchange_client_for_account(db, bot.account_id)
        except Exception as e:
            logger.warning(
                "deactivate_bot: no exchange for account %s: %s", bot.account_id, e,
            )
            client = None

    if client is None:
        return

    try:
        # local import: breaks cycle with app.services.pending_order_cancel — do NOT lift to top-level
        from app.services.pending_order_cancel import (
            cancel_pending_orders_on_exchange,
            clear_limit_closes_for_bot,
        )
        await cancel_pending_orders_on_exchange(
            db, client, bot_id=bot.id, mark_cancelled=True,
        )
        await clear_limit_closes_for_bot(db, client, bot.id)
    except Exception as e:
        logger.warning(
            "deactivate_bot: cancel pending for bot %s failed: %s", bot.id, e,
        )
