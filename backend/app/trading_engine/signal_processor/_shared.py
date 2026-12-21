"""Shared helpers for the signal_processor package.

Internal module — consumers should import through app.trading_engine.signal_processor.
Split out of the original monolithic signal_processor.py as part of
code-quality Phase 5.1.
"""

import logging
from app.utils.timeutil import utcnow
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.indicators.indicator_calculator import IndicatorCalculator
from app.models import OrderHistory, Position, Signal
from app.trading_engine.ladder_exit import (
    cancel_steps_if_position_closed, exit_size_override, last_position_trade, prepare_market_exit,
)
from app.trading_engine.position_quote import deployed_quote
from app.trading_engine.sell_executor import execute_sell
from app.trading_engine.dynamic_ceiling import apply_dynamic_ceiling
from app.trading_engine.trade_context import TradeContext
from app.trading_engine.soft_ceiling_config import (
    get_configured_max_concurrent_deals,
    is_soft_ceiling_enabled,
    largest_quote_minimum,
    soft_ceiling_max,
)

logger = logging.getLogger(__name__)

# Last ungated soft-ceiling per bot id — recompute-then-commit anchor: while a
# target-configured bot is gated, the ceiling never exceeds this (idle deposit
# cash cannot raise it). Only target-configured bots are tracked.
_soft_ceiling_committed: Dict[int, int] = {}

# Module-level singleton — IndicatorCalculator is stateless, no need to re-instantiate per call
_indicator_calc = IndicatorCalculator()


async def _record_signal(
    db: AsyncSession,
    position: "Position",
    signal_type: str,
    action_taken: str,
    reason: str,
    current_price: float,
    signal_data: Optional[Dict[str, Any]] = None,
) -> Signal:
    """Create and persist a Signal record.

    Deduplicates the repeated Signal-creation pattern found throughout
    the buy/sell decision functions.
    """
    signal = Signal(
        position_id=position.id,
        timestamp=utcnow(),
        signal_type=signal_type,
        macd_value=(signal_data or {}).get("macd_value", 0),
        macd_signal=(signal_data or {}).get("macd_signal", 0),
        macd_histogram=(signal_data or {}).get("macd_histogram", 0),
        price=current_price,
        action_taken=action_taken,
        reason=reason,
    )
    db.add(signal)
    await db.commit()
    return signal


async def _is_duplicate_failed_order(
    db: AsyncSession, bot_id: int, product_id: str, trade_type: str,
    error_message: str, position: Optional["Position"] = None,
) -> bool:
    """Check if the most recent failed order for this deal+trade_type has the same error."""
    query = (
        select(OrderHistory.error_message)
        .where(
            OrderHistory.bot_id == bot_id,
            OrderHistory.product_id == product_id,
            OrderHistory.trade_type == trade_type,
            OrderHistory.status == "failed",
        )
    )
    if position is not None:
        query = query.where(OrderHistory.position_id == position.id)
    else:
        query = query.where(OrderHistory.position_id.is_(None))
    result = await db.execute(query.order_by(OrderHistory.timestamp.desc()).limit(1))
    last_error = result.scalar_one_or_none()
    return last_error == error_message

# Cache previous market context for crossing detection (bot_id_product_id -> context).
# Bounded (LRU-ish: writers pop+reinsert, then evict the oldest) so entries for deleted
# bots / dropped pairs don't accumulate forever in a long-running process.
_previous_market_context: Dict[str, Dict[str, Any]] = {}
_MARKET_CONTEXT_MAX = 1000


