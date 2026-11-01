"""
Post-trade bookkeeping for long-close sells.

Extracted from sell_executor.py (same pattern as sell_executor_short.py):
booking the Trade record + position close/partial-reduce, dust closes,
unconfirmed-fill handling, and the best-effort post-sell notifications.
Dependency direction: sell_executor imports from this module, never the
reverse.
"""

from app.utils.timeutil import utcnow
import logging
import math
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.currency_utils import get_quote_currency
from app.exchange_clients.base import ExchangeClient
from app.models import Bot, Position, Trade
from app.product_precision import get_base_precision
from app.services.exchange_paper import exchange_is_paper
from app.services.websocket_manager import OrderFillEvent
from app.services.broadcast_backend import broadcast_backend
from app.services.pnl_service import calculate_realized_spot_profit
from app.services.exit_provenance import record_exit_provenance
from app.exchange_clients.trading_client import TradingClient
from app.trading_engine.order_logger import log_order_to_history, OrderLogEntry

logger = logging.getLogger(__name__)


def _accumulate_close_totals(
    position: Any, quote_received: float, profit_quote: float, profit_percentage: Optional[float] = None,
) -> float:
    """Fold one closing step into the deal's lifetime totals (single source of truth).

    Partial sells used to leave their gains off the position record, so the
    final close booked only its own step (Deal #1589 showed the dust
    remnant's 3.69% instead of the deal's real profit). Every close path —
    partial, full, dust — funnels its step through here: proceeds and
    fee-net profit accumulate, and the percentage is recomputed over the
    lifetime cost basis (lifetime received minus lifetime exit fees minus
    lifetime profit), which reduces to spent + entry fees. Call only after
    the step's exit fee is already on ``position.exit_fees_quote``.

    The one exception is a no-prior plain full close: with no earlier steps
    the reconstructed basis cancels catastrophically at large magnitudes
    (spent 1, received 1e22 stores 0.0 where the step formula returns 1e24),
    so when the caller passes the step percentage it already computed
    (``pnl_service.calculate_realized_spot_profit`` over spent + entry
    fees) it is stored directly. Non-finite values fall back to the
    reconstruction, and closes with prior steps always reconstruct.
    """
    prior_received = float(getattr(position, "total_quote_received", None) or 0.0)
    prior_profit = float(getattr(position, "profit_quote", None) or 0.0)
    total_received = prior_received + quote_received
    position.total_quote_received = total_received
    total_profit = prior_profit + profit_quote
    position.profit_quote = total_profit
    if (
        profit_percentage is not None
        and prior_received == 0.0
        and prior_profit == 0.0
        and math.isfinite(profit_percentage)
    ):
        position.profit_percentage = profit_percentage
    else:
        cost_basis = total_received - float(getattr(position, "exit_fees_quote", None) or 0.0) - total_profit
        position.profit_percentage = (total_profit / cost_basis * 100.0) if cost_basis > 0 else 0.0
    return total_profit


async def _remainder_meets_minimums(
    exchange: ExchangeClient, product_id: str, remainder_base: float, price: float,
) -> bool:
    """Whether a leftover could still be sold: base_min_size and quote_min_size x price.

    An order below either exchange minimum is rejected, so such a remainder
    is a crumb (full close) rather than an open deal that can never exit.
    If the minimums cannot be determined, keep the lot-size-only behaviour.
    """
    from app.services.order_validation import validate_order_size

    try:
        valid, msg = await validate_order_size(
            exchange, product_id, quote_amount=remainder_base * price, base_amount=remainder_base,
        )
    except Exception as e:  # unknown minimums: do not change the close decision
        logger.warning("Could not check exchange minimums for %s remainder: %s", product_id, e)
        return True
    if not valid:
        logger.info("  Remainder %.8f %s is below exchange minimums (%s): full close", remainder_base, product_id, msg)
    return valid


