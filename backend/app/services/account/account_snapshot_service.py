"""
Account Value Snapshot Service

Captures daily snapshots of account values for historical charting.
Runs once per day via scheduled task.
"""

import asyncio
from app.utils.timeutil import utcnow
import logging
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import String, and_, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account, AccountTransfer, AccountValueSnapshot, Position
from app.services.exchange_service import get_exchange_client_for_account

logger = logging.getLogger(__name__)


async def _fetch_position_prices(client, positions: List) -> Dict[str, float]:
    """Fetch prices for unique product_ids in parallel using asyncio.gather."""
    unique_products = list({p.product_id for p in positions})
    if not unique_products:
        return {}

    async def _get_price(product_id: str):
        try:
            price = await client.get_current_price(product_id)
            return (product_id, price)
        except Exception:
            return (product_id, None)

    results = await asyncio.gather(*[_get_price(pid) for pid in unique_products])
    return {pid: price for pid, price in results if price is not None}


async def capture_account_snapshot(db: AsyncSession, account: Account, session_maker=None) -> bool:
    """
    Capture a single account value snapshot.

    Args:
        db: Database session
        account: Account to snapshot

    Returns:
        True if snapshot captured successfully
    """
    try:
        # Use the same portfolio calculation that the header/dashboard uses
        from app.services.portfolio_fetch_service import get_cex_portfolio, get_dex_portfolio
        from app.services.exchange_service import get_coinbase_for_account

        usd_portion_usd = None
        btc_portion_btc = None
        unrealized_pnl_usd = 0.0
        unrealized_pnl_btc = 0.0
        btc_usd_price = None

        if account.is_paper_trading:
            # Paper trading - use exchange client directly
            client = await get_exchange_client_for_account(db, account.id, session_maker=session_maker)
            if not client:
                logger.error(f"Failed to get exchange client for account {account.id}")
                return False

            total_btc = await client.calculate_aggregate_btc_value()
            total_usd = await client.calculate_aggregate_usd_value()

            # Fetch BTC price for snapshot
            try:
                btc_usd_price = await client.get_current_price("BTC-USD")
            except Exception:
                logger.debug(
                    "Snapshot: BTC price fetch failed for account %s; proceeding without it",
                    account.id, exc_info=True,
                )

            # Compute quote-currency deployment portions.
            # Use calculate_market_budget (free balance + open position
            # values) so btc_portion_btc doesn't shrink as BTC bots deploy
            # capital into altcoins — the position values offset the drop in
            # free BTC balance.
            btc_portion_btc = await client.calculate_market_budget("BTC")
            usd_portion_usd = await client.calculate_market_budget("USD")

            # Compute unrealized PnL from open positions
            pos_result = await db.execute(
                select(Position).where(
                    Position.account_id == account.id,
                    Position.status == "open"
                )
            )
            open_positions = pos_result.scalars().all()

            # Parallel price fetch: dedupe product_ids, gather all at once
            price_map = await _fetch_position_prices(
                client, [p for p in open_positions if p.total_base_acquired and p.total_base_acquired > 0]
            )
            for pos in open_positions:
                if pos.total_base_acquired and pos.total_base_acquired > 0:
                    price = price_map.get(pos.product_id)
                    if price:
                        current_value = pos.total_base_acquired * price
                        pos_unrealized = current_value - (pos.total_quote_spent or 0)
                        quote = pos.get_quote_currency()
                        if quote in ("USD", "USDC", "USDT"):
                            unrealized_pnl_usd += pos_unrealized
                        elif quote == "BTC":
                            unrealized_pnl_btc += pos_unrealized

            portfolio = {
                "total_btc_value": total_btc,
                "total_usd_value": total_usd
            }
        elif account.type == "cex":
            portfolio = await get_cex_portfolio(account, db, get_coinbase_for_account)

            # Extract portions from balance breakdown
            breakdown = portfolio.get("balance_breakdown", {})
            usd_portion_usd = (
                breakdown.get("usd", {}).get("total", 0.0)
                + breakdown.get("usdc", {}).get("total", 0.0)
            )
            btc_portion_btc = breakdown.get("btc", {}).get("total", 0.0)

            # Compute unrealized PnL from open positions
            pos_result = await db.execute(
                select(Position).where(
                    Position.account_id == account.id,
                    Position.status == "open"
                )
            )
            cb_client = await get_exchange_client_for_account(db, account.id, session_maker=session_maker)
            open_positions = pos_result.scalars().all()

            # Parallel price fetch: dedupe product_ids, gather all at once
            if cb_client:
                price_map = await _fetch_position_prices(
                    cb_client, [p for p in open_positions if p.total_base_acquired and p.total_base_acquired > 0]
                )
            else:
                price_map = {}

            for pos in open_positions:
                if pos.total_base_acquired and pos.total_base_acquired > 0:
                    price = price_map.get(pos.product_id)
                    if price:
                        pos_unrealized = (
                            pos.total_base_acquired * price
                            - (pos.total_quote_spent or 0)
                        )
                        quote = pos.get_quote_currency()
                        if quote in ("USD", "USDC", "USDT"):
                            unrealized_pnl_usd += pos_unrealized
                        elif quote == "BTC":
                            unrealized_pnl_btc += pos_unrealized

            # Fetch BTC price
            if cb_client:
                try:
                    btc_usd_price = await cb_client.get_current_price("BTC-USD")
                except Exception:
                    logger.debug(
                        "Snapshot: BTC price fetch failed for account %s; proceeding without it",
                        account.id, exc_info=True,
                    )
        elif account.type == "dex":
            portfolio = await get_dex_portfolio(account, db, get_coinbase_for_account)
            # DEX: portions not applicable
        else:
            logger.error(f"Unknown account type: {account.type}")
            return False

        # Extract totals from portfolio
        total_btc = portfolio.get("total_btc_value", 0.0)
        total_usd = portfolio.get("total_usd_value", 0.0)

        # Create snapshot with today's date (00:00:00)
        snapshot_date = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)

        # Append-only vintages (Phase 0): every capture INSERTs a new row and
        # never updates an existing one, so an earlier same-day vintage stays
        # auditable after a later re-capture (the S7 Friday-again defect).
        # Readers resolve a date to its latest-created row.
        snapshot = AccountValueSnapshot(
            account_id=account.id,
            user_id=account.user_id,
            snapshot_date=snapshot_date,
            total_value_btc=total_btc,
            total_value_usd=total_usd,
            usd_portion_usd=usd_portion_usd,
            btc_portion_btc=btc_portion_btc,
            unrealized_pnl_usd=unrealized_pnl_usd,
            unrealized_pnl_btc=unrealized_pnl_btc,
            btc_usd_price=btc_usd_price,
        )
        db.add(snapshot)
        logger.info(f"Created snapshot for account {account.id}: {total_btc:.8f} BTC / ${total_usd:.2f} USD")

        await db.commit()
        return True

    except Exception as e:
        logger.error(f"Failed to capture snapshot for account {account.id}: {e}")
        await db.rollback()
        return False