def _calculate_market_context_with_indicators(
    candles: List[Dict[str, Any]],
    current_price: float,
    candles_by_timeframe: Optional[Dict[str, List[Dict[str, Any]]]] = None
) -> Dict[str, Any]:
    """
    Calculate market context with technical indicators for custom sell conditions

    Args:
        candles: Default candles (FIVE_MINUTE) for backward compatibility
        current_price: Current market price
        candles_by_timeframe: Optional dict of {timeframe: candles} for multi-timeframe support

    Returns a dict with timeframe-prefixed keys like:
    - THREE_MINUTE_bb_percent, THREE_MINUTE_bb_upper_20_2, etc.
    - FIVE_MINUTE_bb_percent, FIVE_MINUTE_bb_upper_20_2, etc.
    """
    result = {
        "price": current_price,
        "rsi": 50.0,
        "rsi_14": 50.0,
        "macd": 0.0,
        "macd_signal": 0.0,
        "macd_histogram": 0.0,
        "macd_12_26_9": 0.0,
        "macd_signal_12_26_9": 0.0,
        "macd_histogram_12_26_9": 0.0,
        "bb_percent": 50.0,
    }

    calc = _indicator_calc

    # Build candles_by_timeframe if not provided (backward compatibility)
    if candles_by_timeframe is None:
        candles_by_timeframe = {"FIVE_MINUTE": candles} if candles else {}

    # Calculate indicators for each timeframe
    for timeframe, tf_candles in candles_by_timeframe.items():
        if not tf_candles or len(tf_candles) < 20:
            # Not enough data - set neutral defaults for this timeframe
            candle_count = len(tf_candles) if tf_candles else 0
            logger.debug(
                f"  📊 {timeframe}: Not enough candles ({candle_count} < 20), using defaults"
            )
            result[f"{timeframe}_bb_percent"] = 50.0
            result[f"{timeframe}_bb_upper_20_2"] = current_price
            result[f"{timeframe}_bb_lower_20_2"] = current_price
            result[f"{timeframe}_bb_middle_20_2"] = current_price
            result[f"{timeframe}_price"] = current_price
            continue

        try:
            prices = [float(c.get("close", c.get("price", 0))) for c in tf_candles]

            # Calculate Bollinger Bands (20 period, 2 std dev)
            bb_upper, bb_middle, bb_lower = calc.calculate_bollinger_bands(prices, period=20, std_dev=2.0)

            # Calculate BB% = (price - lower) / (upper - lower) * 100
            if bb_upper and bb_lower and bb_upper != bb_lower:
                bb_percent = ((current_price - bb_lower) / (bb_upper - bb_lower)) * 100
            else:
                bb_percent = 50.0

            # Use defaults if calculation failed
            if bb_upper is None:
                bb_upper, bb_middle, bb_lower = current_price, current_price, current_price
                bb_percent = 50.0

            # Add timeframe-prefixed keys
            result[f"{timeframe}_bb_percent"] = bb_percent
            result[f"{timeframe}_bb_upper_20_2"] = bb_upper
            result[f"{timeframe}_bb_lower_20_2"] = bb_lower
            result[f"{timeframe}_bb_middle_20_2"] = bb_middle
            result[f"{timeframe}_price"] = current_price
            logger.debug(f"  📊 {timeframe}: BB%={bb_percent:.1f}%, upper={bb_upper:.8f}, lower={bb_lower:.8f}")

            # Also set non-prefixed bb_percent from the primary timeframe (first one)
            if "bb_percent" not in result or result["bb_percent"] == 50.0:
                result["bb_percent"] = bb_percent
                result["bb_upper_20_2"] = bb_upper
                result["bb_lower_20_2"] = bb_lower
                result["bb_middle_20_2"] = bb_middle

            # Calculate RSI and MACD from this timeframe (use first available)
            if result["rsi"] == 50.0 and len(prices) >= 15:
                rsi = calc.calculate_rsi(prices, period=14)
                if rsi is not None:
                    result["rsi"] = rsi
                    result["rsi_14"] = rsi

            if result["macd"] == 0.0:
                macd_line, signal_line, histogram = calc.calculate_macd(prices, 12, 26, 9)
                if macd_line is not None:
                    result["macd"] = macd_line
                    result["macd_signal"] = signal_line
                    result["macd_histogram"] = histogram
                    result["macd_12_26_9"] = macd_line
                    result["macd_signal_12_26_9"] = signal_line
                    result["macd_histogram_12_26_9"] = histogram

            result[f"{timeframe}_indicators_valid"] = True

        except Exception as e:
            # Fail fast (finding M2): a calculation fault is NOT "market is
            # neutral". Fabricating BB values here would feed invented
            # inputs to sell decisions; instead mark the timeframe invalid
            # and let the sell path skip the cycle (force sells exempt).
            logger.warning(
                f"Error calculating {timeframe} indicators: {e} "
                f"— marking {timeframe} indicators invalid for this cycle"
            )
            result[f"{timeframe}_indicators_valid"] = False

    return result


