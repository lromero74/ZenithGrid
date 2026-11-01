"""
Position management utilities for trading engine

Handles position CRUD operations:
- Getting active positions
- Counting open positions
- Creating new positions
"""

from app.utils.timeutil import utcnow
from datetime import datetime, timedelta
from typing import List, Mapping, Optional

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.exchange_clients.base import ExchangeClient
from app.models import Bot, Position
from app.utils.entry_gates import with_volume_gate_audit
from app.strategies.safety_order_calculator import (
    calculate_safety_order_size, resolve_fixed_base_order_size,
)


def calculate_expected_position_budget(config: dict, aggregate_value: float) -> float:
    """
    Calculate the expected total budget for a position including base order + safety orders.

    This handles both manual sizing mode AND fixed base orders with safety orders enabled.
    When using fixed base orders with safety orders, the total budget must include room
    for all potential safety orders to prevent over-allocation.

    Args:
        config: Bot strategy config with order sizing parameters
        aggregate_value: Total account liquidation value (for percentage calculations)

    Returns:
        Expected total budget for this position (base + all safety orders), or 0.0 if using percentage-based sizing
    """
    # CRITICAL: If auto-calculate is enabled, return 0 to use quote_balance as max_quote_allowed
    # Auto-calculate dynamically sizes orders based on available budget, not config values
    if config.get("auto_calculate_order_sizes", False):
        return 0.0

    # Handle manual sizing mode (original logic)
    if config.get("use_manual_sizing", False) and aggregate_value > 0:
        # Get order sizing config
        base_order_type = config.get("base_order_type", "percentage")
        base_order_value = config.get("base_order_value", 0.0)
        dca_order_type = config.get("dca_order_type", "percentage")
        dca_order_value = config.get("dca_order_value", 0.0)
        dca_multiplier = config.get("dca_order_multiplier", 1.0)
        max_dca_orders = config.get("manual_max_dca_orders", config.get("max_safety_orders", 3))

        total_expected = 0.0

        # Calculate base order amount
        if base_order_type == "percentage":
            total_expected += aggregate_value * (base_order_value / 100.0)
        else:
            total_expected += base_order_value

        # Calculate DCA orders amount (each can have multiplier)
        for i in range(max_dca_orders):
            order_size = dca_order_value * (dca_multiplier ** i)
            if dca_order_type == "percentage":
                total_expected += aggregate_value * (order_size / 100.0)
            else:
                total_expected += order_size

        return total_expected

    # Handle fixed base orders with safety orders (MACD Bot, etc.)
    base_order_type = config.get("base_order_type", "percentage")
    max_safety_orders = config.get("max_safety_orders", 0)

    # Only calculate total budget for fixed orders with safety orders enabled
    # NOTE: "fixed_usd" must be included — it's a real base_order_type option
    # (indicator_params), and omitting it made this return 0 for USD-fixed bots, so
    # max_quote_allowed fell back to the whole balance (no per-deal cap). The base/SO
    # sizing below already routes fixed_usd to the *_fixed (USD) fields via their else.
    if base_order_type in ["fixed", "fixed_btc", "fixed_usd"] and max_safety_orders > 0:
        total_expected = 0.0

        # Get base order size via the single source of truth (btc-vs-fixed selection).
        # Exchange-specific minimums are enforced by order_validation at execution time.
        base_order_size = resolve_fixed_base_order_size(config)
        total_expected += base_order_size

        # Calculate safety orders with volume scaling. auto_calculate_order_sizes
        # is guaranteed False here (early return above), so calculate_safety_order_size
        # — the single source of truth for SO sizing — yields identical numbers.
        for order_num in range(1, max_safety_orders + 1):
            total_expected += calculate_safety_order_size(config, base_order_size, order_num)

        return total_expected

    # For percentage-based orders or no safety orders, return 0 (use default per-position budget)
    return 0.0