async def capture_all_account_snapshots(db: AsyncSession, user_id: int, session_maker=None) -> Dict[str, Any]:
    """
    Capture snapshots for all active accounts belonging to a user.

    Args:
        db: Database session
        user_id: User ID

    Returns:
        Dict with success count and errors
    """
    result = await db.execute(
        select(Account.id, Account.name, Account).where(
            Account.user_id == user_id,
            Account.is_active.is_(True)
        )
    )
    account_tuples = result.all()

    success_count = 0
    errors = []

    for account_id, account_name, account in account_tuples:
        try:
            success = await capture_account_snapshot(db, account, session_maker=session_maker)
            if success:
                success_count += 1
            else:
                errors.append(f"Account {account_id} ({account_name}): Snapshot failed")
        except Exception as e:
            errors.append(f"Account {account_id} ({account_name}): {str(e)}")

    # After all account snapshots, capture goal progress snapshots
    if success_count > 0:
        try:
            from app.services.goal_snapshot_service import capture_goal_snapshots
            goal_count = await capture_goal_snapshots(db, user_id)
            if goal_count > 0:
                await db.commit()
                logger.info(f"Captured {goal_count} goal progress snapshots for user {user_id}")
        except Exception as e:
            logger.error(f"Failed to capture goal snapshots for user {user_id}: {e}")

    return {
        "success_count": success_count,
        "total_accounts": len(account_tuples),
        "errors": errors
    }


