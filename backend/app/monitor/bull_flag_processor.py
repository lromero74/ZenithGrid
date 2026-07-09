"""
Bull Flag Processor for Multi-Bot Monitor

Handles processing of bull flag strategy bots, which scan for volume spikes
and bull flag patterns, enter positions, and manage trailing stops.
Extracted from MultiBotMonitor.process_bull_flag_bot().
"""

import logging
from typing import Any, Dict, Optional, Tuple  # Tuple used by exit helper

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot
from app.strategies.bull_flag_scanner import log_scanner_decision, scan_for_bull_flag_opportunities
from app.trading_engine.trailing_stops import (
    check_bull_flag_exit_conditions,
    setup_bull_flag_position_stops,
)
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)


def _order_succeeded(order: Optional[Dict[str, Any]]) -> bool:
    if not order:
        return False
    if order.get("success") is True:
        return True
    if order.get("success_response"):
        return True
    # Some adapters put order_id at top level on success
    if order.get("order_id") and not order.get("error_response"):
        return True
    return False


async def _resolve_entry_usd_amount(monitor, bot: Bot, max_concurrent: int) -> float:
    """Resolve position size in quote (USD) from bot budget SSOT."""
    cfg = bot.strategy_config or {}
    budget_mode = cfg.get("budget_mode", "percentage")
    if budget_mode == "fixed_usd":
        return float(cfg.get("fixed_usd_amount", 100.0) or 100.0)

    quote_currency = bot.get_quote_currency() if hasattr(bot, "get_quote_currency") else "USD"
    aggregate_val = await monitor.exchange.calculate_market_budget(quote_currency)

    # Prefer bot-level budget_percentage via get_reserved_balance (same as other strategies)
    bot_pct = getattr(bot, "budget_percentage", None)
    try:
        bot_pct_f = float(bot_pct) if bot_pct is not None else 0.0
    except (TypeError, ValueError):
        bot_pct_f = 0.0

    if bot_pct_f > 0 and hasattr(bot, "get_reserved_balance"):
        try:
            reserved = bot.get_reserved_balance(aggregate_val)
            if reserved is not None:
                return float(reserved)
        except Exception as e:
            logger.warning("bull_flag: get_reserved_balance failed: %s", e)

    # strategy_config override / legacy
    budget_pct = float(cfg.get("budget_percentage", 5.0) or 5.0)
    if bot_pct_f > 0:
        budget_pct = bot_pct_f
    return float(aggregate_val) * (budget_pct / 100.0)


async def _execute_bull_flag_exit(
    monitor,
    db: AsyncSession,
    bot: Bot,
    position,
    current_price: float,
    reason: str,
) -> Tuple[bool, Optional[float], Optional[float]]:
    """Market-close via shared sell executor. Returns (closed, profit_quote, profit_pct)."""
    from app.services.pending_order_cancel import (
        cancel_pending_orders_on_exchange,
        cancel_position_limit_close,
    )
    from app.strategies import StrategyRegistry
    from app.trading_engine_v2 import StrategyTradingEngine

    try:
        await cancel_pending_orders_on_exchange(
            db, monitor.exchange, position_ids=[position.id], mark_cancelled=True,
        )
    except Exception as e:
        logger.warning(
            "bull_flag exit: cancel pending for position %s failed: %s", position.id, e,
        )
    try:
        await cancel_position_limit_close(monitor.exchange, position)
    except Exception as e:
        logger.warning(
            "bull_flag exit: cancel limit-close for position %s failed: %s", position.id, e,
        )

    strategy = StrategyRegistry.get_strategy(
        bot.strategy_type, bot.strategy_config or {},
    )
    engine = StrategyTradingEngine(
        db=db,
        exchange=monitor.exchange,
        bot=bot,
        strategy=strategy,
        product_id=position.product_id,
    )
    trade, profit_quote, profit_pct = await engine.execute_sell(
        position,
        current_price,
        signal_data={
            "exit_kind": "protective",
            "exit_trigger_reason": reason,
            "signal_type": "sell",
        },
        force_market=True,
    )

    closed = trade is not None or getattr(position, "status", None) == "closed"
    if closed and getattr(position, "status", None) != "closed":
        # Executor should have closed; ensure flags if trade returned
        position.status = "closed"
        position.closed_at = utcnow()
        position.close_price = current_price

    return closed, profit_quote, profit_pct


