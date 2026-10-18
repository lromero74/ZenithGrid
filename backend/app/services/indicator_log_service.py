"""
Indicator Log Service

Logs indicator condition evaluations to the database for non-AI bots.
This allows users to see which conditions matched and why.

Volume caution: evaluation logging is frequent (every signal check), so the
isolated write below runs on the bounded non-critical pool via
app.database.run_noncritical_write and drops loudly (CRITICAL log, returns
None) instead of waiting when the pool is saturated. Drops under load are BY
DESIGN — the drop count is the signal to tune the non-critical pool size,
not a reason to move this back onto the trading write pool.
"""

import logging
import asyncio
from app.utils.timeutil import utcnow
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.database import run_noncritical_write
from app.models import Bot, IndicatorLog

logger = logging.getLogger(__name__)

INDICATOR_LOG_CONCURRENCY = 2
_indicator_log_semaphores: Dict[int, asyncio.Semaphore] = {}


def get_indicator_log_semaphore() -> asyncio.Semaphore:
    """Return a loop-local lane for best-effort indicator diagnostic writes."""
    loop_id = id(asyncio.get_running_loop())
    semaphore = _indicator_log_semaphores.get(loop_id)
    if semaphore is None:
        semaphore = asyncio.Semaphore(INDICATOR_LOG_CONCURRENCY)
        _indicator_log_semaphores[loop_id] = semaphore
    return semaphore


async def log_indicator_evaluation(
    db: AsyncSession,
    bot_id: int,
    product_id: str,
    phase: str,
    conditions_met: bool,
    conditions_detail: List[Dict[str, Any]],
    indicators_snapshot: Optional[Dict[str, Any]] = None,
    current_price: Optional[float] = None,
    session_maker=None,
    *,
    account_id: Optional[int] = None,
    user_id: Optional[int] = None,
    evaluation_engine: Optional[str] = None,
    candle_start: Optional[Any] = None,
    candle_close: Optional[Any] = None,
    evaluation_latency_ms: Optional[float] = None,
) -> Optional[IndicatorLog]:
    """
    Log an indicator condition evaluation to the database.

    Uses an isolated session on the non-critical pool (via
    app.database.run_noncritical_write) so that a "database is locked" error
    on this diagnostic write cannot poison the caller's trading session
    and cause trade execution to fail. Pool exhaustion drops loudly
    (CRITICAL log, returns None) — eval logging is loss-tolerant telemetry.

    Args:
        db: Database session (unused — kept for API compatibility)
        bot_id: Bot ID that ran the evaluation
        product_id: Trading pair (e.g., "ETH-BTC")
        phase: Phase being evaluated ("base_order", "safety_order", "take_profit")
        conditions_met: Whether all conditions passed
        conditions_detail: List of condition evaluation details
        indicators_snapshot: All indicator values at evaluation time
        current_price: Current price at evaluation time
        account_id: Optional exact account scope; requires user_id too
        user_id: Owner of the bot when account-scoped logging is requested
        evaluation_engine: Optional source engine ("stream" or "rest")
        candle_start: Optional evaluated candle start timestamp
        candle_close: Optional evaluated candle close timestamp
        evaluation_latency_ms: Optional elapsed time from candle close to diagnostic write

    Returns:
        IndicatorLog record if created, None on error or pool-exhaustion drop
    """
    if not conditions_detail:
        return None

    try:
        semaphore = get_indicator_log_semaphore()
        if semaphore.locked():
            logger.debug(
                "Dropping indicator evaluation log: diagnostic lane busy bot=%s pair=%s phase=%s",
                bot_id,
                product_id,
                phase,
            )
            return None

        async with semaphore:
            holder: Dict[str, Any] = {}

            async def _write(log_db: AsyncSession) -> None:
                # run_noncritical_write commits on success, so a scope miss is
                # recorded in the holder (no raise: a raise would burn retries
                # and log a bogus CRITICAL drop for a plain authz skip).
                if account_id is not None or user_id is not None:
                    if any(type(value) is not int or value <= 0 for value in (account_id, user_id, bot_id)):
                        holder["skipped"] = True
                        return
                    scoped_bot = await log_db.scalar(select(Bot.id).where(
                        Bot.id == bot_id, Bot.account_id == account_id, Bot.user_id == user_id,
                    ))
                    if scoped_bot is None:
                        holder["skipped"] = True
                        return
                log_entry = IndicatorLog(
                    bot_id=bot_id,
                    timestamp=utcnow(),
                    product_id=product_id,
                    phase=phase,
                    evaluation_engine=evaluation_engine,
                    candle_start=candle_start,
                    candle_close=candle_close,
                    evaluation_latency_ms=evaluation_latency_ms,
                    conditions_met=conditions_met,
                    conditions_detail=conditions_detail,
                    indicators_snapshot=indicators_snapshot,
                    current_price=current_price,
                )
                log_db.add(log_entry)
                holder["entry"] = log_entry

            # session_maker=None falls back to the non-critical pool inside
            # run_noncritical_write (tests inject a recording/fake factory).
            ok = await run_noncritical_write("indicator-log", _write, session_factory=session_maker)
            if not ok or holder.get("skipped") or "entry" not in holder:
                return None

        logger.debug(
            f"Logged indicator evaluation: bot={bot_id}, pair={product_id}, "
            f"phase={phase}, met={conditions_met}, conditions={len(conditions_detail)}"
        )
        return holder["entry"]

    except Exception as e:
        logger.error(f"Failed to log indicator evaluation: {e}")
        return None


