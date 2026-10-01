"""
Sell order execution for trading engine
Handles market and limit sell orders
"""

from app.utils.timeutil import utcnow
import logging
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.exchange_clients.base import ExchangeClient
from app.trading_engine.execution_mode import (
    LIMIT,
    POST_ONLY_LIMIT,
    resolve_execution_type,
)
from app.models import Bot, Position, Trade
from app.product_precision import ensure_product_precision, floor_to_precision, get_base_precision
from app.services.exchange_paper import exchange_is_paper
from app.services.shutdown_manager import shutdown_manager
from app.trading_engine.cancel_safe import run_order_finalize
from app.exchange_clients.trading_client import TradingClient
from app.trading_engine.fill_reconciler import reconcile_order_fill
from app.trading_engine.order_submit import extract_order_id, propguard_block_reason
from app.trading_engine.order_logger import log_order_to_history, OrderLogEntry
from app.trading_engine.sell_bookkeeping import (
    _close_sell_position_as_dust,
    _create_sell_trade_record,
    _handle_unconfirmed_close,
    _post_sell_operations,
)
from app.trading_engine.sell_executor_limit import (
    _try_limit_sell,
    _validate_market_fallback,
)

logger = logging.getLogger(__name__)

# Tiny haircut applied when clamping a sell to the wallet's available balance.
# Mirrors the dust sweeper's 0.999 — leaves rounding/hold-timing slack so the
# exchange never rejects the order for being a hair over the true free balance.
SELL_BALANCE_HAIRCUT = 0.999


def clamp_sell_base_amount(
    recorded: float, available: float, precision: int,
) -> Tuple[float, bool]:
    """Resolve how much base to sell without exceeding the wallet balance.

    A position's recorded ``total_base_acquired`` can drift ABOVE the coins
    actually held on the exchange — fees, prior rebalance/dust sweeps, or
    partial fills shave the wallet while the position record stays whole.
    Selling the full recorded amount then fails with INSUFFICIENT_FUND and the
    position is stuck forever, retried every cycle. When the wallet is short,
    sell the available balance minus a tiny haircut; otherwise sell the full
    recorded amount. Both are floored to the exchange's base precision so we
    never submit more than we can cover.

    Returns ``(base_amount, clamped)`` where ``clamped`` is True when the wallet
    balance forced a reduction below the recorded size.
    """
    clamped = available < recorded
    target = (available * SELL_BALANCE_HAIRCUT) if clamped else recorded
    if target < 0:
        target = 0.0
    base_amount = floor_to_precision(target, precision)
    return base_amount, clamped


async def _resolve_real_close_amount(
    exchange: ExchangeClient,
    product_id: str,
    position: Position,
    raw_amount: float,
    precision: int,
) -> Tuple[float, bool]:
    """Clamp a real (non-paper) close to the wallet's live available balance.

    Fetches the current available base balance and defers to
    ``clamp_sell_base_amount``. If the balance lookup fails, falls back to the
    recorded amount (floored) so a transient API hiccup never blocks a close.
    """
    base_currency = product_id.split("-")[0]
    try:
        try:
            bal_info = await exchange.get_balance(base_currency, force_fresh=True)
        except TypeError:
            # Exchange clients whose get_balance has no force_fresh kwarg.
            bal_info = await exchange.get_balance(base_currency)
        available = float(bal_info.get("available", bal_info.get("balance", 0)) or 0)
    except Exception as e:
        logger.warning(
            f"  Could not fetch {base_currency} balance to clamp sell "
            f"({e}); proceeding with recorded amount."
        )
        return floor_to_precision(raw_amount, precision), False

    base_amount, clamped = clamp_sell_base_amount(raw_amount, available, precision)
    if clamped:
        logger.warning(
            f"  Wallet short for {product_id}: position holds {raw_amount:.8f} "
            f"{base_currency} on record but only {available:.8f} is available. "
            f"Clamping close to {base_amount:.8f} (booking the real, smaller "
            f"proceeds)."
        )
        # Audit the drift so this class of issue is greppable after the fact.
        try:
            from app.services.realmoney_audit import record_event
            record_event(
                "sell_clamped",
                account_id=getattr(position, "account_id", None),
                position_id=getattr(position, "id", None),
                product_id=product_id,
                recorded=raw_amount,
                available=available,
                clamped_to=base_amount,
            )
        except Exception:
            logger.debug("clamp audit failed", exc_info=True)
    return base_amount, clamped