_POSITION_NOT_SET = object()  # sentinel to distinguish None from not-provided


async def _handle_ai_failsafe(
    ctx: TradeContext, position: Position,
) -> Optional[Dict[str, Any]]:
    """Handle AI failsafe sell when signal analysis returned None.

    Only applies to ai_autonomous bots with an existing position.
    Returns a result dict if failsafe was triggered, None otherwise.
    """
    db, exchange, trading_client = ctx.db, ctx.exchange, ctx.trading_client
    bot, product_id, current_price, strategy = ctx.bot, ctx.product_id, ctx.current_price, ctx.strategy
    if bot.strategy_type != "ai_autonomous" or position is None:
        return None

    logger.warning(f"  🛡️ AI analysis failed for {product_id} - checking failsafe for position #{position.id}")

    # Check if failsafe should sell to protect profit
    should_sell_failsafe, failsafe_reason = await strategy.should_sell_failsafe(position, current_price)

    if not should_sell_failsafe:
        logger.info(f"  Failsafe checked but not triggered: {failsafe_reason}")
        return None

    logger.warning(f"  🛡️ FAILSAFE ACTIVATED: {failsafe_reason}")

    # Re-fetch position from DB to guard against TOCTOU: the limit order
    # monitor or a concurrent pair task could have closed the position
    # between the initial fetch and this failsafe execution.
    from app.trading_engine.position_manager import get_active_position
    fresh_position = await get_active_position(db, bot, product_id)
    if fresh_position is None or fresh_position.status != "open":
        logger.warning(
            f"  ⚠️ Position #{position.id} was closed by another process "
            f"before failsafe could execute — skipping"
        )
        return {
            "action": "failsafe_position_already_closed",
            "reason": "Position closed by another process before failsafe execution",
            "position_id": position.id,
        }
    position = fresh_position

    # Failsafe is a hard safety net: cancel any resting limit close / ladder / entry
    # orders and force a market exit. A far-from-market limit must not block
    # profit protection when AI analysis has already failed.
    closed, free_base = await prepare_market_exit(db, exchange, position)
    if closed:
        # Booked ladder fills already closed the position: nothing to sell, report their real P&L.
        logger.warning(f"  🛡️ Failsafe: position #{position.id} already closed by limit-ladder fills")
        return {
            "action": "failsafe_sell",
            "reason": failsafe_reason,
            "signal": None,
            "trade": await last_position_trade(db, position),
            "position": position,
            "profit_quote": position.profit_quote or 0.0,
            "profit_percentage": position.profit_percentage or 0.0,
        }
    if free_base <= 0:
        logger.error(
            f"  🛡️ Failsafe held for position #{position.id}: ladder step cancel failed, "
            f"all base still resting; retrying next cycle"
        )
        return {
            "action": "failsafe_sell_failed",
            "reason": f"{failsafe_reason} (waiting: ladder step cancel failed)",
            "position_id": position.id,
        }
    failsafe_signal = {
        "signal_type": "sell",
        "confidence": 100,
        "reasoning": failsafe_reason,
    }
    override = exit_size_override(position, free_base)
    if override is not None:
        failsafe_signal["_base_amount_override"] = override  # never sell base a resting step reserves

    trade, profit_quote, profit_pct = await execute_sell(
        db=db,
        exchange=exchange,
        trading_client=trading_client,
        bot=bot,
        product_id=product_id,
        position=position,
        current_price=current_price,
        signal_data=failsafe_signal,
        force_market=True,
    )
    await cancel_steps_if_position_closed(db, exchange, position)

    if trade is None:
        logger.error(
            f"  🛡️ Failsafe market sell did not produce a fill for position "
            f"#{position.id} — position may still be open"
        )
        return {
            "action": "failsafe_sell_failed",
            "reason": failsafe_reason,
            "position_id": position.id,
        }

    # Record signal for market sell
    await _record_signal(db, position, "sell", "sell", failsafe_reason, current_price)

    logger.warning(f"  🛡️ FAILSAFE SELL COMPLETED: Profit protected at {profit_pct:.2f}%")

    return {
        "action": "failsafe_sell",
        "reason": failsafe_reason,
        "signal": None,
        "trade": trade,
        "position": position,
        "profit_quote": profit_quote,
        "profit_percentage": profit_pct,
    }