async def _create_sell_trade_record(
    db: AsyncSession,
    exchange: ExchangeClient,
    position: Position,
    order_id: str,
    product_id: str,
    actual_base_sold: float,
    quote_received: float,
    actual_price: float,
    fee_quote: float,
    signal_data: Optional[Dict[str, Any]],
) -> Tuple[Trade, float, float]:
    """
    Create Trade record, compute profit, and close or partially reduce the position.

    Full close when sold size is essentially the whole position. Partial when a
    ``_base_amount_override`` (e.g. webhook quantity) sold less than remaining
    inventory — position stays open with reduced base/quote spent.

    Args:
        db: Database session
        exchange: Exchange client instance (for BTC/USD price)
        position: Current position to close
        order_id: Exchange order ID
        product_id: Trading pair
        actual_base_sold: Actual base currency sold
        quote_received: Actual quote currency received
        actual_price: Actual average fill price
        signal_data: Optional signal metadata

    Returns:
        Tuple of (trade, profit_quote, profit_percentage)
    """
    quote_currency = get_quote_currency(product_id)
    held = float(position.total_base_acquired or 0.0)
    # Partial if we clearly sold less than remaining inventory AND what is left is
    # still sellable. Sells are floored to the exchange's base increment, so a crumb
    # smaller than one increment can never be sold: treat that as a full close (the
    # crumb stays in the wallet) instead of leaving an open "dust" deal forever
    # (NMR deal #1182: sold 0.32 of 0.321 at a 0.01 increment).
    lot = 10 ** -get_base_precision(product_id)
    remainder = held - actual_base_sold
    remainder_sellable = remainder >= lot * 0.999999 and await _remainder_meets_minimums(
        exchange, product_id, remainder, actual_price,
    )
    is_partial = (
        held > 0 and actual_base_sold > 0 and actual_base_sold < held * 0.999 and remainder_sellable
    )

    if is_partial:
        frac = min(1.0, actual_base_sold / held)
        cost_basis_sold = float(position.total_quote_spent or 0.0) * frac
        entry_fees_alloc = float(position.entry_fees_quote or 0.0) * frac
        exit_fees_quote = fee_quote
        profit_quote, profit_percentage = calculate_realized_spot_profit(
            cost_basis_sold,
            quote_received,
            entry_fees_alloc,
            exit_fees_quote,
        )
    else:
        # This step's fee only — the position total is updated at close below.
        # Adding the running total here double-counted prior partials' exit
        # fees (Deal #1589 follow-up: the final step ate $0.50 twice).
        exit_fees_quote = fee_quote
        profit_quote, profit_percentage = calculate_realized_spot_profit(
            position.total_quote_spent,
            quote_received,
            position.entry_fees_quote or 0.0,
            exit_fees_quote,
        )

    # Get BTC/USD price for USD profit tracking
    try:
        btc_usd_price_at_close = await exchange.get_btc_usd_price()
        # Convert profit to USD if quote is BTC
        if quote_currency == "BTC":
            profit_usd = profit_quote * btc_usd_price_at_close
        else:  # quote is USD
            profit_usd = profit_quote
    except Exception:
        logger.warning("Failed to get BTC/USD price for profit calculation", exc_info=True)
        btc_usd_price_at_close = None
        profit_usd = None

    # Record trade with actual fill data
    trade = Trade(
        position_id=position.id,
        timestamp=utcnow(),
        side="sell",
        quote_amount=quote_received,
        base_amount=actual_base_sold,
        price=actual_price,
        trade_type="partial_sell" if is_partial else "sell",
        order_id=order_id,
        fee_quote=fee_quote,
        macd_value=signal_data.get("macd_value") if signal_data else None,
        macd_signal=signal_data.get("macd_signal") if signal_data else None,
        macd_histogram=signal_data.get("macd_histogram") if signal_data else None,
    )

    db.add(trade)

    trigger_reason = (signal_data or {}).get("exit_trigger_reason") or position.exit_reason or "Automated exit"
    trade.trigger_reason = trigger_reason

    if is_partial:
        frac = min(1.0, actual_base_sold / held)
        remain = 1.0 - frac
        position.total_base_acquired = max(0.0, held - actual_base_sold)
        position.total_quote_spent = max(
            0.0, float(position.total_quote_spent or 0.0) * remain,
        )
        if position.entry_fees_quote:
            position.entry_fees_quote = max(
                0.0, float(position.entry_fees_quote) * remain,
            )
        # Budget / soft-ceiling caps scale with remaining inventory
        if getattr(position, "max_quote_allowed", None) is not None:
            try:
                position.max_quote_allowed = max(
                    0.0, float(position.max_quote_allowed or 0.0) * remain,
                )
            except (TypeError, ValueError):
                pass
        if getattr(position, "initial_quote_balance", None) is not None:
            try:
                position.initial_quote_balance = max(
                    0.0, float(position.initial_quote_balance or 0.0) * remain,
                )
            except (TypeError, ValueError):
                pass
        # average_buy_price unchanged (same cost basis per remaining unit)
        position.exit_fees_quote = (position.exit_fees_quote or 0.0) + fee_quote
        position.total_quote_received = (
            float(position.total_quote_received or 0.0) + quote_received
        )
        # Lifetime realized gains accumulate per step — otherwise the final
        # close books only its own step (Deal #1589). USD follows the same
        # rule when this step's conversion is known.
        position.profit_quote = float(getattr(position, "profit_quote", None) or 0.0) + profit_quote
        if profit_usd is not None:
            position.profit_usd = float(getattr(position, "profit_usd", None) or 0.0) + profit_usd
        # Keep open — do not set closed_at / status
        logger.info(
            "  Partial sell on position #%s: sold %.8f of %.8f, remaining %.8f "
            "(avg_buy=%.8f quote_spent=%.8f)",
            position.id, actual_base_sold, held, position.total_base_acquired,
            float(position.average_buy_price or 0.0),
            float(position.total_quote_spent or 0.0),
        )
    else:
        # Close position using actual fill data
        position.status = "closed"
        position.closed_at = utcnow()
        position.sell_price = actual_price
        position.exit_fees_quote = (position.exit_fees_quote or 0.0) + fee_quote
        # No-prior plain full closes store the step percentage directly
        # (reconstruction cancels at large magnitudes); closes with prior
        # steps ignore it and reconstruct the lifetime percentage.
        _accumulate_close_totals(position, quote_received, profit_quote, profit_percentage=profit_percentage)
        position.btc_usd_price_at_close = btc_usd_price_at_close
        if profit_usd is not None:
            # A failed final conversion keeps the partial-step sum (best known),
            # matching the partial branch which never poisons it with None.
            position.profit_usd = float(getattr(position, "profit_usd", None) or 0.0) + profit_usd
        record_exit_provenance(position, trigger_reason, order_id)

    # CRITICAL: Commit trade and position update IMMEDIATELY
    # This ensures we never lose a sell record even if subsequent operations fail
    await db.commit()
    await db.refresh(trade)

    return trade, profit_quote, profit_percentage