def calculate_max_deal_cost(config: dict, base_order_size: float) -> float:
    """
    Calculate the true max cost of a deal: base order + all safety orders with volume scaling.

    Use this when calculate_expected_position_budget() returns 0 (percentage-based or auto-calc modes)
    and we need to derive the max cost from the position's actual first buy size.

    Args:
        config: Bot strategy config with safety order parameters
        base_order_size: The actual base order size (e.g. from the position's first trade)

    Returns:
        Total max cost (base + all safety orders)
    """
    if base_order_size <= 0:
        return 0.0

    total = base_order_size
    max_safety_orders = config.get("max_safety_orders", 0)

    if max_safety_orders <= 0:
        return total

    # Check for manual sizing mode (DCA orders)
    if config.get("use_manual_sizing", False):
        dca_order_type = config.get("dca_order_type", "percentage")
        dca_order_value = config.get("dca_order_value", 0.0)
        dca_multiplier = config.get("dca_order_multiplier", 1.0)
        max_dca_orders = config.get("manual_max_dca_orders", max_safety_orders)

        for i in range(max_dca_orders):
            order_size = dca_order_value * (dca_multiplier ** i)
            if dca_order_type == "percentage":
                # percentage of base order
                total += base_order_size * (order_size / 100.0)
            else:
                total += order_size
        return total

    # Standard safety order calculation — defer to calculate_safety_order_size,
    # the single source of truth (handles percentage_of_base, fixed/fixed_btc with
    # auto_calculate_order_sizes, legacy fallback, and volume scaling).
    for order_num in range(1, max_safety_orders + 1):
        total += calculate_safety_order_size(config, base_order_size, order_num)

    return total


def compute_grace_expanded_budget(
    config: dict, deployed_safety_orders: int, base_order_size: float, aggregate_value: float,
) -> float:
    """Just-in-time deal budget once a deal has crossed into its GRACE safety orders.

    Returns the deal cost for (configured + grace) safety orders — the exact value a
    manual bump of "Max Safety Orders" to that count would compute — but ONLY after the
    deal has already deployed its configured SOs. Returns 0.0 when grace doesn't apply,
    so the caller leaves ``max_quote_allowed`` untouched (grace stays invisible to the
    planned budget until actually needed). Reuses the SAME budget formulas with an
    effective count — no separate grace math (CLAUDE.md rule 13).
    """
    configured = int(config.get("max_safety_orders", 0) or 0)
    grace = int(config.get("grace_safety_orders", 0) or 0)
    if configured <= 0 or grace <= 0 or deployed_safety_orders < configured:
        return 0.0
    eff_config = {**config, "max_safety_orders": configured + grace}
    expanded = calculate_expected_position_budget(eff_config, aggregate_value or 0.0)
    if expanded <= 0:
        expanded = calculate_max_deal_cost(eff_config, base_order_size or 0.0)
    return expanded


async def get_active_position(db: AsyncSession, bot: Bot, product_id: str) -> Optional[Position]:
    """Get currently active position for this bot/pair combination"""
    query = (
        select(Position)
        # Trades are eagerly loaded because entry_trades_for_position() reads
        # position.trades in the async monitor/strategy path; removing this
        # lazy-loads -> MissingGreenlet.
        .options(selectinload(Position.trades))
        .where(
            Position.bot_id == bot.id,
            Position.account_id == bot.account_id,
            Position.product_id == product_id,  # Filter by pair for multi-pair support
            Position.status == "open",
        )
        .order_by(desc(Position.opened_at))
    )

    result = await db.execute(query)
    return result.scalars().first()


async def get_active_positions_for_pair(db: AsyncSession, bot: Bot, product_id: str) -> List[Position]:
    """Get ALL open positions for this bot/pair combination, ordered oldest first.

    Trades are eagerly loaded because entry_trades_for_position() reads
    position.trades in the async monitor/strategy path; removing this
    lazy-loads -> MissingGreenlet.
    """
    query = (
        select(Position)
        .options(selectinload(Position.trades))
        .where(
            Position.bot_id == bot.id,
            Position.account_id == bot.account_id,
            Position.product_id == product_id,
            Position.status == "open",
        )
        .order_by(Position.opened_at)  # oldest first
    )
    result = await db.execute(query)
    return list(result.scalars().all())


