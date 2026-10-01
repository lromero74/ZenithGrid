"""Sell-side decision + execution for the signal processor.

Internal module — consumers should import through app.trading_engine.signal_processor.
Split out of the original monolithic signal_processor.py as part of
code-quality Phase 5.1.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from app.models import Position
from app.services.pnl_service import fee_adjusted_tp_floor
from app.trading_engine.execution_mode import (
    LIMIT,
    MARKET,
    POST_ONLY_LIMIT,
    resolve_execution_type,
)
from app.trading_engine.book_depth_guard import check_sell_slippage
from app.product_precision import floor_to_precision, get_base_precision
from app.trading_engine.buy_executor_close_short import execute_buy_close_short
from app.trading_engine.order_logger import save_ai_log
from app.trading_engine.perps_executor import execute_perps_close
from app.trading_engine.execution_mode import mid_price
from app.trading_engine.sell_executor import execute_sell
from app.trading_engine.signal_processor._shared import (
    _calculate_market_context_with_indicators,
    _MARKET_CONTEXT_MAX,
    _previous_market_context,
    _record_signal,
)
from app.trading_engine.trade_context import TradeContext

logger = logging.getLogger(__name__)


def _build_market_context(
    signal_data: Dict[str, Any],
    candles: List[Dict[str, Any]],
    candles_by_timeframe: Optional[Dict[str, List[Dict[str, Any]]]],
    current_price: float,
) -> Dict[str, Any]:
    """Assemble market_context for strategy.should_sell.

    Reuses indicators already present in signal_data when available (E4)
    to avoid redundant recomputation; otherwise recalculates from candles.
    """
    if not (signal_data and "indicators" in signal_data):
        return _calculate_market_context_with_indicators(
            candles, current_price, candles_by_timeframe,
        )

    market_context: Dict[str, Any] = {
        "price": current_price,
        "rsi": 50.0, "rsi_14": 50.0,
        "macd": 0.0, "macd_signal": 0.0, "macd_histogram": 0.0,
        "macd_12_26_9": 0.0, "macd_signal_12_26_9": 0.0, "macd_histogram_12_26_9": 0.0,
        "bb_percent": 50.0,
    }
    ind = signal_data["indicators"]
    for key in ("rsi_14", "macd_12_26_9", "macd_signal_12_26_9", "macd_histogram_12_26_9"):
        if key in ind:
            market_context[key] = ind[key]
    if "rsi_14" in ind:
        market_context["rsi"] = ind["rsi_14"]
    for mk in ("macd", "macd_signal", "macd_histogram"):
        k = f"{mk}_12_26_9" if mk != "macd" else "macd_12_26_9"
        if k in ind:
            market_context[mk] = ind[k]
    # Copy timeframe-prefixed keys (bb_percent, bb_upper, etc.)
    for key, val in ind.items():
        if "_bb_" in key or key.endswith("_price"):
            market_context[key] = val
    # Set non-prefixed BB values from first available timeframe
    for key, val in ind.items():
        if key.endswith("_bb_percent") and market_context["bb_percent"] == 50.0:
            market_context["bb_percent"] = val
        if key.endswith("_bb_upper_20_2") and "bb_upper_20_2" not in market_context:
            market_context["bb_upper_20_2"] = val
        if key.endswith("_bb_lower_20_2") and "bb_lower_20_2" not in market_context:
            market_context["bb_lower_20_2"] = val
        if key.endswith("_bb_middle_20_2") and "bb_middle_20_2" not in market_context:
            market_context["bb_middle_20_2"] = val
    return market_context


def _resolve_take_profit_mode(config: Dict[str, Any]) -> str:
    """Resolve take_profit_mode with legacy-inference fallback."""
    mode = config.get("take_profit_mode")
    if mode is not None:
        return mode
    if config.get("trailing_take_profit", False):
        return "trailing"
    if config.get("min_profit_for_conditions") is not None:
        return "minimum"
    return "fixed"


def _is_protective_exit(sell_reason: str, signal_data: Optional[Dict[str, Any]] = None) -> bool:
    """True for stop-loss / TSL / trailing-TP exits that must market-fill.

    Prefers structured ``exit_kind`` on signal_data when present; falls back to
    sell-reason substrings used by indicator and bull-flag strategies.
    """
    kind = None
    if signal_data:
        kind = signal_data.get("exit_kind") or signal_data.get("exit_type")
    if kind:
        kind_l = str(kind).lower()
        if kind_l in (
            "stop_loss", "trailing_stop", "trailing_stop_loss", "tsl",
            "trailing_tp", "trailing_take_profit", "ttp",
            # Explicit external sells (TradingView webhook) must market-fill
            "webhook", "force_market", "force",
        ):
            return True
        if kind_l in ("take_profit", "tp", "signal", "conditions"):
            return False

    r = (sell_reason or "").lower()
    return any(
        token in r
        for token in (
            "stop loss",
            "tsl triggered",
            "trailing stop",
            "trailing tp",
            "trailing take profit",
        )
    )


async def _verify_mark_profit_allows_sell(
    ctx: TradeContext, position: Position, config: Dict[str, Any],
) -> Tuple[bool, str]:
    """For limit TP orders, gate the sell on mark-price profit meeting take_profit_percentage.

    Returns (allowed, block_reason). block_reason populated only when blocked.
    """
    if resolve_execution_type(position, config, "take_profit_order_type") not in (LIMIT, POST_ONLY_LIMIT):
        return True, ""

    exchange = ctx.exchange
    product_id, current_price = ctx.product_id, ctx.current_price
    tp_pct = config.get("take_profit_percentage", 3.0)

    try:
        ticker = await exchange.get_ticker(product_id)
        mark_price = mid_price(ticker) or current_price

        # Direction-aware mark profit: a short's basis is the quote it sold
        # (short_total_sold_quote) and its cost is buying the base back at mark — the
        # long formula yields 0 for shorts and would permanently block a limit-TP close.
        if getattr(position, "direction", "long") == "short":
            basis = float(position.short_total_sold_quote or 0.0)
            mark_profit = basis - float(position.short_total_sold_base or 0.0) * mark_price
        else:
            basis = float(position.total_quote_spent or 0.0)
            mark_profit = float(position.total_base_acquired or 0.0) * mark_price - basis
        mark_profit_pct = (mark_profit / basis * 100) if basis > 0 else 0.0
        # Raise the floor so the configured target is met NET of round-trip fees.
        tp_floor = fee_adjusted_tp_floor(position, tp_pct)

        if mark_profit_pct < tp_floor:
            logger.info(
                f"  ⚠️ Sell conditions met BUT mark price profit ({mark_profit_pct:.2f}%) "
                f"< fee-adjusted take_profit floor ({tp_floor:.2f}% for {tp_pct}% net) - HOLDING"
            )
            return False, f"Conditions met but mark profit {mark_profit_pct:.2f}% < {tp_floor:.2f}% (net {tp_pct}%)"

        logger.info(
            f"  ✓ Mark price profit ({mark_profit_pct:.2f}%)"
            f" >= take_profit ({tp_pct}%)"
            " - proceeding"
        )
        return True, ""
    except Exception as e:
        # Fail CLOSED: if we can't verify mark-price profit, hold the position
        # rather than risk selling below the profit threshold.
        logger.warning(f"Could not verify mark price profit, HOLDING sell: {e}")
        return False, f"Mark price profit verification failed: {e}"


async def _execute_position_close(
    ctx: TradeContext, position: Position, signal_data: Dict[str, Any],
    is_stop_loss: bool,
) -> Tuple[Any, float, float]:
    """Route close-order execution to the right executor (perps / short / long).

    Returns (trade, profit_quote, profit_pct). trade may be None when a limit
    order was placed or a dust-close completed.
    """
    db, exchange, trading_client = ctx.db, ctx.exchange, ctx.trading_client
    bot = ctx.bot
    product_id, current_price = ctx.product_id, ctx.current_price

    # Perps path
    if getattr(position, "product_type", "spot") == "future":
        coinbase_client = getattr(exchange, "_client", None) or getattr(exchange, "client", None)
        if coinbase_client is None:
            logger.error("Cannot get CoinbaseClient for perps close")
            raise RuntimeError("Perps trading requires CoinbaseClient")

        success, profit_quote, profit_pct = await execute_perps_close(
            db=db,
            client=coinbase_client,
            position=position,
            current_price=current_price,
            reason="signal",
        )
        if not success:
            raise RuntimeError("Perps close order failed")
        return None, profit_quote, profit_pct

    # Close SHORT: buy back base
    if position.direction == "short":
        return await execute_buy_close_short(
            db=db,
            exchange=exchange,
            trading_client=trading_client,
            bot=bot,
            product_id=product_id,
            position=position,
            current_price=current_price,
            signal_data=signal_data,
        )

    # Close LONG
    return await execute_sell(
        db=db,
        exchange=exchange,
        trading_client=trading_client,
        bot=bot,
        product_id=product_id,
        position=position,
        current_price=current_price,
        signal_data=signal_data,
        force_market=is_stop_loss,
    )


async def _is_dust_remnant(exchange, product_id: str, position: Position, current_price: float) -> bool:
    """True when an open long's remainder can never be sold on-exchange.

    Catches the post-partial-TP remnant (Deal #1589): the leftover base either
    floors to zero at the product precision or its quote notional sits below
    the exchange minimum. Long spot positions only; a resting limit close may
    still fill the remainder, so those are left alone. Operates on the
    already-scoped position — no cross-account queries. Fails closed: any
    validation error means hold, never dust.
    """
    if getattr(position, "direction", "long") != "long":
        return False
    if getattr(position, "product_type", "spot") != "spot":
        return False
    if getattr(position, "status", "open") != "open":
        return False
    if getattr(position, "closing_via_limit", False):
        return False
    try:
        remaining = float(position.total_base_acquired or 0.0)
    except (TypeError, ValueError):
        return False
    if remaining <= 0:
        return False
    if not current_price or current_price <= 0:
        return False
    try:
        precision = get_base_precision(product_id)
    except Exception:
        logger.warning("Dust check: no precision for %s, holding position #%s", product_id, position.id)
        return False
    if floor_to_precision(remaining, precision) <= 0:
        return True
    # local import: breaks cycle with app.services.order_validation — do NOT lift to top-level
    from app.services.order_validation import validate_order_size
    try:
        is_valid, _ = await validate_order_size(
            exchange, product_id,
            quote_amount=remaining * current_price,
            base_amount=remaining,
        )
    except Exception:
        logger.warning(
            "Dust check: order-size validation failed for %s, holding position #%s", product_id, position.id,
        )
        return False
    return not is_valid


async def _decide_and_execute_sell(
    ctx: TradeContext, position: Position,
    signal_data: Dict[str, Any],
    candles: List[Dict[str, Any]],
    candles_by_timeframe: Optional[Dict[str, List[Dict[str, Any]]]],
) -> Optional[Dict[str, Any]]:
    """Decide whether to sell and execute the sell if conditions are met.

    Returns a result dict if sell/hold action taken, None if no position.
    """
    db, exchange = ctx.db, ctx.exchange
    bot, strategy = ctx.bot, ctx.strategy
    product_id, current_price = ctx.product_id, ctx.current_price

    market_context = _prepare_market_context_with_previous(
        bot, product_id, signal_data, candles, candles_by_timeframe, current_price,
    )

    should_sell, sell_reason, force_webhook = await _resolve_sell_decision(
        strategy, signal_data, position, current_price, market_context,
    )

    # Dust-remnant re-trigger: partial TPs can leave a remainder below the
    # exchange minimum (Deal #1589: 0.1 SXT of 219.6). No future sell signal
    # will fire for it, so route it to execute_sell/dust-close now instead of
    # holding forever. Skips gates below and force-markets: a remnant that can
    # never meet a profit target or pass a limit gate must still close.
    dust_sweep = False
    if not should_sell:
        if await _is_dust_remnant(exchange, product_id, position, current_price):
            dust_sweep = True
            sell_reason = "Dust remnant below exchange minimum - auto-close"
            signal_data["exit_trigger_reason"] = sell_reason
            signal_data["_dust_sweep"] = True
            signal_data.setdefault("exit_kind", "dust")
            if not position.exit_reason:
                position.exit_reason = sell_reason
            logger.warning(
                "  Position #%s %s remnant %.8f below exchange minimum - auto-closing as dust",
                position.id, product_id, float(position.total_base_acquired or 0.0),
            )
        else:
            await _record_signal(
                db, position, signal_data.get("signal_type", "hold"), "hold",
                sell_reason, current_price, signal_data,
            )
            return {"action": "hold", "reason": sell_reason, "signal": signal_data, "position": position}

    config = position.strategy_config_snapshot or {}
    # Resolve/record tp mode for clarity (used implicitly by downstream gates)
    _resolve_take_profit_mode(config)

    # Protective exits (SL / TSL / TTP) and webhook force sells always market-fill;
    # detect BEFORE mark-profit / limit-close gates so limit TP configs cannot block.
    is_protective = _is_protective_exit(sell_reason, signal_data) or force_webhook
    signal_data["exit_trigger_reason"] = sell_reason
    if is_protective and not signal_data.get("exit_kind"):
        signal_data["exit_kind"] = "protective" if not force_webhook else "webhook"

    # Gates: mark-price, slippage guard, pending-limit dedupe (dust sweeps skip:
    # an unsellable remnant can never satisfy them, and holding is strictly worse)
    hold_result = None
    if not dust_sweep:
        hold_result = await _check_sell_gates(ctx, position, signal_data, config, is_protective)
    if hold_result is not None:
        return hold_result

    if is_protective and position.closing_via_limit:
        await _cancel_limit_close_for_protective(db, exchange, position)

    trade, profit_quote, profit_pct = await _execute_position_close(
        ctx, position, signal_data, is_protective or dust_sweep,
    )

    if trade is None:
        if position.status == "closed":
            # Dust close — position was closed without an exchange order
            logger.warning(f"  ⚠️ Position #{position.id} dust-closed (profit: {profit_pct:.2f}%)")
            await _record_signal(
                db, position, signal_data.get("signal_type", "sell"), "sell",
                f"Dust close: {sell_reason}", current_price, signal_data,
            )
            return {
                "action": "sell",
                "reason": f"Dust close: {sell_reason}",
                "profit_pct": profit_pct,
                "position_id": position.id,
            }
        logger.info(f"  📊 Limit close order placed for position #{position.id}, waiting for fill")
        return {
            "action": "limit_close_pending",
            "reason": sell_reason,
            "limit_order_placed": True,
            "position_id": position.id,
        }

    # Market sell: record signal + AI log
    await _record_signal(
        db, position, signal_data.get("signal_type", "sell"), "sell",
        sell_reason, current_price, signal_data,
    )

    await save_ai_log(
        db=db,
        bot=bot,
        product_id=product_id,
        signal_data={
            **signal_data,
            "signal_type": "sell",
            "reasoning": f"SELL EXECUTED: {sell_reason}",
            "confidence": 100,
        },
        decision="sell",
        current_price=current_price,
        position=position,
    )

    return {
        "action": "sell",
        "reason": sell_reason,
        "signal": signal_data,
        "trade": trade,
        "position": position,
        "profit_quote": profit_quote,
        "profit_percentage": profit_pct,
    }


def _prepare_market_context_with_previous(
    bot, product_id: str,
    signal_data: Dict[str, Any],
    candles: List[Dict[str, Any]],
    candles_by_timeframe: Optional[Dict[str, List[Dict[str, Any]]]],
    current_price: float,
) -> Dict[str, Any]:
    """Build market_context and attach the previous cycle's context for
    crossing detection."""
    if candles_by_timeframe:
        for tf, tf_candles in candles_by_timeframe.items():
            logger.debug(f"  📊 candles_by_timeframe[{tf}]: {len(tf_candles) if tf_candles else 0} candles")
    else:
        logger.debug("  📊 candles_by_timeframe is None or empty")

    market_context = _build_market_context(signal_data, candles, candles_by_timeframe, current_price)

    # Crossing detection: previous-context cache, keyed by bot + product.
    # pop+reinsert keeps the active key most-recent; then evict oldest beyond the cap
    # so stale entries (deleted bots / dropped pairs) can't grow the dict unbounded.
    cache_key = f"{bot.id}_{product_id}"
    previous_context = _previous_market_context.pop(cache_key, None)
    market_context["_previous"] = previous_context
    _previous_market_context[cache_key] = {k: v for k, v in market_context.items() if k != "_previous"}
    while len(_previous_market_context) > _MARKET_CONTEXT_MAX:
        _previous_market_context.pop(next(iter(_previous_market_context)))

    return market_context


async def _resolve_sell_decision(
    strategy, signal_data: Dict[str, Any], position: Position,
    current_price: float, market_context: Dict[str, Any],
) -> Tuple[bool, str, bool]:
    """Resolve (should_sell, sell_reason, force_webhook).

    TradingView / explicit force sells do not wait for strategy TP rules.
    """
    force_webhook = bool(
        signal_data.get("_webhook_force_sell") or signal_data.get("_force_sell")
    )
    if force_webhook:
        should_sell = True
        sell_reason = (
            signal_data.get("exit_trigger_reason")
            or "TradingView webhook sell"
        )
        signal_data.setdefault("exit_kind", "webhook")
        signal_data["exit_trigger_reason"] = sell_reason
        logger.info("  📡 Force sell (webhook/external): %s", sell_reason)
    else:
        should_sell, sell_reason = await strategy.should_sell(
            signal_data, position, current_price, market_context,
        )
    return should_sell, sell_reason, force_webhook


async def _check_sell_gates(
    ctx: TradeContext, position: Position,
    signal_data: Dict[str, Any], config: Dict[str, Any], is_protective: bool,
) -> Optional[Dict[str, Any]]:
    """Run the pre-sell gates. Returns a hold-result dict if any gate blocks,
    None when the sell may proceed."""
    db, exchange = ctx.db, ctx.exchange
    product_id, current_price = ctx.product_id, ctx.current_price

    # Mark-price gate for limit TP orders (non-protective only — SL is underwater)
    if not is_protective:
        allowed, block_reason = await _verify_mark_profit_allows_sell(ctx, position, config)
        if not allowed:
            await _record_signal(db, position, "hold", "hold", block_reason, current_price, signal_data)
            return {
                "action": "hold",
                "reason": f"Sell blocked: {block_reason}",
                "signal": signal_data,
                "position": position,
            }

    # Slippage guard for market sells (skip for protective — exit now)
    if (
        not is_protective
        and resolve_execution_type(position, config, "take_profit_order_type") == MARKET
        and config.get("slippage_guard", False)
    ):
        proceed, guard_reason = await check_sell_slippage(exchange, product_id, position, config)
        if not proceed:
            logger.info(f"  🛡️ Slippage guard blocked sell: {guard_reason}")
            await _record_signal(
                db, position, "hold", "hold",
                f"Slippage guard: {guard_reason}", current_price, signal_data,
            )
            return {
                "action": "hold",
                "reason": f"Slippage guard: {guard_reason}",
                "signal": signal_data,
                "position": position,
            }

    # Pending limit-close: non-protective dedupe (protective cancels then markets)
    if position.closing_via_limit and not is_protective:
        logger.warning(
            f"  ⚠️ Position #{position.id} already has a pending limit close order, skipping sell signal"
        )
        await _record_signal(
            db, position, "hold", "hold",
            f"Limit close order already pending (order_id: {position.limit_close_order_id})",
            current_price, signal_data,
        )
        return {
            "action": "hold",
            "reason": "Limit close order already pending",
            "signal": signal_data,
            "position": position,
        }

    return None


async def _cancel_limit_close_for_protective(db, exchange, position: Position) -> None:
    """Cancel a resting limit-close before a protective market sell."""
    logger.warning(
        f"  ⚠️ Protective exit for position #{position.id}: canceling resting "
        f"limit-close (order_id: {position.limit_close_order_id}) before market sell"
    )
    try:
        # local import: breaks cycle with app.services.pending_order_cancel — do NOT lift to top-level
        from app.services.pending_order_cancel import (
            cancel_pending_orders_on_exchange,
            cancel_position_limit_close,
        )
        await cancel_pending_orders_on_exchange(
            db, exchange, position_ids=[position.id], mark_cancelled=True,
        )
        await cancel_position_limit_close(exchange, position)
    except Exception as cancel_err:
        logger.warning(
            "Protective exit: cancel before market sell failed for position %s: %s",
            position.id, cancel_err,
        )
        # Still clear flags so execute_sell(force_market) is not blocked
        position.closing_via_limit = False
        position.limit_close_order_id = None