async def _reconcile_sell_fill(
    exchange: ExchangeClient,
    order_id: str,
    product_id: str,
    fallback_price: float,
) -> tuple:
    """
    Fetch actual sell fill data from exchange with retry logic.

    CRITICAL: unlike the buy path, the sell path does NOT pass a ``fallback_base``
    to the reconciler. A close must be booked only from a confirmed fill — if the
    exchange never reports a fill, fabricating one would mark the position closed
    while the coins are still in the wallet (the stranded-balance bug). When the
    fill is unconfirmed the reconciler returns zeros with ``reconciled=False`` and
    the caller leaves the position open to retry. ``fallback_price`` is used only
    to label the (zero-amount) result's price, never to invent a quantity.

    Args:
        exchange: Exchange client instance
        order_id: The exchange order ID to check
        product_id: Trading pair
        fallback_price: Price used only for the price field when no fill data

    Returns:
        Tuple of (actual_base_sold, quote_received, actual_price, total_fees,
        reconciled) where ``reconciled`` is True only for a real exchange fill.
    """
    logger.info(f"Fetching fill data for sell order {order_id}")

    fill_data = await reconcile_order_fill(
        exchange=exchange,
        order_id=order_id,
        product_id=product_id,
        max_retries=10,
        adjust_btc_fees=False,
        round_base_to_precision=False,
        fallback_base=None,
        fallback_price=None,
    )

    actual_price = fill_data.average_price if fill_data.average_price > 0 else fallback_price
    return (
        fill_data.filled_size,
        fill_data.filled_value,
        actual_price,
        fill_data.total_fees,
        fill_data.reconciled,
    )


async def _submit_sell_market_order(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    base_amount: float,
    current_price: float,
) -> Tuple[str, float, float, float, float, bool]:
    """Submit a market sell order and reconcile the fill.

    Wraps exchange-submission bookkeeping (shutdown-manager counters,
    PropGuard gate, error-path position + order-history logging) and returns
    (order_id, actual_base_sold, quote_received, actual_price, fee_quote,
    reconciled). ``reconciled`` is True only when the returned amounts came from
    a real exchange fill — the caller must not close the position on a False.

    Re-raises the original exception on failure after logging.
    """
    await shutdown_manager.increment_in_flight()
    try:
        order_response = await trading_client.sell(product_id=product_id, base_amount=base_amount)
        logger.info(f"Exchange sell order response: {order_response}")

        propguard_reason = propguard_block_reason(order_response)
        if propguard_reason:
            raise ValueError(propguard_reason)

        if not order_response.get("success", False):
            error_response = order_response.get("error_response", {})
            if error_response:
                error_msg = error_response.get("message", "Unknown error")
                error_details = error_response.get("error_details", "")
                error_code = error_response.get("error", "UNKNOWN")
                raise ValueError(
                    f"Sell order failed [{error_code}]: {error_msg}. Details: {error_details}"
                )
            raise ValueError(f"Sell order failed with no error details. Full response: {order_response}")

        order_id = extract_order_id(order_response)

        if not order_id:
            logger.error(f"Full exchange response: {order_response}")
            raise ValueError(
                f"No order_id found in successful exchange response. "
                f"Response keys: {list(order_response.keys())}"
            )

        actual_base_sold, quote_received, actual_price, fee_quote, reconciled = await _reconcile_sell_fill(
            exchange=exchange,
            order_id=order_id,
            product_id=product_id,
            fallback_price=current_price,
        )
        return order_id, actual_base_sold, quote_received, actual_price, fee_quote, reconciled

    except Exception as e:
        logger.error(f"Error executing sell order: {e}")

        try:
            position.last_error_message = f"Sell failed: {str(e)[:200]}"
            position.last_error_timestamp = utcnow()
            await db.commit()
        except Exception:
            logger.warning(
                "Could not persist last_error on position %s after sell failure",
                position.id, exc_info=True,
            )  # Don't mask the original error — log and move on

        try:
            await log_order_to_history(
                db=db, bot=bot, position=position,
                entry=OrderLogEntry(
                    product_id=product_id, side="SELL", order_type="MARKET",
                    trade_type="sell", quote_amount=base_amount * current_price,
                    price=current_price, status="failed",
                    error_message=str(e)[:200],
                ),
            )
            await db.commit()
        except Exception:
            logger.warning(
                "Failed to write sell-failure audit entry for position %s",
                position.id, exc_info=True,
            )  # Best-effort audit; don't mask the original sell error below

        raise

    finally:
        await shutdown_manager.decrement_in_flight()


