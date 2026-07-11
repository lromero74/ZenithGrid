"""
Report Data Service

Gathers metrics for report generation:
- Account value from snapshots
- Closed positions and profit calculations
- Goal progress computation
- Prior period data for comparisons
"""

import asyncio
import logging
from app.utils.timeutil import utcnow
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker
from app.models import (
    Account, AccountTransfer, AccountValueSnapshot, Bot, GoalProgressSnapshot,
    Position, Report, ReportGoal,
)

logger = logging.getLogger(__name__)


async def gather_report_data(
    db: AsyncSession,
    user_id: int,
    account_id: Optional[int],
    period_start: datetime,
    period_end: datetime,
    goals: List[ReportGoal],
) -> Dict[str, Any]:
    """
    Gather all metrics for a report period.

    Orchestrates helpers that each gather one category of data:
    trade stats, bot strategies, transfers, and native-currency accounting.
    """
    # Account value snapshots at period boundaries
    end_value = await _get_account_value_at(db, user_id, account_id, period_end)
    start_value = await _get_account_value_at(db, user_id, account_id, period_start)

    # Closed positions in this period
    pos_filters = [
        Position.user_id == user_id,
        Position.status == "closed",
        Position.closed_at >= period_start,
        Position.closed_at <= period_end,
    ]
    if account_id:
        pos_filters.append(Position.account_id == account_id)
    result = await db.execute(select(Position).where(and_(*pos_filters)))
    closed_positions = result.scalars().all()

    # Align the deposit/withdrawal window to the snapshots' ACTUAL capture times,
    # not the nominal period midnights. The equity change is measured between when
    # the two snapshots were taken; counting transfers over that same window stops a
    # deposit that cleared in the gap between the period boundary and the daily
    # snapshot run from landing in the equity but not in net_deposits.
    transfer_window_start = _aligned_window_boundary(
        start_value.get("snapshot_created_at"), period_start
    )
    transfer_window_end = _aligned_window_boundary(
        end_value.get("snapshot_created_at"), period_end
    )
    if transfer_window_end < transfer_window_start:
        transfer_window_start, transfer_window_end = period_start, period_end

    # Gather sub-sections
    trade_stats = _gather_trade_stats(closed_positions)
    bot_strategies = await _gather_bot_strategies(db, closed_positions)
    transfer_data = await _gather_transfer_data(
        db, user_id, account_id, transfer_window_start, transfer_window_end
    )
    # Deposits recorded just AFTER the window — these explain a positive residual:
    # their value is already in the ending equity (provisional credit) but their
    # transfer timestamp fell just past the period boundary, so they weren't counted
    # as in-period deposits. Surfacing them lets the report attribute the residual to
    # a confirmed deposit instead of hedging.
    post_window_deposits = await _gather_post_window_deposits(
        db, user_id, account_id, transfer_window_end
    )
    accounting = _compute_native_accounting(
        start_value, end_value,
        trade_stats["period_profit_usd"], trade_stats["period_profit_btc"],
        closed_positions, transfer_data["all_transfers"], transfer_data["net_deposits_usd"],
    )

    # Compute goal progress concurrently. Each goal gets its own session because a
    # single AsyncSession can't run queries concurrently; compute_goal_progress
    # reads only scalar goal attributes, so a separate session is safe.
    async def _goal_progress(goal):
        async with async_session_maker() as goal_db:
            return await compute_goal_progress(
                goal_db, goal,
                current_usd=end_value["usd"],
                current_btc=end_value["btc"],
                period_profit_usd=trade_stats["period_profit_usd"],
                period_profit_btc=trade_stats["period_profit_btc"],
                period_start=period_start,
                period_end=period_end,
                account_id=account_id,
            )

    goal_data = list(await asyncio.gather(*[_goal_progress(g) for g in goals]))

    return {
        "account_value_usd": end_value["usd"],
        "account_value_btc": end_value["btc"],
        "period_start_value_usd": start_value["usd"],
        "period_start_value_btc": start_value["btc"],
        "period_profit_usd": round(trade_stats["period_profit_usd"], 2),
        "period_profit_btc": round(trade_stats["period_profit_btc"], 8),
        "total_trades": trade_stats["total_trades"],
        "winning_trades": trade_stats["winning_trades"],
        "losing_trades": trade_stats["losing_trades"],
        "win_rate": round(trade_stats["win_rate"], 1),
        "goals": goal_data,
        "prior_period": None,  # Filled in by caller if prior report exists
        # Deposit/withdrawal data
        "net_deposits_usd": accounting["net_deposits_usd"],
        "total_deposits_usd": round(transfer_data["total_deposits_usd"], 2),
        "total_withdrawals_usd": round(transfer_data["total_withdrawals_usd"], 2),
        "adjusted_account_growth_usd": accounting["adjusted_growth_usd"],
        "transfer_count": len(transfer_data["all_transfers"]),
        "deposits_source": accounting["deposits_source"],
        "transfer_records": transfer_data["transfer_records"],
        "post_window_deposits": post_window_deposits,
        "trade_summary": {
            "total_trades": trade_stats["total_trades"],
            "winning_trades": trade_stats["winning_trades"],
            "losing_trades": trade_stats["losing_trades"],
            "net_profit_usd": round(trade_stats["period_profit_usd"], 2),
        },
        "bot_strategies": bot_strategies,
        "market_value_effect_usd": accounting["market_value_effect_usd"],
        "unrealized_pnl_change_usd": accounting["unrealized_pnl_change_usd"],
        "unrealized_pnl_usd": accounting.get("unrealized_pnl_usd"),
        "start_btc_usd_price": start_value.get("btc_usd_price"),
        "end_btc_usd_price": end_value.get("btc_usd_price"),
    }


