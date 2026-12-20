"""
Batch Analyzer for Multi-Bot Monitor

Handles batch analysis of multiple trading pairs using AI batch analysis
(single API call for all pairs). Extracted from MultiBotMonitor.process_bot_batch().
"""

import asyncio
from app.utils.timeutil import utcnow
import logging
from typing import Any, Dict, List

from sqlalchemy.ext.asyncio import AsyncSession

from app.coinbase_api.public_request_health import CALLER_PAIR_PROCESSOR, with_caller
from app.constants import compute_pair_processing_delay
from app.models import Bot
from app.services.candle_requirements import BATCH_CANDLE_REQUIREMENTS
from app.trading_engine.position_quote import deployed_quote
from app.trading_engine.signal_processor import calculate_soft_ceiling
from app.trading_engine.trade_context import TradeContext
from app.trading_engine.soft_ceiling_config import is_soft_ceiling_enabled
from app.utils.candle_utils import prepare_market_context

logger = logging.getLogger(__name__)

# Cap on concurrent candle fetches per pair. Cache misses hit the exchange
# API, so this bounds the burst against the rate budget while still
# overlapping the network waits. Synthetic timeframes coalesce onto their
# base fetch inside get_candles_cached, so total call count never increases.
_CANDLE_FETCH_CONCURRENCY = 3


async def _calculate_batch_budget(monitor, db: AsyncSession, bot: Bot, open_positions: list, strategy: Any) -> dict:
    """Calculate budget availability for new positions.

    Returns dict with: quote_currency, reserved_balance, budget_pct, available_budget,
    min_per_position, has_budget_for_new, max_concurrent_deals.
    """
    raw_max_concurrent_deals = max(bot.strategy_config.get("max_concurrent_deals", 1), 1)
    quote_currency = bot.get_quote_currency()

    async def _fetch_aggregate():
        try:
            return await monitor.exchange.calculate_market_budget(quote_currency, bypass_cache=True)
        except Exception as e:
            # Refuse to trade on invented data: return 0.0 (like _fetch_available) so the
            # budget gate blocks new positions during an aggregate-balance API outage,
            # rather than a tiny fabricated balance that yields a near-zero min_per_position.
            logger.error(f"  ⚠️  Failed to get aggregate balance (API error); returning 0.0 (no-trade): {e}")
            return 0.0

    async def _fetch_available():
        try:
            balance = await monitor.exchange.get_balance(quote_currency)
            return float(balance.get("available", 0.0))
        except Exception as e:
            logger.warning(f"  ⚠️  Failed to get actual available balance: {e}")
            return 0.0

    # Independent exchange calls — run concurrently to halve per-cycle latency.
    aggregate_value, actual_available = await asyncio.gather(_fetch_aggregate(), _fetch_available())

    if aggregate_value < 0.0001:
        logger.warning(
            f"  ⚠️  SUSPICIOUS: Aggregate {quote_currency} value is very low"
            f" ({aggregate_value:.8f}). This may indicate API issues."
        )
        logger.warning("  ⚠️  Bot may be unable to open new positions due to insufficient calculated balance.")

    reserved_balance = bot.get_reserved_balance(aggregate_value)
    max_concurrent_deals = raw_max_concurrent_deals
    # Step 1c (T2): without the soft ceiling the counting max comes from
    # the deal-exchange resolver (configured + net borrowed slots); the
    # sizing max stays on the raw configured basis either way.
    sizing_max_concurrent_deals = raw_max_concurrent_deals
    if is_soft_ceiling_enabled(bot):
        ctx = TradeContext(
            db=db, exchange=monitor.exchange, trading_client=None,
            bot=bot, product_id=(bot.get_trading_pairs()[0] if bot.get_trading_pairs() else ""),
            current_price=0.0, strategy=strategy,
        )
        max_concurrent_deals = await calculate_soft_ceiling(ctx, aggregate_value)
        sizing_max_concurrent_deals = (
            ctx.sizing_max_deals if ctx.sizing_max_deals is not None else max_concurrent_deals
        )
        bot.soft_ceiling_effective_max = sizing_max_concurrent_deals
    else:
        from app.services.rebalance.deal_exchange_resolver import effective_counting_max
        max_concurrent_deals = await effective_counting_max(db, bot, raw_max_concurrent_deals)
    budget_pct = bot.budget_percentage
    # Direction-aware (shorts deploy quote into short_total_sold_quote, not
    # total_quote_spent) — single source of truth in trading_engine.position_quote.
    total_in_positions = sum(deployed_quote(p) for p in open_positions)
    available_budget = reserved_balance - total_in_positions
    # The min-per-position divisor is a SIZING figure: pre-exchange basis
    # only (consumer-trace #15 / trap T2), never the counting max.
    min_per_position = reserved_balance / max(sizing_max_concurrent_deals, 1)

    has_allocation_room = available_budget >= min_per_position
    has_actual_balance = actual_available >= min_per_position
    has_budget_for_new = has_allocation_room and has_actual_balance

    # Routine per-cycle budget breakdown — info, not warning (these aren't problems
    # and at WARNING they flood aggregators and bury real warnings).
    logger.info(
        f"  💰 Budget: {reserved_balance:.8f} {quote_currency} reserved ({budget_pct}% of {aggregate_value:.8f})"
    )
    logger.info(
        f"  💰 In positions: {total_in_positions:.8f} {quote_currency},"
        f" Available allocation: {available_budget:.8f} {quote_currency}"
    )
    logger.info(f"  💰 Actual {quote_currency} balance: {actual_available:.8f} {quote_currency}")
    logger.info(f"  💰 Min per position: {min_per_position:.8f} {quote_currency}")
    logger.info(
        f"  💰 Has allocation room: {has_allocation_room},"
        f" Has actual balance: {has_actual_balance},"
        f" Can open new: {has_budget_for_new}"
    )

    return {
        "quote_currency": quote_currency,
        "reserved_balance": reserved_balance,
        "available_budget": available_budget,
        "min_per_position": min_per_position,
        "has_budget_for_new": has_budget_for_new,
        "max_concurrent_deals": max_concurrent_deals,
        "sizing_max_concurrent_deals": sizing_max_concurrent_deals,
        "raw_max_concurrent_deals": raw_max_concurrent_deals,
        "aggregate_value": aggregate_value,
    }