# A close is only booked when the exchange confirms a substantially complete
# fill. The slack (1%) absorbs precision/fee rounding on the filled size; below
# it the order did not (fully) execute, so the position must stay OPEN rather
# than be marked closed with proceeds that never arrived.
SELL_COMPLETE_FILL_RATIO = 0.99


def sell_fill_is_complete(
    reconciled: bool,
    actual_base_sold: float,
    quote_received: float,
    requested_base: float,
) -> bool:
    """Decide whether a sell fill is safe to book as a position close.

    Returns True ONLY for a confirmed (``reconciled``) fill whose size covers at
    least ``SELL_COMPLETE_FILL_RATIO`` of the submitted amount and that received
    quote currency. An unconfirmed, zero, or partial fill returns False so the
    caller leaves the position open to retry — never fabricating a sale.
    """
    if not reconciled or actual_base_sold <= 0 or quote_received <= 0:
        return False
    if requested_base <= 0:
        return False
    return actual_base_sold >= requested_base * SELL_COMPLETE_FILL_RATIO


async def execute_sell(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    current_price: float,
    signal_data: Optional[Dict[str, Any]] = None,
    force_market: bool = False,
) -> Tuple[Optional[Trade], float, float]:
    """
    Execute a sell order for entire position (market or limit based on configuration)

    Args:
        db: Database session
        exchange: Exchange client instance (CEX or DEX)
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair (e.g., 'ETH-BTC')
        position: Current position to close
        current_price: Current market price
        signal_data: Optional signal metadata

    Returns:
        Tuple of (trade, profit_quote, profit_percentage)
        If limit order is placed, returns (None, 0.0, 0.0) and position remains open
    """
    # Check if shutdown is in progress - reject new orders
    if shutdown_manager.is_shutting_down:
        logger.warning(f"Rejecting sell order for {product_id} - shutdown in progress")
        raise RuntimeError("Cannot place orders - shutdown in progress")

    # CRITICAL: Prevent duplicate limit sell orders — unless force_market, in which
    # case cancel/clear the resting limit-close so a protective exit can proceed.
    if position.closing_via_limit:
        if force_market:
            logger.warning(
                f"Position #{position.id} has pending limit close "
                f"(order_id: {position.limit_close_order_id}); force_market — "
                f"canceling before market sell"
            )
            try:
                from app.services.pending_order_cancel import cancel_position_limit_close
                await cancel_position_limit_close(exchange, position)
            except Exception as e:
                logger.warning(
                    "force_market: cancel_position_limit_close failed for %s: %s",
                    position.id, e,
                )
                position.closing_via_limit = False
                position.limit_close_order_id = None
        else:
            logger.warning(
                f"Position #{position.id} already has a pending limit close order "
                f"(order_id: {position.limit_close_order_id}). Skipping duplicate sell."
            )
            return None, 0.0, 0.0

    # Check if we should use a limit order for closing
    # Stop loss and trailing stop loss always use market orders (force_market=True)
    config: Dict = position.strategy_config_snapshot or {}
    # Per-deal override wins over the frozen snapshot's take_profit_order_type.
    take_profit_order_type = resolve_execution_type(position, config, "take_profit_order_type")

    # Paper trading cannot simulate pending limit orders -- always use market
    is_paper = await exchange_is_paper(exchange)

    if take_profit_order_type in (LIMIT, POST_ONLY_LIMIT) and not force_market and not is_paper:
        # Try placing a limit sell order (post_only_limit joins the ask, maker-only)
        handled, result = await _try_limit_sell(
            db=db,
            exchange=exchange,
            trading_client=trading_client,
            bot=bot,
            product_id=product_id,
            position=position,
            current_price=current_price,
            signal_data=signal_data,
            post_only=(take_profit_order_type == POST_ONLY_LIMIT),
        )

        if handled:
            return result

        # Limit order failed - validate profit before market fallback
        if not await _validate_market_fallback(position, current_price, config):
            return None, 0.0, 0.0
        # Fall through to market order execution below

    # Execute market order (default behavior or fallback)
    logger.info(f"  Executing MARKET close order @ {current_price:.8f}")

    # Resolve the base amount to sell (precision, paper top-up, real-balance
    # clamp, optional webhook/base override) — or close as dust if it rounds
    # to 0 / falls below the minimum.
    base_amount, dust_result = await _prepare_market_sell_amount(
        db, exchange, bot, product_id, position, current_price, is_paper,
        signal_data=signal_data,
    )
    if dust_result is not None:
        return dust_result

    async def _finalize_market_sell():
        """Submit → reconcile → record/close (or unconfirmed handling) → commit.
        Cancel-safe: a watchdog cancellation mid-span must not sell the coins
        without closing the position in the DB."""
        order_id, actual_base_sold, quote_received, actual_price, fee_quote, reconciled = (
            await _submit_sell_market_order(
                db=db,
                exchange=exchange,
                trading_client=trading_client,
                bot=bot,
                product_id=product_id,
                position=position,
                base_amount=base_amount,
                current_price=current_price,
            )
        )

        # A close may ONLY be booked from a confirmed, (substantially) complete fill.
        # If the exchange did not confirm the sale, the coins are still in the wallet
        # — marking the position closed here would fabricate proceeds and orphan the
        # coins (the v3.9.x stranded-balance bug). Leave the position open to retry.
        if not sell_fill_is_complete(reconciled, actual_base_sold, quote_received, base_amount):
            unconfirmed = await _handle_unconfirmed_close(
                db=db,
                exchange=exchange,
                bot=bot,
                product_id=product_id,
                position=position,
                order_id=order_id,
                requested_base=base_amount,
                actual_base_sold=actual_base_sold,
                quote_received=quote_received,
                reconciled=reconciled,
            )
            return unconfirmed, None

        # Create trade record, compute profit, and close position
        booked = await _create_sell_trade_record(
            db=db,
            exchange=exchange,
            position=position,
            order_id=order_id,
            product_id=product_id,
            actual_base_sold=actual_base_sold,
            quote_received=quote_received,
            actual_price=actual_price,
            fee_quote=fee_quote,
            signal_data=signal_data,
        )
        return booked, (order_id, actual_base_sold, quote_received, actual_price)

    result, fill_meta = await run_order_finalize(
        _finalize_market_sell(), label=f"market sell {product_id} (position {position.id})",
    )
    if fill_meta is None:
        return result  # unconfirmed-close path already handled everything

    trade, profit_quote, profit_percentage = result
    order_id, actual_base_sold, quote_received, actual_price = fill_meta

    # === NON-CRITICAL OPERATIONS BELOW ===
    # These can fail without losing the trade record
    await _post_sell_operations(
        db=db,
        exchange=exchange,
        trading_client=trading_client,
        bot=bot,
        product_id=product_id,
        position=position,
        order_id=order_id,
        actual_base_sold=actual_base_sold,
        quote_received=quote_received,
        actual_price=actual_price,
        profit_quote=profit_quote,
        profit_percentage=profit_percentage,
    )

    return trade, profit_quote, profit_percentage


