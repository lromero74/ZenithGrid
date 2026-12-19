"""
Report Data Service — user trading metrics.

Annual return and balance metrics extracted from reports_router. Report-data
gathering lives in report_data_gathering.py; goal-progress computation in
report_goal_progress.py.
"""

import logging
from app.utils.timeutil import utcnow
import math

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AccountValueSnapshot, Position

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Financial helpers (extracted from reports_router)
# ---------------------------------------------------------------------------

def realized_profit_run_rate(total_profit: float, lookback_days: float, period_days: float) -> float:
    """Projected income from the income flow's own history (F4).

    A realized-profit run-rate: total_profit over the lookback, scaled to the
    target period. It never reads a balance, so a deposit vintage cannot lower
    it and a payment vintage cannot raise it (S7 Grid B inversion).
    """
    if lookback_days <= 0:
        return 0.0
    return total_profit / lookback_days * period_days


def annual_return_from_history(total_profit: float, lookback_days: float, average_balance: float) -> float:
    """Annual return derived from the income flow's own history (F4).

    Realized profit over the lookback, relative to the AVERAGE snapshot
    balance over the same lookback — never a point balance, and never the
    compound (1 + daily/balance)^365 annualization that printed 781,256%
    on the S7 Grid B fixture.
    """
    if total_profit <= 0 or lookback_days <= 0 or average_balance <= 0:
        return 0.0
    daily_profit = total_profit / lookback_days
    return round(daily_profit / average_balance * 365 * 100, 4)


async def get_realized_profit_run_rate(
    db: AsyncSession, user_id: int, is_btc: bool = False, account_id: int = None,
    period_days: float = 30.0, lookback_days: int = 30,
) -> float:
    """Projected income for a period, from closed-position profit history only.

    This is the history-based computation the report path uses
    (report_goal_progress._lookback_realized_income's run-rate), shared so the
    live expenses endpoint stops deriving income as balance x growth rate.
    """
    from datetime import timedelta

    now = utcnow()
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
    return realized_profit_run_rate(float(total_profit), lookback_days, period_days)


async def get_user_trading_metrics(
    db: AsyncSession, user_id: int, is_btc: bool = False, account_id: int = None
) -> tuple:
    """
    Return (annual_return_pct, account_balance) for a user.

    Thin wrapper over get_user_trading_metrics_vintage that drops the
    balance vintage; see that function for the full contract.
    """
    annual_pct, account_balance, _balance_as_of = await get_user_trading_metrics_vintage(
        db, user_id, is_btc=is_btc, account_id=account_id
    )
    return annual_pct, account_balance


async def get_user_trading_metrics_vintage(
    db: AsyncSession, user_id: int, is_btc: bool = False, account_id: int = None
) -> tuple:
    """
    Return (annual_return_pct, account_balance, balance_as_of) for a user.

    If account_id is provided, scopes both the position profit and the balance
    snapshot to that specific account. This prevents paper trading accounts or
    other accounts from inflating or diluting the metrics used for expense planning.

    Uses closed positions (30-day window) for the return rate and
    AccountValueSnapshot for the current balance. The return is derived
    from the profit history relative to the average snapshot balance over
    the lookback (F4), never from the latest point balance.

    H2: with no account_id there is no scoped balance to report — returns
    (0.0, None, None) instead of a blended cross-account sum. "Unknown"
    beats a wrong blended number.

    Append-only vintages (Phase 0): the balance is the latest-created capture
    per account on the most recent snapshot date, and balance_as_of is that
    vintage's capture time (created_at) — None when no snapshot exists.
    """
    if account_id is None:
        return 0.0, None, None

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
        return 0.0, 0.0, None
    # Latest-created vintage per account on the latest date only.
    latest_ids = (
        select(func.max(AccountValueSnapshot.id))
        .where(*snap_filters, AccountValueSnapshot.snapshot_date == latest_date)
        .group_by(AccountValueSnapshot.account_id)
    )
    r_value = await db.execute(
        select(func.sum(value_col), func.max(AccountValueSnapshot.created_at)).where(
            AccountValueSnapshot.id.in_(latest_ids)
        )
    )
    row = r_value.one()
    account_balance = row[0] or 0.0
    balance_as_of = row[1]

    if total_profit <= 0 or account_balance <= 0:
        return 0.0, account_balance, balance_as_of

    # F4: the return comes from the income flow's own history, relative to the
    # average snapshot balance over the same lookback — never the latest
    # point balance as a denominator.
    avg_filters = [
        AccountValueSnapshot.user_id == user_id,
        AccountValueSnapshot.snapshot_date >= cutoff,
    ]
    if account_id is not None:
        avg_filters.append(AccountValueSnapshot.account_id == account_id)
    r_avg = await db.execute(select(func.avg(value_col)).where(*avg_filters))
    average_balance = r_avg.scalar() or account_balance

    annual_pct = annual_return_from_history(total_profit, lookback_days, float(average_balance))
    return round(annual_pct, 4), account_balance, balance_as_of


async def get_annual_return_pct(
    db: AsyncSession, user_id: int, is_btc: bool = False, account_id: int = None
) -> float:
    """
    Estimate the annualized return for ONE account from profit history (F4).

    Uses realized profit from the last 30 days of closed positions relative
    to the average snapshot balance over the same lookback
    (annual_return_from_history) — never a point balance denominator.

    H2: account_id scopes both queries. With no account_id there is no
    scoped return to compute, so returns 0.0 rather than a blended
    cross-account figure.

    Returns 0.0 if insufficient data.
    """
    if account_id is None:
        return 0.0

    from datetime import timedelta

    now = utcnow()
    lookback_days = 30
    cutoff = now - timedelta(days=lookback_days)

    # 30-day closed positions profit (this account only)
    profit_col = Position.profit_usd if not is_btc else Position.profit_quote
    r_profit = await db.execute(
        select(func.sum(profit_col)).where(
            Position.user_id == user_id,
            Position.account_id == account_id,
            Position.status == "closed",
            Position.closed_at >= cutoff,
        )
    )
    total_profit = r_profit.scalar() or 0.0
    if total_profit <= 0:
        return 0.0

    # Average account value over the same lookback (F4) — the return is
    # derived from the income flow's history relative to that average,
    # never from a point balance.
    value_col = AccountValueSnapshot.total_value_btc if is_btc else AccountValueSnapshot.total_value_usd
    r_value = await db.execute(
        select(func.avg(value_col)).where(
            AccountValueSnapshot.user_id == user_id,
            AccountValueSnapshot.account_id == account_id,
            AccountValueSnapshot.snapshot_date >= cutoff,
        )
    )
    average_balance = r_value.scalar() or 0.0
    if average_balance <= 0:
        return 0.0

    return annual_return_from_history(total_profit, lookback_days, float(average_balance))


def compute_monthly_growth_rate(annual_return_pct: float) -> float:
    """Convert an annual return percentage to a monthly growth rate.

    Formula: (1 + annual_return_pct/100)^(1/12) - 1

    Returns 0.0 if annual_return_pct is zero or negative.
    """
    if annual_return_pct <= 0:
        return 0.0
    return math.pow(1 + annual_return_pct / 100, 1 / 12) - 1