async def _determine_pairs_to_analyze(
    monitor, bot: Bot, trading_pairs: List[str], open_positions: list,
    strategy: Any, budget_info: dict,
) -> List[str]:
    """Determine which pairs to analyze based on bot state, capacity, and budget.

    Returns filtered list of pairs, or empty list if nothing to analyze.
    May return a special skip result via exception if bot should skip entirely.
    """
    open_count = len(open_positions)
    max_concurrent_deals = budget_info["max_concurrent_deals"]
    has_budget_for_new = budget_info["has_budget_for_new"]
    quote_currency = budget_info["quote_currency"]
    available_budget = budget_info["available_budget"]
    min_per_position = budget_info["min_per_position"]

    pairs_to_analyze = list(trading_pairs)

    # Build once; reused in the three constrained branches below.
    pairs_with_positions = {p.product_id for p in open_positions if p.product_id}

    if not bot.is_active:
        pairs_to_analyze = [p for p in trading_pairs if p in pairs_with_positions]
        logger.info(
            f"  ⏸️  Bot is STOPPED - analyzing only {len(pairs_to_analyze)}"
            " pairs with open positions for DCA/exit"
        )
    elif open_count >= max_concurrent_deals:
        pairs_to_analyze = [p for p in trading_pairs if p in pairs_with_positions]
        if len(pairs_to_analyze) < len(trading_pairs):
            logger.info(f"  📊 Bot at max capacity ({open_count}/{max_concurrent_deals} positions)")
            logger.info(
                f"  🎯 Analyzing only {len(pairs_to_analyze)} pairs with open positions: {pairs_to_analyze}"
            )
            logger.info(f"  ⏭️  Skipping {len(trading_pairs) - len(pairs_to_analyze)} pairs without positions")
    elif not has_budget_for_new:
        pairs_to_analyze = [p for p in trading_pairs if p in pairs_with_positions]
        logger.warning(
            f"  ⚠️  INSUFFICIENT FUNDS: Only {available_budget:.8f}"
            f" {quote_currency} available, need {min_per_position:.8f}"
        )
        logger.info(
            f"  💰 Skipping new position analysis - analyzing only"
            f" {len(pairs_to_analyze)} pairs with open positions for sell signals"
        )
        logger.info("  ℹ️  Will resume looking for new opportunities once funds are available")
    else:
        logger.info(f"  📊 Bot below capacity ({open_count}/{max_concurrent_deals} positions)")
        logger.info(f"  🔍 Analyzing all {len(trading_pairs)} pairs for opportunities")

        min_daily_volume = strategy.config.get("min_daily_volume", 0.0)
        if min_daily_volume > 0:
            pairs_to_analyze = await _filter_by_volume(
                monitor, pairs_to_analyze, open_positions, min_daily_volume,
            )

    return pairs_to_analyze


