"""
Goal-progress computation for reports — income and expense goal trajectories.
"""

from app.utils.timeutil import utcnow
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import GoalProgressSnapshot, Position, ReportGoal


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
    balance_as_of: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Compute progress towards a goal.

    For income goals, queries closed positions to calculate income rate.
    The lookback window comes from the schedule's period bounds
    (period_start/period_end), not from goal.lookback_days.

    balance_as_of is the balance vintage (snapshot capture time) the
    current_usd/current_btc values came from; expenses goals forward it
    to the coverage waterfall, which echoes it in its result.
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
            balance_as_of=balance_as_of,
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


async def _average_snapshot_balance(
    db: AsyncSession,
    *,
    user_id: int,
    account_id: Optional[int],
    is_btc: bool,
    lookback_start: datetime,
    lookback_end: datetime,
    fallback: float,
) -> float:
    """Average AccountValueSnapshot balance over the lookback window (F4).

    Falls back to ``fallback`` (the current account value) when the window
    holds no snapshots.
    """
    from app.models import AccountValueSnapshot

    value_col = (
        AccountValueSnapshot.total_value_btc if is_btc
        else AccountValueSnapshot.total_value_usd
    )
    filters = [
        AccountValueSnapshot.user_id == user_id,
        AccountValueSnapshot.snapshot_date >= lookback_start,
        AccountValueSnapshot.snapshot_date <= lookback_end,
    ]
    if account_id:
        filters.append(AccountValueSnapshot.account_id == account_id)
    result = await db.execute(select(func.avg(value_col)).where(*filters))
    avg_value = result.scalar()
    return float(avg_value) if avg_value else fallback


async def _compute_expenses_goal_progress(
    db: AsyncSession,
    goal: ReportGoal,
    current_usd: float,
    current_btc: float,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    account_id: Optional[int] = None,
    balance_as_of: Optional[datetime] = None,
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

    # Compute account return rate first so savings targets can use it.
    # F4: the return comes from the income flow's own history — realized
    # profit over the lookback relative to the AVERAGE snapshot balance over
    # the same lookback — never re-derived from a point balance, and never
    # the compound (1 + daily_income/account_value)^365 - 1 annualization.
    # (No configured/user return source exists on ReportGoal, so the
    # history-based derivation is the source.)
    from app.services.reports.report_data_service import annual_return_from_history

    average_balance = account_value
    if daily_income > 0:
        average_balance = await _average_snapshot_balance(
            db, user_id=goal.user_id, account_id=account_id, is_btc=is_btc,
            lookback_start=lookback_start, lookback_end=lookback_end,
            fallback=account_value,
        )

    daily_return_rate = 0.0
    projected_income_compound = 0.0
    if average_balance > 0 and daily_income > 0:
        daily_return_rate = daily_income / average_balance
        projected_income_compound = average_balance * (
            (1 + daily_return_rate) ** period_days - 1
        )
    account_annual_return_pct = annual_return_from_history(
        total_profit, lookback_days_actual, average_balance
    )

    # Run coverage waterfall using user-defined order, passing live account return
    # and full account balance so savings targets can reserve dynamically in sort order
    coverage = compute_expense_coverage(
        expense_items, expense_period, projected_income, tax_pct,
        sort_mode="custom",
        account_annual_return_pct=account_annual_return_pct,
        account_balance=account_value,
        balance_as_of=balance_as_of,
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