async def get_account_value_history(
    db: AsyncSession,
    user_id: int,
    days: int = 365,
    include_paper_trading: bool = False,
    account_id: Optional[int] = None
) -> List[Dict[str, Any]]:
    """
    Get account value history for a user.

    If account_id is provided, returns snapshots for that specific account only.
    Otherwise, returns aggregated snapshots across all user accounts.

    Args:
        db: Database session
        user_id: User ID
        days: Number of days to fetch (default 365)
        include_paper_trading: Whether to include paper trading accounts (default False)
        account_id: Optional specific account ID to filter by

    Returns:
        List of daily snapshots with values (aggregated if account_id is None)
    """
    cutoff_date = utcnow() - timedelta(days=days)

    if account_id is not None:
        # Single account mode - return snapshots for specific account only.
        # Append-only vintages: one row per date — the latest-created capture
        # for that date (max id per snapshot_date).
        latest_ids = (
            select(func.max(AccountValueSnapshot.id))
            .where(
                AccountValueSnapshot.user_id == user_id,
                AccountValueSnapshot.account_id == account_id,
                AccountValueSnapshot.snapshot_date >= cutoff_date
            )
            .group_by(AccountValueSnapshot.snapshot_date)
        )
        query = (
            select(
                AccountValueSnapshot.snapshot_date,
                AccountValueSnapshot.total_value_btc.label("total_btc"),
                AccountValueSnapshot.total_value_usd.label("total_usd"),
                AccountValueSnapshot.usd_portion_usd.label("usd_portion"),
                AccountValueSnapshot.btc_portion_btc.label("btc_portion"),
            )
            .where(AccountValueSnapshot.id.in_(latest_ids))
            .order_by(AccountValueSnapshot.snapshot_date)
        )
    else:
        # Aggregated mode - sum across user's accounts
        # Exclude paper trading accounts by default (virtual money shouldn't mix with real)
        query = (
            select(
                AccountValueSnapshot.snapshot_date,
                func.sum(AccountValueSnapshot.total_value_btc).label("total_btc"),
                func.sum(AccountValueSnapshot.total_value_usd).label("total_usd"),
                func.sum(AccountValueSnapshot.usd_portion_usd).label("usd_portion"),
                func.sum(AccountValueSnapshot.btc_portion_btc).label("btc_portion"),
            )
            .join(Account, AccountValueSnapshot.account_id == Account.id)
            .where(
                AccountValueSnapshot.user_id == user_id,
                AccountValueSnapshot.snapshot_date >= cutoff_date
            )
        )

        # Filter out paper trading accounts unless explicitly requested
        if not include_paper_trading:
            query = query.where(Account.is_paper_trading.is_(False))

        # Append-only vintages: sum only the latest-created capture per
        # (account, date), so a same-day re-capture replaces — never adds to —
        # that date's aggregated value.
        latest_ids = (
            select(func.max(AccountValueSnapshot.id))
            .join(Account, AccountValueSnapshot.account_id == Account.id)
            .where(
                AccountValueSnapshot.user_id == user_id,
                AccountValueSnapshot.snapshot_date >= cutoff_date
            )
        )
        if not include_paper_trading:
            latest_ids = latest_ids.where(Account.is_paper_trading.is_(False))
        latest_ids = latest_ids.group_by(
            AccountValueSnapshot.account_id, AccountValueSnapshot.snapshot_date
        )
        query = query.where(AccountValueSnapshot.id.in_(latest_ids))

        query = query.group_by(AccountValueSnapshot.snapshot_date).order_by(AccountValueSnapshot.snapshot_date)

    result = await db.execute(query)

    snapshots = []
    for row in result:
        snapshots.append({
            "date": row.snapshot_date.strftime("%Y-%m-%d"),
            "timestamp": row.snapshot_date.isoformat(),
            "total_value_btc": float(row.total_btc),
            "total_value_usd": float(row.total_usd),
            "usd_portion_usd": float(row.usd_portion) if row.usd_portion is not None else None,
            "btc_portion_btc": float(row.btc_portion) if row.btc_portion is not None else None,
        })

    return snapshots