async def _filter_by_volume(
    monitor, pairs: List[str], open_positions: list, min_daily_volume: float,
) -> List[str]:
    """Filter pairs by minimum 24h volume, always keeping pairs with open positions."""
    logger.info(f"  📊 Filtering pairs by minimum 24h volume: {min_daily_volume}")
    pairs_with_existing_positions = {p.product_id for p in open_positions if p.product_id}

    # Separate pairs into bypass (have positions) and need-check groups
    bypass_pairs = []
    check_pairs = []
    for product_id in pairs:
        if product_id in pairs_with_existing_positions:
            bypass_pairs.append(product_id)
            logger.info(f"    🔒 {product_id}: Has open position (bypassing volume filter)")
        else:
            check_pairs.append(product_id)

    # Fetch all volume stats concurrently instead of serially
    async def _fetch_stats(product_id):
        try:
            stats = await monitor.exchange.get_product_stats(product_id)
            # Quote units (thresholds are quote currency); missing reads
            # as 0.0 so the pair is excluded fail-closed below.
            return product_id, stats.get("quote_volume_24h", 0.0) or 0.0, None
        except Exception as e:
            return product_id, None, e

    results = await asyncio.gather(*[_fetch_stats(pid) for pid in check_pairs])

    filtered_pairs = list(bypass_pairs)
    for product_id, volume_24h, error in results:
        if error is not None:
            # Fail closed (conditions contract): an unmeasurable volume
            # gate must not read as satisfied. Open positions already
            # bypassed above, so exits are unaffected.
            logger.error(f"    🚫 {product_id}: Could not fetch volume stats ({error}), excluding")
        elif volume_24h >= min_daily_volume:
            filtered_pairs.append(product_id)
            logger.info(f"    ✅ {product_id}: Volume {volume_24h:.2f} (meets threshold)")
        else:
            logger.info(f"    ⏭️  {product_id}: Volume {volume_24h:.2f} (below {min_daily_volume})")

    logger.info(f"  📊 After volume filter: {len(filtered_pairs)} pairs remain")
    return filtered_pairs


