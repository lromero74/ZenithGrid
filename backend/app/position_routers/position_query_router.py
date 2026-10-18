"""
Position Query Router

Handles position listing, details, trades, AI logs, and P&L timeseries.
"""

import logging
from app.utils.timeutil import utcnow
from collections import defaultdict
from datetime import datetime, timedelta
import time
from typing import Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy import case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Account, AIBotLog, AIOpinionLog, BlacklistedCoin, Bot, PendingOrder, Position, Trade, User
from app.auth.dependencies import get_current_user, get_current_user_cached
from app.services.account.account_access import accessible_account_ids, manager_account_ids, wealth_account_ids
from app.services.soft_block_service import (
    SOFT_BLOCK_WINDOW_DAYS,
    get_pair_rankings,
    get_soft_block_config,
    get_soft_blocked_pairs,
    set_soft_block_config,
)
from app.services.portfolio_aggregate_service import get_account_balances
from app.schemas import AIBotLogResponse, AIOpinionLogResponse, PositionResponse, TradeResponse
from app.position_routers.schemas import SoftBlockConfigRequest
from app.schemas.position import ExitProgress, LimitOrderDetails, PendingOrderSummary
from app.services.pnl_service import resolve_btc_usd_price
from app.trading_engine.chunked_exit import get_exit_progress as _chunked_exit_progress

logger = logging.getLogger(__name__)
router = APIRouter()

POSITIONS_SUMMARY_CACHE_TTL_SECONDS = 20.0
_positions_summary_cache: Dict[tuple[int, int], tuple[float, dict]] = {}


def _get_page_summary_cache_key(user_id: int, account_id: int) -> tuple[int, int]:
    return user_id, account_id


def clear_positions_summary_cache() -> None:
    _positions_summary_cache.clear()


LIST_SAFE_STRATEGY_CONFIG_KEYS = {
    "take_profit_percentage",
    "take_profit_percent",
    "min_profit_percentage",
    "price_deviation",
    "safety_order_step_scale",
    "max_safety_orders",
    "grace_safety_orders",
    "dca_target_reference",
    "base_order_size",
    "trailing_take_profit",
    "trailing_tp_deviation",
    "stop_loss_enabled",
    "stop_loss_percentage",
}

OPEN_LIST_UNUSED_OPTIONAL_FIELDS = (
    "account_id",
    "user_attempt_number",
    "sell_price",
    "total_quote_received",
    "profit_quote",
    "btc_usd_price_at_close",
    "profit_usd",
    "limit_close_order_id",
)


def _trim_strategy_snapshot_for_list(strategy_config_snapshot: Optional[dict]) -> Optional[dict]:
    """Keep only the strategy config fields used by the hot open-positions UI."""
    if not isinstance(strategy_config_snapshot, dict):
        return strategy_config_snapshot

    return {
        key: value
        for key, value in strategy_config_snapshot.items()
        if key in LIST_SAFE_STRATEGY_CONFIG_KEYS
    }


def _trim_open_list_optional_fields(pos_response: PositionResponse) -> None:
    """Clear optional fields the open-positions list view never reads."""
    for field_name in OPEN_LIST_UNUSED_OPTIONAL_FIELDS:
        setattr(pos_response, field_name, None)