async def process_bull_flag_bot(monitor, db: AsyncSession, bot: Bot) -> Dict[str, Any]:
    """
    Process a bull flag strategy bot.

    Bull flag bots work differently from other strategies:
    1. Scan allowed USD coins for volume spikes and bull flag patterns
    2. Enter positions when patterns are detected (with TSL at pullback low, TTP at 2x risk)
    3. Monitor existing positions for TSL/TTP exit conditions

    Stopped bots (is_active=False) only manage exits — no new scans/entries.

    Args:
        monitor: MultiBotMonitor instance (provides exchange client access)
        db: Database session
        bot: Bot instance with bull_flag strategy

    Returns:
        Result dictionary with actions taken
    """
    from app.models import Position

    try:
        logger.info(f"Processing bull flag bot: {bot.name}")
        results: Dict[str, Any] = {
            "scanned": 0, "opportunities": 0, "entries": [], "exits": [], "errors": [],
        }

        # Step 1: Get open positions for this bot
        open_positions_query = select(Position).where(
            Position.bot_id == bot.id,
            Position.status == "open",
        )
        open_positions_result = await db.execute(open_positions_query)
        open_positions = list(open_positions_result.scalars().all())

        # Step 2: Check trailing stops on existing positions
        for position in open_positions:
            try:
                current_price = await monitor.exchange.get_current_price(position.product_id)
                if not current_price or current_price <= 0:
                    logger.warning(f"  Could not get price for {position.product_id}")
                    continue

                should_sell, reason = await check_bull_flag_exit_conditions(
                    position, current_price, db,
                )

                await log_scanner_decision(
                    db=db,
                    bot_id=bot.id,
                    product_id=position.product_id,
                    scan_type="exit_signal",
                    decision="triggered" if should_sell else "hold",
                    reason=reason,
                    current_price=current_price,
                )

                if should_sell:
                    logger.info(f"  🔔 Exit signal for {position.product_id}: {reason}")
                    try:
                        closed, profit_quote, profit_pct = await _execute_bull_flag_exit(
                            monitor, db, bot, position, current_price, reason,
                        )
                        if closed:
                            await db.commit()
                            results["exits"].append({
                                "product_id": position.product_id,
                                "reason": reason,
                                "price": current_price,
                                "quantity": position.total_base_acquired,
                                "profit_quote": profit_quote,
                                "profit_pct": profit_pct,
                            })
                            logger.info(f"  ✅ Sold {position.product_id}: {reason}")

                            try:
                                from app.event_bus import (
                                    event_bus, POSITION_CLOSED, PositionClosedPayload,
                                )
                                await event_bus.publish(POSITION_CLOSED, PositionClosedPayload(
                                    position_id=position.id,
                                    user_id=position.user_id or bot.user_id,
                                    product_id=position.product_id,
                                    bot_id=position.bot_id,
                                    profit_quote=profit_quote,
                                    profit_percentage=profit_pct,
                                ))
                            except Exception as _eb_err:
                                logger.warning(
                                    f"Event bus publish failed (non-critical): {_eb_err}"
                                )
                        else:
                            results["errors"].append(
                                f"Sell error {position.product_id}: no fill / not closed"
                            )
                            logger.error(
                                "  Exit for %s did not produce a fill or closed status",
                                position.product_id,
                            )
                    except Exception as e:
                        logger.error(f"  Error executing sell for {position.product_id}: {e}")
                        results["errors"].append(f"Sell error {position.product_id}: {e}")

            except Exception as e:
                logger.error(f"  Error checking position {position.product_id}: {e}")
                results["errors"].append(f"Position check error: {e}")

        # Stopped bots: manage exits only (parity with other strategies)
        if not bot.is_active:
            logger.info(
                "  ⏸️  Bull flag bot %s is STOPPED — exits only, skipping scan/entry",
                bot.name,
            )
            await db.commit()
            return results

        # Step 3: Check if we can open new positions
        max_concurrent = (bot.strategy_config or {}).get("max_concurrent_positions", 5)
        if len(open_positions) >= max_concurrent:
            logger.info(
                f"  At max positions ({len(open_positions)}/{max_concurrent}), skipping scan"
            )
            await db.commit()
            return results

        # Account-level portfolio rebalancer gate (quote overweight) — same idea
        # as MultiBotMonitor._resolve_scannable_pairs for other strategies.
        if bot.account_id is not None:
            try:
                from app.services.rebalance_monitor import (
                    get_account_gate_data,
                    quote_is_overweight,
                )
                from app.services.rebalancer_gates import clear_gated, mark_gated

                quote = bot.get_quote_currency() if hasattr(bot, "get_quote_currency") else None
                if quote and get_account_gate_data(bot.account_id) is not None:
                    # Account rebalancer keys usd_pct for USD-side; USDC/USDT map to USD
                    check_quotes = [quote]
                    if quote.upper() in ("USDC", "USDT", "DAI"):
                        check_quotes.append("USD")
                    overweight = any(
                        quote_is_overweight(bot.account_id, q) for q in check_quotes
                    )
                    if overweight:
                        mark_gated(bot.id)
                        logger.info(
                            "  ⏸ Bull flag account rebalancer: %s — %s overweight, "
                            "skipping new entries",
                            bot.name, quote,
                        )
                        await db.commit()
                        return results
                    clear_gated(bot.id)
            except Exception as e:
                logger.warning("bull_flag account rebalancer gate error: %s", e)

        # Bot rebalancer gate (parity with other strategies): when known overweight,
        # skip new entries; unknown util soft fail-opens with a warning.
        if getattr(bot, "bot_rebalancer_enabled", False) and bot.account_id is not None:
            try:
                from app.services.rebalancer_gates import get_bot_rebalancer_group
                from app.trading_engine.position_quote import deployed_quote

                _group = await get_bot_rebalancer_group(
                    db, bot.account_id, bot.get_quote_currency(),
                )
                _tolerance = _group.overweight_tolerance_pct if _group else 5.0
                quote = bot.get_quote_currency() if hasattr(bot, "get_quote_currency") else "USD"
                reserved = None
                try:
                    if hasattr(monitor.exchange, "calculate_market_budget"):
                        aggregate = await monitor.exchange.calculate_market_budget(quote)
                        if hasattr(bot, "get_reserved_balance"):
                            reserved = bot.get_reserved_balance(aggregate)
                except Exception as e:
                    logger.warning("bull_flag rebalancer: reserved calc failed: %s", e)
                if reserved is not None and float(reserved) > 0:
                    total_spent = sum(deployed_quote(p) for p in open_positions)
                    util_pct = (total_spent / float(reserved)) * 100.0
                    actual_pct = (
                        util_pct * (float(bot.budget_percentage or 0) / 100.0)
                        if bot.budget_percentage and bot.budget_percentage > 0
                        else util_pct
                    )
                    target = float(getattr(bot, "bot_rebalancer_target_pct", 0) or 0)
                    if target > 0 and actual_pct > target + _tolerance:
                        logger.info(
                            "  ⏸ Bull flag rebalancer: %s overweight "
                            "(%.1f%% > target %.1f%% + tol %.1f%%) — skip entries",
                            bot.name, actual_pct, target, _tolerance,
                        )
                        await db.commit()
                        return results
                else:
                    logger.warning(
                        "  ⚠ Bull flag rebalancer: %s util unknown — soft fail-open",
                        bot.name,
                    )
            except Exception as e:
                logger.warning("bull_flag rebalancer gate error: %s", e)

        # Step 4: Scan for new opportunities
        max_scan_coins = (bot.strategy_config or {}).get("max_scan_coins", 200)
        opportunities = await scan_for_bull_flag_opportunities(
            db=db,
            exchange_client=monitor.exchange,
            config=bot.strategy_config,
            max_coins=max_scan_coins,
            bot_id=bot.id,
            user_id=bot.user_id,
        )

        await db.commit()

        results["scanned"] = len(opportunities)
        results["opportunities"] = len([o for o in opportunities if o.get("pattern")])

        from app.monitor.pair_filters import filter_pairs_by_allowed_categories

        allowed_categories = (
            (bot.strategy_config or {}).get("allowed_categories")
            if bot.strategy_config else None
        )
        if allowed_categories and opportunities:
            opportunity_pairs = [
                o.get("product_id") for o in opportunities if o.get("product_id")
            ]
            filtered_pairs = await filter_pairs_by_allowed_categories(
                db, opportunity_pairs, allowed_categories, user_id=bot.user_id,
            )
            filtered_pairs_set = set(filtered_pairs)
            opportunities = [
                o for o in opportunities if o.get("product_id") in filtered_pairs_set
            ]
            logger.info(f"  Category filtered: {len(opportunities)} opportunities remain")

        # Step 5: Enter positions for valid opportunities
        existing_product_ids = {p.product_id for p in open_positions}
        available_slots = max_concurrent - len(open_positions)

        for opportunity in opportunities[:available_slots]:
            product_id = opportunity.get("product_id")
            pattern = opportunity.get("pattern")

            if not product_id or not pattern:
                continue

            if product_id in existing_product_ids:
                logger.info(f"  Skipping {product_id} - already have position")
                continue

            try:
                usd_amount = await _resolve_entry_usd_amount(monitor, bot, max_concurrent)

                if usd_amount < 10.0:
                    logger.warning(
                        f"  Position size ${usd_amount:.2f} below minimum for {product_id}"
                    )
                    continue

                current_price = pattern.get("entry_price", 0)
                if current_price <= 0:
                    current_price = await monitor.exchange.get_current_price(product_id)

                if not current_price or current_price <= 0:
                    logger.warning(f"  Could not get entry price for {product_id}")
                    continue

                # Real ExchangeClient surface — never invent create_market_buy_order
                order = await monitor.exchange.create_market_order(
                    product_id=product_id,
                    side="BUY",
                    funds=f"{usd_amount:.2f}",
                )

                if not _order_succeeded(order):
                    logger.error(
                        "  Buy order failed for %s: %s", product_id, order,
                    )
                    results["errors"].append(f"Entry error {product_id}: order not successful")
                    continue

                success = order.get("success_response") or {}
                order_id = (
                    order.get("order_id")
                    or success.get("order_id")
                    or ""
                )
                if not order_id:
                    results["errors"].append(
                        f"Entry error {product_id}: no order_id in response"
                    )
                    continue

                # Reconcile actual fill — do not book requested size as filled
                from app.trading_engine.fill_reconciler import reconcile_order_fill

                fill_data = await reconcile_order_fill(
                    exchange=monitor.exchange,
                    order_id=order_id,
                    product_id=product_id,
                    max_retries=10,
                    adjust_btc_fees=True,
                    round_base_to_precision=True,
                )
                filled_base = float(fill_data.filled_size or 0)
                filled_quote = float(fill_data.filled_value or 0)
                fill_price = float(fill_data.average_price or 0)
                fee_quote = float(getattr(fill_data, "total_fees", 0) or 0)

                if filled_base <= 0 or fill_price <= 0:
                    logger.error(
                        "  Buy fill unconfirmed for %s order %s "
                        "(base=%s price=%s) — not booking position",
                        product_id, order_id, filled_base, fill_price,
                    )
                    results["errors"].append(
                        f"Entry error {product_id}: fill unconfirmed (fail closed)"
                    )
                    continue
                if filled_quote <= 0:
                    filled_quote = filled_base * fill_price

                position = Position(
                    bot_id=bot.id,
                    account_id=bot.account_id,
                    user_id=bot.user_id,
                    product_id=product_id,
                    status="open",
                    opened_at=utcnow(),
                    average_buy_price=0.0,
                    total_base_acquired=0.0,
                    total_quote_spent=0.0,
                    initial_quote_balance=filled_quote,
                    max_quote_allowed=filled_quote,
                    strategy_config_snapshot=(
                        bot.strategy_config.copy() if bot.strategy_config else {}
                    ),
                )
                setup_bull_flag_position_stops(position, pattern)
                db.add(position)
                await db.flush()  # need position.id for Trade FK

                from app.trading_engine.buy_executor import _create_buy_trade_record
                await _create_buy_trade_record(
                    db=db,
                    position=position,
                    order_id=order_id,
                    actual_base_amount=filled_base,
                    actual_quote_amount=filled_quote,
                    actual_price=fill_price,
                    trade_type="initial",
                    signal_data={"trigger_reason": "bull_flag_entry"},
                    fee_quote=fee_quote,
                )

                results["entries"].append({
                    "product_id": product_id,
                    "price": fill_price,
                    "quantity": filled_base,
                    "usd_amount": filled_quote,
                    "stop_loss": pattern.get("stop_loss"),
                    "take_profit_target": pattern.get("take_profit_target"),
                })

                logger.info(
                    f"  ✅ Entered {product_id}: ${filled_quote:.2f} at ${fill_price:.4f}, "
                    f"SL=${pattern.get('stop_loss')}, TP=${pattern.get('take_profit_target')}"
                )

                existing_product_ids.add(product_id)

            except Exception as e:
                logger.error(f"  Error entering {product_id}: {e}")
                results["errors"].append(f"Entry error {product_id}: {e}")

        await db.commit()
        return results

    except Exception as e:
        logger.error(f"Error processing bull flag bot {bot.name}: {e}")
        import traceback
        traceback.print_exc()
        return {"error": str(e)}