async def _fetch_batch_market_data(
    monitor, pairs_to_analyze: List[str], open_positions: list,
) -> tuple:
    """Fetch market data for all pairs to analyze.

    Returns (pairs_data, failed_pairs, successful_pairs).
    """
    pairs_data = {}
    failed_pairs = {}
    successful_pairs = set()

    pairs_with_positions = {p.product_id for p in open_positions if p.product_id}
    logger.info(f"  Fetching market data for {len(pairs_to_analyze)} pairs...")

    for product_id in pairs_to_analyze:
        has_open_position = product_id in pairs_with_positions
        max_retries = 3 if has_open_position else 1

        success = False
        last_error = None

        for attempt in range(max_retries):
            try:
                if attempt > 0:
                    logger.info(f"  🔄 Retry {attempt}/{max_retries-1} for {product_id}")
                    await asyncio.sleep(0.5 * attempt)

                # Fetch all timeframes concurrently (bounded — see
                # _CANDLE_FETCH_CONCURRENCY) instead of 7 serial awaits.
                fetch_semaphore = asyncio.Semaphore(_CANDLE_FETCH_CONCURRENCY)

                async def _fetch_timeframe(granularity: str, lookback: int):
                    async with fetch_semaphore:
                        return await monitor.get_candles_cached(product_id, granularity, lookback)

                (
                    candles,
                    one_min_candles,
                    three_min_candles,
                    ten_min_candles,
                    one_hour_candles,
                    fifteen_min_candles,
                    four_hour_candles,
                ) = await asyncio.gather(*[
                    _fetch_timeframe(granularity, lookback)
                    for granularity, lookback in BATCH_CANDLE_REQUIREMENTS
                ])

                if not candles or len(candles) == 0:
                    last_error = "No candles available from API"
                    if attempt < max_retries - 1:
                        continue
                    logger.warning(f"  ⚠️  {product_id}: {last_error} after {max_retries} attempts")
                    break

                current_price = float(candles[-1].get("close", 0))
                if current_price is None or current_price <= 0:
                    last_error = f"Invalid price: {current_price}"
                    if attempt < max_retries - 1:
                        continue
                    logger.warning(f"  ⚠️  {product_id}: {last_error} after {max_retries} attempts")
                    break

                candles_by_timeframe = _build_candles_by_timeframe(
                    product_id, candles, one_min_candles, three_min_candles,
                    ten_min_candles, one_hour_candles, fifteen_min_candles, four_hour_candles,
                )

                market_context = prepare_market_context(candles, current_price)
                pairs_data[product_id] = {
                    "current_price": current_price,
                    "candles": candles,
                    "candles_by_timeframe": candles_by_timeframe,
                    "market_context": market_context,
                }
                success = True
                break

            except Exception as e:
                last_error = str(e)
                if attempt < max_retries - 1:
                    logger.warning(f"  ⚠️  {product_id}: Error on attempt {attempt+1}: {e}, retrying...")
                    continue
                logger.error(f"  ❌ {product_id}: Error after {max_retries} attempts: {e}")

        if not success and has_open_position:
            failed_pairs[product_id] = last_error
            logger.error(f"  🚨 CRITICAL: Failed to fetch data for open position {product_id}: {last_error}")
        elif success and has_open_position:
            successful_pairs.add(product_id)

        await asyncio.sleep(compute_pair_processing_delay())

    return pairs_data, failed_pairs, successful_pairs


def _build_candles_by_timeframe(
    product_id: str, candles: list,
    one_min: list, three_min: list, ten_min: list,
    one_hour: list, fifteen_min: list, four_hour: list,
) -> Dict[str, list]:
    """Assemble candles_by_timeframe dict, validating minimum counts per timeframe."""
    result = {"FIVE_MINUTE": candles}

    if one_min and len(one_min) > 0:
        result["ONE_MINUTE"] = one_min

    if three_min and len(three_min) >= 20:
        result["THREE_MINUTE"] = three_min
        logger.debug(f"  ✅ THREE_MINUTE OK for {product_id}: {len(three_min)} candles")
    else:
        count = len(three_min) if three_min else 0
        logger.warning(
            f"  ⚠️ THREE_MINUTE insufficient for {product_id}: "
            f"have {count}/20 candles after gap-filling (very low volume pair)"
        )

    for tf_name, tf_candles, min_count in [
        ("TEN_MINUTE", ten_min, 36),
        ("ONE_HOUR", one_hour, 36),
        ("FIFTEEN_MINUTE", fifteen_min, 36),
        ("FOUR_HOUR", four_hour, 36),
    ]:
        if tf_candles and len(tf_candles) >= min_count:
            result[tf_name] = tf_candles
            logger.debug(f"  ✅ {tf_name} OK for {product_id}: {len(tf_candles)} candles")

    return result