async def _post_sell_operations(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    order_id: str,
    actual_base_sold: float,
    quote_received: float,
    actual_price: float,
    profit_quote: float,
    profit_percentage: float,
) -> None:
    """
    Non-critical post-sell operations: logging, WebSocket, event bus, cache, re-analysis.

    All operations are best-effort and will not raise exceptions if they fail.
    The trade record has already been committed before this is called.

    Args:
        db: Database session
        exchange: Exchange client instance
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair
        position: Current position
        order_id: Exchange order ID
        actual_base_sold: Actual base currency sold
        quote_received: Actual quote currency received
        actual_price: Actual average fill price
        profit_quote: Profit in quote currency
        profit_percentage: Profit percentage
    """
    # Log successful sell to order history (best-effort)
    try:
        await log_order_to_history(
            db=db, bot=bot, position=position,
            entry=OrderLogEntry(
                product_id=product_id, side="SELL", order_type="MARKET",
                trade_type="sell", quote_amount=quote_received,
                price=actual_price, status="success",
                order_id=order_id, base_amount=actual_base_sold,
            ),
        )
    except Exception as e:
        logger.warning(f"Failed to log sell order to history (trade was recorded): {e}")

    # Broadcast sell order fill notification via WebSocket (best-effort)
    try:
        is_paper = await exchange_is_paper(exchange)
        await broadcast_backend.broadcast_order_fill(OrderFillEvent(
            fill_type="sell_order",
            product_id=product_id,
            bot_name=bot.name,
            base_amount=actual_base_sold,
            quote_amount=quote_received,
            price=actual_price,
            position_id=position.id,
            profit=profit_quote,
            profit_percentage=profit_percentage,
            user_id=position.user_id,
            is_paper_trading=is_paper,
            exit_source=position.exit_source,
            exit_trigger_reason=position.exit_trigger_reason,
            exit_process_role=position.exit_process_role,
            exit_hostname=position.exit_hostname,
            exit_order_id=position.exit_order_id,
            unexpected_exit=getattr(position, "exit_was_unexpected", False),
        ))
    except Exception as e:
        logger.warning(f"Failed to broadcast WebSocket notification (trade was recorded): {e}")

    # Publish domain event (best-effort — polling fallback handles misses)
    try:
        from app.event_bus import (
            event_bus, ORDER_FILLED, OrderFilledPayload,
            POSITION_CLOSED, PositionClosedPayload,
        )
        await event_bus.publish(ORDER_FILLED, OrderFilledPayload(
            position_id=position.id,
            user_id=position.user_id,
            product_id=product_id,
            fill_type="sell_order",
            quote_amount=quote_received,
            base_amount=actual_base_sold,
            price=actual_price,
            profit=profit_quote,
            profit_percentage=profit_percentage,
            is_paper_trading=is_paper,
        ))
        # Partial sells leave the position open — only emit POSITION_CLOSED on full exit
        if getattr(position, "status", None) == "closed":
            await event_bus.publish(POSITION_CLOSED, PositionClosedPayload(
                position_id=position.id,
                user_id=position.user_id,
                product_id=product_id,
                bot_id=bot.id,
                profit_quote=profit_quote,
                profit_percentage=profit_percentage,
            ))
    except Exception as e:
        logger.warning(f"Event bus publish failed (non-critical): {e}")

    # Invalidate balance cache after trade (best-effort)
    try:
        await trading_client.invalidate_balance_cache()
    except Exception as e:
        logger.warning(f"Failed to invalidate balance cache (trade was recorded): {e}")

    # Trigger immediate re-analysis only when the deal fully closed
    if getattr(position, "status", None) == "closed":
        try:
            logger.info("Position closed - triggering immediate re-analysis to find replacement")
            bot.last_signal_check = None
            await db.commit()
        except Exception as e:
            logger.warning(f"Failed to trigger re-analysis (trade was recorded): {e}")


