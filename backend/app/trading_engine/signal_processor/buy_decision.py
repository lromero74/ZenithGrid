"""Buy-side decision + execution for the signal processor.

Internal module — consumers should import through app.trading_engine.signal_processor.
Split out of the original monolithic signal_processor.py as part of
code-quality Phase 5.1.
"""

import asyncio
import logging
import weakref
from app.utils.timeutil import utcnow
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.currency_utils import format_with_usd, get_quote_currency
from app.models import BlacklistedCoin, Position
from app.services.exchange_paper import exchange_is_paper
from app.services.indicator_log_service import log_indicator_evaluation
from app.trading_engine.book_depth_guard import check_buy_slippage
from app.trading_engine.buy_executor import execute_buy
from app.trading_engine.restricted_pairs import check_pair_tradable, venue_for_bot
from app.trading_engine.signal_processor.collapse_gate import _safe_new_deal_block
from app.trading_engine.signal_processor.soft_block_gate import _evaluate_soft_block
from app.trading_engine.cancel_safe import (
    OrderFinalizeFailedDuringCancellation,
    buy_budget_exhausted,
)
from app.trading_engine.order_logger import OrderLogEntry, log_order_to_history
from app.trading_engine.perps_executor import execute_perps_open
from app.trading_engine.position_manager import (
    create_position,
    get_open_positions_count,
)
from app.trading_engine.sell_executor_short import execute_sell_short
from app.services.order_validation import get_product_minimums, validate_order_size
from app.trading_engine.signal_processor._shared import (
    _is_duplicate_failed_order,
    _record_signal,
    calculate_soft_ceiling,
)
from app.trading_engine.soft_ceiling_config import is_soft_ceiling_enabled
from app.trading_engine.trade_context import TradeContext
from app.trading_engine.signal_processor.post_admission_checks import (
    _enforce_sellable_floor,
    _run_post_admission_checks,
)
from app.trading_engine.signal_processor.buy_ceiling_reservation import (
    _bot_ceiling_reservations,
    _CeilingReservation,
    _ceiling_reservation_ctx,
    _release_ceiling_reservation,
)

logger = logging.getLogger(__name__)


async def _fail_new_position(
    db: AsyncSession,
    position: Position,
    message: str,
    *,
    protect_commit_from_cancellation: bool = False,
) -> None:
    """Mark a newly-created position as failed instead of leaving it
    orphaned open with zero fill and no recorded reason.

    Single source of truth (CLAUDE.md rule 13) for "the initial buy did not
    happen" across every path that can produce that outcome: a pre-trade
    guard (e.g. slippage) declining to proceed, a cancellation landing
    before order submission, a cancellation landing after submission where
    the finalize then definitively failed (see
    cancel_safe.OrderFinalizeFailedDuringCancellation), and any other
    exception during the buy attempt. Without this, a position sits open
    with $0 spent / 0 coins acquired forever — confirmed live on
    fedora.local: position #3942, stuck 17+ hours after Coinbase rejected
    the base order ("Orderbook is in limit only mode").

    protect_commit_from_cancellation=True shields the commit itself with
    asyncio.shield — use from inside a CancelledError handler (or anywhere a
    watchdog cancellation may land mid-cleanup), where a second cancellation
    could otherwise interrupt the commit and leave the position stuck open
    anyway (prod position #5056: executor-committed error, status open).

    Never raises: a failed commit is rolled back and retried once (a doomed
    transaction or transient connection loss right after the executor's own
    error commit must not orphan the position), and a still-failing marking
    is logged critically. Anything else pending on this session was already
    uncommittable once the first commit failed, so the fallback rollback
    loses nothing salvageable (e.g. a pending AI log row is only discarded
    when it could not have been committed anyway).
    """
    pid = getattr(position, "id", "?")

    async def _rollback_remark_and_commit() -> None:
        try:
            await db.rollback()
        except Exception:
            logger.critical(
                "Rollback before fail-marking position %s failed", pid, exc_info=True,
            )
        db.add(position)
        position.status = "failed"
        position.last_error_message = message
        position.last_error_timestamp = utcnow()
        position.closed_at = utcnow()
        await db.commit()

    position.status = "failed"
    position.last_error_message = message
    position.last_error_timestamp = utcnow()
    position.closed_at = utcnow()
    try:
        if protect_commit_from_cancellation:
            await asyncio.shield(db.commit())
        else:
            await db.commit()
    except Exception:
        logger.critical(
            "Fail-marking commit for position %s failed; rolling back and retrying",
            pid, exc_info=True,
        )
        try:
            if protect_commit_from_cancellation:
                await asyncio.shield(_rollback_remark_and_commit())
            else:
                await _rollback_remark_and_commit()
        except Exception:
            logger.critical(
                "Could not fail position %s", pid, exc_info=True,
            )

# Per-bot locks to prevent concurrent pair tasks from exceeding
# max_concurrent_deals. When multiple pair tasks for the same bot run
# concurrently, they share a stale open_positions_count snapshot.
# WeakValueDictionary so a bot's lock is auto-evicted once no in-flight task
# references it — bounds memory without the race of manually pruning a lock
# another task may already hold (which would break mutual exclusion).
_bot_position_locks: "weakref.WeakValueDictionary[int, asyncio.Lock]" = weakref.WeakValueDictionary()


async def _commit_sqlite_live_position_before_order(
    db,
    exchange,
    position: Position,
) -> None:
    """Release SQLite's write lane before a live external order call.

    Creating a position flushes a SQLite write transaction. If we keep that
    transaction open while waiting on a real exchange API, unrelated writes can
    hit `database is locked`. Paper trading binds its balance mutation to this
    same session, so keep paper atomic; live trading gets an auditable committed
    attempt row before the external call and is later failed or booked.
    """
    if settings.is_postgres or await exchange_is_paper(exchange):
        return

    logger.info(
        "  🧾 SQLite live-trade checkpoint: committing position %s before external order",
        position.id,
    )
    await db.commit()
    await db.refresh(position)