def _gather_trade_stats(closed_positions: list) -> Dict[str, Any]:
    """Calculate trade statistics from closed positions."""
    total_trades = len(closed_positions)
    winning_trades = sum(1 for p in closed_positions if (p.profit_usd or 0) > 0)
    losing_trades = sum(1 for p in closed_positions if (p.profit_usd or 0) < 0)
    win_rate = (winning_trades / total_trades * 100) if total_trades > 0 else 0.0

    period_profit_usd = sum(p.profit_usd or 0 for p in closed_positions)
    period_profit_btc = sum(
        p.profit_quote or 0 for p in closed_positions
        if p.get_quote_currency() == "BTC"
    )

    return {
        "total_trades": total_trades,
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "win_rate": win_rate,
        "period_profit_usd": period_profit_usd,
        "period_profit_btc": period_profit_btc,
    }


async def _gather_bot_strategies(
    db: AsyncSession,
    closed_positions: list,
) -> List[Dict[str, Any]]:
    """Query bots referenced by closed positions and build strategy context."""
    bot_ids = list({p.bot_id for p in closed_positions if p.bot_id})
    if not bot_ids:
        return []

    bot_result = await db.execute(
        select(Bot).where(Bot.id.in_(bot_ids))
    )
    bots = {b.id: b for b in bot_result.scalars().all()}

    # Pre-group position stats by bot_id in a single O(P) pass
    trades_by_bot: Dict[int, int] = {}
    wins_by_bot: Dict[int, int] = {}
    profit_by_bot: Dict[int, float] = {}
    for p in closed_positions:
        if p.bot_id:
            trades_by_bot[p.bot_id] = trades_by_bot.get(p.bot_id, 0) + 1
            profit_by_bot[p.bot_id] = profit_by_bot.get(p.bot_id, 0.0) + (p.profit_usd or 0.0)
            if (p.profit_usd or 0) > 0:
                wins_by_bot[p.bot_id] = wins_by_bot.get(p.bot_id, 0) + 1

    bot_strategies = []
    for bid in bot_ids:
        bot = bots.get(bid)
        if not bot:
            continue
        cfg = bot.strategy_config or {}
        pairs = bot.product_ids or ([bot.product_id] if bot.product_id else [])
        bot_trades = trades_by_bot.get(bid, 0)
        bot_wins = wins_by_bot.get(bid, 0)
        bot_profit = round(profit_by_bot.get(bid, 0.0), 2)
        bot_strategies.append({
            "name": bot.name,
            "strategy_type": bot.strategy_type,
            "pairs": pairs,
            "config": cfg,
            "trades_in_period": bot_trades,
            "wins_in_period": bot_wins,
            # Actual realized USD profit for this bot's closed deals this period —
            # so the model reports real per-bot performance instead of fabricating it.
            "profit_usd_in_period": bot_profit,
        })
    return bot_strategies


async def _gather_post_window_deposits(
    db: AsyncSession, user_id: int, account_id: Optional[int],
    window_end: datetime, grace_days: int = 2,
) -> list:
    """Deposits recorded in the short grace window just after the period's end.

    These are the prime suspects for a positive unreconciled residual: a deposit
    whose provisional credit is already in the ending balance but whose recorded
    timestamp fell just past the boundary. Returns [{date, amount_usd}].
    """
    filters = [
        AccountTransfer.user_id == user_id,
        AccountTransfer.transfer_type == "deposit",
        AccountTransfer.occurred_at > window_end,
        AccountTransfer.occurred_at <= window_end + timedelta(days=grace_days),
    ]
    if account_id:
        filters.append(AccountTransfer.account_id == account_id)
    rows = (await db.execute(select(AccountTransfer).where(and_(*filters)))).scalars().all()
    return [
        {
            "date": t.occurred_at.strftime("%Y-%m-%d %H:%M") if t.occurred_at else "",
            "amount_usd": round(t.amount_usd or 0, 2),
        }
        for t in sorted(rows, key=lambda t: t.occurred_at or datetime.min)
    ]


def _aligned_window_boundary(capture_time: Optional[datetime], nominal: datetime) -> datetime:
    """Return the transfer-window boundary aligned to a snapshot's capture time.

    Live daily snapshots are captured within hours of their nominal date, so the
    real capture time is the right boundary (it's when the equity was measured).
    Backfilled or test rows have a ``created_at`` that is just the insert time and
    unrelated to the nominal date — only trust the capture time when it falls
    within a day of the nominal boundary, otherwise fall back to nominal.
    """
    if capture_time is not None and nominal <= capture_time <= nominal + timedelta(days=1):
        return capture_time
    return nominal


