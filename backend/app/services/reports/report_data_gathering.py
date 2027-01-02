"""
Report data gathering — window boundaries, trades, transfers, account values.
"""

import asyncio
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.database import async_session_maker
from app.models import Account, AccountTransfer, AccountValueSnapshot, Bot, Position, Report, ReportGoal
from app.services.reports.report_goal_progress import compute_goal_progress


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
                balance_as_of=end_value.get("snapshot_created_at"),
            )

    goal_data = list(await asyncio.gather(*[_goal_progress(g) for g in goals]))

    return {
        "account_value_usd": end_value["usd"],
        "account_value_btc": end_value["btc"],
        # Balance vintage: capture time of the snapshot(s) the ending balance
        # came from (Phase 0 vintage plumbing). Stored as an ISO string —
        # report_data is a JSON column and a raw datetime breaks its insert.
        "balance_as_of": (
            end_value["snapshot_created_at"].isoformat()
            if end_value.get("snapshot_created_at") is not None else None
        ),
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
        # Single account — latest vintage on or before at_date: newest date,
        # then latest-created capture for that date (append-only vintages).
        result = await db.execute(
            select(AccountValueSnapshot)
            .where(and_(*filters))
            .order_by(
                AccountValueSnapshot.snapshot_date.desc(),
                AccountValueSnapshot.created_at.desc(),
                AccountValueSnapshot.id.desc(),
            )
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
        # Append-only vintages: within each account's max date, only the
        # latest-created capture counts (a same-day re-capture must replace,
        # not add to, the earlier vintage).
        latest_ids = (
            select(func.max(AccountValueSnapshot.id).label("latest_id"))
            .join(
                subq,
                and_(
                    AccountValueSnapshot.account_id == subq.c.account_id,
                    AccountValueSnapshot.snapshot_date == subq.c.max_date,
                ),
            )
            .where(AccountValueSnapshot.user_id == user_id)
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
            .join(latest_ids, AccountValueSnapshot.id == latest_ids.c.latest_id)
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