async def _log_budget_blocker_if_applicable(
    ctx: TradeContext, signal_data: Dict[str, Any],
    position: Optional[Position], quote_amount: Optional[float],
    quote_balance: float, buy_reason: str,
    phase: str, trade_type: str,
) -> None:
    """Record a budget-blocker to indicator_logs + order_history (deduplicated).

    No-op if buy_reason isn't a budget/insufficient message.
    """
    reason_lower = (buy_reason or "").lower()
    if "insufficient" not in reason_lower and "budget" not in reason_lower:
        return

    db, bot = ctx.db, ctx.bot
    product_id, current_price = ctx.product_id, ctx.current_price

    await log_indicator_evaluation(
        db=db,
        bot_id=bot.id,
        product_id=product_id,
        phase=phase,
        conditions_met=False,
        conditions_detail=[{
            "type": "budget",
            "indicator": "Available Balance",
            "operator": "sufficient_for",
            "threshold": quote_amount if quote_amount else 0,
            "actual_value": quote_balance,
            "result": False,
            "reason": buy_reason,
        }],
        indicators_snapshot=signal_data.get("indicators", {}),
        current_price=current_price,
    )

    is_dup = await _is_duplicate_failed_order(
        db, bot.id, product_id, trade_type, buy_reason, position,
    )
    if not is_dup:
        await log_order_to_history(
            db=db, bot=bot, position=position,
            entry=OrderLogEntry(
                product_id=product_id, side="BUY", order_type="MARKET",
                trade_type=trade_type, quote_amount=0.0,
                price=current_price, status="failed",
                error_message=buy_reason,
            ),
        )
        await db.commit()


async def _run_new_position_preflight(
    ctx: TradeContext, aggregate_value: Optional[float],
    open_positions_count: Optional[int],
    max_deals: Optional[int] = None,
) -> Tuple[bool, str, Optional[int]]:
    """Preflight checks for opening a NEW position.

    Runs stable-pair guard, minimum-daily-volume gate, soft-ceiling /
    max-concurrent-deals, and per-pair deal-cooldown. Returns (blocked,
    reason, open_positions_count). When blocked=True, reason is populated
    and the caller should skip the buy.

    Args:
        max_deals: Pre-computed soft-ceiling-clamped max deals. If None,
            computes it via calculate_soft_ceiling (backward compat).
    """
    db, bot, strategy = ctx.db, ctx.bot, ctx.strategy
    product_id = ctx.product_id

    # Skip stable/pegged pairs (layer-2 safety check)
    skip_stable = bot.strategy_config.get("skip_stable_pairs", True) if bot.strategy_config else True
    if skip_stable:
        from app.services.monitors.delisted_pair_monitor import is_stable_pair
        if is_stable_pair(product_id):
            return True, f"{product_id} is a stable/pegged pair (skipped)", open_positions_count

    # Minimum 24h volume gate (conditions contract: never decoration).
    # Runs here — inside the funnel every entry path passes through — not
    # just in the batch analyzer. Checked before the ceiling slot is
    # claimed, so a blocked pair holds no slot.
    min_daily_volume = 0.0
    if strategy is not None and getattr(strategy, "config", None):
        min_daily_volume = strategy.config.get("min_daily_volume", 0.0) or 0.0
    if min_daily_volume > 0:
        from app.utils.entry_gates import check_min_daily_volume
        blocked, reason = await check_min_daily_volume(ctx.exchange, product_id, min_daily_volume)
        if blocked:
            logger.debug(f"Should buy: FALSE - {reason}")
            return True, reason, open_positions_count

    if open_positions_count is None:
        open_positions_count = await get_open_positions_count(db, bot)

    # Acquire the per-bot lock to make the count + admission decision atomic
    # with respect to other pair tasks of the SAME bot. Without it, two tasks
    # both read open_positions_count=N-1 and both open → N+1 > max_deals.
    #
    # The lock is keyed on bot.id, so unrelated bots never contend, and it is
    # held only across the count query — never across an exchange call.
    lock = _bot_position_locks.setdefault(bot.id, asyncio.Lock())
    async with lock:
        # Re-fetch under lock — another task may have opened a position
        # since the initial fetch above.
        open_positions_count = await get_open_positions_count(db, bot)

        if max_deals is None:
            max_deals = await calculate_soft_ceiling(ctx, aggregate_value or 0.0)

        # Persist the computed value so the bot list can display it
        if is_soft_ceiling_enabled(bot):
            bot.soft_ceiling_effective_max = max_deals
            await db.commit()

        # Positions this bot has admitted but not yet persisted don't show up in
        # the count query. Count them so the ceiling covers in-flight admissions
        # as well as committed rows — this is what actually enforces the cap.
        in_flight = _bot_ceiling_reservations.get(bot.id, 0)
        projected_open = open_positions_count + in_flight

        logger.debug(
            f"Open positions: {open_positions_count}/{max_deals}"
            f" (+{in_flight} admitted, not yet persisted)"
        )

        if projected_open >= max_deals:
            ceiling_type = (
                "Soft ceiling" if is_soft_ceiling_enabled(bot)
                else "Max concurrent deals"
            )
            reason = f"{ceiling_type} reached ({projected_open}/{max_deals})"
            logger.debug(f"Should buy: FALSE - {reason}")
            logger.info(f"  🔒 {ctx.product_id} blocked: {reason}")
            return True, reason, projected_open

        # Admitted. Claim the slot before releasing the lock so the next task
        # sees it. It is released by _execute_buy_trade once the position is
        # committed or the attempt is abandoned.
        _bot_ceiling_reservations[bot.id] = in_flight + 1
        reservation = _CeilingReservation(bot.id)
        _ceiling_reservation_ctx.set(reservation)
        logger.debug(
            "  Admitted new position for bot %s (%d/%d, slot held until the "
            "position is committed)",
            bot.id, projected_open + 1, max_deals,
        )

    # From here on the slot is HELD and this task owns it. Everything below is
    # awaited work outside the lock: any exception would strand the slot and
    # ratchet this bot's ceiling down one deal per failure, with no path back.
    # On success the caller reaches _execute_buy_trade, which commits and releases.
    try:
        return await _run_post_admission_checks(
            ctx, db, bot, strategy, product_id, aggregate_value, open_positions_count,
        )
    except BaseException:
        _release_ceiling_reservation()
        raise