async def _gather_transfer_data(
    db: AsyncSession,
    user_id: int,
    account_id: Optional[int],
    window_start: datetime,
    window_end: datetime,
) -> Dict[str, Any]:
    """Query deposits/withdrawals in the window and compute totals.

    The window is the snapshot-capture-aligned interval (see caller), not the
    nominal report period, so transfers line up with the equity change.
    """
    transfer_filters = [
        AccountTransfer.user_id == user_id,
        AccountTransfer.occurred_at >= window_start,
        AccountTransfer.occurred_at <= window_end,
    ]
    if account_id:
        transfer_filters.append(AccountTransfer.account_id == account_id)

    transfer_result = await db.execute(
        select(AccountTransfer).where(and_(*transfer_filters))
    )
    all_transfers = transfer_result.scalars().all()

    # Serialize individual transfer records (most recent first)
    sorted_transfers = sorted(
        all_transfers,
        key=lambda t: t.occurred_at or datetime.min,
        reverse=True,
    )
    # Build transfer records and compute totals in a single pass
    transfer_records = []
    total_deposits_usd = 0.0
    total_withdrawals_usd = 0.0
    for t in sorted_transfers:
        transfer_records.append({
            "date": t.occurred_at.strftime("%Y-%m-%d") if t.occurred_at else "",
            "type": t.transfer_type,
            "amount_usd": round(t.amount_usd or 0, 2),
            "currency": t.currency or "USD",
            "source": t.source or "unknown",
            "original_type": t.original_type,
        })
        amt = t.amount_usd or 0
        if t.transfer_type == "deposit":
            total_deposits_usd += amt
        elif t.transfer_type == "withdrawal":
            total_withdrawals_usd += amt
    net_deposits_usd = round(total_deposits_usd - total_withdrawals_usd, 2)

    return {
        "transfer_records": transfer_records,
        "total_deposits_usd": total_deposits_usd,
        "total_withdrawals_usd": total_withdrawals_usd,
        "net_deposits_usd": net_deposits_usd,
        "all_transfers": all_transfers,
    }


def _compute_native_accounting(
    start_value: Dict[str, Any],
    end_value: Dict[str, Any],
    period_profit_usd: float,
    period_profit_btc: float,
    closed_positions: list,
    all_transfers: list,
    net_deposits_from_transfers: float,
) -> Dict[str, Any]:
    """Compute implied deposits, market value effect, unrealized PnL change, and adjusted growth.

    Uses native-currency accounting: compute implied net deposits per currency
    in native units, then combine. BTC price movements cancel out in
    BTC terms, preventing phantom deposits/withdrawals.
    """
    account_growth_usd = end_value["usd"] - start_value["usd"]
    net_deposits_usd = net_deposits_from_transfers

    # Realized profit from USD-pair positions only
    realized_profit_usd_pairs = sum(
        p.profit_usd or 0 for p in closed_positions
        if p.get_quote_currency() != "BTC"
    )

    # Extract portion data from start/end snapshots
    start_btc = start_value.get("btc_portion_btc")
    end_btc = end_value.get("btc_portion_btc")
    start_usd_portion = start_value.get("usd_portion_usd")
    end_usd_portion = end_value.get("usd_portion_usd")
    end_btc_price = end_value.get("btc_usd_price")
    start_btc_price = start_value.get("btc_usd_price")

    market_value_effect_usd = None
    unrealized_pnl_change_usd = None

    if (start_btc is not None and end_btc is not None
            and start_usd_portion is not None and end_usd_portion is not None
            and end_btc_price is not None):
        # Native-currency accounting per currency
        btc_implied_deposit = (end_btc - start_btc) - period_profit_btc
        usd_implied_deposit = (end_usd_portion - start_usd_portion) - realized_profit_usd_pairs

        # Subtract unrealized PnL changes if available (isolate actual deposits)
        start_upnl_usd = start_value.get("unrealized_pnl_usd")
        end_upnl_usd = end_value.get("unrealized_pnl_usd")
        start_upnl_btc = start_value.get("unrealized_pnl_btc")
        end_upnl_btc = end_value.get("unrealized_pnl_btc")

        if (start_upnl_usd is not None and end_upnl_usd is not None):
            usd_upnl_delta = end_upnl_usd - start_upnl_usd
            usd_implied_deposit -= usd_upnl_delta
            # Track total unrealized PnL change in USD
            unrealized_pnl_change_usd = round(usd_upnl_delta, 2)
        if (start_upnl_btc is not None and end_upnl_btc is not None):
            btc_upnl_delta = end_upnl_btc - start_upnl_btc
            btc_implied_deposit -= btc_upnl_delta
            # Add BTC unrealized PnL change converted to USD
            btc_upnl_usd = round(btc_upnl_delta * end_btc_price, 2)
            if unrealized_pnl_change_usd is not None:
                unrealized_pnl_change_usd = round(
                    unrealized_pnl_change_usd + btc_upnl_usd, 2
                )
            else:
                unrealized_pnl_change_usd = btc_upnl_usd

        # Combine: BTC deposits valued at end-of-period price
        implied_net_deposits = round(
            btc_implied_deposit * end_btc_price + usd_implied_deposit, 2
        )

        # Market Value Effect: how much USD value changed from BTC price alone
        if start_btc_price is not None:
            market_value_effect_usd = round(
                start_btc * (end_btc_price - start_btc_price), 2
            )
    else:
        # Fallback for old snapshots without portion data
        implied_net_deposits = round(account_growth_usd - period_profit_usd, 2)

    if not all_transfers and abs(implied_net_deposits) >= 0.01:
        # No transfer records — use the implied value
        net_deposits_usd = implied_net_deposits
        deposits_source = "implied"
    else:
        deposits_source = "transfers"

    # True trading-driven account growth = (end - start) - net deposits
    adjusted_growth_usd = round(account_growth_usd - net_deposits_usd, 2)

    # Absolute unrealized P&L on open positions at period end — the figure the
    # live UI shows. Distinct from unrealized_pnl_change_usd (the period delta).
    end_upnl_abs = end_value.get("unrealized_pnl_usd")
    end_upnl_btc = end_value.get("unrealized_pnl_btc")
    end_btc_price = end_value.get("btc_usd_price")
    if end_upnl_abs is not None and end_upnl_btc and end_btc_price:
        end_upnl_abs = end_upnl_abs + end_upnl_btc * end_btc_price
    unrealized_pnl_usd = round(end_upnl_abs, 2) if end_upnl_abs is not None else None

    return {
        "net_deposits_usd": net_deposits_usd,
        "adjusted_growth_usd": adjusted_growth_usd,
        "deposits_source": deposits_source,
        "market_value_effect_usd": market_value_effect_usd,
        "unrealized_pnl_change_usd": unrealized_pnl_change_usd,
        "unrealized_pnl_usd": unrealized_pnl_usd,
    }