async def get_indicator_logs(
    db: AsyncSession,
    bot_id: int,
    limit: int = 100,
    offset: int = 0,
    product_id: Optional[str] = None,
    phase: Optional[str] = None,
) -> List[IndicatorLog]:
    """
    Get indicator logs for a bot.

    Args:
        db: Database session
        bot_id: Bot ID to get logs for
        limit: Maximum number of logs to return
        offset: Offset for pagination
        product_id: Filter by product ID (optional)
        phase: Filter by phase (optional)

    Returns:
        List of IndicatorLog records
    """
    from sqlalchemy import select, desc

    query = select(IndicatorLog).where(IndicatorLog.bot_id == bot_id)

    if product_id:
        query = query.where(IndicatorLog.product_id == product_id)

    if phase:
        query = query.where(IndicatorLog.phase == phase)

    query = query.order_by(desc(IndicatorLog.timestamp)).offset(offset).limit(limit)

    result = await db.execute(query)
    return list(result.scalars().all())


async def cleanup_old_indicator_logs(
    db: AsyncSession,
    bot_id: int,
    keep_count: int = 1000,
) -> int:
    """
    Clean up old indicator logs to prevent database bloat.
    Keeps the most recent `keep_count` logs per bot.

    Args:
        db: Database session
        bot_id: Bot ID to clean logs for
        keep_count: Number of recent logs to keep

    Returns:
        Number of logs deleted
    """
    from sqlalchemy import select, delete

    try:
        # Get the timestamp of the Nth most recent log
        subquery = (
            select(IndicatorLog.timestamp)
            .where(IndicatorLog.bot_id == bot_id)
            .order_by(IndicatorLog.timestamp.desc())
            .offset(keep_count)
            .limit(1)
        )
        result = await db.execute(subquery)
        cutoff_row = result.scalar_one_or_none()

        if cutoff_row is None:
            # Not enough logs to cleanup
            return 0

        # Delete logs older than the cutoff
        delete_stmt = (
            delete(IndicatorLog)
            .where(IndicatorLog.bot_id == bot_id)
            .where(IndicatorLog.timestamp < cutoff_row)
        )
        result = await db.execute(delete_stmt)
        await db.commit()

        deleted_count = result.rowcount
        if deleted_count > 0:
            logger.info(f"Cleaned up {deleted_count} old indicator logs for bot {bot_id}")

        return deleted_count

    except Exception as e:
        logger.error(f"Failed to cleanup indicator logs: {e}")
        return 0