async def _evaluate_blacklist_category(
    ctx: TradeContext,
) -> Tuple[bool, str, str]:
    """Look up the base symbol's blacklist entry and decide allow/deny.

    Returns (allowed, category, reason). If no entry exists, allowed=True
    with empty category/reason. If blocked, allowed=False and reason
    contains the user-facing explanation.
    """
    from sqlalchemy import or_

    db, bot = ctx.db, ctx.bot
    product_id = ctx.product_id
    base_symbol = product_id.split("-")[0]

    blacklist_query = select(BlacklistedCoin).where(
        BlacklistedCoin.symbol == base_symbol,
        or_(
            BlacklistedCoin.user_id == bot.user_id,
            BlacklistedCoin.user_id.is_(None),
        ),
    )
    blacklist_result = await db.execute(blacklist_query)
    blacklist_entries = blacklist_result.scalars().all()

    # Prefer user-specific entry over global
    blacklisted_entry = None
    for entry in blacklist_entries:
        if entry.user_id is not None:
            blacklisted_entry = entry
            break
    if blacklisted_entry is None and blacklist_entries:
        blacklisted_entry = blacklist_entries[0]

    if blacklisted_entry is None:
        return True, "", ""

    reason = blacklisted_entry.reason or ""
    if reason.startswith("[APPROVED]"):
        coin_category = "APPROVED"
    elif reason.startswith("[BORDERLINE]"):
        coin_category = "BORDERLINE"
    elif reason.startswith("[QUESTIONABLE]"):
        coin_category = "QUESTIONABLE"
    elif reason.startswith("[MEME]"):
        coin_category = "MEME"
    else:
        coin_category = "BLACKLISTED"

    allowed_categories = ["APPROVED"]
    if bot.strategy_config and bot.strategy_config.get("allowed_categories"):
        allowed_categories = bot.strategy_config["allowed_categories"]

    if coin_category in allowed_categories:
        logger.debug(f"{base_symbol} is {coin_category} (allowed): {reason}")
        logger.info(f"  ✅ {coin_category}: {base_symbol} - allowed to trade")
        return True, coin_category, ""

    category_tag = f"[{coin_category}] "
    block_reason = (
        f"{base_symbol} is {coin_category}:"
        f" {reason.replace(category_tag, '')}"
    )
    logger.debug(f"Should buy: FALSE - {block_reason}")
    logger.info(f"  🚫 {coin_category} (blocked): {block_reason}")
    return False, coin_category, block_reason


