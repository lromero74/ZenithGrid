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


async def auto_manage_bots(
    bots: list,
    status: "SeasonalityStatus",
) -> Dict[str, Any]:
    """
    Disable active bots that are not allowed under the current seasonality mode.

    Disable-only (does not re-enable bots when the mode becomes favorable again —
    users start bots manually; start paths enforce seasonality).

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

        if status.mode == "risk_off" and quote_currency == "BTC":
            # cancel_orders=False: caller batches cancel_pending_for_bots
            await deactivate_bot(None, bot, cancel_orders=False)  # type: ignore[arg-type]
            disabled_btc += 1
            disabled_bots.append(bot)
            logger.info(
                f"Seasonality: Auto-disabled BTC bot '{bot.name}' (ID: {bot.id}) - Risk-Off mode"
            )

        elif status.mode == "risk_on" and quote_currency == "USD":
            await deactivate_bot(None, bot, cancel_orders=False)  # type: ignore[arg-type]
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
    When mode flips, **disables** restricted bots and cancels their resting
    orders. Does not auto-restart bots that become allowed again.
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
    }


async def run_seasonality_mode_check_job() -> Dict[str, Any]:
    """Scheduler entrypoint: open a DB session and run mode check."""
    from app.database import async_session_maker

    async with async_session_maker() as db:
        return await run_seasonality_mode_check(db)