async def _prepare_market_sell_amount(
    db: AsyncSession, exchange: ExchangeClient, bot: Bot, product_id: str,
    position: Position, current_price: float, is_paper: bool,
    signal_data: Optional[Dict[str, Any]] = None,
):
    """Resolve the base amount to sell for a market close — applying precision
    rounding, paper-wallet top-up, optional size override, and the real-balance clamp.

    Returns (base_amount, dust_result):
      - dust_result is not None  -> the position was closed as dust; the caller
        must return it immediately (amount rounded to 0 or fell below the min).
      - base_amount is not None  -> proceed to submit the market order.
    """
    # Ensure precision data is cached for this product (fetches from API if missing)
    await ensure_product_precision(product_id)

    # Round base_amount down to proper precision (floor to avoid INSUFFICIENT_FUND)
    precision = get_base_precision(product_id)
    raw_amount = float(position.total_base_acquired or 0.0)
    # Optional webhook / pre-analyzed base size (never sell more than held)
    override = (signal_data or {}).get("_base_amount_override")
    if override is not None:
        try:
            ov = float(override)
            if ov > 0:
                raw_amount = min(raw_amount, ov)
                logger.info(
                    "  Sell size override: requested=%.8f held=%.8f using=%.8f",
                    ov, float(position.total_base_acquired or 0.0), raw_amount,
                )
        except (TypeError, ValueError):
            pass

    # For paper trading: ensure the wallet has enough base currency.
    # Multiple positions can share the same base currency on one account,
    # so the wallet may temporarily be short. Top up if needed to avoid
    # selling less than the position holds (which causes artificial losses).
    clamped = False
    if is_paper:
        base_currency = product_id.split("-")[0]
        try:
            bal_info = await exchange.get_balance(base_currency)
            available = float(bal_info.get("available", bal_info.get("balance", 0)))
            if available < raw_amount:
                shortfall = raw_amount - available
                logger.info(
                    f"  Paper balance top-up: position needs {raw_amount:.8f} "
                    f"{base_currency} but wallet has {available:.8f}. "
                    f"Adding {shortfall:.8f} to cover position."
                )
                await exchange.adjust_balance(base_currency, shortfall)
        except Exception as e:
            logger.warning(f"Could not check/adjust paper balance: {e}")
        base_amount = floor_to_precision(raw_amount, precision)
    else:
        # Real account: never try to sell more base than the wallet actually
        # holds. The recorded size can drift above the on-exchange balance, and
        # selling the full amount then fails with INSUFFICIENT_FUND, stranding
        # the position. Clamp to the live available balance.
        base_amount, clamped = await _resolve_real_close_amount(
            exchange, product_id, position, raw_amount, precision
        )

    logger.info(
        f"  Selling {base_amount:.8f} {product_id.split('-')[0]} "
        f"(raw: {position.total_base_acquired:.8f}, precision: {precision} decimals)"
    )

    # Dust position: if base_amount rounds to 0, close as dust (no exchange order)
    if base_amount <= 0:
        logger.warning(
            f"  Sell amount rounds to 0 for {product_id} "
            f"(raw={raw_amount:.8f}, precision={precision}). Closing as dust."
        )
        return None, await _close_sell_position_as_dust(
            db, exchange, bot, product_id, position, current_price,
        )

    # If the wallet balance forced a clamp, the remaining base may now sit below
    # the exchange minimum — close as dust rather than submit a doomed order.
    # A flagged dust sweep (sell-decision re-trigger with no fresh signal) takes
    # the same path even unclamped: the remnant was already verified unsellable,
    # re-checked here so a recovered price still sells normally instead.
    dust_sweep = bool((signal_data or {}).get("_dust_sweep"))
    if clamped or dust_sweep:
        from app.services.order_validation import validate_order_size
        if dust_sweep:
            is_valid, _vmsg = await validate_order_size(
                exchange, product_id,
                quote_amount=base_amount * current_price,
                base_amount=base_amount,
            )
        else:
            is_valid, _vmsg = await validate_order_size(
                exchange, product_id, base_amount=base_amount
            )
        if not is_valid:
            logger.warning(
                f"  Clamped sell {base_amount:.8f} {product_id} is below the "
                f"exchange minimum ({_vmsg}). Closing as dust."
            )
            return None, await _close_sell_position_as_dust(
                db, exchange, bot, product_id, position, current_price,
                available_base=base_amount,
            )

    return base_amount, None
