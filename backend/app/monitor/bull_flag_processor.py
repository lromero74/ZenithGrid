"""
Bull Flag Processor for Multi-Bot Monitor

Handles processing of bull flag strategy bots, which scan for volume spikes
and bull flag patterns, enter positions, and manage trailing stops.
Extracted from MultiBotMonitor.process_bull_flag_bot().
"""

import asyncio
import logging
from typing import Any, Dict, Optional, Tuple  # Tuple used by exit helper

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Bot
from app.strategies.bull_flag_scanner import log_scanner_decision, scan_for_bull_flag_opportunities
from app.trading_engine.ladder_exit import cancel_steps_if_position_closed, exit_size_override, prepare_market_exit
from app.trading_engine.order_submit import extract_order_id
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
    from app.strategies import StrategyRegistry
    # local import: breaks cycle with app.trading_engine.trading_engine_v2 — do NOT lift to top-level
    from app.trading_engine.trading_engine_v2 import StrategyTradingEngine

    closed_by_fills, free_base = await prepare_market_exit(db, monitor.exchange, position)
    if closed_by_fills:  # booked ladder fills already closed it: nothing to sell
        return True, position.profit_quote, position.profit_percentage
    if free_base <= 0:
        logger.error("bull_flag exit: position %s held - ladder step cancel failed, retry later", position.id)
        return False, None, None
    override = exit_size_override(position, free_base)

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
            **({"_base_amount_override": override} if override is not None else {}),
        },
        force_market=True,
    )
    await cancel_steps_if_position_closed(db, monitor.exchange, position)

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
            Position.account_id == bot.account_id,
            Position.status == "open",
        )
        open_positions_result = await db.execute(open_positions_query)
        open_positions = list(open_positions_result.scalars().all())

        # Step 2: Check trailing stops on existing positions
        await _check_bull_flag_exits(monitor, db, bot, open_positions, results)

        # Stopped bots: manage exits only (parity with other strategies)
        if not bot.is_active:
            logger.info(
                "  ⏸️  Bull flag bot %s is STOPPED — exits only, skipping scan/entry",
                bot.name,
            )
            await db.commit()
            return results

        # Step 3: Check if we can open new positions (+ rebalancer gates)
        # Step 1c (B1): the count gate and the opportunities slicing below
        # use the deal-exchange counting max. Bull-flag bots never
        # participate in the exchange, so the resolver returns the
        # configured value unchanged — the wiring is uniform so no cap
        # site reads a raw config max directly.
        from app.services.rebalance.deal_exchange_resolver import effective_counting_max
        configured_max_concurrent = (bot.strategy_config or {}).get("max_concurrent_positions", 5)
        max_concurrent = await effective_counting_max(db, bot, configured_max_concurrent)
        allowed = await _bull_flag_entry_gates(
            monitor, db, bot, open_positions, max_concurrent,
        )
        if not allowed:
            return results

        # Step 4: Scan for new opportunities (+ category filter)
        opportunities = await _scan_bull_flag_pairs(monitor, db, bot, results)

        # Step 5: Enter positions for valid opportunities
        existing_product_ids = {p.product_id for p in open_positions}
        available_slots = max_concurrent - len(open_positions)

        for opportunity in opportunities[:available_slots]:
            await _enter_bull_flag_position(
                monitor, db, bot, opportunity, existing_product_ids,
                max_concurrent, results,
            )

        await db.commit()
        return results

    except Exception as e:
        logger.error(f"Error processing bull flag bot {bot.name}: {e}")
        import traceback
        traceback.print_exc()
        return {"error": str(e)}


async def _check_bull_flag_exits(
    monitor, db: AsyncSession, bot: Bot, open_positions, results,
) -> None:
    """Step 2: Check trailing-stop/target exit conditions on existing positions."""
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