async def _decide_buy(
    ctx: TradeContext, signal_data: Dict[str, Any],
    position: Optional[Position], quote_balance: float,
    aggregate_value: Optional[float],
    open_positions_count: Optional[int] = None,
    max_deals: Optional[int] = None,
) -> tuple:
    """Decide whether to buy, including all checks (max deals, cooldown, blacklist).

    Returns (should_buy, quote_amount, buy_reason) tuple.

    Args:
        max_deals: Pre-computed soft-ceiling-clamped max deals. If None,
            computed inside _run_new_position_preflight (backward compat).
    """
    bot, strategy = ctx.bot, ctx.strategy

    logger.debug(f"Bot active: {bot.is_active}, Position exists: {position is not None}")
    logger.info(f"  🤖 Bot active: {bot.is_active}, Position exists: {position is not None}")

    dca_rounding_tolerance = 0.0
    quote_increment = 0.0
    if position is not None:
        try:
            minimums = await get_product_minimums(ctx.exchange, ctx.product_id)
            base_increment = float(minimums.get("base_increment", 0) or 0)
            quote_increment = float(minimums.get("quote_increment", 0) or 0)
            dca_rounding_tolerance = max(base_increment * ctx.current_price, quote_increment)
        except (TypeError, ValueError) as exc:
            logger.warning("Could not derive DCA rounding tolerance for %s: %s", ctx.product_id, exc)

    if not bot.is_active:
        return await _decide_buy_bot_stopped(
            ctx, signal_data, position, quote_balance, aggregate_value,
            dca_rounding_tolerance, quote_increment,
        )

    # Active bot, existing position → DCA path
    if position is not None:
        return await _decide_buy_dca(
            ctx, signal_data, position, quote_balance, aggregate_value,
            dca_rounding_tolerance, quote_increment,
        )

    # Active bot, no position → new-position path with preflight + blacklist gates
    blocked, reason, _ = await _run_new_position_preflight(
        ctx, aggregate_value, open_positions_count,
        max_deals=max_deals,
    )
    if blocked:
        return False, 0, reason

    # Past the preflight this task holds a ceiling slot for a position that does
    # not exist yet. From here on, every outcome that does NOT reach
    # _execute_buy_trade must give the slot back, or the bot's ceiling ratchets
    # down by one on every blocked cycle and it stops opening deals forever.
    try:
        allowed, _category, block_reason = await _evaluate_blacklist_category(ctx)
        if not allowed:
            _release_ceiling_reservation()
            return False, 0, block_reason

        soft_block_reason = await _evaluate_soft_block(ctx, position)
        if soft_block_reason is not None:
            _release_ceiling_reservation()
            return False, 0, soft_block_reason

        collapse_block = await _safe_new_deal_block(ctx)
        if collapse_block is not None:
            reason = f"skipped: {collapse_block.describe()}; no new deals (open deals unaffected)"
            logger.info(f"  🚫 {ctx.product_id} {reason}")
            # The slot was taken by the preflight above and this path never reaches
            # _execute_buy_trade, so it must be handed back or the ceiling ratchets
            # down one deal per collapse-blocked cycle.
            _release_ceiling_reservation()
            return False, 0, reason

        # Pass the effective soft-ceiling deal count so bidirectional base-order
        # sizing splits the budget by the same number the preflight gated on (the
        # preflight persisted it to bot.soft_ceiling_effective_max just above).
        # Use is_soft_ceiling_enabled so column vs strategy_config stay consistent.
        effective_max_deals = (
            bot.soft_ceiling_effective_max if is_soft_ceiling_enabled(bot) else None
        )
        should_buy, quote_amount, buy_reason = await strategy.should_buy(
            signal_data, position, quote_balance,
            aggregate_value=aggregate_value,
            effective_max_deals=effective_max_deals,
            soft_ceiling_enabled=is_soft_ceiling_enabled(bot),
            # Pair quote currency for the strategy's budget-blocker label
            # (a USD bot's amounts are USD, not BTC), and why the budget came
            # out as it did (e.g. FULL-mode pair pool used up by siblings).
            quote_currency=get_quote_currency(ctx.product_id),
            budget_note=ctx.budget_note,
        )
        logger.debug(
            f"Should buy result: {should_buy},"
            f" amount: {quote_amount or 0:.8f}, reason: {buy_reason}"
        )

        if should_buy:
            quote_amount = _apply_quote_amount_override(
                signal_data, quote_amount, quote_balance,
            )
            # Phase 1 warn-only telemetry for the confluence + trend gates
            # (conditions contract). Never blocks in Phase 1; Phase 2 flips
            # ENTRY_GATE_ENFORCE and blocks here with slot release. The
            # helper can never raise: telemetry must not kill a valid buy.
            await _log_entry_gate_telemetry(ctx, strategy, signal_data)

        if not should_buy:
            _release_ceiling_reservation()
            await _log_budget_blocker_if_applicable(
                ctx, signal_data, None, quote_amount, quote_balance,
                buy_reason, phase="budget_check", trade_type="initial",
            )

        return should_buy, quote_amount, buy_reason
    except BaseException:
        # Includes CancelledError: the watchdog can land anywhere between here
        # and _execute_buy_trade, and a leaked slot would cost the bot a deal.
        _release_ceiling_reservation()
        raise


async def _log_entry_gate_telemetry(ctx, strategy, signal_data) -> None:
    """Phase 1 warn-only telemetry for confluence + trend-alignment gates.

    Runs post-signal on would-be entries. Logs what Phase 2 enforcement
    would block (low confluence, misaligned trend, missing trend data) so
    the flip can be sized from real traffic. Never blocks: entries proceed
    regardless. When ENTRY_GATE_ENFORCE flips True, this same evaluation
    must release the ceiling slot and return blocked instead (Phase 2).
    """
    # Telemetry must never break trading: any failure here degrades to
    # silence, never to a blocked buy or a leaked ceiling slot.
    try:
        from app.utils.entry_gates import (
            compute_confluence_score,
            effective_confluence_threshold,
            trend_allows_entry,
        )

        config = getattr(strategy, "config", None) or {}
        product_id = ctx.product_id

        threshold = effective_confluence_threshold(config)
        if threshold > 0:
            score, basis = compute_confluence_score(signal_data or {})
            if score is None:
                logger.info(
                    f"  📊 [telemetry] {product_id} confluence unevaluable ({basis}); "
                    f"threshold {threshold} not applied"
                )
            elif score < threshold:
                logger.warning(
                    f"  ⚠️ [would-block] {product_id} confluence {score:.1f} < "
                    f"{threshold} ({basis}); Phase 1 warn-only, entry proceeds"
                )

        if config.get("require_trend_alignment", False):
            trend = (signal_data or {}).get("trend_direction", "nodata")
            direction = (signal_data or {}).get("direction", "long")
            if trend == "nodata":
                logger.info(
                    f"  📊 [telemetry] {product_id} no trend data "
                    f"(timeframe {(signal_data or {}).get('trend_timeframe', 'unset')}); "
                    "alignment not applied"
                )
            elif not trend_allows_entry(direction, trend):
                logger.warning(
                    f"  ⚠️ [would-block] {product_id} trend {trend} misaligned with "
                    f"{direction}; Phase 1 warn-only, entry proceeds"
                )
    except Exception:
        logger.debug("entry-gate telemetry failed; entry proceeds", exc_info=True)