async def _close_sell_position_as_dust(
    db: AsyncSession,
    exchange: ExchangeClient,
    bot: Bot,
    product_id: str,
    position: Position,
    current_price: float,
    available_base: Optional[float] = None,
) -> Tuple[None, float, float]:
    """Close a long position as dust (rounds to zero base) with no exchange order.

    Calculates profit at current price, finalizes the Position row, and
    publishes a POSITION_CLOSED event (best-effort). Writes the same fields the
    normal market close does (``sell_price``, BTC→USD-converted ``profit_usd``) so
    dust closes aren't inconsistent — ``sell_price`` is the persisted column
    (``close_price`` is not a column), and ``profit_usd`` must be converted for
    BTC-quoted pairs rather than booking the BTC amount as USD.
    """
    # Value the retained dust at the ACTUAL base on hand. The round-to-zero caller
    # leaves available_base=None (the recorded amount IS what's held, just too small
    # to sell). The clamped caller passes the clamped wallet balance — there the
    # recorded total_base_acquired exceeds what's actually in the wallet, so booking
    # the recorded amount would over-book proceeds the position never received.
    effective_base = available_base if available_base is not None else position.total_base_acquired
    quote_value = effective_base * current_price
    spent = position.total_quote_spent or 0
    # Fee-net like a normal close: the remnant carries all remaining entry fees
    # (partials already took their pro-rata share), so the lifetime cost basis
    # reconciles through _accumulate_close_totals.
    dust_entry_fees = float(position.entry_fees_quote or 0.0)
    dust_profit = quote_value - spent - dust_entry_fees
    dust_cost = spent + dust_entry_fees
    dust_pct = (dust_profit / dust_cost * 100) if dust_cost > 0 else -100.0
    position.status = "closed"
    position.closed_at = utcnow()
    position.sell_price = current_price
    _accumulate_close_totals(position, quote_value, dust_profit)

    # Convert profit to USD using the quote currency (matches _create_sell_trade_record).
    if get_quote_currency(product_id) == "BTC":
        try:
            btc_usd_price_at_close = await exchange.get_btc_usd_price()
            position.btc_usd_price_at_close = btc_usd_price_at_close
            position.profit_usd = (
                float(getattr(position, "profit_usd", None) or 0.0) + dust_profit * btc_usd_price_at_close
            )
        except Exception:
            logger.warning("Dust close: failed to fetch BTC/USD for profit_usd", exc_info=True)
    else:  # USD/USDC/USDT-quoted
        position.profit_usd = float(getattr(position, "profit_usd", None) or 0.0) + dust_profit

    # Record a Trade row so per-deal history reconciles (bought = sold + dust)
    # and derived counts (trade_count = Trade rows per position) stay consistent.
    # No exchange order exists: order_id stays None and fees are zero — the dust
    # is retained, not sold. The return stays (None, ...) — callers treat a None
    # trade with a closed position as "dust-close completed".
    trade = Trade(
        position_id=position.id,
        timestamp=utcnow(),
        side="sell",
        quote_amount=quote_value,
        base_amount=float(effective_base or 0.0),
        price=current_price,
        trade_type="dust",
        order_id=None,
        fee_quote=0.0,
    )
    trade.trigger_reason = position.exit_reason or "Dust position close"
    db.add(trade)

    record_exit_provenance(position, position.exit_reason or "Dust position close", None)
    await db.commit()
    try:
        from app.event_bus import event_bus, POSITION_CLOSED, PositionClosedPayload
        await event_bus.publish(POSITION_CLOSED, PositionClosedPayload(
            position_id=position.id,
            user_id=position.user_id,
            product_id=product_id,
            bot_id=bot.id,
            profit_quote=dust_profit,
            profit_percentage=dust_pct,
        ))
    except Exception as e:
        logger.warning(f"Event bus publish failed (non-critical): {e}")
    return None, dust_profit, dust_pct


