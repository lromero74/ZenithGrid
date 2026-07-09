"""
Seasonality Service — business logic for seasonality-based bot management.

Extracted from seasonality_router.py. Contains:
- auto_manage_bots: disable/enable bots based on market cycle mode
- build_seasonality_response: assemble response dict from status + settings
- run_seasonality_mode_check: continuous mode-transition re-apply (scheduler)
"""

import logging
from app.utils.timeutil import utcnow
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.season_detector import SeasonalityStatus

logger = logging.getLogger(__name__)


# Dollar / stable quotes treated as "USD side" for BTC risk-on/off seasonality.
# EUR/GBP intentionally excluded — cycle mode is a BTC vs dollar-stable rule.
_USD_LIKE_QUOTES = frozenset({"USD", "USDC", "USDT", "DAI"})


def _quote_is_btc(quote: Optional[str]) -> bool:
    return (quote or "").upper() == "BTC"


def _quote_is_usd_like(quote: Optional[str]) -> bool:
    """True for USD and common dollar stables (USDC, USDT, DAI).

    ``get_quote_currency()`` returns the pair suffix (e.g. ETH-USDC → USDC),
    so exact ``== "USD"`` missed most Coinbase USD-side bots. Fiat quotes
    like EUR/GBP are not seasonality-managed here.
    """
    return (quote or "").upper() in _USD_LIKE_QUOTES


async def auto_manage_bots(
    bots: list,
    status: "SeasonalityStatus",
) -> Dict[str, Any]:
    """
    Disable active bots that are not allowed under the current seasonality mode.

    Marks disabled bots with ``seasonality_paused=True`` so a later mode flip
    can re-enable them. Does not re-enable here — callers use
    ``reenable_seasonality_paused_bots`` on mode transitions.

    Risk-Off mode: Disable BTC bots, keep USD bots
    Risk-On mode: Disable USD bots, keep BTC bots
    Grid bots are always exempt.

    Args:
        bots: List of active Bot objects to evaluate.
        status: Current SeasonalityStatus with mode field.

    Returns:
        Dict with disabled_btc, disabled_usd counts, and disabled_bots list
        (bot objects that were flipped off — callers should cancel their
        resting exchange orders).
    """
    from app.services.bot_lifecycle import deactivate_bot

    disabled_btc = 0
    disabled_usd = 0
    disabled_bots: list = []

    for bot in bots:
        # Grid bots are exempt from seasonality restrictions
        if bot.strategy_type == "grid_trading":
            continue

        quote_currency = bot.get_quote_currency()

        if status.mode == "risk_off" and _quote_is_btc(quote_currency):
            # cancel_orders=False: caller batches cancel_pending_for_bots
            await deactivate_bot(
                None, bot, cancel_orders=False, seasonality_pause=True,
            )  # type: ignore[arg-type]
            disabled_btc += 1
            disabled_bots.append(bot)
            logger.info(
                f"Seasonality: Auto-disabled BTC bot '{bot.name}' (ID: {bot.id}) - Risk-Off mode"
            )

        elif status.mode == "risk_on" and _quote_is_usd_like(quote_currency):
            await deactivate_bot(
                None, bot, cancel_orders=False, seasonality_pause=True,
            )  # type: ignore[arg-type]
            disabled_usd += 1
            disabled_bots.append(bot)
            logger.info(
                f"Seasonality: Auto-disabled USD bot '{bot.name}' (ID: {bot.id}) - Risk-On mode"
            )

    return {
        "disabled_btc": disabled_btc,
        "disabled_usd": disabled_usd,
        "disabled_bots": disabled_bots,
    }


async def reenable_seasonality_paused_bots(
    db: AsyncSession,
    status: "SeasonalityStatus",
) -> Dict[str, Any]:
    """Re-start bots that seasonality previously paused and are now allowed.

    Only bots with ``seasonality_paused=True`` are candidates — manual stops
    clear that flag so they are not auto-restarted.
    """
    from app.models import Bot
    from app.services.bot_lifecycle import BotStartBlocked, activate_bot

    result = await db.execute(
        select(Bot).where(
            Bot.seasonality_paused.is_(True),
            Bot.is_active.is_(False),
        )
    )
    candidates = list(result.scalars().all())
    enabled_btc = 0
    enabled_usd = 0
    enabled_bots: list = []
    skipped = 0

    for bot in candidates:
        if bot.strategy_type == "grid_trading":
            # Grid should never have been paused; clear stale flag.
            bot.seasonality_paused = False
            skipped += 1
            continue

        quote = bot.get_quote_currency()
        # Only re-enable when current mode allows this quote (mirrors auto-disable rules)
        if status.mode == "risk_on":
            allowed = _quote_is_btc(quote)
        elif status.mode == "risk_off":
            allowed = _quote_is_usd_like(quote)
        else:
            allowed = False

        if not allowed:
            # Still restricted under new mode (e.g. still risk_off and BTC)
            skipped += 1
            continue

        try:
            await activate_bot(db, bot)
        except BotStartBlocked as e:
            logger.info(
                "Seasonality re-enable skipped bot %s: %s", bot.id, e.reason,
            )
            skipped += 1
            continue

        enabled_bots.append(bot)
        if _quote_is_btc(quote):
            enabled_btc += 1
        else:
            enabled_usd += 1
        logger.info(
            "Seasonality: Auto-re-enabled bot '%s' (ID: %s) under %s mode",
            bot.name, bot.id, status.mode,
        )

    return {
        "enabled_btc": enabled_btc,
        "enabled_usd": enabled_usd,
        "enabled_bots": enabled_bots,
        "skipped": skipped,
    }