def _apply_quote_amount_override(
    signal_data: Dict[str, Any],
    quote_amount: Optional[float],
    quote_balance: float,
) -> Optional[float]:
    """Apply optional webhook/pre-analyzed quote size override (never oversizes).

    Cap order: min(override, engine_quote_amount if set, quote_balance if > 0).
    """
    raw = signal_data.get("_quote_amount_override") if signal_data else None
    if raw is None:
        return quote_amount
    try:
        override = float(raw)
    except (TypeError, ValueError):
        return quote_amount
    if override <= 0 or override != override:
        return quote_amount

    capped = override
    if quote_amount is not None and float(quote_amount) > 0:
        capped = min(capped, float(quote_amount))
    if quote_balance is not None and float(quote_balance) > 0:
        capped = min(capped, float(quote_balance))
    if capped <= 0:
        return quote_amount
    if abs(capped - override) > 1e-12:
        logger.info(
            "  Quote override capped: requested=%.8f applied=%.8f "
            "(engine=%.8f balance=%.8f)",
            override, capped, float(quote_amount or 0), float(quote_balance or 0),
        )
    return capped


async def _decide_buy_dca(
    ctx: TradeContext, signal_data: Dict[str, Any],
    position: Position, quote_balance: float,
    aggregate_value: Optional[float],
    dca_rounding_tolerance: float = 0.0,
    quote_increment: float = 0.0,
) -> tuple:
    """Active-bot path when a position already exists (DCA check)."""
    strategy = ctx.strategy
    should_buy, quote_amount, buy_reason = await strategy.should_buy(
        signal_data, position, quote_balance,
        aggregate_value=aggregate_value,
        dca_rounding_tolerance=dca_rounding_tolerance,
        quote_increment=quote_increment,
    )
    if not should_buy:
        await _log_budget_blocker_if_applicable(
            ctx, signal_data, position, quote_amount, quote_balance,
            buy_reason, phase="budget_check_dca", trade_type="safety_order",
        )
    return should_buy, quote_amount, buy_reason


async def _decide_buy_bot_stopped(
    ctx: TradeContext, signal_data: Dict[str, Any],
    position: Optional[Position], quote_balance: float,
    aggregate_value: Optional[float],
    dca_rounding_tolerance: float = 0.0,
    quote_increment: float = 0.0,
) -> tuple:
    """Stopped-bot path: don't open new positions; still evaluate DCA for existing."""
    strategy = ctx.strategy
    if position is None:
        return False, 0, "Bot is stopped - not opening new positions"

    should_buy, quote_amount, buy_reason = await strategy.should_buy(
        signal_data, position, quote_balance,
        aggregate_value=aggregate_value,
        dca_rounding_tolerance=dca_rounding_tolerance,
        quote_increment=quote_increment,
    )
    if not should_buy:
        buy_reason = f"Bot stopped, DCA check: {buy_reason}"
        await _log_budget_blocker_if_applicable(
            ctx, signal_data, position, quote_amount, quote_balance,
            buy_reason, phase="budget_check_dca", trade_type="safety_order",
        )
    return should_buy, quote_amount, buy_reason


async def _execute_buy_trade(
    ctx: TradeContext, position: Optional[Position],
    quote_amount: float, quote_balance: float,
    signal_data: Dict[str, Any], aggregate_value: Optional[float],
    buy_reason: str,
) -> Optional[Dict[str, Any]]:
    """Execute buy trade (initial or DCA), handling position creation and routing.

    Returns a result dict if a buy was executed (or failed), None should not happen
    since this is only called when should_buy is True.

    Releases the caller's max-deals ceiling slot on every exit path: once this
    returns, the position row is either committed (so the count query sees it)
    or the attempt has been abandoned/failed (so the slot must go back).
    """
    try:
        return await _execute_buy_trade_locked(
            ctx, position, quote_amount, quote_balance,
            signal_data, aggregate_value, buy_reason,
        )
    finally:
        _release_ceiling_reservation()


