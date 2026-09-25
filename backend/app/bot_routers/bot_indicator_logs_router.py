"""
Bot Indicator Logs Router

Handles indicator condition evaluation log retrieval.
Shows which indicators matched, at what values, for non-AI bots.
"""

import logging
from app.utils.timeutil import NaiveUtcDatetime, utcnow
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, desc, select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.config import settings
from app.models import Bot, IndicatorLog, User
from app.bot_routers.schemas import IndicatorLogResponse
from app.auth.dependencies import get_current_user
from app.services.account.account_access import accessible_account_ids
from app.services.bot_scan_telemetry import get_bot_scan_telemetry
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.bot_telemetry import load_bot_stream_telemetry
from app.services.stream_account_service import stream_account_eligible
from app.market_stream.ownership import EvaluationEngine, get_bot_evaluation_engine

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/{bot_id}/indicator-logs/scan-telemetry")
async def get_indicator_scan_telemetry(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the latest in-memory monitor pass counts for an accessible bot."""
    account_ids = await accessible_account_ids(db, current_user.id)
    bot_result = await db.execute(select(Bot).where(
        Bot.id == bot_id,
        or_(
            and_(Bot.account_id.is_(None), Bot.user_id == current_user.id),
            Bot.account_id.in_(account_ids),
        ),
    ))
    bot = bot_result.scalar_one_or_none()
    if bot is None:
        raise HTTPException(status_code=404, detail="Bot not found")
    telemetry = await get_bot_scan_telemetry(bot.account_id, bot_id)
    configured_engine = EvaluationEngine.REST
    if bot.account_id is not None:
        configured_engine = get_bot_evaluation_engine(
            bot.account_id,
            bot.id,
            bot.user_id,
            StreamMarketDataConfig.from_settings(settings),
            strategy_type=bot.strategy_type,
            strategy_config=bot.strategy_config or {},
            account_eligible=await stream_account_eligible(db, bot.account_id),
            bot_market_type=bot.market_type or "spot",
            bot_exchange_type=bot.exchange_type,
        )
    stream_telemetry = None
    if bot.account_id is not None and configured_engine is not EvaluationEngine.REST:
        stream_telemetry = await load_bot_stream_telemetry(bot.account_id, bot.id, bot.user_id)
    if telemetry is None and stream_telemetry is None:
        return None
    if telemetry is None:
        updated_at = stream_telemetry["updated_at"]
        telemetry = {
            "account_id": bot.account_id,
            "bot_id": bot.id,
            "configured_pairs": len(bot.get_trading_pairs()),
            "eligible_pairs": 0,
            "selected_pairs": 0,
            "completed_pairs": 0,
            "timed_out_pairs": 0,
            "error_pairs": 0,
            "not_completed_pairs": 0,
            "deferred_pairs": 0,
            "started_at": updated_at,
            "finished_at": None,
        }
    return {
        **telemetry,
        "entry_engine": (
            EvaluationEngine.STREAM.value
            if configured_engine is EvaluationEngine.STREAM
            else EvaluationEngine.REST.value
        ),
        "observation_engine": (
            EvaluationEngine.STREAM_SHADOW.value
            if configured_engine is EvaluationEngine.STREAM_SHADOW
            else None
        ),
        "position_engine": EvaluationEngine.REST.value,
        "stream": stream_telemetry,
    }


@router.get("/{bot_id}/indicator-logs", response_model=List[IndicatorLogResponse])
async def get_indicator_logs(
    bot_id: int,
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    product_id: Optional[str] = None,
    phase: Optional[str] = None,
    conditions_met: Optional[bool] = None,
    since: Optional[NaiveUtcDatetime] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get indicator condition evaluation logs (most recent first)

    Args:
        bot_id: Bot ID to get logs for
        limit: Maximum number of logs to return
        offset: Pagination offset
        product_id: Optional filter by trading pair (e.g., "ETH-BTC")
        phase: Optional filter by phase ("base_order", "safety_order", "take_profit")
        conditions_met: Optional filter by whether conditions were met
        since: Optional filter for logs since this timestamp
    """
    # Verify bot exists and is accessible (owned account or shared account)
    account_ids = await accessible_account_ids(db, current_user.id)
    bot_query = select(Bot).where(
        Bot.id == bot_id,
        # Accessible if the user OWNS the bot OR has access to the bot's account.
        # (Fix: old ternary hid owner-bots-without-account_id when user had any shared accounts.)
        or_(Bot.user_id == current_user.id, Bot.account_id.in_(account_ids)),
    )
    bot_result = await db.execute(bot_query)
    bot = bot_result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Build query with optional filters
    logs_query = select(IndicatorLog).where(IndicatorLog.bot_id == bot_id)

    if product_id:
        logs_query = logs_query.where(IndicatorLog.product_id == product_id)

    if phase:
        logs_query = logs_query.where(IndicatorLog.phase == phase)

    if conditions_met is not None:
        logs_query = logs_query.where(IndicatorLog.conditions_met == conditions_met)

    if since:
        since_naive = since.replace(tzinfo=None)
        logs_query = logs_query.where(IndicatorLog.timestamp >= since_naive)

    logs_query = logs_query.order_by(desc(IndicatorLog.timestamp)).limit(limit).offset(offset)

    logs_result = await db.execute(logs_query)
    logs = logs_result.scalars().all()

    return [IndicatorLogResponse.model_validate(log) for log in logs]


@router.get("/{bot_id}/indicator-logs/summary")
async def get_indicator_logs_summary(
    bot_id: int,
    product_id: Optional[str] = None,
    hours: int = 24,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get a summary of indicator evaluations over a time period.

    Returns counts of conditions met vs not met by phase.
    """
    from datetime import timedelta

    # Verify bot exists and is accessible (owned account or shared account)
    account_ids = await accessible_account_ids(db, current_user.id)
    bot_query = select(Bot).where(
        Bot.id == bot_id,
        # Accessible if the user OWNS the bot OR has access to the bot's account.
        # (Fix: old ternary hid owner-bots-without-account_id when user had any shared accounts.)
        or_(Bot.user_id == current_user.id, Bot.account_id.in_(account_ids)),
    )
    bot_result = await db.execute(bot_query)
    bot = bot_result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    since = utcnow() - timedelta(hours=hours)

    # Build base query
    base_query = select(IndicatorLog).where(
        IndicatorLog.bot_id == bot_id,
        IndicatorLog.timestamp >= since
    )

    if product_id:
        base_query = base_query.where(IndicatorLog.product_id == product_id)

    result = await db.execute(base_query)
    logs = list(result.scalars().all())

    # Aggregate by phase
    summary = {
        "total_evaluations": len(logs),
        "time_period_hours": hours,
        "by_phase": {},
        "by_product": {},
    }

    for log in logs:
        # By phase
        if log.phase not in summary["by_phase"]:
            summary["by_phase"][log.phase] = {"total": 0, "met": 0, "not_met": 0}
        summary["by_phase"][log.phase]["total"] += 1
        if log.conditions_met:
            summary["by_phase"][log.phase]["met"] += 1
        else:
            summary["by_phase"][log.phase]["not_met"] += 1

        # By product
        if log.product_id not in summary["by_product"]:
            summary["by_product"][log.product_id] = {"total": 0, "met": 0, "not_met": 0}
        summary["by_product"][log.product_id]["total"] += 1
        if log.conditions_met:
            summary["by_product"][log.product_id]["met"] += 1
        else:
            summary["by_product"][log.product_id]["not_met"] += 1

    return summary
