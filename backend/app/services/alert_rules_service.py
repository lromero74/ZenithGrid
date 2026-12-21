"""Risk-alert rule evaluation.

Run periodically by the scheduler. For each enabled rule (past its cooldown),
evaluate a DB-only check and, if triggered, push a `risk_alert` toast to the
owning user via the WebSocket manager. No exchange calls — everything is computed
from the database so the job stays cheap.
"""

import logging
from datetime import timedelta
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.database import async_session_maker as _default_session_maker
from app.models import AlertRule, Position, Trade
from app.models.reporting import AccountValueSnapshot
from app.services.account.account_access import owned_account_ids
from app.services.websocket_manager import ws_manager
from app.strategies.safety_order_calculator import (
    count_deployed_safety_orders,
    effective_max_safety_orders,
    entry_trades_for_position,
)
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

RULE_TYPES = {
    "bot_inactivity_hours",
    "account_drawdown_pct",
    "position_safety_orders_remaining",
}

_TITLES = {
    "bot_inactivity_hours": "Bot inactivity alert",
    "account_drawdown_pct": "Account drawdown alert",
    "position_safety_orders_remaining": "Safety orders running low",
}


async def _scope_account_ids(db, rule: AlertRule) -> List[int]:
    """Accounts this rule covers — pin if set, else **owned only**.

    Unpinned alerts must not fire on membership-shared accounts (spouse
    watching your account is not their risk surface).
    """
    if rule.account_id is not None:
        return [rule.account_id]
    return await owned_account_ids(db, rule.user_id)


async def _check_bot_inactivity(db, rule: AlertRule, account_ids: List[int]) -> Optional[str]:
    if not account_ids:
        return None
    cutoff = utcnow() - timedelta(hours=rule.threshold)
    # bot_id -> last trade timestamp, for bots that currently have an open position
    rows = (await db.execute(
        select(Position.bot_id, func.max(Trade.timestamp))
        .join(Trade, Trade.position_id == Position.id)
        .where(Position.account_id.in_(account_ids))
        .group_by(Position.bot_id)
    )).all()
    open_bot_ids = set((await db.execute(
        select(Position.bot_id)
        .where(Position.status == "open", Position.account_id.in_(account_ids))
        .distinct()
    )).scalars().all())
    stale = [bid for bid, last_ts in rows if bid in open_bot_ids and (last_ts is None or last_ts < cutoff)]
    if stale:
        return (f"{len(stale)} bot(s) with open positions haven't traded in over "
                f"{rule.threshold:.0f} hours.")
    return None


async def _check_account_drawdown(db, rule: AlertRule, account_ids: List[int]) -> Optional[str]:
    cutoff = utcnow() - timedelta(days=30)
    for acct_id in account_ids:
        values = (await db.execute(
            select(AccountValueSnapshot.total_value_usd)
            .where(
                AccountValueSnapshot.account_id == acct_id,
                AccountValueSnapshot.snapshot_date >= cutoff,
            )
            .order_by(
                AccountValueSnapshot.snapshot_date,
                AccountValueSnapshot.created_at,
                AccountValueSnapshot.id,
            )
        )).scalars().all()
        if len(values) < 2:
            continue
        peak = max(values)
        latest = values[-1]
        if peak > 0:
            drawdown = (peak - latest) / peak * 100.0
            if drawdown >= rule.threshold:
                return (f"An account is down {drawdown:.1f}% from its 30-day peak "
                        f"(alert at {rule.threshold:.0f}%).")
    return None


async def _check_safety_orders_remaining(db, rule: AlertRule, account_ids: List[int]) -> Optional[str]:
    if not account_ids:
        return None
    positions = (await db.execute(
        select(Position)
        .options(selectinload(Position.trades))
        .where(Position.status == "open", Position.account_id.in_(account_ids))
    )).scalars().all()
    low = 0
    for p in positions:
        config = p.strategy_config_snapshot or {}
        remaining = effective_max_safety_orders(config) - count_deployed_safety_orders(
            entry_trades_for_position(p)
        )
        if remaining <= rule.threshold:
            low += 1
    if low:
        return (f"{low} open position(s) have {int(rule.threshold)} or fewer "
                f"safety orders left.")
    return None


_CHECKS = {
    "bot_inactivity_hours": _check_bot_inactivity,
    "account_drawdown_pct": _check_account_drawdown,
    "position_safety_orders_remaining": _check_safety_orders_remaining,
}


async def _fire(rule: AlertRule, message: str) -> None:
    title = _TITLES.get(rule.rule_type, "Risk alert")
    try:
        await ws_manager.send_to_user(rule.user_id, {
            "type": "risk_alert",
            "title": title,
            "message": message,
            "rule_type": rule.rule_type,
        })
    except Exception:
        logger.warning("Failed to push risk_alert toast for rule %s", rule.id, exc_info=True)


async def evaluate_alert_rules(session_maker=None) -> int:
    """Evaluate all enabled rules; fire toasts for triggered ones. Returns the
    number of alerts fired (handy for tests/logging)."""
    sm = session_maker or _default_session_maker
    fired = 0
    async with sm() as db:
        rules = (await db.execute(
            select(AlertRule).where(AlertRule.enabled.is_(True))
        )).scalars().all()
        now = utcnow()
        for rule in rules:
            check = _CHECKS.get(rule.rule_type)
            if check is None:
                continue
            if rule.last_triggered_at and (now - rule.last_triggered_at) < timedelta(
                minutes=rule.cooldown_minutes
            ):
                continue
            try:
                account_ids = await _scope_account_ids(db, rule)
                message = await check(db, rule, account_ids)
            except Exception:
                logger.warning("Alert rule %s evaluation failed", rule.id, exc_info=True)
                continue
            if message:
                await _fire(rule, message)
                rule.last_triggered_at = now
                fired += 1
        await db.commit()
    return fired