@router.get("/", response_model=List[PositionResponse])
async def get_positions(
    response: Response,
    status: Optional[str] = None,
    limit: int = Query(500, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    account_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
    # Hot poll (10s): read-only cached identity; writes stay on the live dep.
    current_user: User = Depends(get_current_user_cached),
):
    """Get positions with optional status and account_id filters."""
    # Prevent browser HTTP caching of position data (force fresh data on every request)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"

    # Unpinned list = owned accounts only (shared membership is not "my deals").
    # Pinned account_id may be a shared account the user is viewing.
    try:
        scope_ids = await wealth_account_ids(db, current_user.id, account_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access to this account is not permitted")
    if not scope_ids:
        return []

    query = _build_positions_list_query(scope_ids, status, limit, offset)
    result = await db.execute(query)
    position_rows = result.all()
    positions = [row[0] for row in position_rows]
    if not positions:
        return []

    maps = await _load_position_enrichment_maps(db, current_user.id, positions, position_rows)

    return [
        _assemble_position_response(pos, status, maps)
        for pos in positions
    ]


def _build_positions_list_query(scope_ids, status: Optional[str], limit: int, offset: int):
    """Positions list query with per-row enrichment scalar subqueries."""
    trade_count = (
        select(func.count(Trade.id))
        .where(Trade.position_id == Position.id)
        .correlate(Position)
        .scalar_subquery()
    )
    safety_orders_deployed = (
        select(func.coalesce(func.sum(Trade.dca_levels), 0))
        .where(Trade.position_id == Position.id, Trade.trade_type == "dca")
        .correlate(Position)
        .scalar_subquery()
    )
    first_buy_price = (
        select(Trade.price)
        .where(Trade.position_id == Position.id, Trade.side == "buy")
        .order_by(Trade.timestamp.asc(), Trade.id.asc())
        .limit(1)
        .correlate(Position)
        .scalar_subquery()
    )
    last_buy_price = (
        select(Trade.price)
        .where(Trade.position_id == Position.id, Trade.side == "buy")
        .order_by(Trade.timestamp.desc(), Trade.id.desc())
        .limit(1)
        .correlate(Position)
        .scalar_subquery()
    )
    first_buy_quote_amount = (
        select(Trade.quote_amount)
        .where(Trade.position_id == Position.id, Trade.side == "buy")
        .order_by(Trade.timestamp.asc(), Trade.id.asc())
        .limit(1)
        .correlate(Position)
        .scalar_subquery()
    )
    pending_order_count = (
        select(func.count(PendingOrder.id))
        .where(
            PendingOrder.position_id == Position.id,
            PendingOrder.status.in_(("pending", "partially_filled")),
        )
        .correlate(Position)
        .scalar_subquery()
    )
    query = select(
        Position,
        trade_count.label("trade_count"),
        safety_orders_deployed.label("safety_orders_deployed"),
        first_buy_price.label("first_buy_price"),
        last_buy_price.label("last_buy_price"),
        first_buy_quote_amount.label("first_buy_quote_amount"),
        pending_order_count.label("pending_order_count"),
    ).where(Position.account_id.in_(scope_ids))

    if status:
        query = query.where(Position.status == status)
        if status == "closed":
            return query.order_by(desc(Position.closed_at)).offset(offset).limit(limit)
    return query.order_by(desc(Position.opened_at)).offset(offset).limit(limit)


async def _load_position_enrichment_maps(db, user_id: int, positions, position_rows) -> dict:
    """Bulk-load the per-position enrichment lookups for the list response."""
    base_symbols = {pos.product_id.split("-")[0] for pos in positions if pos.product_id}

    # Fetch blacklisted coins: global entries + current user's overrides
    from sqlalchemy import or_
    blacklist_query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol.in_(base_symbols),
        or_(
            BlacklistedCoin.user_id.is_(None),
            BlacklistedCoin.user_id == user_id,
        )
    )
    blacklist_result = await db.execute(blacklist_query)
    blacklisted_coins = blacklist_result.scalars().all()
    # Blacklist rows are exchange-scoped: resolve per account exchange with the
    # one authoritative precedence (user override > stamped > global).
    from app.services.coin_category_filter import resolve_blacklist_entries

    account_ids = {pos.account_id for pos in positions if pos.account_id is not None}
    exchange_by_account = {}
    if account_ids:
        rows = await db.execute(select(Account.id, Account.exchange).where(Account.id.in_(account_ids)))
        exchange_by_account = {
            acc_id: ((name or "").strip().lower() or "coinbase") for acc_id, name in rows.all()
        }
    blacklist_by_exchange = {
        exchange: {sym: row.reason for sym, row in resolve_blacklist_entries(blacklisted_coins, exchange).items()}
        for exchange in set(exchange_by_account.values()) | {"coinbase"}
    }

    trade_count_map = {
        row[0].id: row.trade_count
        for row in position_rows
    }

    # Safety orders DEPLOYED = sum of dca_levels over DCA trades (a cascade fills
    # several SO levels in one trade), not the number of DCA trade rows. Covers
    # both long (buy) and short (sell) DCA trades.
    so_deployed_map = {
        row[0].id: int(row.safety_orders_deployed or 0)
        for row in position_rows
    }
    buy_price_map = {
        row[0].id: (row.first_buy_price, row.last_buy_price, row.first_buy_quote_amount)
        for row in position_rows
    }
    pending_count_map = {
        row[0].id: row.pending_order_count
        for row in position_rows
    }

    # Live limit orders (entry/safety/exit) per position, for the partial-fill UI.
    pending_orders_map = {}
    position_ids = [pos.id for pos in positions]
    if position_ids:
        pending_rows = await db.execute(
            select(PendingOrder).where(
                PendingOrder.position_id.in_(position_ids),
                PendingOrder.status.in_(("pending", "partially_filled")),
            ).order_by(PendingOrder.id)  # deterministic live_orders order
        )
        for po in pending_rows.scalars().all():
            pending_orders_map.setdefault(po.position_id, []).append(po)

    limit_order_ids = [
        pos.limit_close_order_id
        for pos in positions
        if pos.closing_via_limit and pos.limit_close_order_id
    ]
    limit_order_map = {}
    if limit_order_ids:
        limit_order_result = await db.execute(
            select(PendingOrder).where(PendingOrder.order_id.in_(limit_order_ids))
        )
        limit_order_map = {
            order.order_id: order
            for order in limit_order_result.scalars().all()
        }

    # Pre-load bots for open positions (needed for computed_max_budget)
    open_bot_ids = {
        pos.bot_id
        for pos in positions
        if pos.bot_id and pos.status == "open" and not pos.strategy_config_snapshot
    }
    bots_map = {}
    if open_bot_ids:
        bots_result = await db.execute(select(Bot).where(Bot.id.in_(open_bot_ids)))
        bots_map = {b.id: b for b in bots_result.scalars().all()}

    atr_by_position = await _load_atr_by_position(positions, exchange_by_account, bots_map)

    return {
        "atr_by_position": atr_by_position,
        "blacklist_by_exchange": blacklist_by_exchange,
        "exchange_by_account": exchange_by_account,
        "trade_count": trade_count_map,
        "so_deployed": so_deployed_map,
        "buy_price": buy_price_map,
        "pending_count": pending_count_map,
        "pending_orders": pending_orders_map,
        "limit_orders": limit_order_map,
        "bots": bots_map,
    }


async def _load_atr_by_position(positions, exchange_by_account: dict, bots_map: dict) -> dict:
    """ATR(14) on each open Coinbase deal's own timeframe (None when not computable)."""
    from app.position_routers.helpers import live_strategy_config
    from app.services.position_atr import atr_timeframe, load_atr_14_map

    pair_by_position = {
        pos.id: (pos.product_id, atr_timeframe(live_strategy_config(pos, bots_map.get(pos.bot_id))))
        for pos in positions
        if pos.status == "open" and exchange_by_account.get(pos.account_id, "coinbase") == "coinbase"
    }
    if not pair_by_position:
        return {}
    from app.redis_client import get_redis

    atr_by_pair = await load_atr_14_map(await get_redis(), pair_by_position.values())
    return {pos_id: atr_by_pair.get(pair) for pos_id, pair in pair_by_position.items()}


def _assemble_position_response(pos, status: Optional[str], maps: dict) -> PositionResponse:
    """Build one PositionResponse from a Position row + enrichment maps."""
    from app.position_routers.helpers import compute_resize_budget, compute_tp_min_profit_price

    pos_response = PositionResponse.model_validate(pos)
    if status == "open":
        pos_response.strategy_config_snapshot = _trim_strategy_snapshot_for_list(
            pos_response.strategy_config_snapshot
        )
        _trim_open_list_optional_fields(pos_response)
    pos_response.trade_count = maps["trade_count"].get(pos.id, 0)
    pos_response.safety_orders_deployed = maps["so_deployed"].get(pos.id, 0)
    pos_response.pending_orders_count = maps["pending_count"].get(pos.id, 0)
    pos_response.live_orders = [
        PendingOrderSummary.from_pending(po) for po in maps["pending_orders"].get(pos.id, [])
    ]

    # Set first/last buy prices for DCA reference
    first_buy_price, last_buy_price, first_buy_quote_amount = maps["buy_price"].get(pos.id, (None, None, None))
    pos_response.first_buy_price = first_buy_price
    pos_response.last_buy_price = last_buy_price

    # Attach coin category from the account-exchange-scoped blacklist view.
    from app.services.coin_category_filter import category_from_reason

    base_symbol = pos.product_id.split("-")[0]  # "ETH-BTC" -> "ETH"
    exchange = maps["exchange_by_account"].get(pos.account_id, "coinbase")
    blacklist = maps["blacklist_by_exchange"].get(exchange, {})
    if base_symbol in blacklist:
        reason = blacklist[base_symbol]
        pos_response.is_blacklisted = True
        pos_response.blacklist_reason = reason
        pos_response.coin_category = category_from_reason(reason)

    # Compute resize budget for open positions
    if pos.status == "open":
        bot = maps["bots"].get(pos.bot_id) if pos.bot_id else None
        computed = compute_resize_budget(pos, bot, base_order_size=first_buy_quote_amount)
        if computed > 0:
            pos_response.computed_max_budget = computed
        pos_response.tp_min_profit_price = compute_tp_min_profit_price(pos, bot)
        pos_response.atr_14 = maps["atr_by_position"].get(pos.id)

    # If position is closing via limit, fetch order details (already loaded)
    if pos.closing_via_limit and pos.limit_close_order_id:
        limit_order = maps["limit_orders"].get(pos.limit_close_order_id)

        if limit_order:
            # remaining 0.0 means fully filled; only None means "not reported".
            base_amount = limit_order.base_amount or 0.0
            remaining = (
                limit_order.remaining_base_amount
                if limit_order.remaining_base_amount is not None else base_amount
            )
            filled_amount = base_amount - remaining
            fill_percentage = (filled_amount / base_amount * 100) if base_amount > 0 else 0

            pos_response.limit_order_details = LimitOrderDetails(
                limit_price=limit_order.limit_price,
                remaining_amount=remaining,
                filled_amount=filled_amount,
                fill_percentage=fill_percentage,
                fills=[],
                status=limit_order.status,
            )

    return pos_response


@router.get("/pnl-timeseries")
async def get_pnl_timeseries(
    account_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get P&L time series data for cumulative profit chart.

    Returns cumulative profit over time from closed positions.
    If account_id is provided, only returns data for that account.
    """
    # Get closed positions ordered by close date.
    # NB: .isnot(None) — not Python `is not None`, which evaluates at
    # construction time to the Column object's Python identity (always
    # True) and never reaches the SQL layer. Fixed in v2.166.6 per the
    # multiuser-security audit's Low finding.
    query = select(Position).where(
        Position.status == "closed",
        Position.closed_at.isnot(None),
        Position.profit_usd.isnot(None),
    )

    user_account_ids = await accessible_account_ids(db, current_user.id)
    if user_account_ids:
        query = query.where(Position.account_id.in_(user_account_ids))
    else:
        return {"summary": [], "by_day": [], "by_pair": [], "active_trades": 0, "most_profitable_bot": None}

    # Filter by account_id if provided (must be owned by user)
    if account_id is not None:
        query = query.where(Position.account_id == account_id)

    query = query.order_by(Position.closed_at)

    result = await db.execute(query)
    positions = result.scalars().all()

    if not positions:
        # No data yet
        return {"summary": [], "by_day": [], "by_pair": []}

    # Pre-fetch bot names for all positions to avoid N+1 queries
    bot_ids = list(set(pos.bot_id for pos in positions if pos.bot_id))
    bot_name_map: Dict[int, str] = {}
    if bot_ids:
        bots_query = select(Bot).where(Bot.id.in_(bot_ids))
        bots_result = await db.execute(bots_query)
        for bot in bots_result.scalars().all():
            bot_name_map[bot.id] = bot.name

    # Build cumulative P&L over time
    cumulative_pnl_usd = 0.0
    cumulative_pnl_btc = 0.0
    summary_data = []
    daily_pnl_usd: Dict[str, float] = defaultdict(float)
    daily_pnl_btc: Dict[str, float] = defaultdict(float)
    pair_pnl_usd: Dict[str, float] = defaultdict(float)
    pair_pnl_btc: Dict[str, float] = defaultdict(float)

    for pos in positions:
        profit_usd = pos.profit_usd or 0.0

        # Calculate profit_btc based on pair type
        if pos.product_id and "-BTC" in pos.product_id:
            # BTC pair: profit_quote IS the BTC profit
            profit_btc = pos.profit_quote or 0.0
        else:
            # USD/USDC/USDT pair: convert USD profit to BTC
            btc_price = resolve_btc_usd_price(pos)
            if btc_price > 0:
                profit_btc = profit_usd / btc_price
            else:
                profit_btc = 0.0

        cumulative_pnl_usd += profit_usd
        cumulative_pnl_btc += profit_btc

        # Add to summary timeline
        summary_data.append(
            {
                "timestamp": pos.closed_at.isoformat(),
                "date": pos.closed_at.strftime("%Y-%m-%d"),
                "cumulative_pnl_usd": round(cumulative_pnl_usd, 2),
                "cumulative_pnl_btc": round(cumulative_pnl_btc, 8),
                "profit_usd": round(profit_usd, 2),
                "profit_btc": round(profit_btc, 8),
                "product_id": pos.product_id,  # Include pair for frontend filtering
                "bot_id": pos.bot_id,  # Include bot_id for frontend filtering
                "bot_name": bot_name_map.get(pos.bot_id, "Unknown"),  # Include bot name for display
            }
        )

        # Aggregate by day
        day_key = pos.closed_at.date().isoformat()
        daily_pnl_usd[day_key] += profit_usd
        daily_pnl_btc[day_key] += profit_btc

        # Aggregate by pair
        pair_pnl_usd[pos.product_id] += profit_usd
        pair_pnl_btc[pos.product_id] += profit_btc

    # Convert daily P&L to cumulative
    by_day_data = []
    cumulative_usd = 0.0
    cumulative_btc = 0.0
    all_days = sorted(set(daily_pnl_usd.keys()) | set(daily_pnl_btc.keys()))
    for day in all_days:
        cumulative_usd += daily_pnl_usd[day]
        cumulative_btc += daily_pnl_btc[day]
        by_day_data.append({
            "date": day,
            "daily_pnl_usd": round(daily_pnl_usd[day], 2),
            "daily_pnl_btc": round(daily_pnl_btc[day], 8),
            "cumulative_pnl_usd": round(cumulative_usd, 2),
            "cumulative_pnl_btc": round(cumulative_btc, 8)
        })

    # Convert pair P&L to list
    all_pairs = sorted(set(pair_pnl_usd.keys()) | set(pair_pnl_btc.keys()))
    by_pair_data = [
        {
            "pair": pair,
            "total_pnl_usd": round(pair_pnl_usd[pair], 2),
            "total_pnl_btc": round(pair_pnl_btc[pair], 8)
        }
        for pair in all_pairs
    ]
    # Sort by USD profit (descending)
    by_pair_data.sort(key=lambda x: x["total_pnl_usd"], reverse=True)

    # Get active trades count (scoped to current user's accounts)
    active_count_query = select(func.count(Position.id)).where(
        Position.status == "open",
        Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
    )
    if account_id is not None:
        active_count_query = active_count_query.where(Position.account_id == account_id)
    active_count_result = await db.execute(active_count_query)
    active_trades = active_count_result.scalar() or 0

    # Calculate bot-level P&L from already-fetched positions
    bot_pnl_map: Dict[int, dict] = {}
    for pos in positions:
        if pos.bot_id:
            profit_usd = pos.profit_usd or 0.0

            # Calculate profit_btc based on pair type
            if pos.product_id and "-BTC" in pos.product_id:
                profit_btc = pos.profit_quote or 0.0
            else:
                btc_price = resolve_btc_usd_price(pos)
                profit_btc = profit_usd / btc_price if btc_price > 0 else 0.0

            if pos.bot_id not in bot_pnl_map:
                bot_pnl_map[pos.bot_id] = {"total_pnl_usd": 0.0, "total_pnl_btc": 0.0}
            bot_pnl_map[pos.bot_id]["total_pnl_usd"] += profit_usd
            bot_pnl_map[pos.bot_id]["total_pnl_btc"] += profit_btc

    most_profitable_bot = None
    if bot_pnl_map:
        # Find bot with highest USD profit
        top_bot_id = max(bot_pnl_map.keys(), key=lambda k: bot_pnl_map[k]["total_pnl_usd"])
        top_bot_data = bot_pnl_map[top_bot_id]

        # Get bot name
        if top_bot_id in bot_name_map:
            most_profitable_bot = {
                "bot_id": top_bot_id,
                "bot_name": bot_name_map[top_bot_id],
                "total_pnl_usd": round(top_bot_data["total_pnl_usd"], 2),
                "total_pnl_btc": round(top_bot_data["total_pnl_btc"], 8)
            }

    return {
        "summary": summary_data,
        "by_day": by_day_data,
        "by_pair": by_pair_data,
        "active_trades": active_trades,
        "most_profitable_bot": most_profitable_bot,
    }


@router.get("/completed/stats")
async def get_completed_trades_stats(
    account_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get completed trades profit statistics.

    Returns statistics for closed positions including:
    - Total profit (BTC and USD)
    - Win rate
    - Total completed trades count
    - Average profit per trade
    """
    empty_stats = {
        "total_profit_btc": 0.0,
        "total_profit_usd": 0.0,
        "win_rate": 0.0,
        "total_trades": 0,
        "winning_trades": 0,
        "losing_trades": 0,
        "average_profit_usd": 0.0,
    }

    # Unpinned P&L stats = owned only; pin may be shared account being viewed.
    try:
        scope_ids = await wealth_account_ids(db, current_user.id, account_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access to this account is not permitted")
    if not scope_ids:
        return empty_stats

    # Build conditions for closed positions — exclude manual closes from win rate stats
    conditions = [
        Position.status == "closed",
        Position.account_id.in_(scope_ids),
        or_(Position.exit_reason.is_(None), Position.exit_reason != "manual"),
    ]

    # Use SQL aggregation instead of materializing all rows
    # BTC profit: profit_quote for BTC pairs, profit_usd/btc_usd_price_at_close for others
    btc_profit_expr = func.coalesce(func.sum(
        case(
            (Position.product_id.like('%-BTC'), Position.profit_quote),
            else_=case(
                (Position.btc_usd_price_at_close > 0,
                 Position.profit_usd / Position.btc_usd_price_at_close),
                else_=0.0,
            ),
        )
    ), 0.0)

    agg_query = select(
        func.count(Position.id),
        func.coalesce(func.sum(Position.profit_usd), 0.0),
        func.count(case((Position.profit_usd > 0, 1))),
        func.count(case((Position.profit_usd < 0, 1))),
        btc_profit_expr,
    ).where(*conditions)

    result = await db.execute(agg_query)
    row = result.one()
    total_trades, total_profit_usd, winning_trades, losing_trades, total_profit_btc = row

    if total_trades == 0:
        return empty_stats

    win_rate = (winning_trades / total_trades * 100)
    average_profit_usd = total_profit_usd / total_trades

    return {
        "total_profit_btc": round(float(total_profit_btc), 8),
        "total_profit_usd": round(float(total_profit_usd), 2),
        "win_rate": round(win_rate, 2),
        "total_trades": total_trades,
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "average_profit_usd": round(average_profit_usd, 2),
    }


@router.get("/realized-pnl")
async def get_realized_pnl(
    account_id: Optional[int] = None,
    by_pair: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Get realized PnL for multiple time periods.

    Returns realized profit/loss for positions closed:
    - Today (since midnight UTC)
    - Yesterday (previous day)
    - Last week (previous calendar week, Monday to Sunday)
    - Last month (previous calendar month)
    - Last quarter (previous calendar quarter)
    - Last year (previous calendar year)
    - WTD (week to date - since Monday of current week)
    - MTD (month to date - since 1st of current month)
    - QTD (quarter to date - since 1st of current quarter)
    - YTD (year to date - since January 1st of current year)
    """
    now = utcnow()
    # Pre-compute all period boundaries
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_yesterday = start_of_today - timedelta(days=1)
    end_of_yesterday = start_of_today - timedelta(microseconds=1)
    days_since_monday = now.weekday()
    start_of_this_week = (now - timedelta(days=days_since_monday)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_last_week = start_of_this_week - timedelta(days=7)
    end_of_last_week = start_of_this_week - timedelta(microseconds=1)
    first_of_current_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_day_of_prev_month = first_of_current_month - timedelta(days=1)
    start_of_last_month = last_day_of_prev_month.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end_of_last_month = last_day_of_prev_month.replace(hour=23, minute=59, second=59, microsecond=999999)
    start_of_month = first_of_current_month
    start_of_wtd = start_of_this_week
    current_quarter = (now.month - 1) // 3 + 1
    start_month_of_quarter = (current_quarter - 1) * 3 + 1
    start_of_quarter = now.replace(month=start_month_of_quarter, day=1, hour=0, minute=0, second=0, microsecond=0)
    previous_quarter = current_quarter - 1 if current_quarter > 1 else 4
    previous_quarter_year = now.year if current_quarter > 1 else now.year - 1
    start_month_of_prev_quarter = (previous_quarter - 1) * 3 + 1
    start_of_last_quarter = datetime(previous_quarter_year, start_month_of_prev_quarter, 1, 0, 0, 0)
    end_of_last_quarter = start_of_quarter - timedelta(microseconds=1)
    start_of_last_year = datetime(now.year - 1, 1, 1, 0, 0, 0)
    end_of_last_year = datetime(now.year - 1, 12, 31, 23, 59, 59, 999999)
    start_of_year = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)

    periods = [
        'daily', 'yesterday', 'last_week', 'last_month', 'last_quarter',
        'last_year', 'wtd', 'mtd', 'qtd', 'ytd', 'alltime']

    try:
        scope_ids = await wealth_account_ids(db, current_user.id, account_id)
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access to this account is not permitted")
    if by_pair:
        if account_id is None:
            raise HTTPException(status_code=400, detail="account_id is required with by_pair=1")
        rankings = await get_pair_rankings(db, account_id)
        blocked = await get_soft_blocked_pairs(db, account_id)
        cfg = await get_soft_block_config(db, account_id)
        pairs = [
            {
                "product_id": row["product_id"],
                "pnl_usd": round(float(row["pnl_usd"] or 0.0), 2),
                "rank": row["rank"],
                "blocked": row["product_id"] in blocked,
            }
            for row in rankings
        ]
        return {
            "account_id": account_id,
            "enabled": bool(cfg.enabled) if cfg else False,
            "n": int(cfg.n) if cfg else 0,
            "window_days": SOFT_BLOCK_WINDOW_DAYS,
            "pairs": pairs,
        }
    if not scope_ids:
        empty = {}
        for p in periods:
            empty[f"{p}_profit_btc"] = 0.0
            empty[f"{p}_profit_usd"] = 0.0
            empty[f"{p}_profit_by_quote"] = {}
        return empty

    base_where = [
        Position.status == "closed",
        Position.closed_at.isnot(None),
        Position.account_id.in_(scope_ids),
    ]

    period_bounds = {
        "daily": (start_of_today, None),
        "yesterday": (start_of_yesterday, end_of_yesterday),
        "last_week": (start_of_last_week, end_of_last_week),
        "last_month": (start_of_last_month, end_of_last_month),
        "last_quarter": (start_of_last_quarter, end_of_last_quarter),
        "last_year": (start_of_last_year, end_of_last_year),
        "wtd": (start_of_wtd, None),
        "mtd": (start_of_month, None),
        "qtd": (start_of_quarter, None),
        "ytd": (start_of_year, None),
        "alltime": (None, None),
    }

    # One grouped SQL query returns one row per product rather than one row per
    # closed position. Both USD totals and native quote totals are aggregated in
    # the database; Python only maps the small product result set into currencies.
    usd_value = func.coalesce(Position.profit_usd, 0.0)
    stable_quote = or_(
        Position.product_id.like('%-USD'),
        Position.product_id.like('%-USDC'),
        Position.product_id.like('%-USDT'),
    )
    quote_value = func.coalesce(
        Position.profit_quote,
        case((stable_quote, usd_value), else_=0.0),
        0.0,
    )
    aggregate_columns = [Position.product_id.label("product_id")]
    for period_name, (start, end) in period_bounds.items():
        if start is None:
            aggregate_columns.extend([
                func.coalesce(func.sum(usd_value), 0.0).label(f"{period_name}_usd"),
                func.coalesce(func.sum(quote_value), 0.0).label(f"{period_name}_quote"),
            ])
            continue
        condition = Position.closed_at >= start if end is None else Position.closed_at.between(start, end)
        aggregate_columns.extend([
            func.coalesce(func.sum(case((condition, usd_value), else_=0.0)), 0.0).label(f"{period_name}_usd"),
            func.coalesce(func.sum(case((condition, quote_value), else_=0.0)), 0.0).label(f"{period_name}_quote"),
        ])

    grouped_result = await db.execute(
        select(*aggregate_columns).where(*base_where).group_by(Position.product_id)
    )
    grouped_rows = grouped_result.mappings().all()

    usd_map = {p: 0.0 for p in periods}
    by_quote = {p: {} for p in periods}
    for row in grouped_rows:
        product_id = row["product_id"]
        quote_currency = product_id.split('-')[1] if product_id and '-' in product_id else 'BTC'
        for period_name in periods:
            usd_map[period_name] += float(row[f"{period_name}_usd"] or 0.0)
            quote_total = float(row[f"{period_name}_quote"] or 0.0)
            if quote_total:
                by_quote[period_name][quote_currency] = (
                    by_quote[period_name].get(quote_currency, 0.0) + quote_total
                )

    # Build response
    resp: dict = {}
    for p in periods:
        resp[f"{p}_profit_usd"] = round(float(usd_map[p] or 0.0), 2)
        resp[f"{p}_profit_btc"] = round(by_quote[p].get('BTC', 0.0), 8)
        resp[f"{p}_profit_by_quote"] = {k: round(v, 8) for k, v in by_quote[p].items()}
    return resp


@router.put("/soft-block-config")
async def set_soft_block_config_endpoint(
    account_id: int = Query(...),
    body: SoftBlockConfigRequest = Body(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set the account's soft-block-losers config ({enabled, n}, n >= 0)."""
    manageable_ids = await manager_account_ids(db, current_user.id)
    if account_id not in manageable_ids:
        raise HTTPException(status_code=403, detail="Not authorized for this account")
    if int(body.n) < 0:
        raise HTTPException(status_code=422, detail="n must be >= 0")
    cfg = await set_soft_block_config(db, account_id, enabled=bool(body.enabled), n=int(body.n))
    await db.commit()
    return {"account_id": account_id, "enabled": bool(cfg.enabled), "n": int(cfg.n)}


@router.get("/page-summary")
async def get_positions_summary(
    account_id: int = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the three account-scoped summary panels in one HTTP response."""
    user_account_ids = await accessible_account_ids(db, current_user.id)
    if account_id not in user_account_ids:
        raise HTTPException(status_code=404, detail="Account not found")

    cache_key = _get_page_summary_cache_key(current_user.id, account_id)
    now = time.monotonic()
    cached = _positions_summary_cache.get(cache_key)
    if cached and now - cached[0] < POSITIONS_SUMMARY_CACHE_TTL_SECONDS:
        return cached[1]

    completed_stats = await get_completed_trades_stats(account_id=account_id, db=db, current_user=current_user)
    realized_pnl = await get_realized_pnl(account_id=account_id, db=db, current_user=current_user)
    balances = await get_account_balances(db=db, current_user=current_user, account_id=account_id)
    summary = {
        "completed_stats": completed_stats,
        "realized_pnl": realized_pnl,
        "balances": balances,
    }
    _positions_summary_cache[cache_key] = (now, summary)
    return summary


@router.get("/ai-opinions", response_model=Dict[int, Optional[AIOpinionLogResponse]])
async def get_position_ai_opinions(
    position_ids: List[int] = Query(..., min_length=1, max_length=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the latest AI opinion for each authorized position in one query batch."""
    deduped_ids = list(dict.fromkeys(position_ids))
    if len(deduped_ids) > 200:
        raise HTTPException(status_code=400, detail="At most 200 position_ids are allowed")

    user_account_ids = await accessible_account_ids(db, current_user.id)
    if not user_account_ids:
        return {}

    positions_query = select(Position.id).where(
        Position.id.in_(deduped_ids),
        Position.account_id.in_(user_account_ids),
    )
    authorized_ids = list((await db.execute(positions_query)).scalars().all())
    if not authorized_ids:
        return {}

    opinions_by_position: Dict[int, Optional[AIOpinionLogResponse]] = {
        position_id: None for position_id in authorized_ids
    }
    opinions_query = (
        select(AIOpinionLog)
        .where(AIOpinionLog.position_id.in_(authorized_ids))
        .order_by(AIOpinionLog.position_id, desc(AIOpinionLog.created_at))
    )
    opinions = (await db.execute(opinions_query)).scalars().all()
    for opinion in opinions:
        position_id = opinion.position_id
        if position_id is not None and opinions_by_position.get(position_id) is None:
            opinions_by_position[position_id] = AIOpinionLogResponse.model_validate(opinion)

    return opinions_by_position


@router.get("/exit-progress/by-account", response_model=Dict[int, ExitProgress])
async def get_positions_exit_progress(
    account_id: int = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Chunked-exit progress per open position of one account.

    Returns {position_id: ExitProgress} for open positions with partial sells
    since the last buy; positions without progress are omitted. Scoped strictly
    by account_id (never user_id); the account must be accessible to the caller.
    """
    user_account_ids = await accessible_account_ids(db, current_user.id)
    if account_id not in user_account_ids:
        raise HTTPException(status_code=404, detail="Account not found")
    query = select(Position).where(
        Position.account_id == account_id,
        Position.status == "open",
    )
    positions = (await db.execute(query)).scalars().all()
    progress_by_position: Dict[int, ExitProgress] = {}
    for position in positions:
        progress = await _chunked_exit_progress(db, position)
        if progress is None:
            continue
        progress_by_position[position.id] = ExitProgress.model_validate(progress)
    return progress_by_position


@router.get("/{position_id}", response_model=PositionResponse)
async def get_position(
    position_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get specific position details"""
    from fastapi import HTTPException

    query = select(Position).where(Position.id == position_id)

    user_account_ids = await accessible_account_ids(db, current_user.id)
    if user_account_ids:
        query = query.where(Position.account_id.in_(user_account_ids))
    else:
        raise HTTPException(status_code=404, detail="Position not found")

    result = await db.execute(query)
    position = result.scalars().first()

    if not position:
        raise HTTPException(status_code=404, detail="Position not found")

    # Count trades
    trade_count_query = select(func.count(Trade.id)).where(Trade.position_id == position.id)
    trade_count_result = await db.execute(trade_count_query)
    trade_count = trade_count_result.scalar()

    # Count pending orders
    pending_count_query = select(func.count(PendingOrder.id)).where(
        PendingOrder.position_id == position.id,
        PendingOrder.status.in_(("pending", "partially_filled")),
    )
    pending_count_result = await db.execute(pending_count_query)
    pending_count = pending_count_result.scalar()

    # First/last buy prices (needed for DCA tick marks) — two LIMIT-1 lookups
    # instead of materializing every buy trade. Tie-break on id so trades with
    # identical timestamps keep their insertion order.
    first_buy_query = (
        select(Trade.price)
        .where(Trade.position_id == position.id, Trade.side == "buy")
        .order_by(Trade.timestamp.asc(), Trade.id.asc())
        .limit(1)
    )
    last_buy_query = (
        select(Trade.price)
        .where(Trade.position_id == position.id, Trade.side == "buy")
        .order_by(Trade.timestamp.desc(), Trade.id.desc())
        .limit(1)
    )
    first_buy_price = (await db.execute(first_buy_query)).scalar_one_or_none()
    last_buy_price = (await db.execute(last_buy_query)).scalar_one_or_none()

    # SO levels deployed = sum of dca_levels over DCA trades (cascades fill >1).
    so_deployed_query = select(func.coalesce(func.sum(Trade.dca_levels), 0)).where(
        Trade.position_id == position.id, Trade.trade_type == "dca"
    )
    safety_orders_deployed = int((await db.execute(so_deployed_query)).scalar() or 0)

    pos_response = PositionResponse.model_validate(position)
    pos_response.trade_count = trade_count
    pos_response.safety_orders_deployed = safety_orders_deployed
    pos_response.pending_orders_count = pending_count
    if position.status == "open":
        from app.position_routers.helpers import compute_tp_min_profit_price

        bot = await db.get(Bot, position.bot_id) if position.bot_id else None
        pos_response.tp_min_profit_price = compute_tp_min_profit_price(position, bot)
        account = await db.get(Account, position.account_id)
        if account is not None and (account.exchange or "coinbase").strip().lower() == "coinbase":
            from app.position_routers.helpers import live_strategy_config
            from app.services.position_atr import atr_timeframe, load_atr_14_map

            pair = (position.product_id, atr_timeframe(live_strategy_config(position, bot)))
            from app.redis_client import get_redis

            pos_response.atr_14 = (await load_atr_14_map(await get_redis(), [pair])).get(pair)

    # Set first/last buy prices for DCA reference
    if first_buy_price is not None:
        pos_response.first_buy_price = first_buy_price
        pos_response.last_buy_price = last_buy_price

    # Check if position's coin is blacklisted
    base_symbol = position.product_id.split("-")[0]  # "ETH-BTC" -> "ETH"
    blacklist_query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == base_symbol,
        # Only the global entry or THIS user's override — never another user's
        # private category override (which would leak / show the wrong category).
        or_(BlacklistedCoin.user_id.is_(None), BlacklistedCoin.user_id == current_user.id),
    )
    blacklist_result = await db.execute(blacklist_query)
    blacklisted_coin = blacklist_result.scalars().first()
    if blacklisted_coin:
        pos_response.is_blacklisted = True
        pos_response.blacklist_reason = blacklisted_coin.reason

    return pos_response


@router.get("/{position_id}/trades", response_model=List[TradeResponse])
async def get_position_trades(
    position_id: int, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get all trades for a position (verifies ownership)"""
    # Verify position belongs to current user
    user_account_ids = await accessible_account_ids(db, current_user.id)

    pos_query = select(Position).where(
        Position.id == position_id,
        Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
    )
    pos_result = await db.execute(pos_query)
    if not pos_result.scalars().first():
        raise HTTPException(status_code=404, detail="Position not found")

    query = select(Trade).where(Trade.position_id == position_id).order_by(Trade.timestamp)
    result = await db.execute(query)
    trades = result.scalars().all()

    return [TradeResponse.model_validate(t) for t in trades]


@router.get("/{position_id}/ai-logs", response_model=List[AIBotLogResponse])
async def get_position_ai_logs(
    position_id: int, include_before_open: bool = True,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """
    Get AI reasoning logs for a position.

    By default, includes logs from 30 seconds before position opened and
    30 seconds after position closed. This captures the AI's complete
    decision-making process including what led to opening and closing.
    """
    # Verify position belongs to current user
    user_account_ids = await accessible_account_ids(db, current_user.id)

    pos_query = select(Position).where(
        Position.id == position_id,
        Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
    )
    pos_result = await db.execute(pos_query)
    position = pos_result.scalars().first()

    if not position:
        raise HTTPException(status_code=404, detail="Position not found")

    # Build query for AI logs
    query = select(AIBotLog).where(AIBotLog.position_id == position_id)

    # If include_before_open is True, also get logs from 30s before open and 30s after close
    # that belong to the same bot and product
    if include_before_open and position.opened_at:
        time_before = position.opened_at - timedelta(seconds=30)

        # Calculate time after (30s after close, or far future if still open)
        if position.closed_at:
            time_after = position.closed_at + timedelta(seconds=30)
        else:
            time_after = utcnow() + timedelta(days=365)

        query = select(AIBotLog).where(
            (AIBotLog.position_id == position_id)
            | (
                (AIBotLog.bot_id == position.bot_id)
                & (AIBotLog.product_id == position.product_id)
                & (AIBotLog.timestamp >= time_before)
                & (AIBotLog.timestamp <= time_after)
                & (AIBotLog.position_id.is_(None))  # SQL IS NULL (not Python `is None`)
            )
        )

    query = query.order_by(AIBotLog.timestamp)

    result = await db.execute(query)
    logs = result.scalars().all()

    return [AIBotLogResponse.model_validate(log) for log in logs]


@router.get("/{position_id}/ai-opinion", response_model=Optional[AIOpinionLogResponse])
async def get_position_ai_opinion(
    position_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the most recent AI opinion log for a position, including any
    tool_calls the model issued (Phase E — tool-use transparency UI).

    Returns `null` when the position has no opinion logged yet — the Positions
    page renders this widget for every row, so a missing opinion is the
    expected common case and should not surface as a 404 in the browser.
    """
    user_account_ids = await accessible_account_ids(db, current_user.id)

    pos_query = select(Position).where(
        Position.id == position_id,
        Position.account_id.in_(user_account_ids) if user_account_ids else Position.id < 0,
    )
    position = (await db.execute(pos_query)).scalars().first()
    if not position:
        raise HTTPException(status_code=404, detail="Position not found")

    opinion_query = (
        select(AIOpinionLog)
        .where(AIOpinionLog.position_id == position_id)
        .order_by(desc(AIOpinionLog.created_at))
        .limit(1)
    )
    opinion = (await db.execute(opinion_query)).scalars().first()
    if not opinion:
        return None

    return AIOpinionLogResponse.model_validate(opinion)