async def _bull_flag_entry_gates(
    monitor, db: AsyncSession, bot: Bot, open_positions, max_concurrent: int,
) -> bool:
    """Step 3: max-position + rebalancer gates. Returns False when new entries
    must be skipped this cycle (the gate has already committed)."""
    from app.config import settings
    from app.market_stream.config import StreamMarketDataConfig
    from app.market_stream.ownership import rest_owns_new_entries
    from app.services.stream_account_service import stream_account_eligible

    if not rest_owns_new_entries(
        bot.account_id,
        bot.id,
        bot.user_id,
        StreamMarketDataConfig.from_settings(settings),
        strategy_type=bot.strategy_type,
        strategy_config=bot.strategy_config or {},
        account_eligible=await stream_account_eligible(db, bot.account_id),
        bot_market_type=bot.market_type or "spot",
        bot_exchange_type=bot.exchange_type,
    ):
        logger.warning(
            "Bull flag entries are disabled while streaming owns bot %s new entries",
            bot.id,
        )
        return False
    if len(open_positions) >= max_concurrent:
        logger.info(
            f"  At max positions ({len(open_positions)}/{max_concurrent}), skipping scan"
        )
        await db.commit()
        return False

    # Account-level portfolio rebalancer gate (quote overweight) — same idea
    # as MultiBotMonitor._resolve_scannable_pairs for other strategies.
    if bot.account_id is not None:
        try:
            # local import: breaks cycle with app.services.rebalance.rebalance_monitor — do NOT lift to top-level
            from app.services.rebalance.rebalance_monitor import (
                get_account_gate_data,
                quote_is_overweight,
            )
            from app.services.rebalance.rebalancer_gates import clear_gated, mark_gated

            quote = bot.get_quote_currency() if hasattr(bot, "get_quote_currency") else None
            # Only the bot's own quote sleeve (usd_pct / usdc_pct / …) —
            # do not cross-block USDC bots when free-USD alone is heavy.
            if quote and get_account_gate_data(bot.account_id) is not None:
                if quote_is_overweight(bot.account_id, quote):
                    mark_gated(bot.id)
                    logger.info(
                        "  ⏸ Bull flag account rebalancer: %s — %s overweight, "
                        "skipping new entries",
                        bot.name, quote,
                    )
                    await db.commit()
                    return False
                clear_gated(bot.id)
        except Exception as e:
            logger.warning("bull_flag account rebalancer gate error: %s", e)

    # Bot rebalancer gate (parity with other strategies): when known overweight,
    # skip new entries; unknown util soft fail-opens with a warning. Utilization
    # and the actual-pct conversion use the SAME shared formulas as the standard
    # scanner path — a bot must get the same gate decision on both entry paths.
    if getattr(bot, "bot_rebalancer_enabled", False) and bot.account_id is not None:
        try:
            from app.services.rebalance.deal_exchange_resolver import load_bot_derived_state
            from app.services.rebalance.rebalancer_gates import (
                borrowed_slot_exempt_actual_pct,
                bot_overweight_actual_pct,
                bot_overweight_allowance_pct,
                get_bot_rebalancer_group,
            )
            from app.trading_engine.position_quote import compute_budget_utilization

            _group = await get_bot_rebalancer_group(
                db, bot.account_id, bot.get_quote_currency(),
            )
            _tolerance = _group.overweight_tolerance_pct if _group else 5.0
            utilization = await compute_budget_utilization(
                monitor.exchange, bot, open_positions,
            )
            actual_pct = bot_overweight_actual_pct(bot, utilization)
            if actual_pct is not None:
                # Step 1c (B2): ONE allowance basis shared with the
                # scanner gate — configured % + net borrowed slots x
                # configured slice (was: target % alone, a pre-existing
                # divergence from the scanner path). Positions opened
                # under currently-borrowed slots are exempt: when the
                # exempt measurement exists it replaces the actual.
                _dx_state = await load_bot_derived_state(db, bot)
                _net_slots = _dx_state.net_borrowed_slots if _dx_state else 0
                _allowed_pct = bot_overweight_allowance_pct(bot, _net_slots)
                if _net_slots > 0:
                    _exempt_pct = await borrowed_slot_exempt_actual_pct(
                        monitor.exchange, bot, open_positions,
                        (bot.strategy_config or {}).get("max_concurrent_positions", 5),
                        _net_slots,
                    )
                    if _exempt_pct is not None:
                        actual_pct = _exempt_pct
                target = float(getattr(bot, "bot_rebalancer_target_pct", 0) or 0)
                if target > 0 and actual_pct > _allowed_pct + _tolerance:
                    logger.info(
                        "  ⏸ Bull flag rebalancer: %s overweight "
                        "(%.1f%% > allowance %.1f%% + tol %.1f%%) — skip entries",
                        bot.name, actual_pct, _allowed_pct, _tolerance,
                    )
                    await db.commit()
                    return False
            else:
                logger.warning(
                    "  ⚠ Bull flag rebalancer: %s util unknown — soft fail-open",
                    bot.name,
                )
        except Exception as e:
            logger.warning("bull_flag rebalancer gate error: %s", e)

    return True