async def record_unconfirmed_fill(
    db: AsyncSession,
    exchange: ExchangeClient,
    bot: Bot,
    position: Position,
    order_id: str,
    *,
    error_message: str,
    audit_event: str,
    audit_fields: dict,
    order_log_entry: OrderLogEntry,
) -> None:
    """Shared bookkeeping for a fill the exchange did not confirm as complete.

    Best-effort cancels the order (so a stray resting order can't fill later
    unaccounted), flags the position's last_error, records the drift for audit
    and order history, and commits — every step best-effort so the caller's
    own control flow (leave-open sentinel vs raise) is never disrupted.
    """
    # Best-effort cancel: a market order showing no fill after ~30s has almost
    # certainly failed, but cancel defensively so a stray resting order can't
    # fill later without the position being open to record it.
    try:
        if hasattr(exchange, "cancel_order"):
            await exchange.cancel_order(order_id)
    except Exception:
        logger.debug(f"cancel_order({order_id}) failed (best-effort)", exc_info=True)

    position.last_error_message = error_message
    position.last_error_timestamp = utcnow()

    try:
        from app.services.realmoney_audit import record_event
        record_event(
            audit_event,
            account_id=getattr(position, "account_id", None),
            position_id=getattr(position, "id", None),
            order_id=order_id,
            **audit_fields,
        )
    except Exception:
        logger.debug(f"{audit_event} audit failed", exc_info=True)

    try:
        await log_order_to_history(db=db, bot=bot, position=position, entry=order_log_entry)
    except Exception:
        logger.debug(f"order-history log for {audit_event} failed", exc_info=True)

    try:
        await db.commit()
    except Exception:
        logger.warning(
            "Could not persist %s state on position %s",
            audit_event, position.id, exc_info=True,
        )


async def _handle_unconfirmed_close(
    db: AsyncSession,
    exchange: ExchangeClient,
    bot: Bot,
    product_id: str,
    position: Position,
    order_id: str,
    requested_base: float,
    actual_base_sold: float,
    quote_received: float,
    reconciled: bool,
) -> Tuple[None, float, float]:
    """Handle a sell whose fill the exchange did not confirm as complete.

    Leaves the position OPEN (never marks it closed), best-effort cancels the
    order so a late fill can't slip through unaccounted, records the drift for
    audit, and returns the ``(None, 0.0, 0.0)`` "not closed" sentinel. The next
    monitor cycle re-attempts the close, clamping to the live wallet balance — so
    coins are never abandoned and proceeds are never fabricated.
    """
    logger.error(
        f"  Sell for {product_id} (order {order_id}) did NOT confirm a complete "
        f"fill: requested {requested_base:.8f}, exchange reported "
        f"{actual_base_sold:.8f} sold (reconciled={reconciled}). Leaving position "
        f"#{position.id} OPEN to retry — refusing to book a phantom close."
    )

    await record_unconfirmed_fill(
        db, exchange, bot, position, order_id,
        error_message=(
            f"Sell not confirmed: exchange reported {actual_base_sold:.8f}/"
            f"{requested_base:.8f} sold. Position left open to retry."
        ),
        audit_event="sell_unconfirmed",
        audit_fields={
            "product_id": product_id,
            "requested": requested_base,
            "actual_sold": actual_base_sold,
            "quote_received": quote_received,
            "reconciled": reconciled,
        },
        order_log_entry=OrderLogEntry(
            product_id=product_id, side="SELL", order_type="MARKET",
            trade_type="sell", quote_amount=quote_received,
            price=0.0, status="failed", order_id=order_id,
            base_amount=actual_base_sold,
            error_message="Sell did not confirm a complete fill",
        ),
    )
    return None, 0.0, 0.0