async def _execute_buy_trade_locked(
    ctx: TradeContext, position: Optional[Position],
    quote_amount: float, quote_balance: float,
    signal_data: Dict[str, Any], aggregate_value: Optional[float],
    buy_reason: str,
) -> Optional[Dict[str, Any]]:
    """Body of _execute_buy_trade; see that function for the contract."""
    db, exchange = ctx.db, ctx.exchange
    product_id, current_price = ctx.product_id, ctx.current_price
    # Get BTC/USD price for logging
    try:
        btc_usd_price = await exchange.get_btc_usd_price()
    except Exception:
        btc_usd_price = None

    quote_formatted = format_with_usd(quote_amount, product_id, btc_usd_price)
    logger.info(f"  💰 BUY DECISION: will buy {quote_formatted} worth of {product_id}")

    hold_result = await _prevalidate_buy_order(ctx, quote_amount, signal_data)
    if hold_result is not None:
        return hold_result

    quote_amount, hold_result = await _enforce_sellable_floor(
        ctx, quote_amount, quote_balance, signal_data,
    )
    if hold_result is not None:
        return hold_result

    hold_result = await _verify_buy_balance_toctou(ctx, quote_amount, signal_data)
    if hold_result is not None:
        return hold_result

    # Determine trade type
    is_new_position = position is None
    trade_type = "initial" if is_new_position else "dca"

    # Check if this is a short order (bidirectional DCA)
    direction = signal_data.get("direction", "long")
    is_short = direction == "short"
    entry_authorization = ctx.entry_authorization if is_new_position else None

    if is_new_position and not is_short and getattr(ctx.bot, "market_type", "spot") != "perps":
        hold_result = await _prevalidate_new_entry_slippage(ctx, quote_amount, signal_data)
        if hold_result is not None:
            return hold_result

    if (
        is_new_position
        and not is_short
        and getattr(ctx.bot, "market_type", "spot") != "perps"
        and (ctx.bot.strategy_config or {}).get("base_execution_type", "market") == "market"
    ):
        # Restricted-pair guard: a wound-down book rejects market orders with
        # a 400 every cycle. Hold BEFORE creating the position row so no failed
        # deal row accrues — and BEFORE entry authorization so a hold never
        # takes (and leaks) a stream entry lease. Limit-execution bots skip
        # this: limit orders still fill on limit-only books. Paper accounts
        # are guarded too (they trade Coinbase prices, so paper mirrors live).
        hold_reason = await check_pair_tradable(
            product_id, exchange=await venue_for_bot(ctx.db, ctx.bot),
        )
        if hold_reason is not None:
            logger.warning(f"  🛡️ Restricted pair hold: {hold_reason}")
            return {
                "action": "hold",
                "reason": hold_reason,
                "signal": signal_data,
            }

    if entry_authorization is not None:
        if not entry_authorization.matches_scope(
            ctx.bot.account_id,
            ctx.bot.id,
            ctx.bot.user_id,
            ctx.product_id,
        ):
            return {
                "action": "hold",
                "reason": "Entry authorization scope does not match the bot account",
                "signal": signal_data,
            }
        if is_short or getattr(ctx.bot, "market_type", "spot") == "perps":
            return {
                "action": "hold",
                "reason": "Stream entry authorization supports spot long base orders only",
                "signal": signal_data,
            }
        if buy_budget_exhausted():
            return {
                "action": "hold",
                "reason": "Buy deferred: insufficient pair time budget for safe order finalize",
                "signal": signal_data,
                "retryable": True,
            }
        authorization_outcome = await entry_authorization.authorize()
        if not entry_authorization.authorized:
            return {
                "action": "hold",
                "reason": f"Entry authorization denied: {authorization_outcome.value}",
                "signal": signal_data,
                "retryable": authorization_outcome.value == "busy",
            }
        entry_authorization.start_renewal()

    if is_new_position:
        action_verb = "SELL" if is_short else "BUY"
        logger.info(
            f"  🔨 Executing {trade_type} {action_verb} order FIRST"
            " (position will be created after success)..."
        )
    else:
        action_verb = "sell" if is_short else "buy"
        logger.info(f"  🔨 Executing {trade_type} {action_verb} order for existing position...")

    # Execute order FIRST - don't create position until we know trade succeeds
    try:
        # For new positions, we need to create position for the trade to reference
        # BUT we do it in a transaction that will rollback if trade fails
        if is_new_position:
            position = await _create_position_for_buy(
                ctx, quote_balance, quote_amount, aggregate_value, signal_data, direction,
            )

        trade, position, early_result = await _dispatch_buy_order(
            ctx, position, quote_amount, signal_data, buy_reason,
            trade_type=trade_type, is_new_position=is_new_position, is_short=is_short,
            entry_authorization=entry_authorization,
        )
        if early_result is not None:
            if entry_authorization is not None:
                await entry_authorization.stop_renewal()
            return early_result

        if trade is None:
            # Limit order was placed instead
            logger.info("  ✅ Limit order placed (pending fill)")
        else:
            # Market order executed immediately
            logger.info(f"  ✅ Trade executed: ID={trade.id}, Order={trade.order_id}")

    except asyncio.CancelledError as ce:
        if entry_authorization is not None:
            await entry_authorization.stop_renewal()
            if not entry_authorization.submission_started:
                if is_new_position and position:
                    await _fail_new_position(
                        db, position, "Initial buy cancelled before submission",
                        protect_commit_from_cancellation=True,
                    )
                await entry_authorization.release_pre_submit()
            elif isinstance(ce, OrderFinalizeFailedDuringCancellation):
                # Submission had already started, so the "unknown fate, wait
                # for reconciliation" assumption normally applies — but here
                # we KNOW it failed (the exchange definitively rejected the
                # order), so leaving the position open forever is wrong.
                # Deliberately does NOT call release_pre_submit/finish_booked:
                # submission_started means we no longer own that Redis-side
                # attempt state cleanly: same as the "unknown fate" case,
                # it expires via the authorizer's own attempt TTL.
                if is_new_position and position:
                    await _fail_new_position(
                        db, position,
                        f"Initial buy failed during cancellation: {ce.original_exception}",
                        protect_commit_from_cancellation=True,
                    )
        raise
    except Exception as e:
        if entry_authorization is not None:
            # Cleanup must never veto fail-marking: any error here used to
            # abort the handler before _fail_new_position ran, orphaning an
            # open, empty position (prod position #5056).
            try:
                await entry_authorization.stop_renewal()
            except Exception:
                logger.error("Failed to stop entry authorization renewal during buy failure handling", exc_info=True)
            if not entry_authorization.submission_started:
                try:
                    await entry_authorization.release_pre_submit()
                except Exception:
                    logger.error("Failed to release pre-submit entry authorization", exc_info=True)
        logger.error(f"  ❌ Trade execution failed: {e}")
        # If this was a new position and trade failed, mark it as failed (don't leave orphaned)
        if is_new_position:
            if position:
                logger.warning(f"  🗑️ Marking position {position.id} as failed (initial buy failed)")
                await _fail_new_position(
                    db, position, f"Initial buy failed: {str(e)}",
                    protect_commit_from_cancellation=True,
                )
            return {
                "action": "none",
                "reason": f"Buy failed: {str(e)}",
                "signal": signal_data,
                "retryable": entry_authorization is not None,
            }

        # CRITICAL FIX: For existing positions (DCA failures), DO NOT raise exception
        # Raising would abort the entire bot cycle and prevent sells on other positions!
        # Instead, log the error on the position and continue processing
        logger.error(f"  ❌ DCA buy failed for existing position: {e}")
        logger.warning("  ⚠️ Continuing bot cycle to check for sells on other positions")

        # The error is already recorded on the position by execute_buy() if commit_on_error=True
        # Just return and let the bot continue to check for sells
        return {"action": "none", "reason": f"DCA buy failed: {str(e)}", "signal": signal_data}

    # Record signal
    await _record_signal(
        db, position, signal_data.get("signal_type", "buy"), "buy",
        buy_reason, current_price, signal_data,
    )

    return {"action": "buy", "reason": buy_reason, "signal": signal_data, "trade": trade, "position": position}