async def _scan_bull_flag_pairs(monitor, db: AsyncSession, bot: Bot, results) -> list:
    """Step 4: scan allowed coins for bull-flag opportunities, apply the
    allowed-categories filter, and record scan counts on results."""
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

    from app.services.coin_category_filter import filter_pairs_by_allowed_categories, get_account_exchange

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
            exchange=await get_account_exchange(db, bot.account_id),
        )
        filtered_pairs_set = set(filtered_pairs)
        opportunities = [
            o for o in opportunities if o.get("product_id") in filtered_pairs_set
        ]
        logger.info(f"  Category filtered: {len(opportunities)} opportunities remain")

    return opportunities


async def _enter_bull_flag_position(
    monitor, db: AsyncSession, bot: Bot, opportunity: dict,
    existing_product_ids: set, max_concurrent: int, results,
) -> None:
    """Step 5: authorize and finalize one scanned opportunity."""
    product_id = opportunity.get("product_id")
    pattern = opportunity.get("pattern")
    if not product_id or not pattern:
        return
    if product_id in existing_product_ids:
        logger.info(f"  Skipping {product_id} - already have position")
        return

    # Minimum 24h volume gate (conditions contract: never decoration).
    # The funnel preflight covers the shared entry path; bull-flag entries
    # bypass it, so the same shared gate runs here before any sizing/order.
    from app.services.exchange_paper import exchange_is_paper
    from app.utils.entry_gates import evaluate_entry_volume_gate
    bot_config = bot.strategy_config or {}
    gate_config = {
        key: bot_config[key]
        for key in (
            "min_daily_volume",
            "volume_gate_use_7d_median",
            "max_entry_spread_pct",
            "allow_unrestricted_volume",
        )
        if key in bot_config
    }
    blocked, reason, volume_gate_audit = await evaluate_entry_volume_gate(
        monitor.exchange, product_id, gate_config,
        is_paper=await exchange_is_paper(monitor.exchange),
    )
    if blocked:
        logger.info(f"  Skipping {product_id} - {reason}")
        return

    entry_authorization = None
    try:
        usd_amount = await _resolve_entry_usd_amount(monitor, bot, max_concurrent)
        if usd_amount < 10.0:
            logger.warning(
                f"  Position size ${usd_amount:.2f} below minimum for {product_id}"
            )
            return
        current_price = pattern.get("entry_price", 0)
        if current_price <= 0:
            current_price = await monitor.exchange.get_current_price(product_id)
        if not current_price or current_price <= 0:
            logger.warning(f"  Could not get entry price for {product_id}")
            return

        if bool(getattr(monitor.exchange, "supports_stable_order_identity", False)):
            from app.market_stream.entry_authorizer import build_rest_entry_authorization_session
            from app.market_stream.execution_fence import ExecutionDecision

            decision = ExecutionDecision(
                account_id=bot.account_id,
                bot_id=bot.id,
                category_user_id=bot.user_id,
                product_id=product_id,
                timeframe=(bot.strategy_config or {}).get("timeframe", "FIFTEEN_MINUTE"),
                candle_start=int(pattern.get("confirmation_timestamp", 0)),
                phase="base_order",
            )
            entry_authorization = build_rest_entry_authorization_session(
                getattr(monitor, "_final_entry_authorizer", None),
                monitor.exchange,
                decision,
            )
            outcome = await entry_authorization.authorize()
            if not entry_authorization.authorized:
                logger.info("Bull flag entry authorization denied for %s: %s", product_id, outcome.value)
                return
            entry_authorization.start_renewal()

        from app.trading_engine.cancel_safe import run_order_finalize

        entry = await run_order_finalize(
            _execute_bull_flag_entry_order(
                monitor, db, bot, product_id, pattern, usd_amount, entry_authorization,
                volume_gate_audit=volume_gate_audit,
            ),
            label=f"bull flag buy {product_id}",
        )
        if entry is None:
            existing_product_ids.add(product_id)
            return
        results["entries"].append(entry)
        logger.info(
            f"  ✅ Entered {product_id}: ${entry['usd_amount']:.2f} at ${entry['price']:.4f}, "
            f"SL=${pattern.get('stop_loss')}, TP=${pattern.get('take_profit_target')}"
        )
        existing_product_ids.add(product_id)

    except asyncio.CancelledError:
        if entry_authorization is not None:
            await entry_authorization.stop_renewal()
            if not entry_authorization.submission_started:
                await entry_authorization.release_pre_submit()
        raise
    except Exception as e:
        if entry_authorization is not None:
            await entry_authorization.stop_renewal()
            if not entry_authorization.submission_started:
                try:
                    await entry_authorization.release_pre_submit()
                except Exception:
                    logger.error("Failed to release bull flag entry authorization", exc_info=True)
        logger.error(f"  Error entering {product_id}: {e}")
        results["errors"].append(f"Entry error {product_id}: {e}")