async def get_prior_period_data(
    db: AsyncSession,
    schedule_id: int,
    current_period_start: datetime,
) -> Optional[Dict[str, Any]]:
    """
    Get report_data from the most recent prior report for the same schedule.

    Returns None if no prior report exists.
    """
    result = await db.execute(
        select(Report)
        .where(
            and_(
                Report.schedule_id == schedule_id,
                Report.period_end < current_period_start,
            )
        )
        .order_by(Report.period_end.desc())
        .limit(1)
    )
    prior_report = result.scalar_one_or_none()

    if prior_report and prior_report.report_data:
        return prior_report.report_data
    return None


async def compute_goal_progress(
    db: AsyncSession,
    goal: ReportGoal,
    current_usd: float,
    current_btc: float,
    period_profit_usd: float,
    period_profit_btc: float,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    account_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Compute progress towards a goal.

    For income goals, queries closed positions to calculate income rate.
    The lookback window comes from the schedule's period bounds
    (period_start/period_end), not from goal.lookback_days.
    """
    if goal.target_type == "income":
        return await _compute_income_goal_progress(
            db, goal, current_usd, current_btc,
            period_start, period_end, account_id,
        )

    if goal.target_type == "expenses":
        return await _compute_expenses_goal_progress(
            db, goal, current_usd, current_btc,
            period_start, period_end, account_id,
        )

    is_btc = goal.target_currency == "BTC"
    current_value = current_btc if is_btc else current_usd

    if goal.target_type == "balance":
        target = goal.target_value
        progress = (current_value / target * 100) if target > 0 else 0
    elif goal.target_type == "profit":
        target = goal.target_value
        profit = period_profit_btc if is_btc else period_profit_usd
        progress = (profit / target * 100) if target > 0 else 0
        current_value = profit
    else:
        # "both" — use balance as primary progress indicator
        target = goal.target_balance_value or goal.target_value
        progress = (current_value / target * 100) if target > 0 else 0

    # Check if on track based on time elapsed
    now = utcnow()
    total_duration = (goal.target_date - goal.start_date).total_seconds()
    elapsed = (now - goal.start_date).total_seconds()
    time_pct = (elapsed / total_duration * 100) if total_duration > 0 else 100
    on_track = progress >= time_pct  # Progress % >= Time elapsed %

    return {
        "goal_id": goal.id,
        "name": goal.name,
        "target_type": goal.target_type,
        "target_currency": goal.target_currency,
        "target_value": goal.target_value,
        "current_value": round(current_value, 8 if is_btc else 2),
        "progress_pct": round(min(progress, 100), 1),
        "on_track": on_track,
        "time_elapsed_pct": round(min(time_pct, 100), 1),
    }


async def _lookback_realized_income(
    db: AsyncSession,
    user_id: int,
    lookback_start: datetime,
    lookback_end: datetime,
    account_id: Optional[int],
    is_btc: bool,
) -> tuple:
    """Realized profit and closed-trade count for a user's closed positions in a
    lookback window — the single source shared by income and expense goal progress.

    For BTC-denominated goals, profit sums ``profit_quote`` over BTC-quoted pairs;
    otherwise ``profit_usd`` over all closed positions. ``sample_trades`` counts
    every closed position in the window in both modes. The window is caller-bounded
    (a goal's period), so this is O(closed positions in window).
    """
    pos_filters = [
        Position.user_id == user_id,
        Position.status == "closed",
        Position.closed_at >= lookback_start,
        Position.closed_at <= lookback_end,
    ]
    if account_id:
        pos_filters.append(Position.account_id == account_id)
    result = await db.execute(select(Position).where(and_(*pos_filters)))
    closed_positions = result.scalars().all()

    if is_btc:
        total_profit = sum(
            p.profit_quote or 0 for p in closed_positions
            if p.get_quote_currency() == "BTC"
        )
    else:
        total_profit = sum(p.profit_usd or 0 for p in closed_positions)

    return float(total_profit), len(closed_positions)


async def _compute_income_goal_progress(
    db: AsyncSession,
    goal: ReportGoal,
    current_usd: float,
    current_btc: float,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    account_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Compute income goal progress by analyzing closed position profits.

    The lookback window is determined by the schedule's period bounds
    (period_start/period_end). Calculates daily income rate from trades
    within that window, then projects income for the goal's period.
    """
    is_btc = goal.target_currency == "BTC"
    account_value = current_btc if is_btc else current_usd
    target = goal.target_value

    period_multipliers = {
        "daily": 1,
        "weekly": 7,
        "monthly": 30,
        "yearly": 365,
    }
    period_days = period_multipliers.get(goal.income_period or "monthly", 30)

    # Use the schedule's period bounds as the lookback window
    now = utcnow()
    lookback_start = period_start or goal.start_date
    lookback_end = period_end or now

    lookback_days_actual = max((lookback_end - lookback_start).days, 1)

    # Realized income over the lookback window (shared with expense goals)
    total_profit, sample_trades = await _lookback_realized_income(
        db, goal.user_id, lookback_start, lookback_end, account_id, is_btc
    )

    # Calculate daily income rate
    daily_income = total_profit / lookback_days_actual if lookback_days_actual > 0 else 0

    # Linear projection
    projected_linear = daily_income * period_days

    # Compound projection
    projected_compound = 0.0
    deposit_needed_linear = None
    deposit_needed_compound = None

    if account_value > 0 and daily_income > 0:
        daily_return_rate = daily_income / account_value
        projected_compound = account_value * (
            (1 + daily_return_rate) ** period_days - 1
        )

        # Deposit needed (linear): extra capital so that rate * period_days >= target
        if projected_linear < target and daily_income > 0:
            # Need: (daily_income / account_value) * (account_value + deposit) * period_days = target
            # deposit = (target / (period_days * daily_return_rate)) - account_value
            needed = (target / (period_days * daily_return_rate)) - account_value
            deposit_needed_linear = round(max(needed, 0), 8 if is_btc else 2)

        # Deposit needed (compound): target / ((1+r)^n - 1) - account_value
        compound_factor = (1 + daily_return_rate) ** period_days - 1
        if compound_factor > 0 and projected_compound < target:
            needed = (target / compound_factor) - account_value
            deposit_needed_compound = round(max(needed, 0), 8 if is_btc else 2)
    elif daily_income <= 0 and target > 0:
        # No positive income — can't project, deposit_needed is N/A
        deposit_needed_linear = None
        deposit_needed_compound = None

    precision = 8 if is_btc else 2
    progress = (projected_linear / target * 100) if target > 0 else 0
    on_track = projected_linear >= target

    # Time elapsed (same as other goals)
    total_duration = (goal.target_date - goal.start_date).total_seconds()
    elapsed = (now - goal.start_date).total_seconds()
    time_pct = (elapsed / total_duration * 100) if total_duration > 0 else 100

    return {
        "goal_id": goal.id,
        "name": goal.name,
        "target_type": "income",
        "target_currency": goal.target_currency,
        "target_value": goal.target_value,
        "current_value": round(projected_linear, precision),
        "progress_pct": round(min(progress, 100), 1),
        "on_track": on_track,
        "time_elapsed_pct": round(min(time_pct, 100), 1),
        # Income-specific fields
        "income_period": goal.income_period,
        "current_daily_income": round(daily_income, precision),
        "projected_income_linear": round(projected_linear, precision),
        "projected_income_compound": round(projected_compound, precision),
        "deposit_needed_linear": deposit_needed_linear,
        "deposit_needed_compound": deposit_needed_compound,
        "lookback_days_used": lookback_days_actual,
        "sample_trades": sample_trades,
    }


def _compute_pace_catchup_deposit(
    progress_pct: float,
    time_elapsed_pct: float,
    total_expenses: float,
    denominator: float,
    precision: int,
) -> Optional[float]:
    """Deposit needed right now to bring coverage% in line with the ideal linear
    pace (time_elapsed_pct) instead of the full 0->100% shortfall `deposit_needed`
    targets. Same "Behind" comparison the trend chart badge uses (progress_pct <
    time_elapsed_pct), expressed as a dollar amount via the same income-generation
    formula (shortfall / denominator) `deposit_needed` already uses.
    """
    if denominator <= 0 or total_expenses <= 0:
        return None
    pace_gap_pct = time_elapsed_pct - progress_pct
    if pace_gap_pct <= 0:
        return None
    pace_shortfall = (pace_gap_pct / 100.0) * total_expenses
    return round(pace_shortfall / denominator, precision)


async def _expense_trajectory_on_track(
    db: AsyncSession,
    goal: ReportGoal,
    current_coverage_pct: float,
    now: datetime,
    time_elapsed_pct: float,
    recent_window_days: int = 14,
) -> tuple:
    """Is the goal on track to reach 100% coverage by its deadline, by trajectory?

    Projects current coverage forward at the RECENT run-rate (coverage gained over
    the trailing ``recent_window_days``) to the target date. on_track when the
    projection reaches 100%. Rewards a rising income trend rather than penalising an
    early-but-accelerating long-horizon goal.

    Returns (on_track: bool, projected_coverage_pct: float|None). Falls back to the
    linear ``coverage% >= time%`` test (projected None) when there isn't enough
    history to measure a rate, or when the target date has passed.
    """
    if current_coverage_pct >= 100:
        return True, 100.0
    if not (goal.start_date and goal.target_date) or goal.target_date <= now:
        return current_coverage_pct >= time_elapsed_pct, None

    window_start = now - timedelta(days=recent_window_days)
    rows = (await db.execute(
        select(GoalProgressSnapshot.snapshot_date, GoalProgressSnapshot.progress_pct)
        .where(
            GoalProgressSnapshot.goal_id == goal.id,
            GoalProgressSnapshot.snapshot_date >= window_start,
        )
        .order_by(GoalProgressSnapshot.snapshot_date)
    )).all()

    # Need an earlier reference point to measure a rate; otherwise fall back.
    if len(rows) < 1:
        return current_coverage_pct >= time_elapsed_pct, None
    earliest_date, earliest_pct = rows[0][0], rows[0][1] or 0.0
    span_days = max((now - earliest_date).days, 1)
    if span_days < 1 or earliest_date >= now:
        return current_coverage_pct >= time_elapsed_pct, None

    rate_per_day = (current_coverage_pct - earliest_pct) / span_days  # %/day
    days_remaining = max((goal.target_date - now).days, 0)
    projected = current_coverage_pct + rate_per_day * days_remaining
    projected = max(0.0, projected)
    return projected >= 100.0, projected


async def _compute_expenses_goal_progress(
    db: AsyncSession,
    goal: ReportGoal,
    current_usd: float,
    current_btc: float,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    account_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Compute expenses goal progress by analyzing income vs expense items.

    Reuses the same income calculation logic as income goals, then runs
    the coverage waterfall from expense_service.
    """
    from app.models import ExpenseItem
    from app.services.expense_service import compute_expense_coverage

    is_btc = goal.target_currency == "BTC"
    account_value = current_btc if is_btc else current_usd
    expense_period = goal.expense_period or "monthly"
    tax_pct = goal.tax_withholding_pct or 0

    period_multipliers = {
        "weekly": 7,
        "monthly": 30,
        "quarterly": 91,
        "yearly": 365,
    }
    period_days = period_multipliers.get(expense_period, 30)

    # Calculate income using same logic as income goals
    now = utcnow()
    lookback_start = period_start or goal.start_date
    lookback_end = period_end or now
    lookback_days_actual = max((lookback_end - lookback_start).days, 1)

    # Realized income over the lookback window (shared with income goals)
    total_profit, sample_trades = await _lookback_realized_income(
        db, goal.user_id, lookback_start, lookback_end, account_id, is_btc
    )
    daily_income = total_profit / lookback_days_actual if lookback_days_actual > 0 else 0
    projected_income = daily_income * period_days

    # Load active expense items (sorted by user-defined order)
    items_result = await db.execute(
        select(ExpenseItem).where(
            ExpenseItem.goal_id == goal.id,
            ExpenseItem.is_active.is_(True),
        ).order_by(ExpenseItem.sort_order, ExpenseItem.created_at)
    )
    expense_items = items_result.scalars().all()

    # Compute account return rate first so savings targets can use it
    daily_return_rate = 0.0
    projected_income_compound = 0.0
    if account_value > 0 and daily_income > 0:
        daily_return_rate = daily_income / account_value
        projected_income_compound = account_value * (
            (1 + daily_return_rate) ** period_days - 1
        )
    # Compound annualization: (1 + daily_rate)^365 - 1, consistent with Dashboard projections
    account_annual_return_pct = (math.pow(1 + daily_return_rate, 365) - 1) * 100 if daily_return_rate > 0 else 0.0

    # Run coverage waterfall using user-defined order, passing live account return
    # and full account balance so savings targets can reserve dynamically in sort order
    coverage = compute_expense_coverage(
        expense_items, expense_period, projected_income, tax_pct,
        sort_mode="custom",
        account_annual_return_pct=account_annual_return_pct,
        account_balance=account_value,
    )

    # Compound projection already computed above
    deposit_needed_compound = None

    # Deposit needed: how much additional capital to generate enough
    # after-tax income to cover the shortfall, based on past return rate.
    # Formula: shortfall / ((1 - tax_pct/100) * daily_return_rate * period_days)
    #
    # SAVINGS GAP coaching: when a savings target in the middle has cap_gap > 0,
    # normal income-based coaching won't fire (partial_item/next_uncovered are empty).
    # Instead: depositing cap_gap directly fills the savings reservation shortfall
    # (no income multiplication needed — it's a capital reservation, not income generation).
    # After filling the savings gap, the items below are unblocked; those expenses
    # need additional income-generating capital on top.
    deposit_needed = None
    deposit_partial = None
    deposit_next = None
    deposit_partial_label = None   # name of the first item needing a deposit
    deposit_next_label = None      # name of the next item after that
    denominator = 0.0               # carried past the block below for the pace-catchup calc
    if account_value > 0 and daily_income > 0:
        after_tax_factor = (1 - tax_pct / 100) if tax_pct < 100 else 0
        denominator = daily_return_rate * period_days * after_tax_factor
        if denominator > 0:
            if coverage["shortfall"] > 0:
                deposit_needed = round(
                    coverage["shortfall"] / denominator,
                    8 if is_btc else 2,
                )
            # Per-item deposits — expense-first path
            partial_short = coverage.get("partial_item_shortfall")
            if partial_short:
                deposit_partial = round(partial_short / denominator, 8 if is_btc else 2)
                deposit_partial_label = coverage.get("partial_item_name")
            next_amt = coverage.get("next_uncovered_amount")
            if next_amt:
                deposit_next = round(next_amt / denominator, 8 if is_btc else 2)
                deposit_next_label = coverage.get("next_uncovered_name")

            # Savings-gap path: overrides expense path when a savings target is blocking
            savings_cap_gap = coverage.get("first_gap_savings_cap_gap")
            if savings_cap_gap and savings_cap_gap > 0 and not partial_short:
                # Depositing cap_gap fills the savings reservation directly
                deposit_partial = round(savings_cap_gap, 8 if is_btc else 2)
                deposit_partial_label = coverage.get("first_gap_savings_name")
                # Additional income-generating deposit to cover the first blocked expense
                blocked_amt = coverage.get("first_blocked_after_savings_amount")
                if blocked_amt and blocked_amt > 0:
                    deposit_next = round(
                        savings_cap_gap + blocked_amt / denominator,
                        8 if is_btc else 2,
                    )
                    deposit_next_label = coverage.get("first_blocked_after_savings_name")

        # Deposit needed (compound): target / ((1+r)^n - 1) - account_value
        compound_factor = (1 + daily_return_rate) ** period_days - 1
        total_expenses = coverage.get("total_expenses", 0)
        if compound_factor > 0 and after_tax_factor > 0 and total_expenses > 0:
            compound_income_at = projected_income_compound * after_tax_factor
            if compound_income_at < total_expenses:
                needed = (
                    total_expenses / (compound_factor * after_tax_factor)
                ) - account_value
                deposit_needed_compound = round(
                    max(needed, 0), 8 if is_btc else 2,
                )

    precision = 8 if is_btc else 2
    progress_pct = coverage["coverage_pct"]

    # Time elapsed toward the target date (kept for display / fallback).
    time_elapsed_pct = 0.0
    if goal.start_date and goal.target_date:
        total_duration = (goal.target_date - goal.start_date).total_seconds()
        elapsed = (now - goal.start_date).total_seconds()
        if total_duration > 0:
            time_elapsed_pct = min(max(elapsed / total_duration * 100, 0), 100)

    # Deposit to catch up to the ideal linear pace right now (same "Behind"
    # comparison the trend chart badge uses), distinct from deposit_needed's
    # full 0->100% shortfall.
    deposit_pace_catchup = _compute_pace_catchup_deposit(
        progress_pct=progress_pct,
        time_elapsed_pct=time_elapsed_pct,
        total_expenses=coverage.get("total_expenses", 0),
        denominator=denominator,
        precision=precision,
    )

    # On-track = TRAJECTORY to deadline: project coverage forward at the recent
    # run-rate and check whether it reaches 100% by the target date. This rewards a
    # rising income trend instead of penalising a long-horizon goal that is early
    # but accelerating. Falls back to the linear (coverage% >= time%) test when
    # there isn't enough history to measure a rate.
    on_track, projected_coverage_pct = await _expense_trajectory_on_track(
        db, goal, progress_pct, now, time_elapsed_pct,
    )

    return {
        "goal_id": goal.id,
        "name": goal.name,
        "target_type": "expenses",
        "target_currency": goal.target_currency,
        "target_value": goal.target_value,
        "current_value": round(coverage["income_after_tax"], precision),
        "progress_pct": round(min(progress_pct, 100), 1),
        "on_track": on_track,
        "time_elapsed_pct": round(time_elapsed_pct, 1),
        "projected_coverage_pct": (
            round(projected_coverage_pct, 1) if projected_coverage_pct is not None else None
        ),
        # Expenses-specific fields
        "expense_period": expense_period,
        "tax_withholding_pct": tax_pct,
        "expense_coverage": coverage,
        "projected_income": round(projected_income, precision),
        "current_daily_income": round(daily_income, precision),
        "projected_income_compound": round(projected_income_compound, precision),
        "deposit_needed": deposit_needed,
        "deposit_needed_compound": deposit_needed_compound,
        "deposit_partial": deposit_partial,
        "deposit_partial_label": deposit_partial_label,
        "deposit_next": deposit_next,
        "deposit_next_label": deposit_next_label,
        "deposit_pace_catchup": deposit_pace_catchup,
        "daily_return_rate": round(daily_return_rate, 6) if account_value > 0 else None,
        "lookback_days_used": lookback_days_actual,
        "sample_trades": sample_trades,
    }


async def _get_account_value_at(
    db: AsyncSession,
    user_id: int,
    account_id: Optional[int],
    at_date: datetime,
) -> Dict[str, Any]:
    """Get the closest account value snapshot on or before at_date.

    Returns dict with usd, btc, plus expanded native-currency fields:
    btc_portion_btc, usd_portion_usd, unrealized_pnl_usd,
    unrealized_pnl_btc, btc_usd_price.
    """
    default = {
        "usd": 0.0, "btc": 0.0,
        "btc_portion_btc": None, "usd_portion_usd": None,
        "unrealized_pnl_usd": None, "unrealized_pnl_btc": None,
        "btc_usd_price": None,
        # Actual capture time of the snapshot (None when no snapshot). Used to align
        # the transfer-counting window with the equity-change window so a deposit
        # that clears between the period's nominal midnight and when the daily
        # snapshot was actually taken isn't dropped from net_deposits.
        "snapshot_created_at": None,
    }

    filters = [
        AccountValueSnapshot.user_id == user_id,
        AccountValueSnapshot.snapshot_date <= at_date,
    ]
    if account_id:
        filters.append(AccountValueSnapshot.account_id == account_id)

    if account_id:
        # Single account — get latest snapshot
        result = await db.execute(
            select(AccountValueSnapshot)
            .where(and_(*filters))
            .order_by(AccountValueSnapshot.snapshot_date.desc())
            .limit(1)
        )
        snapshot = result.scalar_one_or_none()
        if snapshot:
            return _enrich_snapshot_data({
                "usd": snapshot.total_value_usd,
                "btc": snapshot.total_value_btc,
                "btc_portion_btc": snapshot.btc_portion_btc,
                "usd_portion_usd": snapshot.usd_portion_usd,
                "unrealized_pnl_usd": snapshot.unrealized_pnl_usd,
                "unrealized_pnl_btc": snapshot.unrealized_pnl_btc,
                "btc_usd_price": snapshot.btc_usd_price,
                "snapshot_created_at": snapshot.created_at,
            })
    else:
        # All accounts — sum the latest snapshot per account
        # Exclude paper trading and inactive accounts (matches account_snapshot_service)
        subq = (
            select(
                AccountValueSnapshot.account_id,
                func.max(AccountValueSnapshot.snapshot_date).label("max_date"),
            )
            .join(Account, AccountValueSnapshot.account_id == Account.id)
            .where(
                AccountValueSnapshot.user_id == user_id,
                AccountValueSnapshot.snapshot_date <= at_date,
                Account.is_paper_trading.is_(False),
                Account.is_active.is_(True),
            )
            .group_by(AccountValueSnapshot.account_id)
            .subquery()
        )
        result = await db.execute(
            select(
                func.sum(AccountValueSnapshot.total_value_usd),
                func.sum(AccountValueSnapshot.total_value_btc),
                func.sum(AccountValueSnapshot.btc_portion_btc),
                func.sum(AccountValueSnapshot.usd_portion_usd),
                func.sum(AccountValueSnapshot.unrealized_pnl_usd),
                func.sum(AccountValueSnapshot.unrealized_pnl_btc),
                func.max(AccountValueSnapshot.btc_usd_price),
                func.max(AccountValueSnapshot.created_at),
            )
            .join(
                subq,
                and_(
                    AccountValueSnapshot.account_id == subq.c.account_id,
                    AccountValueSnapshot.snapshot_date == subq.c.max_date,
                ),
            )
            .where(AccountValueSnapshot.user_id == user_id)
        )
        row = result.one_or_none()
        if row and row[0] is not None:
            return _enrich_snapshot_data({
                "usd": row[0], "btc": row[1],
                "btc_portion_btc": row[2],
                "usd_portion_usd": row[3],
                "unrealized_pnl_usd": row[4],
                "unrealized_pnl_btc": row[5],
                "btc_usd_price": row[6],
                "snapshot_created_at": row[7],
            })

    return default


def _enrich_snapshot_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """Derive btc_usd_price from snapshot totals when not stored directly.

    For snapshots captured before v2.55.0, btc_usd_price is NULL.
    We can derive it: btc_price = (total_usd - usd_portion) / btc_portion.
    """
    if (data["btc_usd_price"] is None
            and data.get("btc_portion_btc") is not None
            and data.get("usd_portion_usd") is not None
            and data["btc_portion_btc"] > 0):
        btc_value_usd = data["usd"] - data["usd_portion_usd"]
        data["btc_usd_price"] = round(
            btc_value_usd / data["btc_portion_btc"], 2
        )
    return data


# ---------------------------------------------------------------------------
# Financial helpers (extracted from reports_router)
# ---------------------------------------------------------------------------

async def get_user_trading_metrics(
    db: AsyncSession, user_id: int, is_btc: bool = False, account_id: int = None
) -> tuple:
    """
    Return (annual_return_pct, account_balance) for a user.

    If account_id is provided, scopes both the position profit and the balance
    snapshot to that specific account. This prevents paper trading accounts or
    other accounts from inflating or diluting the metrics used for expense planning.

    Uses closed positions (30-day window) for the return rate and
    AccountValueSnapshot for the current balance. Compound-annualizes
    the daily rate consistent with Dashboard Portfolio Totals.
    """
    from datetime import timedelta

    now = utcnow()
    lookback_days = 30
    cutoff = now - timedelta(days=lookback_days)

    profit_col = Position.profit_usd if not is_btc else Position.profit_quote
    profit_filters = [
        Position.user_id == user_id,
        Position.status == "closed",
        Position.closed_at >= cutoff,
    ]
    if account_id is not None:
        profit_filters.append(Position.account_id == account_id)
    r_profit = await db.execute(select(func.sum(profit_col)).where(*profit_filters))
    total_profit = r_profit.scalar() or 0.0

    value_col = AccountValueSnapshot.total_value_btc if is_btc else AccountValueSnapshot.total_value_usd
    snap_filters = [AccountValueSnapshot.user_id == user_id]
    if account_id is not None:
        snap_filters.append(AccountValueSnapshot.account_id == account_id)

    r_date = await db.execute(
        select(func.max(AccountValueSnapshot.snapshot_date)).where(*snap_filters)
    )
    latest_date = r_date.scalar()
    if latest_date is None:
        return 0.0, 0.0
    r_value = await db.execute(
        select(func.sum(value_col)).where(
            *snap_filters,
            AccountValueSnapshot.snapshot_date == latest_date,
        )
    )
    account_balance = r_value.scalar() or 0.0

    if total_profit <= 0 or account_balance <= 0:
        return 0.0, account_balance

    daily_rate = (total_profit / lookback_days) / account_balance
    try:
        annual_pct = (math.pow(1 + daily_rate, 365) - 1) * 100
    except OverflowError:
        annual_pct = 0.0
    return round(annual_pct, 4), account_balance


async def get_annual_return_pct(
    db: AsyncSession, user_id: int, is_btc: bool = False
) -> float:
    """
    Estimate the user's compound-annualized account return, aligned with the
    Dashboard Portfolio Totals calculation.

    Uses average daily PnL from the last 30 days of closed positions divided
    by current account value = daily return rate. Annualizes via compound
    formula: (1 + daily_rate)^365 - 1.

    Returns 0.0 if insufficient data.
    """
    from datetime import timedelta

    now = utcnow()
    lookback_days = 30
    cutoff = now - timedelta(days=lookback_days)

    # 30-day closed positions profit
    profit_col = Position.profit_usd if not is_btc else Position.profit_quote
    r_profit = await db.execute(
        select(func.sum(profit_col)).where(
            Position.user_id == user_id,
            Position.status == "closed",
            Position.closed_at >= cutoff,
        )
    )
    total_profit = r_profit.scalar() or 0.0
    if total_profit <= 0:
        return 0.0

    # Current account value from most recent snapshots
    value_col = AccountValueSnapshot.total_value_btc if is_btc else AccountValueSnapshot.total_value_usd
    r_value = await db.execute(
        select(func.sum(value_col)).where(
            AccountValueSnapshot.user_id == user_id,
            AccountValueSnapshot.snapshot_date >= now - timedelta(days=2),
        )
    )
    account_value = r_value.scalar() or 0.0
    if account_value <= 0:
        return 0.0

    daily_rate = (total_profit / lookback_days) / account_value
    # Compound annualization: (1 + daily_rate)^365 - 1, matching Dashboard compounded row
    annual_pct = (math.pow(1 + daily_rate, 365) - 1) * 100
    return round(annual_pct, 4)


def compute_monthly_growth_rate(annual_return_pct: float) -> float:
    """Convert an annual return percentage to a monthly growth rate.

    Formula: (1 + annual_return_pct/100)^(1/12) - 1

    Returns 0.0 if annual_return_pct is zero or negative.
    """
    if annual_return_pct <= 0:
        return 0.0
    return math.pow(1 + annual_return_pct / 100, 1 / 12) - 1