async def get_active_positions(db: AsyncSession, bot: Bot) -> List[Position]:
    """Get every open position for one exact bot/account scope.

    Trades are eagerly loaded because entry_trades_for_position() reads
    position.trades in the async monitor/strategy path; removing this
    lazy-loads -> MissingGreenlet.
    """
    query = (
        select(Position)
        .options(selectinload(Position.trades))
        .where(
            Position.bot_id == bot.id,
            Position.account_id == bot.account_id,
            Position.status == "open",
        )
        .order_by(Position.opened_at)
    )
    result = await db.execute(query)
    return list(result.scalars().all())


async def get_deal_cooldown_remaining(
    db: AsyncSession,
    bot: Bot,
    product_id: str,
    cooldown_seconds: float,
    *,
    now: datetime | None = None,
) -> float:
    """Return seconds remaining after this exact account last closed the pair."""
    if cooldown_seconds <= 0:
        return 0
    checked_at = now or utcnow()
    result = await db.execute(
        select(Position.closed_at)
        .where(
            Position.bot_id == bot.id,
            Position.account_id == bot.account_id,
            Position.product_id == product_id,
            Position.status == "closed",
            Position.closed_at >= checked_at - timedelta(seconds=cooldown_seconds),
        )
        .order_by(desc(Position.closed_at))
        .limit(1)
    )
    closed_at = result.scalar_one_or_none()
    if closed_at is None:
        return 0
    return max(cooldown_seconds - (checked_at - closed_at).total_seconds(), 0)


def all_positions_exhausted_safety_orders(
    positions: List[Position],
    max_safety_orders: int,
    *,
    entry_trade_level_totals: Mapping[int, int] | None = None,
) -> bool:
    """Check if every position has used all its safety orders.

    Uses count_deployed_safety_orders/entry_trades_for_position (the canonical
    SO-counting helpers) rather than ``buy_count - 1``: the old form under-counted
    cascade fills (one trade can deploy several SO levels via ``dca_levels``) and
    ignored shorts (whose entry trades are sells), so a new same-pair deal could
    open before existing positions truly ran out of safety orders.
    """
    from app.strategies.safety_order_calculator import (
        count_deployed_safety_orders, entry_trades_for_position,
    )
    if not positions:
        return True  # No positions = allowed to open first one
    for pos in positions:
        if entry_trade_level_totals is None:
            safety_count = count_deployed_safety_orders(entry_trades_for_position(pos))
        else:
            safety_count = count_deployed_safety_orders(
                (), total_levels=entry_trade_level_totals.get(pos.id, 0),
            )
        if safety_count < max_safety_orders:
            return False
    return True


async def get_open_positions_count(db: AsyncSession, bot: Bot) -> int:
    """Get count of all open positions for this bot (across all pairs)"""
    query = select(func.count(Position.id)).where(
        Position.bot_id == bot.id,
        Position.account_id == bot.account_id,
        Position.status == "open",
    )
    result = await db.execute(query)
    return result.scalar() or 0


async def get_next_user_attempt_number(db: AsyncSession, user_id: int) -> int:
    """Next attempt number for a user (max + 1, or 1 if none).

    Intentionally **user-scoped** (not account-scoped): one odometer across
    all of the user's accounts for UI continuity. This is not a balance or
    risk calculation — do not use for capital isolation.
    """
    query = select(func.max(Position.user_attempt_number)).where(Position.user_id == user_id)
    result = await db.execute(query)
    max_attempt_number = result.scalar()
    return (max_attempt_number or 0) + 1


async def get_next_user_deal_number(db: AsyncSession, user_id: int) -> int:
    """Next deal number for a user (max + 1, or 1 if none).

    Intentionally **user-scoped** (not account-scoped): one odometer across
    all of the user's accounts for UI continuity. Deal numbers are only for
    SUCCESSFUL deals (base order executed). Failed attempts get attempt_number
    only. Not used for capital isolation.
    """
    query = select(func.max(Position.user_deal_number)).where(Position.user_id == user_id)
    result = await db.execute(query)
    max_deal_number = result.scalar()
    return (max_deal_number or 0) + 1