async def _execute_bull_flag_entry_order(
    monitor,
    db: AsyncSession,
    bot: Bot,
    product_id: str,
    pattern: dict,
    usd_amount: float,
    entry_authorization,
    volume_gate_audit: dict | None = None,
) -> dict | None:
    """Submit, reconcile, and durably book a bull-flag entry."""
    from app.models import Position
    from app.trading_engine.buy_executor import (
        _create_buy_trade_record,
        _find_existing_stable_buy_trade,
    )
    from app.trading_engine.fill_reconciler import reconcile_order_fill

    if entry_authorization is not None:
        await entry_authorization.begin_submission()
    identity_kwargs = (
        {"client_order_id": entry_authorization.stable_order_identity}
        if entry_authorization is not None
        else {}
    )
    order = await monitor.exchange.create_market_order(
        product_id=product_id,
        side="BUY",
        funds=f"{usd_amount:.2f}",
        **identity_kwargs,
    )
    if not _order_succeeded(order):
        raise ValueError("order not successful")
    order_id = extract_order_id(order)
    if not order_id:
        raise ValueError("no order_id in response")
    if entry_authorization is not None:
        existing_trade = await _find_existing_stable_buy_trade(db, bot, order_id)
        if existing_trade is not None:
            await entry_authorization.finish_booked()
            logger.info("Stable bull flag replay found existing trade for %s", product_id)
            return None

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
        raise ValueError("fill unconfirmed (fail closed)")
    if filled_quote <= 0:
        filled_quote = filled_base * fill_price

    from app.utils.entry_gates import with_volume_gate_audit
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
        strategy_config_snapshot=with_volume_gate_audit(
            bot.strategy_config, volume_gate_audit
        ),
    )
    setup_bull_flag_position_stops(position, pattern)
    db.add(position)
    await db.flush()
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
    if entry_authorization is not None:
        await entry_authorization.finish_booked()
    return {
        "product_id": product_id,
        "price": fill_price,
        "quantity": filled_base,
        "usd_amount": filled_quote,
        "stop_loss": pattern.get("stop_loss"),
        "take_profit_target": pattern.get("take_profit_target"),
    }