async def _calculate_budget(
    ctx: TradeContext, position: Optional[Position],
    quote_currency: str, aggregate_value: Optional[float],
    effective_max_deals: Optional[int] = None,
) -> tuple:
    """Calculate budget allocation for the bot.

    Returns (quote_balance, aggregate_value) tuple.

    Args:
        effective_max_deals: Pre-computed soft-ceiling-clamped max deals.
            If None, falls back to raw max_concurrent_deals from strategy config.
    """
    db, exchange = ctx.db, ctx.exchange
    bot, product_id = ctx.bot, ctx.product_id
    logger.debug(f"Bot budget_percentage: {bot.budget_percentage}%, quote_currency: {quote_currency}")
    if bot.budget_percentage > 0:
        # Bot uses percentage-based budgeting - calculate aggregate value.
        # CRITICAL: Only considers assets in this bot's quote currency market
        # (e.g., USD bot gets a percentage of USD-market assets, not BTC).
        aggregate_value = await exchange.calculate_market_budget(
            quote_currency, bypass_cache=True
        )
        logger.debug(f"Aggregate {quote_currency} value: {aggregate_value}")
        logger.info(f"  💰 Aggregate {quote_currency} value: {aggregate_value}")

    reserved_balance = bot.get_reserved_balance(aggregate_value)
    logger.debug(f"Reserved balance (total bot budget): {reserved_balance:.8f}")
    if reserved_balance > 0:
        # Use soft-ceiling-clamped max deals if provided, else raw config value
        deals_for_split = (
            effective_max_deals
            if effective_max_deals is not None
            else max(bot.strategy_config.get("max_concurrent_deals", 1), 1)
        )

        # Only split budget if split_budget_across_pairs is enabled
        # (deal-based: each deal gets full budget by default)
        if bot.split_budget_across_pairs:
            per_position_budget = reserved_balance / deals_for_split
        else:
            per_position_budget = reserved_balance

        # Quote already deployed into open positions on THIS pair (the
        # existing-deal remainder below, and reported for context).
        from sqlalchemy import func as sa_func, case
        # Direction-aware deployed quote (SQL mirror of position_quote.deployed_quote):
        # longs accumulate total_quote_spent, shorts accumulate short_total_sold_quote
        # (total_quote_spent stays 0 for shorts, which would otherwise under-count
        # deployed quote and over-allocate concurrent same-pair shorts).
        _deployed_col = case(
            (Position.direction == "short", Position.short_total_sold_quote),
            else_=Position.total_quote_spent,
        )
        sum_result = await db.execute(
            select(sa_func.coalesce(sa_func.sum(_deployed_col), 0.0)).where(
                Position.bot_id == bot.id, Position.status == "open", Position.product_id == product_id
            )
        )
        # float(): the SQL SUM can come back as Decimal (and as a non-numeric
        # stand-in from a mocked session); the remainder math below compares it.
        total_in_positions = float(sum_result.scalar() or 0.0)
        if position is not None:
            # Existing deal without its own per-deal cap: pair budget minus what
            # is already deployed on the pair. F7: floored at 0 — deployment can
            # exceed the budget (grace-SO over-allocation) and a negative
            # available budget is never a real budget.
            quote_balance = max(0.0, per_position_budget - total_in_positions)
        elif bot.split_budget_across_pairs:
            # SPLIT mode: per_position_budget is THIS deal's own share
            # (reserved_balance / max_deals). Sibling deals on the pair each
            # fund their own share, so their deployment must NOT be subtracted.
            # Subtracting it was the prod bug: the first deal's deployment —
            # including its grace-SO over-allocation — reduced the second deal's
            # share and drove it negative (prod bot 50: -14.938 USD), blocking
            # the deal. The aggregate budget still caps the share: it derives
            # from the aggregate-derived reserved_balance.
            quote_balance = min(per_position_budget, reserved_balance)
        else:
            # FULL mode: per_position_budget is the pool the whole pair draws
            # from — sibling deals spend from that same pool, so their
            # deployment MUST be subtracted, or N simultaneous same-pair deals
            # would each take the full pool and deploy N× the budget on a real
            # account.
            pool_remaining = per_position_budget - total_in_positions
            if pool_remaining > 0:
                quote_balance = pool_remaining
            else:
                # Never negative: the pool is simply exhausted.
                quote_balance = 0.0
                if total_in_positions > 0:
                    # Name the cause so the blocker isn't read as a generic
                    # "insufficient balance" (a sibling's grace safety order can
                    # push its own deployment past the pool).
                    ctx.budget_note = (
                        f"pair pool exhausted by sibling deal(s) on {product_id}"
                        f" ({total_in_positions:.8f} {quote_currency} deployed ≥ this"
                        f" deal's {per_position_budget:.8f} {quote_currency} pool;"
                        f" incl. grace-SO over-allocation)"
                    )
                    logger.warning(
                        f"  💰 BUDGET BLOCKER: pair pool for {product_id} exhausted by"
                        f" sibling deal(s): {total_in_positions:.8f} {quote_currency}"
                        f" already deployed ≥ this deal's"
                        f" {per_position_budget:.8f} {quote_currency} pool"
                        f" (incl. grace-SO over-allocation) — available clamped to 0"
                    )

        # For safety orders (position already exists), use the position's own allocated budget
        # instead of pair-level budget which can over-subtract when multiple positions share a pair
        if position and position.max_quote_allowed:
            # "Spent so far" is direction-aware (single source of truth in
            # trading_engine.position_quote): longs accumulate total_quote_spent,
            # shorts accumulate short_total_sold_quote (total_quote_spent stays 0 for
            # shorts, which otherwise left the remainder at the FULL budget).
            _deployed_quote = deployed_quote(position)
            quote_balance = position.max_quote_allowed - _deployed_quote

            # Grace safety orders: once a deal has spent its CONFIGURED safety orders,
            # expand THIS deal's budget just-in-time to cover the grace (bonus) SOs —
            # exactly what manually bumping "Max Safety Orders" does (compute_resize_budget).
            # Grace is excluded from every up-front/planning budget (those keep using the
            # configured count); only an already-in-grace deal's own ceiling grows, so
            # most deals keep the lean planned budget. (PRP: grace-safety-orders; rule 13:
            # same budget formula, just the effective count.)
            cfg = position.strategy_config_snapshot or {}
            if int(cfg.get("grace_safety_orders", 0) or 0) > 0:
                from app.strategies.safety_order_calculator import (
                    count_deployed_safety_orders, entry_trades_for_position,
                )
                from app.trading_engine.position_manager import compute_grace_expanded_budget
                # entry trades = buys for a long, sells for a short — using buys-only
                # left base_sz = 0 for shorts, silently disabling grace on short deals.
                entries = sorted(
                    entry_trades_for_position(position),
                    key=lambda t: t.timestamp,
                )
                deployed = count_deployed_safety_orders(entries)
                base_sz = (entries[0].quote_amount if entries else 0.0) or 0.0
                eff_cost = compute_grace_expanded_budget(cfg, deployed, base_sz, aggregate_value or 0.0)
                if eff_cost > position.max_quote_allowed:
                    logger.info(
                        f"  🌱 Grace SOs active for position #{position.id}: budget"
                        f" {position.max_quote_allowed:.8f} → {eff_cost:.8f}"
                    )
                    position.max_quote_allowed = eff_cost
                    quote_balance = position.max_quote_allowed - _deployed_quote

        split_mode = "SPLIT" if bot.split_budget_across_pairs else "FULL"
        # Say how a new deal's budget relates to the siblings, or the log reads
        # as if the two lines were subtracted (this is the log that diagnosed
        # the prod bug).
        if position is not None:
            available_label = ""
        elif bot.split_budget_across_pairs:
            available_label = " for new deal (own share; siblings not deducted)"
        else:
            available_label = " for new deal (shared pair pool; siblings deducted)"
        if bot.budget_percentage > 0:
            logger.info(
                f"  💰 Bot budget ({split_mode}):"
                f" {bot.budget_percentage}% of aggregate ({reserved_balance:.8f}),"
                f" Max deals: {deals_for_split},"
                f" Per-position: {per_position_budget:.8f},"
                f" In positions: {total_in_positions:.8f},"
                f" Available{available_label}: {quote_balance:.8f}"
            )
        else:
            logger.info(
                f"  💰 Bot reserved balance ({split_mode}): {reserved_balance},"
                f" Max deals: {deals_for_split},"
                f" Per-position: {per_position_budget:.8f},"
                f" In positions: {total_in_positions},"
                f" Available{available_label}: {quote_balance}"
            )
    else:
        # Fail closed (C2): reserved <= 0 means the bot has no budget —
        # never fall back to the total portfolio quote balance, which would
        # silently re-scope an unconfigured/zero-budget bot to 100% of the
        # account. Block the deal with quote_balance 0 and name the cause.
        quote_balance = 0.0
        ctx.budget_note = (
            f"no reserved balance for bot on {product_id}"
            f" (reserved balance {reserved_balance} {quote_currency});"
            f" deal blocked — configure a bot budget to trade"
        )
        logger.warning(
            f"  💰 BUDGET BLOCKER: bot has no reserved balance"
            f" ({reserved_balance} {quote_currency}) for {product_id}"
            f" — deal blocked, no fallback to total portfolio balance"
        )

    return quote_balance, aggregate_value


