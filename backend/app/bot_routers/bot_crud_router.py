"""
Bot CRUD Router

Handles bot creation, reading, updating, deletion, and strategy listing.
Also includes bot stats and clone operations.
"""

import asyncio
import logging
from app.utils.timeutil import utcnow
from app.bot_routers._shared import bot_write_filter
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, delete, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.bots.bot_link_service import (
    bot_sync_diff,
    bots_in_sync_map,
    clone_bot_to_account as clone_bot_to_link_account,
    resolve_bot_sync_targets,
    sync_bot_config,
    unlink_bot as unlink_bot_service,
)
from app.services.reports.report_link_service import (
    ensure_live_ack_for_accounts,
    get_linked_accounts_map,
)

from app.bot_routers.schemas import BotCreate, BotResponse, BotStats, BotUpdate
from app.database import get_db
from app.exceptions import ExchangeUnavailableError
from app.models import Account, Bot, BotProduct, Position, User
from app.auth.dependencies import get_current_user, get_current_user_cached, require_permission, Perm
from app.services.rebalance.rebalancer_gates import (
    clear_gated,
    clear_overweight,
    is_rebalancer_bot_overweight,
    is_rebalancer_gated,
)
from app.services.account.account_access import accessible_account_ids, manager_accounts_filter
from app.services.exchange_service import get_exchange_client_for_account
from app.services.bot_stats_service import (
    calculate_budget_utilization,
    fetch_aggregate_values,
    fetch_position_prices,
)
from app.services.portfolio_service import get_coinbase_from_db
from app.strategies import StrategyRegistry

logger = logging.getLogger(__name__)
router = APIRouter()


async def _accessible_bot_filter(db: AsyncSession, current_user_id: int):
    """Filter for bots the user can read (owner, observer, or manager)."""
    from sqlalchemy import or_
    acc_ids = await accessible_account_ids(db, current_user_id)
    return or_(Bot.user_id == current_user_id, Bot.account_id.in_(acc_ids))


def sanitize_bot_response(response: BotResponse, bot: Bot, *, reveal_secret: bool) -> BotResponse:
    """Control webhook-secret visibility on outbound bot payloads.

    The webhook token fires real trades for whoever holds it, so only
    fresh issuance (create/regenerate/clone — all BOTS_WRITE) reveals it.
    Every other path strips the secret but keeps webhook_configured so
    callers can show enabled state without ever seeing the bearer value.
    """
    response.webhook_configured = bot.webhook_token is not None
    if not reveal_secret:
        response.webhook_token = None
    return response


async def _get_paper_account(db: AsyncSession, user_id: int):
    """Get the user's first active paper trading account, if any."""
    query = select(Account).where(
        Account.user_id == user_id,
        Account.is_active.is_(True),
        Account.is_paper_trading.is_(True),
    ).limit(1)
    result = await db.execute(query)
    return result.scalar_one_or_none()


def _apply_risk_preset_defaults(strategy_config: Optional[dict]) -> dict:
    """Merge risk-preset defaults into strategy_config if ai_risk_preset is set.

    User-supplied values win over preset defaults — we only FILL IN missing
    keys. This keeps the preset a convenience (one-click sensible defaults)
    without silently overwriting the user's explicit customizations.

    Returns a fresh dict suitable for assignment. Idempotent: re-applying
    the same preset to an already-merged config is a no-op.

    See PRPs/high-risk-doubling-preset.md §Task C2.
    """
    if not isinstance(strategy_config, dict):
        return strategy_config or {}

    preset_name = strategy_config.get("ai_risk_preset")
    if not preset_name:
        return dict(strategy_config)

    from app.indicators.risk_presets import RISK_PRESETS, get_risk_preset_defaults
    if preset_name not in RISK_PRESETS:
        return dict(strategy_config)

    defaults = get_risk_preset_defaults(preset_name)
    merged = dict(defaults)
    # User values win
    merged.update(strategy_config)
    return merged


# Strategy listing lives in strategies_router (GET /api/strategies). The
# duplicate /api/bots/strategies endpoints were removed in the v3.14.13 sweep.