async def get_latest_snapshot(db: AsyncSession, user_id: int, include_paper_trading: bool = False) -> Dict[str, Any]:
    """
    Get the most recent aggregated snapshot for a user.

    Args:
        db: Database session
        user_id: User ID
        include_paper_trading: Whether to include paper trading accounts (default False)

    Returns:
        Latest snapshot data or empty dict if none found
    """
    # Append-only vintages: the latest overall vintage is the latest-created
    # capture per account on the most recent snapshot date — sum those rows
    # only, so same-day re-captures never double-count.
    max_date = (
        select(func.max(AccountValueSnapshot.snapshot_date))
        .join(Account, AccountValueSnapshot.account_id == Account.id)
        .where(AccountValueSnapshot.user_id == user_id)
    )
    if not include_paper_trading:
        max_date = max_date.where(Account.is_paper_trading.is_(False))

    latest_ids = (
        select(func.max(AccountValueSnapshot.id))
        .join(Account, AccountValueSnapshot.account_id == Account.id)
        .where(
            AccountValueSnapshot.user_id == user_id,
            AccountValueSnapshot.snapshot_date == max_date.scalar_subquery(),
        )
    )
    if not include_paper_trading:
        latest_ids = latest_ids.where(Account.is_paper_trading.is_(False))
    latest_ids = latest_ids.group_by(AccountValueSnapshot.account_id)

    query = (
        select(
            AccountValueSnapshot.snapshot_date,
            func.sum(AccountValueSnapshot.total_value_btc).label("total_btc"),
            func.sum(AccountValueSnapshot.total_value_usd).label("total_usd")
        )
        .join(Account, AccountValueSnapshot.account_id == Account.id)
        .where(AccountValueSnapshot.id.in_(latest_ids))
    )

    query = (
        query.group_by(AccountValueSnapshot.snapshot_date)
        .order_by(AccountValueSnapshot.snapshot_date.desc())
        .limit(1)
    )

    result = await db.execute(query)

    row = result.first()
    if not row:
        return {}

    return {
        "date": row.snapshot_date.strftime("%Y-%m-%d"),
        "timestamp": row.snapshot_date.isoformat(),
        "total_value_btc": float(row.total_btc),
        "total_value_usd": float(row.total_usd)
    }