async def create_position(
    db: AsyncSession,
    exchange: ExchangeClient,
    bot: Bot,
    product_id: str,
    quote_balance: float,
    quote_amount: float,
    aggregate_value: float = None,
    pattern_data: dict = None,
    direction: str = "long",
    volume_gate_audit: dict = None,
) -> Position:
    """
    Create a new position for this bot

    Args:
        db: Database session
        exchange: Exchange client instance (CEX or DEX)
        bot: Bot instance
        product_id: Trading pair
        quote_balance: Current per-position budget (BTC or USD)
        quote_amount: Amount of quote currency being spent on initial buy
        aggregate_value: Total account liquidation value (for manual sizing budget calc)
        pattern_data: Optional pattern data (bull_flag targets: entry, stop_loss, take_profit_target)
        direction: Position direction - "long" (buy) or "short" (sell)
        volume_gate_audit: Entry volume-gate audit dict for the snapshot
            (None = gate not evaluated on this path).
    """
    # Get BTC/USD price for USD tracking
    try:
        btc_usd_price = await exchange.get_btc_usd_price()
    except Exception:
        btc_usd_price = None

    # Get next user-specific attempt number (assigned BEFORE base order attempt)
    # Deal number will be assigned AFTER successful base order execution
    user_id = bot.user_id
    user_attempt_number = await get_next_user_attempt_number(db, user_id) if user_id else None

    # Calculate max_quote_allowed based on sizing mode
    # For manual sizing with percentage orders, use expected order totals
    # For AI mode or fixed orders, use the per-position budget
    config = bot.strategy_config or {}
    expected_budget = calculate_expected_position_budget(config, aggregate_value or 0)
    if expected_budget > 0:
        max_quote = expected_budget
    elif quote_amount > 0:
        # Auto-calculate or percentage mode: derive max deal cost from actual base order size
        max_deal_cost = calculate_max_deal_cost(config, quote_amount)
        max_quote = max_deal_cost if max_deal_cost > 0 else quote_balance
    else:
        max_quote = quote_balance

    position = Position(
        bot_id=bot.id,
        account_id=bot.account_id,  # Copy account_id from bot for filtering
        user_id=user_id,  # Owner (for user-specific numbers)
        user_attempt_number=user_attempt_number,  # Sequential attempt number (ALL attempts: success + failed)
        user_deal_number=None,  # Will be assigned AFTER successful base order execution
        product_id=product_id,  # Use the engine's product_id (specific pair being traded)
        status="open",
        direction=direction,  # "long" or "short" for bidirectional DCA
        opened_at=utcnow(),
        initial_quote_balance=quote_balance,
        max_quote_allowed=max_quote,  # Expected total based on order sizes
        total_quote_spent=0.0,
        total_base_acquired=0.0,
        average_buy_price=0.0,
        btc_usd_price_at_open=btc_usd_price,
        # Freeze config at position creation, carrying the volume-gate audit
        # (or the not-evaluated marker) under "entry_volume_gate".
        strategy_config_snapshot=with_volume_gate_audit(
            bot.strategy_config, volume_gate_audit
        ),
    )

    # If pattern data provided (e.g., bull_flag), set up trailing stops
    if pattern_data:
        import json
        position.entry_stop_loss = pattern_data.get("stop_loss")
        position.entry_take_profit_target = pattern_data.get("take_profit_target")
        position.trailing_stop_loss_price = position.entry_stop_loss
        position.trailing_stop_loss_active = True
        position.trailing_tp_active = False
        position.pattern_data = json.dumps(pattern_data)

    db.add(position)
    # Don't commit here - let caller commit after trade succeeds
    # This ensures position only persists if trade is successful
    await db.flush()  # Flush to get position.id but don't commit

    return position