# Bot CRUD Endpoints
@router.post("/", response_model=BotResponse, status_code=201)
async def create_bot(
    bot_data: BotCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Create a new trading bot"""
    # Validate strategy exists
    try:
        StrategyRegistry.get_definition(bot_data.strategy_type)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Unknown strategy: {bot_data.strategy_type}")

    # Merge risk-preset defaults into strategy_config when ai_risk_preset is
    # set (e.g., "speculative"). User-supplied values win — the preset only
    # fills missing keys. See PRPs/high-risk-doubling-preset.md §Task C2.
    bot_data.strategy_config = _apply_risk_preset_defaults(bot_data.strategy_config)

    # If creating a bot on a shared account, verify the user has manager access to it
    if bot_data.account_id is not None:
        acct_check = await db.execute(
            select(Account).where(
                Account.id == bot_data.account_id,
                manager_accounts_filter(current_user.id),
            )
        )
        if not acct_check.scalars().first():
            raise HTTPException(status_code=403, detail="Manager access required to create bots on this account")

    # Check if name is unique for this user (and managers of the same account)
    query = select(Bot).where(Bot.name == bot_data.name, Bot.user_id == current_user.id)
    result = await db.execute(query)
    if result.scalars().first():
        raise HTTPException(status_code=400, detail=f"Bot with name '{bot_data.name}' already exists")

    # Validate all pairs use the same quote currency (BTC or USD, not mixed)
    from app.services.bot_validation_service import (
        apply_quote_currency_to_strategy_config,
        auto_correct_market_focus,
        validate_bidirectional_budget_config,
        validate_quote_currency,
        validate_strategy_config_bounds,
    )

    all_pairs = bot_data.product_ids if bot_data.product_ids else ([bot_data.product_id] if bot_data.product_id else [])
    quote_currency = validate_quote_currency(all_pairs)
    bot_data.strategy_config = apply_quote_currency_to_strategy_config(
        bot_data.strategy_config, quote_currency,
    )

    # Validate strategy config (create temporary instance to validate)
    try:
        StrategyRegistry.get_strategy(bot_data.strategy_type, bot_data.strategy_config)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid strategy configuration")

    # Range/type-check declared strategy params (raises ValidationError → 400).
    validate_strategy_config_bounds(bot_data.strategy_type, bot_data.strategy_config)

    # Validate per-bot allowed_categories against VALID_CATEGORIES (prevents
    # typos like "APROVED" that silently block all trading).
    from app.constants import VALID_CATEGORIES
    allowed = bot_data.strategy_config.get("allowed_categories", [])
    if allowed:
        invalid_cats = [c for c in allowed if c.upper() not in VALID_CATEGORIES]
        if invalid_cats:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid allowed_categories: {invalid_cats}. Valid: {VALID_CATEGORIES}",
            )

    # Auto-correct market_focus for AI autonomous bots based on quote currency
    auto_correct_market_focus(
        bot_data.strategy_type, bot_data.strategy_config, quote_currency,
    )

    # Create bot instance (but don't commit yet - need to validate bidirectional budget first)
    bot = Bot(
        name=bot_data.name,
        description=bot_data.description,
        account_id=bot_data.account_id,
        market_type=getattr(bot_data, 'market_type', 'spot') or 'spot',
        strategy_type=bot_data.strategy_type,
        strategy_config=bot_data.strategy_config,
        product_id=bot_data.product_id,
        product_ids=bot_data.product_ids or [],
        split_budget_across_pairs=bot_data.split_budget_across_pairs,
        reserved_btc_balance=bot_data.reserved_btc_balance,
        reserved_usd_balance=bot_data.reserved_usd_balance,
        budget_percentage=bot_data.budget_percentage,
        is_active=False,
        user_id=current_user.id,
    )

    # Generate webhook token if webhook integration is requested
    if getattr(bot_data, 'webhook_enabled', False):
        import secrets as _secrets
        bot.webhook_token = _secrets.token_urlsafe(32)

    # Validate bidirectional budget if enabled
    if bot.strategy_config.get("enable_bidirectional", False):
        logger.info(f"Validating bidirectional budget for new bot '{bot.name}'")
        required_usd, required_btc = await validate_bidirectional_budget_config(
            db, bot, quote_currency, is_update=False,
        )
        bot.reserved_usd_for_longs = required_usd
        bot.reserved_btc_for_shorts = required_btc
        logger.info(
            f"Bidirectional bot validated: ${required_usd:.2f} USD reserved for longs, "
            f"{required_btc:.8f} BTC reserved for shorts"
        )
    else:
        bot.reserved_usd_for_longs = 0.0
        bot.reserved_btc_for_shorts = 0.0

    db.add(bot)
    await db.commit()
    await db.refresh(bot)

    # Sync bot_products junction table
    pair_list = bot_data.product_ids or ([bot_data.product_id] if bot_data.product_id else [])
    for pid in pair_list:
        if pid:
            db.add(BotProduct(bot_id=bot.id, product_id=pid))
    if pair_list:
        await db.commit()
        await db.refresh(bot)

    # Add counts
    response = BotResponse.model_validate(bot)
    response.open_positions_count = 0
    response.total_positions_count = 0
    response.quote_currency = bot.get_quote_currency()
    sanitize_bot_response(response, bot, reveal_secret=True)

    return response


async def build_account_budget_aggregates(
    db,
    bots,
) -> Dict[int, Dict[str, Optional[float]]]:
    """Map each bot's ``account_id`` to its own per-quote market budgets.

    Budget utilization must reflect each bot's OWN account balance, never the
    default account's — a user owns multiple accounts (CLAUDE.md rule 12). One
    exchange client is built per distinct account. When an account's client
    can't be built (no creds / unavailable), its aggregate is explicitly
    unavailable so another account's balance can never bleed into the row.
    """
    quote_currencies_by_account: Dict[int, set[str]] = {}
    for bot in bots:
        if bot.account_id is not None:
            quote_currencies_by_account.setdefault(bot.account_id, set()).add(
                bot.get_quote_currency()
            )

    clients = {}
    for account_id in quote_currencies_by_account:
        try:
            client = await get_exchange_client_for_account(db, account_id)
        except ExchangeUnavailableError:
            client = None
        clients[account_id] = client

    # Client construction may query account credentials. End that read
    # transaction before waiting on exchange APIs so slow I/O cannot exhaust
    # the web process's SQLAlchemy pool.
    if db is not None:
        await db.commit()

    # Balance fetches are per-account independent (separate clients, separate
    # map entries — gathering preserves the no-bleed partition), so run them
    # concurrently: latency becomes the slowest account, not the sum.
    async def _fetch_for_account(account_id, client):
        quotes = quote_currencies_by_account[account_id]
        if client is None:
            values = None
        else:
            try:
                values = await fetch_aggregate_values(client, quotes)
            except Exception as exc:
                # One sick account must not fail the whole bots list; it reads
                # unavailable exactly like an unbuildable client (the same None
                # map the UI already handles via budget_data_available).
                logger.warning(
                    "Budget aggregates unavailable for account %s: %s",
                    account_id, exc,
                )
                values = None
        if values is None:
            # Do NOT fall back to another account's balances (cross-account leak).
            values = {
                quote_currency: None
                for quote_currency in quotes
            }
        return account_id, values

    results = await asyncio.gather(*(
        _fetch_for_account(account_id, client)
        for account_id, client in clients.items()
    ))
    return dict(results)


@router.get("/", response_model=List[BotResponse])
async def list_bots(
    active_only: bool = False,
    projection_timeframe: Optional[str] = "all",
    account_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    # Hot poll (30s): read-only cached identity; writes stay on the live dep.
    current_user: User = Depends(get_current_user_cached)
):
    """Get list of all bots with projection stats based on selected timeframe"""
    from app.services.bot_stats_service import calculate_bot_pnl

    # Include bots owned by the user AND bots on accounts they have shared access to
    acc_ids = await accessible_account_ids(db, current_user.id)
    from sqlalchemy import or_

    if account_id is not None:
        account_result = await db.execute(
            select(Account.id).where(
                Account.id == account_id,
                or_(Account.user_id == current_user.id, Account.id.in_(acc_ids)),
            )
        )
        if account_result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Not found")

    query = select(Bot).order_by(desc(Bot.created_at))
    query = query.where(
        or_(Bot.user_id == current_user.id, Bot.account_id.in_(acc_ids))
    )

    if account_id is not None:
        query = query.where(Bot.account_id == account_id)

    if active_only:
        query = query.where(Bot.is_active)

    result = await db.execute(query)
    bots = result.scalars().all()
    bot_account_ids = {b.account_id for b in bots if b.account_id is not None}

    # Manual-sync link status (batch-loaded: two extra queries only when groups exist).
    bot_link_map = await get_linked_accounts_map(db, Bot, bots)
    bot_sync_map = await bots_in_sync_map(db, bots)

    # Initialize exchange client for budget calculations (from database)
    try:
        coinbase = await get_coinbase_from_db(db, user_id=current_user.id)
    except ExchangeUnavailableError:
        coinbase = None

    if not coinbase:
        # Fall back to paper trading account for price data + stats
        paper_account = await _get_paper_account(db, current_user.id)
        if paper_account:
            coinbase = await get_exchange_client_for_account(db, paper_account.id)

    if not coinbase:
        # No accounts at all — return bots with position counts only (single aggregate query)
        bot_ids = [b.id for b in bots]
        counts_q = select(
            Position.bot_id,
            func.count(Position.id).label("total"),
            func.count(case((Position.status == "open", Position.id))).label("open_count"),
        ).where(
            Position.bot_id.in_(bot_ids),
            Position.account_id.in_(bot_account_ids) if bot_account_ids else Position.id < 0,
        ).group_by(Position.bot_id)
        counts_result = await db.execute(counts_q)
        counts_map = {row.bot_id: (row.open_count, row.total) for row in counts_result}

        bot_responses = []
        for bot in bots:
            open_count, total_count = counts_map.get(bot.id, (0, 0))
            response = BotResponse.model_validate(bot)
            response.open_positions_count = open_count
            response.total_positions_count = total_count
            response.quote_currency = bot.get_quote_currency()
            response.link_group_id = bot.link_group_id
            response.linked_account_ids = bot_link_map.get(bot.id, [])
            response.in_sync = bot_sync_map.get(bot.id, True)
            sanitize_bot_response(response, bot, reveal_secret=False)
            bot_responses.append(response)
        return bot_responses

    # Batch-load all positions for user's bots in a single query
    from collections import defaultdict
    bot_ids = [b.id for b in bots]
    all_pos_query = select(Position).where(
        Position.bot_id.in_(bot_ids),
        Position.account_id.in_(bot_account_ids) if bot_account_ids else Position.id < 0,
    )
    all_pos_result = await db.execute(all_pos_query)
    all_positions = all_pos_result.scalars().all()
    unique_products = list({
        p.product_id for p in all_positions
        if p.status == "open" and p.product_id
    })

    # Release the request's read transaction before balance and price calls.
    # expire_on_commit=False keeps the already-loaded ORM data usable.
    await db.commit()

    # Position prices are market-wide (account-agnostic) so one client is fine.
    # Budget aggregates, however, are per-account balances — build a map so each
    # bot's budget uses ITS OWN account, not the default account (rule 12).
    aggregates_by_account = await build_account_budget_aggregates(db, bots)
    position_prices = await fetch_position_prices(coinbase, unique_products)

    positions_by_bot = defaultdict(list)
    for p in all_positions:
        positions_by_bot[p.bot_id].append(p)

    # Build responses for each bot
    bot_responses = []
    for bot in bots:
        all_positions = positions_by_bot[bot.id]

        open_positions = [p for p in all_positions if p.status == "open"]
        closed_positions = [p for p in all_positions if p.status == "closed"]

        today_utc = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        closed_today = [
            p for p in closed_positions
            if p.closed_at and p.closed_at.replace(tzinfo=timezone.utc) >= today_utc
        ]

        pnl = calculate_bot_pnl(bot, closed_positions, open_positions, projection_timeframe)
        market_budgets_by_quote = aggregates_by_account.get(bot.account_id)
        budget = calculate_budget_utilization(
            bot, open_positions, position_prices, market_budgets_by_quote,
        )

        bot_response = BotResponse.model_validate(bot)
        bot_response.link_group_id = bot.link_group_id
        bot_response.linked_account_ids = bot_link_map.get(bot.id, [])
        bot_response.in_sync = bot_sync_map.get(bot.id, True)
        bot_response.open_positions_count = len(open_positions)
        bot_response.total_positions_count = len(all_positions)
        bot_response.closed_positions_count = len(closed_positions)
        bot_response.closed_today_count = len(closed_today)
        bot_response.trades_per_day = pnl["trades_per_day"]
        bot_response.total_pnl_usd = pnl["total_pnl_usd"]
        bot_response.total_pnl_btc = pnl["total_pnl_btc"]
        bot_response.total_pnl_percentage = pnl["total_pnl_percentage"]
        bot_response.avg_daily_pnl_usd = pnl["avg_daily_pnl_usd"]
        bot_response.avg_daily_pnl_btc = pnl["avg_daily_pnl_btc"]
        bot_response.avg_daily_pnl_usd_active = pnl["avg_daily_pnl_usd_active"]
        bot_response.avg_daily_pnl_btc_active = pnl["avg_daily_pnl_btc_active"]
        bot_response.aggregate_running_days = pnl["aggregate_running_days"]
        bot_response.calendar_days = pnl["calendar_days"]
        bot_response.insufficient_funds = budget["insufficient_funds"]
        bot_response.budget_utilization_percentage = budget["budget_utilization_percentage"]
        bot_response.budget_data_available = budget.get("budget_data_available", True)
        bot_response.win_rate = pnl["win_rate"]
        bot_response.quote_currency = bot.get_quote_currency()
        bot_response.rebalancer_gated = is_rebalancer_gated(bot.id)
        bot_response.rebalancer_bot_overweight = is_rebalancer_bot_overweight(bot.id)
        sanitize_bot_response(bot_response, bot, reveal_secret=False)
        bot_responses.append(bot_response)

    return bot_responses


@router.get("/{bot_id}", response_model=BotResponse)
async def get_bot(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get details for a specific bot"""
    query = select(Bot).where(Bot.id == bot_id)
    query = query.where(await _accessible_bot_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Count positions via SQL COUNT instead of materializing all rows
    count_query = select(
        func.count(Position.id),
        func.count(case((Position.status == "open", 1))),
    ).where(Position.bot_id == bot.id)
    count_result = await db.execute(count_query)
    total_count, open_count = count_result.one()

    bot_response = BotResponse.model_validate(bot)
    bot_response.open_positions_count = open_count
    bot_response.total_positions_count = total_count
    bot_response.quote_currency = bot.get_quote_currency()
    bot_response.link_group_id = bot.link_group_id
    bot_response.linked_account_ids = (await get_linked_accounts_map(db, Bot, [bot])).get(bot.id, [])
    bot_response.in_sync = (await bots_in_sync_map(db, [bot])).get(bot.id, True)
    sanitize_bot_response(bot_response, bot, reveal_secret=False)

    return bot_response


@router.put("/{bot_id}", response_model=BotResponse)
async def update_bot(
    bot_id: int,
    bot_update: BotUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Update bot configuration"""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    original_quote_currency = bot.get_quote_currency()
    if (
        bot_update.product_id is not None
        and bot_update.product_ids is None
        and not bot.product_ids
        and len(bot.products) > 1
    ):
        new_quote_currency = (
            bot_update.product_id.rsplit("-", 1)[1].upper()
            if "-" in bot_update.product_id
            else ""
        )
        if new_quote_currency != original_quote_currency:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Quote-currency changes for a multi-pair bot require the "
                    "complete product_ids list"
                ),
            )

    # Allow updates while bot is active
    # Changes will apply to new signals/positions, not existing open positions

    # Update fields
    if bot_update.name is not None:
        # Check name uniqueness
        name_query = select(Bot).where(Bot.name == bot_update.name, Bot.id != bot_id, Bot.user_id == bot.user_id)
        name_result = await db.execute(name_query)
        if name_result.scalars().first():
            raise HTTPException(status_code=400, detail=f"Bot with name '{bot_update.name}' already exists")
        bot.name = bot_update.name

    if bot_update.description is not None:
        bot.description = bot_update.description

    if bot_update.market_type is not None:
        bot.market_type = bot_update.market_type

    if bot_update.strategy_config is not None:
        # Apply risk-preset defaults first (user values win). See Task C2.
        merged_config = _apply_risk_preset_defaults(bot_update.strategy_config)
        # Validate new config
        try:
            StrategyRegistry.get_strategy(bot.strategy_type, merged_config)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid strategy configuration")
        # Range/type-check declared params (raises ValidationError → 400 on violation).
        from app.services.bot_validation_service import validate_strategy_config_bounds
        validate_strategy_config_bounds(bot.strategy_type, merged_config)

        # Validate per-bot allowed_categories against VALID_CATEGORIES.
        from app.constants import VALID_CATEGORIES
        allowed = merged_config.get("allowed_categories", [])
        if allowed:
            invalid_cats = [c for c in allowed if c.upper() not in VALID_CATEGORIES]
            if invalid_cats:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid allowed_categories: {invalid_cats}. Valid: {VALID_CATEGORIES}",
                )
        bot.strategy_config = merged_config

    if bot_update.product_id is not None:
        bot.product_id = bot_update.product_id

    if bot_update.product_ids is not None:
        bot.product_ids = bot_update.product_ids
        # Sync bot_products junction table: delete old, insert new
        await db.execute(delete(BotProduct).where(BotProduct.bot_id == bot.id))
        for pid in bot_update.product_ids:
            if pid:
                db.add(BotProduct(bot_id=bot.id, product_id=pid))
    elif (
        bot_update.product_id is not None
        and not bot.product_ids
        and len(bot.products) <= 1
    ):
        # Legacy single-pair bots still carry one normalized junction row.
        await db.execute(delete(BotProduct).where(BotProduct.bot_id == bot.id))
        db.add(BotProduct(bot_id=bot.id, product_id=bot_update.product_id))

    if bot_update.split_budget_across_pairs is not None:
        bot.split_budget_across_pairs = bot_update.split_budget_across_pairs

    if bot_update.reserved_btc_balance is not None:
        bot.reserved_btc_balance = bot_update.reserved_btc_balance

    if bot_update.reserved_usd_balance is not None:
        bot.reserved_usd_balance = bot_update.reserved_usd_balance

    if bot_update.budget_percentage is not None:
        bot.budget_percentage = bot_update.budget_percentage

    # Validate all pairs use the same quote currency after update
    from app.services.bot_validation_service import (
        apply_quote_currency_to_strategy_config,
        auto_correct_market_focus,
        validate_bidirectional_budget_config,
        validate_quote_currency,
    )

    final_pairs = bot.product_ids if bot.product_ids else ([bot.product_id] if bot.product_id else [])
    quote_currency = validate_quote_currency(final_pairs)
    bot.strategy_config = apply_quote_currency_to_strategy_config(
        bot.strategy_config, quote_currency,
    )

    quote_currency_changed = quote_currency != original_quote_currency
    if quote_currency_changed:
        # Rebalancer slots belong to a quote-currency group. Moving a bot must
        # not silently carry its old allocation into a different currency.
        bot.bot_rebalancer_enabled = False
        bot.bot_rebalancer_target_pct = 0.0

    auto_correct_market_focus(
        bot.strategy_type, bot.strategy_config, quote_currency, entity_name=bot.name,
    )

    bot.updated_at = utcnow()

    # Recalculate bidirectional reservations if config or budget changed
    config_changed = bot_update.strategy_config is not None
    budget_changed = bot_update.budget_percentage is not None

    if (config_changed or budget_changed) and bot.strategy_config.get("enable_bidirectional", False):
        logger.info(f"Recalculating bidirectional reservations for updated bot '{bot.name}'")
        required_usd, required_btc = await validate_bidirectional_budget_config(
            db, bot, quote_currency, is_update=True,
        )
        bot.reserved_usd_for_longs = required_usd
        bot.reserved_btc_for_shorts = required_btc
        logger.info(
            f"Bidirectional reservations updated: ${required_usd:.2f} USD for longs, "
            f"{required_btc:.8f} BTC for shorts"
        )
    elif config_changed and not bot.strategy_config.get("enable_bidirectional", False):
        # Bidirectional was disabled - release reservations
        bot.reserved_usd_for_longs = 0.0
        bot.reserved_btc_for_shorts = 0.0
        logger.info(f"Bidirectional disabled for bot '{bot.name}' - reservations released")

    await db.commit()
    if quote_currency_changed:
        clear_gated(bot.id)
        clear_overweight(bot.id)
    await db.refresh(bot)

    bot_response = BotResponse.model_validate(bot)
    bot_response.quote_currency = bot.get_quote_currency()
    sanitize_bot_response(bot_response, bot, reveal_secret=False)
    return bot_response


@router.post("/{bot_id}/webhook-token", response_model=BotResponse)
async def regenerate_webhook_token(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Generate or regenerate the TradingView webhook token for a bot."""
    import secrets as _secrets
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    bot.webhook_token = _secrets.token_urlsafe(32)
    bot.updated_at = utcnow()
    await db.commit()
    await db.refresh(bot)

    return sanitize_bot_response(BotResponse.model_validate(bot), bot, reveal_secret=True)


@router.delete("/{bot_id}/webhook-token", response_model=BotResponse)
async def revoke_webhook_token(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """Revoke the TradingView webhook token for a bot."""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    bot.webhook_token = None
    bot.updated_at = utcnow()
    await db.commit()
    await db.refresh(bot)

    return sanitize_bot_response(BotResponse.model_validate(bot), bot, reveal_secret=False)


@router.delete("/{bot_id}")
async def delete_bot(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_DELETE))
):
    """Delete a bot (only if it has no open positions)"""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Check for open positions
    open_pos_query = select(Position).where(Position.bot_id == bot.id, Position.status == "open")
    open_result = await db.execute(open_pos_query)
    if open_result.scalars().first():
        raise HTTPException(status_code=400, detail="Cannot delete bot with open positions. Close positions first.")

    # Best-effort cancel resting exchange orders so delete does not orphan makers
    try:
        from app.services.pending_order_cancel import cancel_pending_for_bots
        await cancel_pending_for_bots(db, [bot])
    except Exception as cancel_err:
        logger.warning(
            "delete_bot: cancel pending for bot %s failed (continuing delete): %s",
            bot.id, cancel_err,
        )

    # Release bidirectional reservations before deletion
    if bot.strategy_config.get("enable_bidirectional", False):
        logger.info(
            f"Releasing bidirectional reservations for bot "
            f"'{bot.name}' (${bot.reserved_usd_for_longs:.2f} USD, "
            f"{bot.reserved_btc_for_shorts:.8f} BTC)"
        )
        bot.reserved_usd_for_longs = 0.0
        bot.reserved_btc_for_shorts = 0.0

    await db.delete(bot)
    await db.commit()

    return {"message": f"Bot '{bot.name}' deleted successfully"}


@router.post("/{bot_id}/clone", response_model=BotResponse, status_code=201)
async def clone_bot(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """
    Clone/duplicate a bot configuration

    Creates a copy of the bot with:
    - Same strategy and configuration
    - Same trading pairs
    - Incremented name (e.g., "My Bot" → "My Bot (Copy)")
    - Starts in stopped state (is_active = False)
    - No positions copied (fresh start)
    """
    # Get original bot — accessible to owner and managers
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    original_bot = result.scalars().first()

    if not original_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Generate new name with (Copy) suffix
    new_name = original_bot.name

    # Check if name already has (Copy X) pattern
    import re

    copy_match = re.search(r"\(Copy(?: (\d+))?\)$", new_name)

    if copy_match:
        # Name already has (Copy) or (Copy N), increment
        copy_num = copy_match.group(1)
        if copy_num:
            # (Copy N) → (Copy N+1)
            next_num = int(copy_num) + 1
            new_name = re.sub(r"\(Copy \d+\)$", f"(Copy {next_num})", new_name)
        else:
            # (Copy) → (Copy 2)
            new_name = re.sub(r"\(Copy\)$", "(Copy 2)", new_name)
    else:
        # No (Copy) yet → add (Copy)
        new_name = f"{new_name} (Copy)"

    # Ensure name is unique with a single query instead of a per-conflict loop
    base_new_name = new_name
    existing_names_result = await db.execute(
        select(Bot.name).where(
            Bot.user_id == current_user.id,
            Bot.name.like(f"{base_new_name}%"),
        )
    )
    existing_names = {row[0] for row in existing_names_result.all()}
    if new_name in existing_names:
        counter = 2
        while f"{base_new_name} {counter}" in existing_names:
            counter += 1
        new_name = f"{base_new_name} {counter}"

    # Create cloned bot — full config twin (stopped, zero reserved capital).
    # Do not copy runtime state (soft_ceiling_effective_max, last_* checks,
    # seasonality_paused, webhook_token secret). If the original used webhooks,
    # mint a fresh token so the clone can enable TradingView without sharing secrets.
    import secrets as _secrets

    cloned_webhook = None
    if getattr(original_bot, "webhook_token", None):
        cloned_webhook = _secrets.token_urlsafe(32)

    cloned_bot = Bot(
        name=new_name,
        description=original_bot.description,
        account_id=original_bot.account_id,  # Clone to same account
        strategy_type=original_bot.strategy_type,
        strategy_config=original_bot.strategy_config.copy() if original_bot.strategy_config else {},
        product_id=original_bot.product_id,
        product_ids=original_bot.product_ids.copy() if original_bot.product_ids else [],
        split_budget_across_pairs=original_bot.split_budget_across_pairs,
        budget_percentage=original_bot.budget_percentage,
        exchange_type=original_bot.exchange_type,
        market_type=getattr(original_bot, "market_type", None) or "spot",
        chain_id=getattr(original_bot, "chain_id", None),
        dex_router=getattr(original_bot, "dex_router", None),
        rpc_url=getattr(original_bot, "rpc_url", None),
        wallet_address=getattr(original_bot, "wallet_address", None),
        # wallet_private_key intentionally NOT copied
        check_interval_seconds=original_bot.check_interval_seconds,
        bot_rebalancer_enabled=bool(
            getattr(original_bot, "bot_rebalancer_enabled", False)
        ),
        bot_rebalancer_target_pct=float(
            getattr(original_bot, "bot_rebalancer_target_pct", 0.0) or 0.0
        ),
        webhook_token=cloned_webhook,
        reserved_btc_balance=0.0,  # Don't copy reserved balances - user must allocate fresh
        reserved_usd_balance=0.0,
        reserved_usd_for_longs=0.0,
        reserved_btc_for_shorts=0.0,
        is_active=False,  # Start stopped
        seasonality_paused=False,
        created_at=utcnow(),
        updated_at=utcnow(),
        user_id=current_user.id,
    )

    db.add(cloned_bot)
    await db.commit()
    await db.refresh(cloned_bot)

    # Copy bot_products from original bot
    pair_list = original_bot.product_ids.copy() if original_bot.product_ids else []
    if not pair_list and original_bot.product_id:
        pair_list = [original_bot.product_id]
    for pid in pair_list:
        if pid:
            db.add(BotProduct(bot_id=cloned_bot.id, product_id=pid))
    if pair_list:
        await db.commit()
        await db.refresh(cloned_bot)

    bot_response = BotResponse.model_validate(cloned_bot)
    sanitize_bot_response(bot_response, cloned_bot, reveal_secret=True)
    return bot_response


@router.post("/{bot_id}/copy-to-account", response_model=BotResponse, status_code=201)
async def copy_bot_to_account(
    bot_id: int,
    target_account_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE))
):
    """
    Copy bot configuration to a different account (e.g., live to paper trading or vice versa)

    Creates a copy of the bot with:
    - Same strategy and configuration
    - Same trading pairs
    - Assigned to target account
    - Name suffix indicating source account type
    - Starts in stopped state (is_active = False)
    - No positions copied (fresh start)
    - Reserved balances reset to 0
    """
    # Get original bot — accessible to owner and managers
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    original_bot = result.scalars().first()

    if not original_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Get target account — must be owned or managed by caller
    account_query = select(Account).where(
        Account.id == target_account_id,
        manager_accounts_filter(current_user.id),
    )
    account_result = await db.execute(account_query)
    target_account = account_result.scalars().first()

    if not target_account:
        raise HTTPException(status_code=404, detail="Target account not found or not accessible")

    # Generate new name with account type suffix
    new_name = original_bot.name

    # Determine suffix based on target account type
    if target_account.is_paper_trading:
        suffix = " (Paper)"
    else:
        suffix = f" ({target_account.name})"

    # Remove existing suffixes first
    import re
    new_name = re.sub(r" \((Paper|Copy.*?)\)$", "", new_name)
    new_name = f"{new_name}{suffix}"

    # Ensure name is unique
    counter = 2
    base_new_name = new_name
    while True:
        name_check_query = select(Bot).where(Bot.name == new_name, Bot.user_id == current_user.id)
        name_check_result = await db.execute(name_check_query)
        if not name_check_result.scalars().first():
            break
        new_name = f"{base_new_name} {counter}"
        counter += 1

    # Create copied bot
    copied_bot = Bot(
        name=new_name,
        description=original_bot.description,
        account_id=target_account_id,
        strategy_type=original_bot.strategy_type,
        strategy_config=original_bot.strategy_config.copy() if original_bot.strategy_config else {},
        product_id=original_bot.product_id,
        product_ids=original_bot.product_ids.copy() if original_bot.product_ids else [],
        split_budget_across_pairs=original_bot.split_budget_across_pairs,
        budget_percentage=original_bot.budget_percentage,
        reserved_btc_balance=0.0,  # Reset reserved balances
        reserved_usd_balance=0.0,
        reserved_usd_for_longs=0.0,
        reserved_btc_for_shorts=0.0,
        is_active=False,  # Start stopped
        check_interval_seconds=original_bot.check_interval_seconds,
        created_at=utcnow(),
        updated_at=utcnow(),
        user_id=current_user.id,
    )

    db.add(copied_bot)
    await db.commit()
    await db.refresh(copied_bot)

    # Copy bot_products from original bot
    pair_list = original_bot.product_ids.copy() if original_bot.product_ids else []
    if not pair_list and original_bot.product_id:
        pair_list = [original_bot.product_id]
    for pid in pair_list:
        if pid:
            db.add(BotProduct(bot_id=copied_bot.id, product_id=pid))
    if pair_list:
        await db.commit()
        await db.refresh(copied_bot)

    logger.info(f"Copied bot {bot_id} to account {target_account_id} as bot {copied_bot.id}")

    bot_response = BotResponse.model_validate(copied_bot)
    sanitize_bot_response(bot_response, copied_bot, reveal_secret=False)
    return bot_response


class BotLinkRequest(BaseModel):
    target_account_id: int
    acknowledge_live_risk: bool = False


class BotSyncRequest(BaseModel):
    target_bot_id: Optional[int] = None
    target_account_id: Optional[int] = None
    acknowledge_live_risk: bool = False
    scope: Literal["all", "definition", "items"] = "all"


async def _bot_link_response(
    db: AsyncSession, bot: Bot, *, reveal_secret: bool = False,
    synced_bot_ids: Optional[List[int]] = None,
) -> dict:
    """Serialize a bot with its manual-sync link status (link group + drift)."""
    response = BotResponse.model_validate(bot)
    response.link_group_id = bot.link_group_id
    response.linked_account_ids = (
        await get_linked_accounts_map(db, Bot, [bot])
    ).get(bot.id, [])
    response.in_sync = (await bots_in_sync_map(db, [bot])).get(bot.id, True)
    sanitize_bot_response(response, bot, reveal_secret=reveal_secret)
    data = response.model_dump(mode="json")
    if synced_bot_ids is not None:
        data["synced_bot_ids"] = synced_bot_ids
    return data


@router.post("/{bot_id}/link-to-account", status_code=201)
async def link_bot_to_account(
    bot_id: int,
    body: BotLinkRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
):
    """Create a linked config twin of a bot on another account.

    The twin starts stopped with zero reserved balances, copies strategy,
    parameters, pairs, and budget settings, and shares the source's
    link_group_id for later manual sync. Sync toward a non-paper (live)
    account requires acknowledge_live_risk=true.
    """
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    source_bot = result.scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    account_query = select(Account).where(
        Account.id == body.target_account_id,
        manager_accounts_filter(current_user.id),
    )
    account_result = await db.execute(account_query)
    target_account = account_result.scalars().first()
    if not target_account:
        raise HTTPException(status_code=404, detail="Target account not found or not accessible")
    if source_bot.account_id is not None and target_account.id == source_bot.account_id:
        raise HTTPException(
            status_code=400, detail="Target account must be different from source account"
        )
    if not target_account.is_active:
        raise HTTPException(status_code=400, detail="Target account is inactive")
    await ensure_live_ack_for_accounts([target_account], body.acknowledge_live_risk)

    write_uid = target_account.user_id if target_account.user_id is not None else current_user.id
    new_bot = await clone_bot_to_link_account(
        db, source_bot, target_account, write_uid, link=True,
    )
    await db.commit()
    await db.refresh(new_bot)

    logger.info(f"Linked bot {bot_id} to account {target_account.id} as bot {new_bot.id}")
    return await _bot_link_response(db, new_bot, reveal_secret=True)


@router.post("/{bot_id}/sync-to-linked")
async def sync_bot_to_linked(
    bot_id: int,
    body: BotSyncRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
):
    """Manually push this bot's config to linked siblings (config only, never trades).

    Default: every sibling in the link group. Narrow with target_bot_id or
    target_account_id. Scope is "all" (default) or "definition" (identical:
    the bot config has no separate item set); "items" is rejected with 400.
    Sync toward a non-paper (live) account requires acknowledge_live_risk=true.
    Enabled/paused state, positions, orders, balances, and runtime fields are
    never touched.
    """
    if body.scope == "items":
        raise HTTPException(
            status_code=400,
            detail="Bots have no items to sync: scope must be 'all' or 'definition'",
        )
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    source_bot = result.scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    targets = await resolve_bot_sync_targets(
        db,
        current_user,
        source_bot,
        target_bot_id=body.target_bot_id,
        target_account_id=body.target_account_id,
        acknowledge_live_risk=body.acknowledge_live_risk,
    )
    synced = await sync_bot_config(db, source_bot, [t.id for t in targets], scope=body.scope)
    await db.commit()
    await db.refresh(source_bot)
    return await _bot_link_response(
        db, source_bot, synced_bot_ids=[s.id for s in synced],
    )


@router.get("/{bot_id}/sync-preview")
async def bot_sync_preview(
    bot_id: int,
    target_bot_id: Optional[int] = Query(
        None, description="Preview only this sibling (default: all siblings in the link group)",
    ),
    scope: Literal["all", "definition", "items"] = Query(
        "all", description="Preview the whole config or definition only (bots have no items)",
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Read-only preview of what POST sync-to-linked would change per sibling.

    Compares the same config lists the sync copies (never a second
    allowlist) and reports field diffs plus added/removed trading pairs,
    keyed by sibling bot ID. Values are JSON-safe primitives. Performs no
    writes. Scope "items" is rejected with 400: the bot config has no
    separate item set, so pairs ride with the definition.
    """
    if scope == "items":
        raise HTTPException(
            status_code=400,
            detail="Bots have no items to sync: scope must be 'all' or 'definition'",
        )
    query = select(Bot).where(Bot.id == bot_id, await _accessible_bot_filter(db, current_user.id))
    source_bot = (await db.execute(query)).scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")
    if not source_bot.link_group_id:
        raise HTTPException(status_code=400, detail="Bot is not linked to any group")
    sib_res = await db.execute(
        select(Bot).where(
            Bot.link_group_id == source_bot.link_group_id,
            Bot.user_id == source_bot.user_id,
            Bot.id != source_bot.id,
        )
    )
    siblings = list(sib_res.scalars().all())
    if target_bot_id is not None:
        siblings = [s for s in siblings if s.id == target_bot_id]
        if not siblings:
            raise HTTPException(
                status_code=404, detail="Target bot not found in this link group",
            )
    prod_res = await db.execute(
        select(BotProduct.bot_id, BotProduct.product_id).where(
            BotProduct.bot_id.in_([source_bot.id] + [s.id for s in siblings])
        )
    )
    products_by_bot: Dict[int, List[str]] = {}
    for row_bot_id, product_id in prod_res.fetchall():
        products_by_bot.setdefault(row_bot_id, []).append(product_id)
    source_products = products_by_bot.get(source_bot.id, [])
    return {
        s.id: bot_sync_diff(
            source_bot, s, source_products, products_by_bot.get(s.id, []), scope=scope,
        )
        for s in siblings
    }


@router.post("/{bot_id}/unlink")
async def unlink_bot_endpoint(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.BOTS_WRITE)),
):
    """Detach a bot from its link group (siblings are untouched)."""
    query = select(Bot).where(Bot.id == bot_id, await bot_write_filter(db, current_user.id))
    result = await db.execute(query)
    source_bot = result.scalars().first()
    if not source_bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    await unlink_bot_service(db, source_bot)
    await db.commit()
    await db.refresh(source_bot)
    return await _bot_link_response(db, source_bot)


@router.get("/{bot_id}/stats", response_model=BotStats)
async def get_bot_stats(
    bot_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Get statistics for a specific bot"""
    query = select(Bot).where(Bot.id == bot_id)
    query = query.where(await _accessible_bot_filter(db, current_user.id))
    result = await db.execute(query)
    bot = result.scalars().first()

    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    # Get all positions for this bot
    all_pos_query = select(Position).where(
        Position.bot_id == bot.id,
        Position.account_id == bot.account_id,
    )
    all_result = await db.execute(all_pos_query)
    all_positions = all_result.scalars().all()

    open_positions = [p for p in all_positions if p.status == "open"]
    closed_positions = [p for p in all_positions if p.status == "closed"]

    # Calculate total profit
    total_profit = sum(p.profit_quote for p in closed_positions if p.profit_quote)

    # Win rate: exclude manual closes (user intervention) from both numerator and denominator
    bot_driven_positions = [p for p in closed_positions if p.exit_reason != "manual"]
    winning_positions = [p for p in bot_driven_positions if p.profit_quote and p.profit_quote > 0]
    win_rate = (len(winning_positions) / len(bot_driven_positions) * 100) if bot_driven_positions else 0.0

    # Check for both "max_concurrent_deals" and "max_concurrent_positions" (used by bull_flag)
    max_concurrent_deals = (
        bot.strategy_config.get("max_concurrent_deals")
        or bot.strategy_config.get("max_concurrent_positions")
        or 1
    )

    try:
        coinbase = await get_exchange_client_for_account(db, bot.account_id)
        if coinbase is None:
            raise RuntimeError(f"No exchange client for account {bot.account_id}")
        quote_currency = bot.get_quote_currency()

        aggregate_value = await coinbase.calculate_market_budget(quote_currency)
        position_prices = await fetch_position_prices(
            coinbase,
            [position.product_id for position in open_positions if position.product_id],
        )
        budget = calculate_budget_utilization(
            bot, open_positions, position_prices, {quote_currency: aggregate_value},
        )
    except Exception as e:
        logger.error(f"Error calculating budget for bot {bot_id}: {e}")
        # Don't fail the whole request if budget calc fails
        budget = {
            "insufficient_funds": False,
            "budget_utilization_percentage": 0.0,
        }

    return BotStats(
        total_positions=len(all_positions),
        open_positions=len(open_positions),
        closed_positions=len(closed_positions),
        max_concurrent_deals=max_concurrent_deals,
        total_profit_btc=total_profit,
        total_profit_quote=total_profit,  # Same value, field name frontend expects
        quote_currency=bot.get_quote_currency(),
        win_rate=win_rate,
        insufficient_funds=budget["insufficient_funds"],
        budget_utilization_percentage=budget["budget_utilization_percentage"],
    )