async def _prevalidate_new_entry_slippage(
    ctx: TradeContext,
    quote_amount: float,
    signal_data: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Run the final external-data blocker before claiming a new entry attempt."""
    config = ctx.bot.strategy_config or {}
    if config.get("base_execution_type", "market") != "market" or not config.get("slippage_guard", False):
        return None
    proceed, reason = await check_buy_slippage(
        ctx.exchange, ctx.product_id, quote_amount, config,
    )
    if proceed:
        return None
    logger.warning("  🛡️ Slippage guard blocked buy: %s", reason)
    return {
        "action": "hold",
        "reason": f"Slippage guard: {reason}",
        "signal": signal_data,
    }


async def _prevalidate_buy_order(
    ctx: TradeContext, quote_amount: float, signal_data: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Pre-validate order size against exchange minimums BEFORE creating position.

    This prevents a flood of failed positions when the budget is too thin
    (e.g., 15% of $12 split by 20 deals = $0.09, below Coinbase's $1 minimum).
    Returns a "hold" result dict when validation fails, else None.
    """
    db, exchange = ctx.db, ctx.exchange
    bot, product_id, current_price = ctx.bot, ctx.product_id, ctx.current_price
    is_valid, validation_error = await validate_order_size(
        exchange, product_id, quote_amount=quote_amount,
    )
    if not is_valid:
        logger.warning(f"  🚫 Order size pre-validation failed: {validation_error}")
        # Log to indicator_logs so the user can see why buys are being skipped
        await log_indicator_evaluation(
            db=db,
            bot_id=bot.id,
            product_id=product_id,
            phase="order_size_prevalidation",
            conditions_met=False,
            conditions_detail=[{
                "type": "order_minimum",
                "indicator": "quote_amount",
                "operator": ">=",
                "threshold": None,  # min is in validation_error string
                "actual_value": quote_amount,
                "result": False,
                "reason": validation_error,
            }],
            indicators_snapshot=signal_data.get("indicators", {}),
            current_price=current_price,
        )
        return {
            "action": "hold",
            "reason": f"Order size below exchange minimum: {validation_error}",
            "signal": signal_data,
        }
    return None


async def _verify_buy_balance_toctou(
    ctx: TradeContext, quote_amount: float, signal_data: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Re-validate available balance just before order execution to guard
    against TOCTOU: a concurrent pair task for the same bot could have
    consumed part of the budget between _calculate_budget() and here.

    Returns a "hold" result dict when the balance is short/unverifiable, else None.
    """
    exchange, product_id = ctx.exchange, ctx.product_id
    quote_currency = get_quote_currency(product_id)
    try:
        balance_info = await exchange.get_balance(quote_currency)
        fresh_available = float(balance_info.get("available", 0))
        if fresh_available < quote_amount:
            logger.warning(
                f"  🚫 Budget TOCTOU guard: available {quote_currency} balance "
                f"({fresh_available:.8f}) < quote_amount ({quote_amount:.8f}) — "
                f"another pair task likely consumed the budget"
            )
            return {
                "action": "hold",
                "reason": f"Insufficient {quote_currency} balance at execution time "
                          f"({fresh_available:.8f} < {quote_amount:.8f})",
                "signal": signal_data,
            }
    except Exception as e:
        # Fail CLOSED: if we can't verify the balance, hold rather than risk
        # overdrawing the account.  Multiple concurrent pair tasks could all
        # proceed with stale balance assumptions, collectively over-spending.
        logger.warning(
            f"  🚫 Budget TOCTOU guard: could not verify {quote_currency} balance ({e}) — holding"
        )
        return {
            "action": "hold",
            "reason": f"Balance verification failed for {quote_currency}: {e}",
            "signal": signal_data,
        }
    return None


async def _create_position_for_buy(
    ctx: TradeContext, quote_balance: float, quote_amount: float,
    aggregate_value: Optional[float], signal_data: Dict[str, Any], direction: str,
) -> Position:
    """Create the Position row a new-position buy will reference.

    Committed only if the trade succeeds (the caller marks it failed otherwise).
    Extracts bull_flag pattern data if present (for pattern-based TP/SL).
    """
    db, exchange, bot, product_id = ctx.db, ctx.exchange, ctx.bot, ctx.product_id
    logger.info("  📝 Creating position (will commit only if trade succeeds)...")

    pattern_data = None
    indicators = signal_data.get("indicators", {}) if signal_data else {}
    if indicators.get("bull_flag") == 1:
        pattern_data = {
            "entry_price": indicators.get("bull_flag_entry"),
            "stop_loss": indicators.get("bull_flag_stop"),
            "take_profit_target": indicators.get("bull_flag_target"),
            "pattern_type": "bull_flag",
        }
        logger.info(
            f"  🎯 Bull flag pattern detected - using pattern targets:"
            f" SL={pattern_data['stop_loss']:.4f},"
            f" TP={pattern_data['take_profit_target']:.4f}"
        )

    position = await create_position(
        db, exchange, bot, product_id, quote_balance, quote_amount, aggregate_value,
        pattern_data=pattern_data,
        direction=direction  # Pass direction to position
    )
    from app.strategies.safety_order_spacing import seed_safety_order_plan
    seed_safety_order_plan(position, signal_data, bot.strategy_config)
    logger.info(f"  ✅ Position created: ID={position.id} direction={direction} (pending trade execution)")
    await _commit_sqlite_live_position_before_order(db, exchange, position)
    return position


async def _dispatch_buy_order(
    ctx: TradeContext, position: Position, quote_amount: float,
    signal_data: Dict[str, Any], buy_reason: str,
    *, trade_type: str, is_new_position: bool, is_short: bool,
    entry_authorization=None,
):
    """Route the order to the right executor: perps, short (sell-to-open), or long buy.

    Returns (trade, position, early_result). early_result is a non-None "hold"
    dict only when the slippage guard or the restricted-pair (DCA) guard blocked
    the buy — the caller returns it as-is.
    """
    db, exchange, trading_client = ctx.db, ctx.exchange, ctx.trading_client
    bot, product_id, current_price = ctx.bot, ctx.product_id, ctx.current_price
    # Route perps bots to perps executor
    if getattr(bot, 'market_type', 'spot') == 'perps':
        perps_config = bot.strategy_config or {}
        perps_leverage = perps_config.get("leverage", 1)
        perps_margin = perps_config.get("margin_type", "CROSS")
        perps_tp_pct = perps_config.get("default_tp_pct")
        perps_sl_pct = perps_config.get("default_sl_pct")
        perps_side = "SELL" if is_short else "BUY"

        # Get the underlying CoinbaseClient from the exchange adapter
        coinbase_client = getattr(exchange, '_client', None) or getattr(exchange, 'client', None)
        if coinbase_client is None:
            logger.error("Cannot get CoinbaseClient for perps order")
            raise RuntimeError("Perps trading requires CoinbaseClient")

        position, trade = await execute_perps_open(
            db=db,
            client=coinbase_client,
            bot=bot,
            product_id=product_id,
            side=perps_side,
            size_usdc=quote_amount,
            current_price=current_price,
            leverage=perps_leverage,
            margin_type=perps_margin,
            tp_pct=perps_tp_pct,
            sl_pct=perps_sl_pct,
            user_id=bot.user_id,
        )

        if position is None:
            raise RuntimeError("Perps order failed")

        logger.info(f"  ✅ Perps position opened: #{position.id}")

    # Execute the actual trade (direction-aware) — spot path
    elif is_short:
        # SHORT ORDER: Sell BTC for USD
        # Calculate how much BTC to sell based on quote_amount (USD value)
        base_amount = quote_amount / current_price
        logger.info(
            f"  📉 SHORT: Selling {base_amount:.8f} BTC"
            f" (${quote_amount:.2f} worth) @ ${current_price:.2f}"
        )

        # Execute short order using existing sell infrastructure
        # For base orders (trade_type="initial"), we execute market sell
        # For safety orders, we check config for limit vs market.
        # Carry the reason so the executed short trade records why it fired
        # (mirrors the long path below).
        short_signal_data = {**(signal_data or {}), "trigger_reason": buy_reason}
        trade = await execute_sell_short(
            db=db,
            exchange=exchange,
            trading_client=trading_client,
            bot=bot,
            product_id=product_id,
            position=position,
            base_amount=base_amount,
            current_price=current_price,
            trade_type=trade_type,
            signal_data=short_signal_data,
            commit_on_error=not is_new_position,
        )
    else:
        # Slippage guard for market buy orders
        buy_config = bot.strategy_config or {}
        exec_key = "base_execution_type" if trade_type == "initial" else "dca_execution_type"
        if (
            not is_new_position
            and not is_short
            and buy_config.get(exec_key, "market") == "market"
        ):
            # Restricted-pair guard for safety-order (DCA) buys: the new-
            # position check upstream never runs for an existing position,
            # so a limit-only book would reject the market DCA every cycle.
            # Hold with no order and no failed history row. (The in-memory
            # park set by buy_executor on rejection is read here too, so a
            # stale catalog cannot retry either.)
            hold_reason = await check_pair_tradable(
                product_id, exchange=await venue_for_bot(db, bot),
            )
            if hold_reason is not None:
                logger.warning(f"  🛡️ Restricted pair hold (DCA): {hold_reason}")
                return None, position, {
                    "action": "hold",
                    "reason": hold_reason,
                    "signal": signal_data,
                }
        if (
            not is_new_position
            and buy_config.get(exec_key, "market") == "market"
            and buy_config.get("slippage_guard", False)
        ):
            proceed, guard_reason = await check_buy_slippage(
                exchange, product_id, quote_amount, buy_config
            )
            if not proceed:
                logger.warning(f"  🛡️ Slippage guard blocked buy: {guard_reason}")
                if is_new_position and position:
                    await _fail_new_position(db, position, f"Slippage guard: {guard_reason}")
                return None, position, {
                    "action": "hold",
                    "reason": f"Slippage guard: {guard_reason}",
                    "signal": signal_data,
                }

        # LONG ORDER: Buy BTC with USD (existing logic). Carry the buy reason
        # into signal_data so the executed trade records why it fired
        # (entry signal for a base order, price-deviation for a safety order).
        buy_signal_data = {**(signal_data or {}), "trigger_reason": buy_reason}
        entry_authorization_kwargs = (
            {"entry_authorization": entry_authorization}
            if entry_authorization is not None
            else {}
        )
        trade = await execute_buy(
            db=db,
            exchange=exchange,
            trading_client=trading_client,
            bot=bot,
            product_id=product_id,
            position=position,
            quote_amount=quote_amount,
            current_price=current_price,
            trade_type=trade_type,
            signal_data=buy_signal_data,
            commit_on_error=not is_new_position,  # Don't commit errors for base orders
            **entry_authorization_kwargs,
        )

    return trade, position, None