async def _execute_batch_analysis(
    monitor, db: AsyncSession, bot: Bot, pairs_data: Dict[str, Any],
    strategy: Any, open_positions: list, skip_ai_analysis: bool, budget_info: dict,
    account_eligible: bool | None = None,
) -> Dict[str, Any]:
    """Run AI batch analysis and execute trading logic for each pair.

    Returns results dict keyed by product_id.
    """
    # Calculate per-position budget for AI analysis. Step 1c (T2): the
    # per-position split divisor is the SIZING max (pre-exchange basis),
    # never budget_info's counting max.
    max_concurrent_deals = budget_info.get(
        "sizing_max_concurrent_deals",
        budget_info.get(
            "max_concurrent_deals",
            max(bot.strategy_config.get("max_concurrent_deals", 1), 1),
        ),
    )
    quote_currency = bot.get_quote_currency()
    aggregate_value = budget_info.get("aggregate_value")
    if aggregate_value is None:
        aggregate_value = await monitor.exchange.calculate_market_budget(quote_currency)
    total_bot_budget = bot.get_reserved_balance(aggregate_value)

    if bot.split_budget_across_pairs and max_concurrent_deals > 0:
        per_position_budget = total_bot_budget / max_concurrent_deals
        logger.debug(
            f"Budget calculation (SPLIT): Total={total_bot_budget:.8f},"
            f" MaxDeals={max_concurrent_deals}, PerPosition={per_position_budget:.8f}"
        )
    else:
        per_position_budget = total_bot_budget
        logger.debug(
            f"Budget calculation (FULL): Total={total_bot_budget:.8f},"
            f" MaxDeals={max_concurrent_deals}, PerPosition={per_position_budget:.8f}"
            " (each deal gets full budget)"
        )

    # AI analysis (or technical-only fallback)
    if skip_ai_analysis:
        logger.info(f"  ⏭️  SKIPPING AI: Technical-only check for {len(pairs_data)} pairs")
        batch_analyses = {
            pid: {"signal_type": "hold", "confidence": 0, "reasoning": "Technical-only check (no AI)"}
            for pid in pairs_data.keys()
        }
    else:
        logger.info(f"  🧠 Calling AI for batch analysis of {len(pairs_data)} pairs...")
        try:
            batch_analyses = await strategy.analyze_multiple_pairs_batch(pairs_data, per_position_budget)
        except Exception as e:
            # One bad pair's data (or an AI outage) must not starve the whole
            # bot: fall back to technical-only evaluation so every pair —
            # especially exits on open positions — is still processed per-pair.
            logger.error(f"  ❌ Batch AI analysis failed ({e}); falling back to technical-only evaluation")
            batch_analyses = {
                pid: {"signal_type": "hold", "confidence": 0, "reasoning": "Technical-only check (no AI)"}
                for pid in pairs_data.keys()
            }
        else:
            logger.info(f"  ✅ Received {len(batch_analyses)} analyses from AI")

    # Process each pair's result
    results = {}
    logger.info(f"  📋 Processing {len(pairs_data)} pairs from batch analysis...")
    for product_id in pairs_data.keys():
        try:
            signal_data = batch_analyses.get(
                product_id, {"signal_type": "hold", "confidence": 0, "reasoning": "No analysis result"}
            )
            logger.info(
                f"    Processing {product_id}: {signal_data.get('signal_type')}"
                f" ({signal_data.get('confidence')}%)"
            )

            pair_info = pairs_data.get(product_id, {})
            signal_data["current_price"] = pair_info.get("current_price", 0)

            # Log AI analysis (skip for technical-only checks to reduce UI noise)
            ai_log_entry = None
            if signal_data.get("reasoning") != "Technical-only check (no AI)":
                ai_log_entry = await monitor.log_ai_decision(
                    db, bot, product_id, signal_data, pair_info, open_positions
                )
            signal_data["_already_logged"] = True

            result = await monitor.execute_trading_logic(
                db, bot, product_id, signal_data, pair_info,
                account_eligible=account_eligible,
            )
            results[product_id] = result

            await asyncio.sleep(compute_pair_processing_delay())

            # Link AI log to newly created position
            if ai_log_entry and result.get("position") and not ai_log_entry.position_id:
                position = result["position"]
                ai_log_entry.position_id = position.id
                ai_log_entry.position_status = "open"
                logger.info(f"  🔗 Linked AI log to new position #{position.id} for {product_id}")

        except Exception as e:
            logger.error(f"  Error processing {product_id} result: {e}")
            results[product_id] = {"error": str(e)}

    return results