async def release_seasonality_paused_bots(
    db: AsyncSession,
    *,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """When seasonality is turned OFF: re-enable every seasonality_paused bot.

    Feature off means no restrictions — restore bots we auto-stopped. Scoped
    by ``user_id`` when provided (matches toggle ``scope=own``).
    """
    from app.models import Bot
    from app.services.bot_lifecycle import BotStartBlocked, activate_bot

    query = select(Bot).where(
        Bot.seasonality_paused.is_(True),
        Bot.is_active.is_(False),
    )
    if user_id is not None:
        query = query.where(Bot.user_id == user_id)
    result = await db.execute(query)
    candidates = list(result.scalars().all())
    enabled = 0
    failed = 0

    for bot in candidates:
        try:
            await activate_bot(db, bot)
            enabled += 1
            logger.info(
                "Seasonality disabled: re-enabled paused bot '%s' (ID: %s)",
                bot.name, bot.id,
            )
        except BotStartBlocked as e:
            # Should not block when seasonality is off; clear flag anyway
            bot.seasonality_paused = False
            failed += 1
            logger.warning(
                "Seasonality disable: activate blocked for bot %s (%s) — flag cleared",
                bot.id, e.reason,
            )
        except Exception as e:
            bot.seasonality_paused = False
            failed += 1
            logger.warning(
                "Seasonality disable: re-enable failed for bot %s: %s — flag cleared",
                bot.id, e,
            )

    return {"enabled": enabled, "failed": failed, "candidates": len(candidates)}


def build_seasonality_response(
    status: "SeasonalityStatus",
    enabled: bool,
    last_transition: Optional[str],
) -> Dict[str, Any]:
    """Build the seasonality response dict from status and settings."""
    return {
        "enabled": enabled,
        "season": status.season_info.season,
        "season_name": status.season_info.name,
        "subtitle": status.season_info.subtitle,
        "description": status.season_info.description,
        "progress": status.season_info.progress,
        "confidence": status.season_info.confidence,
        "signals": status.season_info.signals,
        "mode": status.mode,
        "btc_bots_allowed": status.btc_bots_allowed if enabled else True,
        "usd_bots_allowed": status.usd_bots_allowed if enabled else True,
        "threshold_crossed": status.threshold_crossed,
        "last_transition": last_transition,
        "halving_days": status.season_info.halving_days,
        "cycle_position": status.season_info.cycle_position,
    }


async def _get_setting_value(db: AsyncSession, key: str) -> Optional[str]:
    from app.models import Settings
    result = await db.execute(select(Settings).where(Settings.key == key))
    row = result.scalars().first()
    return row.value if row else None


async def _set_setting_value(
    db: AsyncSession, key: str, value: str, value_type: str = "string", description: str = None,
) -> None:
    from app.models import Settings
    result = await db.execute(select(Settings).where(Settings.key == key))
    row = result.scalars().first()
    if row:
        row.value = value
        row.value_type = value_type
        if description:
            row.description = description
    else:
        db.add(Settings(
            key=key, value=value, value_type=value_type, description=description,
        ))


async def run_seasonality_mode_check(db: AsyncSession) -> Dict[str, Any]:
    """Re-apply seasonality when the risk_on/risk_off mode changes.

    Called by the scheduler so enabling seasonality is not a one-shot disable.
    When mode flips: disables newly restricted bots (with seasonality_paused),
    cancels their resting orders, and re-enables bots that were paused by
    seasonality and are now allowed.
    """
    from app.models import Bot
    from app.services.season_detector import get_seasonality_status

    enabled_str = await _get_setting_value(db, "seasonality_enabled")
    if str(enabled_str or "").lower() not in ("true", "1", "yes"):
        return {"skipped": True, "reason": "seasonality disabled"}

    status = await get_seasonality_status()
    stored_mode = await _get_setting_value(db, "seasonality_mode")
    if stored_mode == status.mode:
        return {"changed": False, "mode": status.mode}

    logger.info(
        "Seasonality mode transition: %s → %s — auto-managing bots",
        stored_mode, status.mode,
    )

    result = await db.execute(select(Bot).where(Bot.is_active.is_(True)))
    active_bots = list(result.scalars().all())
    counts = await auto_manage_bots(bots=active_bots, status=status)
    disabled_bots = counts.pop("disabled_bots", []) or []

    if disabled_bots:
        from app.services.pending_order_cancel import cancel_pending_for_bots
        try:
            await cancel_pending_for_bots(db, disabled_bots)
        except Exception as e:
            logger.warning("Seasonality transition: cancel pending failed: %s", e)

    reenable = await reenable_seasonality_paused_bots(db, status)

    await _set_setting_value(
        db, "seasonality_mode", status.mode, "string",
        "Current seasonality mode (risk_on or risk_off)",
    )
    await _set_setting_value(
        db, "seasonality_last_transition", utcnow().isoformat(), "string",
        "Timestamp of last mode transition",
    )
    await db.commit()

    return {
        "changed": True,
        "mode": status.mode,
        "previous_mode": stored_mode,
        "disabled_btc": counts.get("disabled_btc", 0),
        "disabled_usd": counts.get("disabled_usd", 0),
        "enabled_btc": reenable.get("enabled_btc", 0),
        "enabled_usd": reenable.get("enabled_usd", 0),
    }


async def run_seasonality_mode_check_job() -> Dict[str, Any]:
    """Scheduler entrypoint: open a DB session and run mode check."""
    from app.database import async_session_maker

    async with async_session_maker() as db:
        return await run_seasonality_mode_check(db)