async def calculate_soft_ceiling(
    ctx: TradeContext, aggregate_value: float,
) -> int:
    """Calculate the 'soft ceiling' for concurrent deals based on budget.

    Determines how many deals the bot can safely open while ensuring every deal
    (including all safety orders) can meet the exchange's minimum order size
    for the 'most expensive' coin in the bot's selected pairs.

    Deal exchange (Step 1c, B1/T2): the RETURN value is the COUNTING max —
    every clamp below is applied against the effective max (configured +
    net borrowed slots, from the one resolver). The pre-exchange SIZING max
    (same pipeline, configured clamp basis) is recorded on
    ``ctx.sizing_max_deals``; split divisors must use that field, never
    this return value, so borrowed slots never resize deals.
    """
    from app.services.rebalance.deal_exchange_resolver import effective_counting_max

    bot, strategy, exchange = ctx.bot, ctx.strategy, ctx.exchange
    # Duck-typed contexts without a DB session cannot consult the ledger:
    # counting falls back to the configured basis (the resolver's own
    # non-participant result).
    ctx_db = getattr(ctx, "db", None)
    if not is_soft_ceiling_enabled(bot):
        # Soft-ceiling-off path: no budget clamp at all, but the counting
        # max still carries borrowed slots (Attack 2: this early return
        # bypassed the clamp entirely, so the resolver applies here too).
        configured = int(strategy.config.get("max_concurrent_deals", 1) or 1)
        ctx.sizing_max_deals = configured
        if ctx_db is None:
            return configured
        return await effective_counting_max(ctx_db, bot, configured)

    # 1. Total bot budget
    total_budget = bot.get_reserved_balance(aggregate_value)
    if total_budget <= 0:
        ctx.sizing_max_deals = 1
        # Zero-counting invariant: a fully lent bot (counting max 0) stays
        # at 0 even on this no-budget early return; sizing keeps its 1.
        if ctx_db is not None:
            _configured = get_configured_max_concurrent_deals(strategy.config)
            if await effective_counting_max(ctx_db, bot, _configured) == 0:
                return 0
        return 1

    # 2. Get DCA multiplier (total capital needed for 1 full deal cycle relative to base order)
    from app.strategies.safety_order_calculator import get_total_multiplier
    multiplier = get_total_multiplier(strategy.config)

    # 3. Find the largest minimum order size among the selected pairs
    # (The 'worst case' coin that dictates our ceiling; one lookup per quote)
    product_ids = bot.product_ids or [bot.product_id]
    max_min_quote = await largest_quote_minimum(exchange, product_ids)

    if max_min_quote <= 0:
        max_min_quote = 1.0  # Fallback for USD pairs

    # 4. Calculate required budget for ONE deal of the 'worst case' coin
    # Each base/safety order must be at least max_min_quote.
    # In auto-calculate mode, they are roughly equal if scales are 1.0.
    # Safe estimate: 1 deal needs (max_min_quote * multiplier)
    required_per_deal = max_min_quote * multiplier

    # 5-6. Effective max deals = floor(budget / per-deal), clamped to 1..user max.
    # Two bases from the same budget-derived figure (Step 1c): SIZING clamps
    # to the configured user max; COUNTING clamps to the resolver's
    # effective max (configured + net borrowed slots). The budget-derived
    # cap itself is computed from the configured budget either way — only
    # the clamp's ceiling changes.
    user_max = get_configured_max_concurrent_deals(strategy.config)
    counting_user_max = (
        user_max if ctx_db is None else await effective_counting_max(ctx_db, bot, user_max)
    )
    sizing_max = soft_ceiling_max(total_budget, required_per_deal, user_max)
    # Zero-counting invariant (GPT review fix 2): soft_ceiling_max clamps
    # its result to >= 1 — correct for sizing/configured paths, but a
    # counting user max of 0 (a fully lent bot) must stay 0, so the
    # counting value bypasses the clamp instead of being raised to 1.
    effective_max = (
        0 if counting_user_max == 0
        else soft_ceiling_max(total_budget, required_per_deal, counting_user_max)
    )

    # 7. Dynamic decay (single choke point; default off, grid skips). A failure
    # keeps the budget-derived cap (the looser, never-surprising direction).
    # The sizing path keeps the recompute+persist call exactly as before;
    # the counting path applies the stored cap read-side against the
    # counting user max (apply_stored_dynamic_cap is the authoritative
    # read-side application, so the recompute runs once).
    try:
        sizing_max = await apply_dynamic_ceiling(ctx.db, bot, sizing_max, user_max)
        from app.trading_engine.dynamic_ceiling import apply_stored_dynamic_cap
        effective_max = apply_stored_dynamic_cap(bot, effective_max, counting_user_max)
    except Exception as exc:
        logger.warning("Dynamic ceiling decay skipped for bot %s: %s", getattr(bot, "id", None), exc)
    # Dynamic step audit: apply_stored_dynamic_cap only lowers via min()
    # (its inner clamp_dynamic_cap floors at 1, but min(0, 1) == 0), so it
    # cannot raise a zero counting max — re-assert anyway so the invariant
    # does not depend on that implementation detail.
    if counting_user_max == 0:
        effective_max = 0

    # 8. Rebalance-pending hysteresis: target pct only selects tracked bots;
    # gated, clamp to the last UNGATED committed anchor (recompute-then-commit);
    # ungated, commit the recomputed value. Step 1c anchor rule: the anchor
    # stores the COUNTING max (this function's return, as before), and while
    # gated it clamps BOTH the counting and the sizing values — a gated bot's
    # caps never exceed the last committed counting max on either basis.
    from app.services.rebalance.rebalancer_gates import is_rebalancer_gated
    _target_configured = bool(
        getattr(bot, "bot_rebalancer_enabled", False)
        and (getattr(bot, "bot_rebalancer_target_pct", 0) or 0) > 0
    )
    if _target_configured and getattr(bot, "id", None) is not None:
        if is_rebalancer_gated(bot.id):
            _anchor = _soft_ceiling_committed.get(bot.id)
            if _anchor is None:
                _anchor = getattr(bot, "soft_ceiling_effective_max", None)
            if _anchor is not None and effective_max > int(_anchor):
                logger.info(
                    "  🏠 Soft Ceiling held at %s for gated bot %s"
                    " (rebalance-pending; raw recompute %s ignored)",
                    int(_anchor), bot.id, effective_max,
                )
                effective_max = int(_anchor)
            if _anchor is not None and sizing_max > int(_anchor):
                sizing_max = int(_anchor)
        else:
            _soft_ceiling_committed[bot.id] = effective_max

    # Hysteresis step audit: the gated branch only ever lowers
    # effective_max toward the anchor (never assigns above it) and the
    # ungated branch only records it, so neither can raise a zero
    # counting max — re-assert anyway, same rationale as the dynamic step.
    if counting_user_max == 0:
        effective_max = 0

    ctx.sizing_max_deals = sizing_max
    logger.info(
        f"  🏠 Soft Ceiling: budget={total_budget:.2f}, "
        f"min_req={max_min_quote:.2f}, mult={multiplier:.1f}, "
        f"user_max={user_max} -> result={effective_max}"
    )

    return effective_max