def _update_position_errors(open_positions: list, failed_pairs: dict, successful_pairs: set):
    """Log errors to positions that failed market data fetch and clear stale errors."""
    if failed_pairs:
        logger.info(f"  💾 Logging {len(failed_pairs)} market data errors to positions...")
        for product_id, error_msg in failed_pairs.items():
            position = next((p for p in open_positions if p.product_id == product_id), None)
            if position:
                position.last_error_message = f"Market data fetch failed: {error_msg}"
                position.last_error_timestamp = utcnow()
                logger.info(f"    📝 Position #{position.id} ({product_id}): Error logged")

    if successful_pairs:
        cleared_count = 0
        for product_id in successful_pairs:
            position = next((p for p in open_positions if p.product_id == product_id), None)
            if position and position.last_error_message:
                position.last_error_message = None
                position.last_error_timestamp = None
                cleared_count += 1
                logger.debug(f"    ✅ Position #{position.id} ({product_id}): Stale error cleared")
        if cleared_count > 0:
            logger.info(f"  🧹 Cleared {cleared_count} stale error(s) from positions")


@with_caller(CALLER_PAIR_PROCESSOR)
async def process_bot_batch(
    monitor, db: AsyncSession, bot: Bot, trading_pairs: List[str], strategy: Any, skip_ai_analysis: bool = False,
    account_eligible: bool | None = None,
) -> Dict[str, Any]:
    """
    Process multiple trading pairs using AI batch analysis (single API call for all pairs)

    Args:
        monitor: MultiBotMonitor instance (provides exchange, caching, logging methods)
        db: Database session
        bot: Bot instance
        trading_pairs: List of product IDs to analyze
        strategy: Strategy instance that supports batch analysis
        skip_ai_analysis: If True, skip AI analysis and check only technical conditions

    Returns:
        Result dictionary with action/signal info for all pairs
    """
    try:
        from app.trading_engine.position_manager import get_active_positions

        # Phase 1: Get open positions and refresh bot config
        open_positions = await get_active_positions(db, bot)
        await db.refresh(bot)

        # Phase 2: Calculate budget availability
        budget_info = await _calculate_batch_budget(monitor, db, bot, open_positions, strategy)

        # Phase 3: Determine which pairs to analyze
        pairs_to_analyze = await _determine_pairs_to_analyze(
            monitor, bot, trading_pairs, open_positions, strategy, budget_info,
        )
        if not bot.is_active and not pairs_to_analyze:
            return {"action": "skip", "reason": "Bot stopped with no open positions"}
        if not pairs_to_analyze:
            logger.info("  ⏭️  No pairs to analyze")
            return {}

        # Phase 4: Fetch market data
        pairs_data, failed_pairs, successful_pairs = await _fetch_batch_market_data(
            monitor, pairs_to_analyze, open_positions,
        )

        if not pairs_data:
            _update_position_errors(open_positions, failed_pairs, successful_pairs)
            await db.commit()
            return {}

        # Phase 5: Run AI analysis + execute trades
        results = await _execute_batch_analysis(
            monitor, db, bot, pairs_data, strategy, open_positions, skip_ai_analysis, budget_info,
            account_eligible=account_eligible,
        )

        # Phase 6: Update position error tracking
        _update_position_errors(open_positions, failed_pairs, successful_pairs)

        await db.commit()
        return results

    except Exception as e:
        logger.error(f"Error in batch processing: {e}")
        import traceback
        traceback.print_exc()
        # Roll back any partial writes from mid-batch trade execution so the session
        # isn't left dirty/unusable on the next cycle.
        try:
            await db.rollback()
        except Exception:
            logger.debug("rollback after batch error failed", exc_info=True)
        return {"error": str(e)}