async def get_daily_activity(
    db: AsyncSession,
    user_id: int,
    days: int = 365,
    include_paper_trading: bool = False,
    account_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Aggregate closed positions and transfers by (date, line, category)
    for chart activity markers.

    Categories: trade_win, trade_loss, deposit, withdrawal
    Lines: "btc" for BTC-pair trades/BTC transfers, "usd" for everything else

    Returns flat list of aggregated records sorted by date.
    """
    cutoff = utcnow() - timedelta(days=days)

    # Bound activity to when tracking started — the earliest account-value snapshot
    # in scope. After an account reset the snapshot history restarts, so without this
    # the chart would surface pre-reset deposits/withdrawals/trades that predate the
    # fresh tracking window (e.g. months-old fiat deposits and card spends crammed
    # onto a 2-day post-reset chart). If no snapshots exist yet (tracking hasn't
    # started), fall back to the rolling `days` window unchanged.
    snap_filters = [AccountValueSnapshot.user_id == user_id]
    if account_id is not None:
        snap_filters.append(AccountValueSnapshot.account_id == account_id)
    if not include_paper_trading:
        snap_filters.append(
            AccountValueSnapshot.account_id.in_(
                select(Account.id).where(
                    Account.user_id == user_id,
                    Account.is_paper_trading.is_(False),
                )
            )
        )
    tracking_start = await db.scalar(
        select(func.min(AccountValueSnapshot.snapshot_date)).where(and_(*snap_filters))
    )
    if tracking_start and tracking_start > cutoff:
        cutoff = tracking_start

    # --- Closed positions ---
    pos_filters = [
        Position.user_id == user_id,
        Position.status == "closed",
        Position.closed_at >= cutoff,
    ]
    if account_id is not None:
        pos_filters.append(Position.account_id == account_id)
    if not include_paper_trading:
        pos_filters.append(
            Position.account_id.in_(
                select(Account.id).where(
                    Account.user_id == user_id,
                    Account.is_paper_trading.is_(False),
                )
            )
        )

    # --- Transfers filter ---
    xfer_filters = [
        AccountTransfer.user_id == user_id,
        AccountTransfer.occurred_at >= cutoff,
    ]
    if account_id is not None:
        xfer_filters.append(AccountTransfer.account_id == account_id)

    # Aggregate in SQL (GROUP BY date/line/category) instead of hydrating every
    # closed position and transfer into Python. The date is truncated with
    # substr(cast(ts AS str), 1, 10) — "YYYY-MM-DD" on both SQLite (dev) and
    # Postgres (prod), which emit ISO date-first text — so no dialect-specific
    # date function is needed. Positions and transfers use disjoint categories
    # (trade_win/trade_loss vs deposit/withdrawal), so their grouped rows never
    # share a (date, line, category) key and can simply be concatenated.
    def _date_str(col):
        return func.substr(cast(col, String), 1, 10)

    # Positions: a BTC quote means the pair ends in "-BTC"; win/loss and the
    # micro-trade filter key off profit_usd (matching get_quote_currency + the
    # old Python), while the recorded amount uses profit_quote for BTC pairs.
    pos_is_btc = Position.product_id.like("%-BTC")
    pos_line = case((pos_is_btc, "btc"), else_="usd")
    pos_amount = case(
        (pos_is_btc, func.coalesce(Position.profit_quote, 0.0)),
        else_=func.coalesce(Position.profit_usd, 0.0),
    )
    pos_category = case((Position.profit_usd > 0, "trade_win"), else_="trade_loss")
    pos_date = _date_str(Position.closed_at)
    pos_rows = (await db.execute(
        select(
            pos_date,
            pos_line,
            pos_category,
            func.sum(pos_amount),
            func.count(),
        )
        .where(and_(*pos_filters, func.abs(func.coalesce(Position.profit_usd, 0.0)) >= 0.01))
        .group_by(pos_date, pos_line, pos_category)
    )).all()

    # Transfers: BTC line only when the currency is BTC AND it isn't a card spend
    # (card spends are BTC-denominated but are really USD purchases → USD line).
    xfer_is_btc = and_(
        func.upper(AccountTransfer.currency) == "BTC",
        func.coalesce(AccountTransfer.original_type, "") != "cardspend",
    )
    xfer_line = case((xfer_is_btc, "btc"), else_="usd")
    xfer_amount = case(
        (xfer_is_btc, func.coalesce(AccountTransfer.amount, 0.0)),
        else_=func.coalesce(AccountTransfer.amount_usd, 0.0),
    )
    xfer_date = _date_str(AccountTransfer.occurred_at)
    xfer_rows = (await db.execute(
        select(
            xfer_date,
            xfer_line,
            AccountTransfer.transfer_type,
            func.sum(xfer_amount),
            func.count(),
        )
        # Skip micro-transfers (e.g. staking rewards < $1) — they clutter the chart.
        .where(and_(*xfer_filters, func.coalesce(AccountTransfer.amount_usd, 0.0) >= 1.0))
        .group_by(xfer_date, xfer_line, AccountTransfer.transfer_type)
    )).all()

    # --- Build sorted result (round per line: 8 dp for BTC, 2 for USD) ---
    result = []
    for date_str, line, category, amount, count in list(pos_rows) + list(xfer_rows):
        result.append({
            "date": date_str,
            "line": line,
            "category": category,
            "amount": round(float(amount or 0.0), 8 if line == "btc" else 2),
            "count": int(count or 0),
        })

    result.sort(key=lambda r: r["date"])
    return result


async def run_account_snapshot_once(session_maker=None):
    """Capture daily account value snapshots for all active users. Called by APScheduler."""
    from sqlalchemy import select
    from app.database import async_session_maker as _default_sm
    from app.models import User

    sm = session_maker or _default_sm
    try:
        async with sm() as db:
            result = await db.execute(select(User).where(User.is_active.is_(True)))
            users = result.scalars().all()

            for user in users:
                try:
                    logger.info(f"Capturing account snapshots for user {user.id}")
                    res = await capture_all_account_snapshots(db, user.id, session_maker=sm)
                    logger.info(
                        f"User {user.id}: {res['success_count']}/"
                        f"{res['total_accounts']} snapshots captured"
                    )
                    if res['errors']:
                        for error in res['errors']:
                            logger.warning(f"Snapshot error: {error}")
                except asyncio.CancelledError:
                    raise  # propagate immediately (shutdown) — outer handler logs it quietly
                except Exception as e:
                    logger.error(f"Failed to capture snapshots for user {user.id}: {e}")
    except asyncio.CancelledError:
        # Job cancelled mid-run (typically app shutdown interrupting a retry
        # backoff). Not a failure — return quietly instead of surfacing a
        # scary traceback through APScheduler's executor.
        logger.debug("Account snapshot job cancelled (shutdown)")
    except Exception as e:
        logger.error(f"Error in account snapshot capture: {e}")
