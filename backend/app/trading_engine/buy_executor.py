"""
Buy order execution for trading engine
Handles market and limit buy orders
"""

from app.utils.timeutil import utcnow
import logging
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.coinbase_api.public_request_health import CALLER_BUY_EXECUTOR, with_caller
from app.currency_utils import get_quote_currency
from app.exchange_clients.base import ExchangeClient
from app.trading_engine.execution_mode import (
    LIMIT,
    POST_ONLY_LIMIT,
    passive_limit_price,
    resolve_execution_type,
)
from app.models import Bot, PendingOrder, Position, Trade
from app.services.order_validation import validate_order_size
from app.services.exchange_paper import exchange_is_paper
from app.services.shutdown_manager import shutdown_manager
from app.trading_engine.cancel_safe import buy_budget_exhausted, run_order_finalize
from app.trading_engine.order_submit import build_pending_order, extract_order_id, propguard_block_reason
from app.services.websocket_manager import OrderFillEvent
from app.services.broadcast_backend import broadcast_backend
from app.exchange_clients.trading_client import TradingClient
from app.trading_engine.fill_reconciler import reconcile_order_fill
from app.trading_engine.order_logger import log_order_to_history, OrderLogEntry
from app.trading_engine.restricted_pairs import (
    exchange_error_text,
    is_limit_only_rejection,
    park_pair,
    venue_for_bot,
)

logger = logging.getLogger(__name__)


def _validate_stable_order_account(bot: Bot, position: Position) -> int:
    account_id = getattr(bot, "account_id", None)
    position_account_id = getattr(position, "account_id", None)
    bot_id = getattr(bot, "id", None)
    position_bot_id = getattr(position, "bot_id", None)
    if (
        not isinstance(account_id, int)
        or isinstance(account_id, bool)
        or account_id <= 0
        or position_account_id != account_id
        or not isinstance(bot_id, int)
        or isinstance(bot_id, bool)
        or bot_id <= 0
        or position_bot_id != bot_id
    ):
        raise ValueError("stable order identity requires the position's exact account and bot")
    return account_id


async def _find_existing_stable_buy_trade(
    db: AsyncSession,
    bot: Bot,
    order_id: str,
) -> Optional[Trade]:
    result = await db.execute(
        select(Trade)
        .join(Position, Trade.position_id == Position.id)
        .where(
            Trade.order_id == order_id,
            Position.account_id == bot.account_id,
            Position.bot_id == bot.id,
        )
    )
    return result.scalar_one_or_none()


async def _find_existing_stable_pending_order(
    db: AsyncSession,
    bot: Bot,
    order_id: str,
) -> Optional[PendingOrder]:
    result = await db.execute(
        select(PendingOrder)
        .join(Bot, PendingOrder.bot_id == Bot.id)
        .where(
            PendingOrder.order_id == order_id,
            PendingOrder.bot_id == bot.id,
            Bot.account_id == bot.account_id,
        )
    )
    return result.scalar_one_or_none()


async def _validate_and_reject(
    db: AsyncSession,
    bot: Bot,
    product_id: str,
    position: Position,
    quote_amount: float,
    current_price: float,
    trade_type: str,
    commit_on_error: bool,
    exchange: ExchangeClient,
) -> None:
    """
    Validate order meets minimum size requirements and reject if invalid.

    Logs the failed order to history, records error on position (for DCA orders),
    and raises ValueError if validation fails.

    Args:
        db: Database session
        bot: Bot instance
        product_id: Trading pair
        position: Current position
        quote_amount: Amount of quote currency to spend
        current_price: Current market price
        trade_type: Order type identifier
        commit_on_error: Whether to commit errors to DB
        exchange: Exchange client for validation

    Raises:
        ValueError: If order does not meet minimum size requirements
    """
    is_valid, error_msg = await validate_order_size(exchange, product_id, quote_amount=quote_amount)

    if not is_valid:
        logger.warning(f"Order validation failed: {error_msg}")

        # Log failed order to history
        await log_order_to_history(
            db=db, bot=bot, position=position,
            entry=OrderLogEntry(
                product_id=product_id, side="BUY", order_type="MARKET",
                trade_type=trade_type, quote_amount=quote_amount,
                price=current_price, status="failed", error_message=error_msg,
            ),
        )

        # Save error to position for UI display (only for DCA orders)
        if commit_on_error:
            position.last_error_message = error_msg
            position.last_error_timestamp = utcnow()
            await db.commit()
        raise ValueError(error_msg)


async def _reconcile_buy_fill(
    exchange: ExchangeClient,
    order_id: str,
    product_id: str,
) -> tuple:
    """
    Fetch actual fill data from exchange with retry logic.

    Uses the shared fill reconciler with BTC fee adjustment and precision
    rounding enabled (specific to buy orders).

    Args:
        exchange: Exchange client instance
        order_id: The exchange order ID to check
        product_id: Trading pair

    Returns:
        Tuple of (actual_base_amount, actual_quote_amount, actual_price)
    """
    logger.info(f"Fetching order details for order_id: {order_id}")

    fill_data = await reconcile_order_fill(
        exchange=exchange,
        order_id=order_id,
        product_id=product_id,
        max_retries=10,
        adjust_btc_fees=True,
        round_base_to_precision=True,
    )

    return fill_data.filled_size, fill_data.filled_value, fill_data.average_price, fill_data.total_fees


async def _create_buy_trade_record(
    db: AsyncSession,
    position: Position,
    order_id: str,
    actual_base_amount: float,
    actual_quote_amount: float,
    actual_price: float,
    trade_type: str,
    signal_data: Optional[Dict[str, Any]],
    fee_quote: float = 0.0,
) -> Trade:
    """
    Create Trade record and update Position with actual filled amounts.

    Clears previous errors, updates position totals, assigns deal number
    on first successful trade, and commits immediately.

    Args:
        db: Database session
        position: Current position to update
        order_id: Exchange order ID
        actual_base_amount: Actual base currency filled
        actual_quote_amount: Actual quote currency filled
        actual_price: Actual average fill price
        trade_type: Order type identifier
        signal_data: Optional signal metadata

    Returns:
        Committed Trade record
    """
    trade = Trade(
        position_id=position.id,
        timestamp=utcnow(),
        side="buy",
        quote_amount=actual_quote_amount,
        base_amount=actual_base_amount,
        price=actual_price,
        trade_type=trade_type,
        order_id=order_id,
        dca_levels=(signal_data.get("dca_levels", 1) if signal_data else 1),
        fee_quote=fee_quote,
        macd_value=signal_data.get("macd_value") if signal_data else None,
        macd_signal=signal_data.get("macd_signal") if signal_data else None,
        macd_histogram=signal_data.get("macd_histogram") if signal_data else None,
        trigger_reason=signal_data.get("trigger_reason") if signal_data else None,
    )

    db.add(trade)

    # Clear any previous errors on successful trade
    position.last_error_message = None
    position.last_error_timestamp = None

    # Update position totals with ACTUAL filled amounts
    position.total_quote_spent += actual_quote_amount
    position.entry_fees_quote = (position.entry_fees_quote or 0.0) + fee_quote
    position.total_base_acquired += actual_base_amount
    # Update average buy price manually (don't use update_averages() - it triggers lazy loading)
    if position.total_base_acquired > 0:
        position.average_buy_price = position.total_quote_spent / position.total_base_acquired
    else:
        position.average_buy_price = 0.0

    # Assign deal number on FIRST successful trade (base order success)
    # This ensures only successfully opened positions get deal numbers
    if position.user_deal_number is None and position.user_id:
        from app.trading_engine.position_manager import get_next_user_deal_number
        position.user_deal_number = await get_next_user_deal_number(db, position.user_id)
        logger.info(f"  Assigned deal #{position.user_deal_number} (attempt #{position.user_attempt_number})")

    # Lock ATR SO targets at the exact moment the base order fills.
    if trade_type == "initial":
        from app.strategies.safety_order_spacing import lock_safety_order_plan
        lock_safety_order_plan(position, actual_price, signal_data)

    # CRITICAL: Commit trade and position update IMMEDIATELY
    # This ensures we never lose a trade record even if subsequent operations fail
    await db.commit()
    await db.refresh(trade)

    return trade


async def _post_buy_operations(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    order_id: str,
    actual_base_amount: float,
    actual_quote_amount: float,
    actual_price: float,
    trade_type: str,
) -> None:
    """
    Non-critical post-buy operations: logging, WebSocket notifications, cache invalidation.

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
        actual_base_amount: Actual base currency filled
        actual_quote_amount: Actual quote currency filled
        actual_price: Actual average fill price
        trade_type: Order type identifier
    """
    # Log successful order to history (best-effort)
    try:
        await log_order_to_history(
            db=db, bot=bot, position=position,
            entry=OrderLogEntry(
                product_id=product_id, side="BUY", order_type="MARKET",
                trade_type=trade_type, quote_amount=actual_quote_amount,
                price=actual_price, status="success",
                order_id=order_id, base_amount=actual_base_amount,
            ),
        )
    except Exception as e:
        logger.warning(f"Failed to log order to history (trade was recorded): {e}")

    # Broadcast order fill notification via WebSocket (best-effort)
    try:
        fill_type = "base_order" if trade_type == "initial" else "dca_order"
        is_paper = await exchange_is_paper(exchange)
        await broadcast_backend.broadcast_order_fill(OrderFillEvent(
            fill_type=fill_type,
            product_id=product_id,
            bot_name=bot.name,
            base_amount=actual_base_amount,
            quote_amount=actual_quote_amount,
            price=actual_price,
            position_id=position.id,
            user_id=position.user_id,
            is_paper_trading=is_paper,
        ))
    except Exception as e:
        logger.warning(f"Failed to broadcast WebSocket notification (trade was recorded): {e}")

    # Publish domain event (best-effort — polling fallback handles misses)
    try:
        from app.event_bus import event_bus, ORDER_FILLED, OrderFilledPayload
        await event_bus.publish(ORDER_FILLED, OrderFilledPayload(
            position_id=position.id,
            user_id=position.user_id,
            product_id=product_id,
            fill_type=fill_type,
            quote_amount=actual_quote_amount,
            base_amount=actual_base_amount,
            price=actual_price,
            is_paper_trading=is_paper,
        ))
    except Exception as e:
        logger.warning(f"Event bus publish failed (non-critical): {e}")

    # Invalidate balance cache after trade (best-effort)
    try:
        await trading_client.invalidate_balance_cache()
    except Exception as e:
        logger.warning(f"Failed to invalidate balance cache (trade was recorded): {e}")


async def _submit_buy_market_order(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    quote_amount: float,
    current_price: float,
    trade_type: str,
    commit_on_error: bool,
    client_order_id: Optional[str] = None,
) -> Tuple[str, float, float, float, float]:
    """Submit a market buy order and reconcile the fill.

    Handles shutdown-manager tracking, PropGuard gate, exchange error
    responses, failed-order history logging, and fill reconciliation.

    Returns (order_id, actual_base_amount, actual_quote_amount, actual_price).
    Re-raises on failure after recording the error on the position when
    commit_on_error=True.
    """
    await shutdown_manager.increment_in_flight()
    try:
        kwargs = {"client_order_id": client_order_id} if client_order_id is not None else {}
        order_response = await trading_client.buy(
            product_id=product_id, quote_amount=quote_amount, **kwargs,
        )

        # PropGuard safety block
        error_msg = propguard_block_reason(order_response)
        if error_msg:
            logger.warning(f"  PropGuard blocked buy order for {product_id}: {error_msg}")
            await log_order_to_history(
                db=db, bot=bot, position=position,
                entry=OrderLogEntry(
                    product_id=product_id, side="BUY", order_type="MARKET",
                    trade_type=trade_type, quote_amount=quote_amount,
                    price=current_price, status="failed", error_message=error_msg,
                ),
            )
            if commit_on_error:
                position.last_error_message = error_msg
                position.last_error_timestamp = utcnow()
                await db.commit()
            raise ValueError(error_msg)

        error_response = order_response.get("error_response", {})
        order_id = extract_order_id(order_response)

        if not order_id:
            logger.error(f"Exchange order failed - Full response: {order_response}")

            if error_response:
                error_msg = error_response.get("message") or error_response.get("error") or "Unknown error"
                error_details = error_response.get("error_details", "")
                failure_reason = error_response.get("failure_reason", "")
                preview_failure_reason = error_response.get("preview_failure_reason", "")

                error_parts = [error_msg]
                if error_details:
                    error_parts.append(error_details)
                if failure_reason:
                    error_parts.append(f"Reason: {failure_reason}")
                if preview_failure_reason:
                    error_parts.append(f"Preview: {preview_failure_reason}")

                full_error = " - ".join(error_parts)

                if full_error == "Unknown error":
                    import json
                    full_error = f"Exchange error: {json.dumps(error_response)}"

                logger.error(f"Exchange error details: {full_error}")
            else:
                full_error = "No order_id returned from exchange (no error_response provided)"

            if "limit only" in full_error.lower():
                # Stale catalog (or none): park the pair so the signal stops
                # retrying every cycle. Repeats re-park (backoff).
                park_pair(
                    product_id,
                    f"limit-only rejection: {full_error[:200]}",
                    exchange=await venue_for_bot(db, bot),
                )

            await log_order_to_history(
                db=db, bot=bot, position=position,
                entry=OrderLogEntry(
                    product_id=product_id, side="BUY", order_type="MARKET",
                    trade_type=trade_type, quote_amount=quote_amount,
                    price=current_price, status="failed", error_message=full_error,
                ),
            )

            if commit_on_error:
                position.last_error_message = full_error
                position.last_error_timestamp = utcnow()
                await db.commit()

            raise ValueError(f"Exchange order failed: {full_error}")

        # Reconcile actual fill from exchange (with retries)
        actual_base_amount, actual_quote_amount, actual_price, fee_quote = await _reconcile_buy_fill(
            exchange=exchange,
            order_id=order_id,
            product_id=product_id,
        )

        if actual_base_amount == 0 or actual_quote_amount == 0:
            logger.error(
                f"Order {order_id} has zero fill amounts after all retries — "
                f"the buy did not execute. execute_buy() will refuse to book it "
                f"and the position will be failed (new) or the DCA skipped."
            )

        return order_id, actual_base_amount, actual_quote_amount, actual_price, fee_quote

    except Exception as e:
        logger.error(f"Error executing buy order: {e}")

        # Fail rows keep the real exchange body (httpx's str alone is just
        # "400 Bad Request"), and a limit-only rejection parks the pair so
        # the signal stops retrying every cycle — even with a stale catalog.
        error_text = exchange_error_text(e)
        if is_limit_only_rejection(e):
            # Deliberate: the venue lookup runs on a session that just saw a
            # failed submit. If the session is unusable it falls back to the
            # coinbase venue (the only fully-wired one) — a park under the
            # wrong venue key only delays backoff, never blocks trading.
            park_pair(
                product_id,
                f"limit-only rejection: {error_text[:200]}",
                exchange=await venue_for_bot(db, bot),
            )

        # ValueError paths above already logged to history — skip to avoid duplicates
        if not isinstance(e, ValueError):
            await log_order_to_history(
                db=db, bot=bot, position=position,
                entry=OrderLogEntry(
                    product_id=product_id, side="BUY", order_type="MARKET",
                    trade_type=trade_type, quote_amount=quote_amount,
                    price=current_price, status="failed", error_message=error_text,
                ),
            )

        if position:
            if not position.last_error_message:
                position.last_error_message = error_text
                position.last_error_timestamp = utcnow()
            try:
                await db.commit()
            except Exception:
                pass  # Don't mask the original error
        raise

    finally:
        await shutdown_manager.decrement_in_flight()


async def _handle_unconfirmed_buy(
    db: AsyncSession,
    exchange: ExchangeClient,
    position: Position,
    order_id: str,
    product_id: str,
    trade_type: str,
) -> None:
    """Handle a buy whose fill the exchange never confirmed.

    Records the drift (audit + last_error), best-effort cancels the stray order,
    and commits. Does NOT create a Trade or advance the position — the caller
    raises afterwards so a new position is marked failed / a DCA add is skipped.
    """
    logger.error(
        f"  Buy for {product_id} (order {order_id}, {trade_type}) reported zero "
        f"fill. NOT booking a $0 trade — refusing to leave a phantom/empty "
        f"position #{position.id}."
    )

    try:
        if hasattr(exchange, "cancel_order"):
            await exchange.cancel_order(order_id)
    except Exception:
        logger.debug(f"cancel_order({order_id}) failed (best-effort)", exc_info=True)

    try:
        from app.services.realmoney_audit import record_event
        record_event(
            "buy_unconfirmed",
            account_id=getattr(position, "account_id", None),
            position_id=getattr(position, "id", None),
            product_id=product_id,
            order_id=order_id,
            trade_type=trade_type,
        )
    except Exception:
        logger.debug("buy_unconfirmed audit failed", exc_info=True)

    if not position.last_error_message:
        position.last_error_message = (
            f"Buy not confirmed: exchange reported zero fill ({trade_type})."
        )
        position.last_error_timestamp = utcnow()
    try:
        await db.commit()
    except Exception:
        logger.warning(
            "Could not persist unconfirmed-buy state on position %s",
            position.id, exc_info=True,
        )


def _resolve_buy_order_identity(
    bot: Bot,
    position: Position,
    client_order_id: Optional[str],
    entry_authorization: Any,
) -> Optional[str]:
    if entry_authorization is not None:
        if client_order_id is not None:
            raise ValueError("entry authorization and client order identity cannot both be supplied")
        client_order_id = entry_authorization.stable_order_identity
    if client_order_id is not None:
        _validate_stable_order_account(bot, position)
    return client_order_id


async def _find_existing_paper_buy_replay(
    db: AsyncSession,
    exchange: ExchangeClient,
    bot: Bot,
    product_id: str,
    client_order_id: Optional[str],
    entry_authorization: Any,
) -> Optional[Trade]:
    if client_order_id is None or not await exchange_is_paper(exchange):
        return None
    existing_trade = await _find_existing_stable_buy_trade(
        db, bot, f"paper-{client_order_id}",
    )
    if existing_trade is not None:
        if entry_authorization is not None:
            await entry_authorization.begin_submission()
            await entry_authorization.finish_booked()
        logger.info("Stable paper replay found existing trade for %s", product_id)
    return existing_trade


@with_caller(CALLER_BUY_EXECUTOR)
async def execute_buy(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    quote_amount: float,
    current_price: float,
    trade_type: str,
    signal_data: Optional[Dict[str, Any]] = None,
    commit_on_error: bool = True,
    client_order_id: Optional[str] = None,
    entry_authorization: Any = None,
) -> Optional[Trade]:
    """
    Execute a buy order (market or limit based on configuration)

    For safety orders, checks position's strategy_config_snapshot for safety_order_type.
    If "limit", places a limit order instead of executing immediately.

    Args:
        db: Database session
        exchange: Exchange client instance (CEX or DEX)
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair (e.g., 'ETH-BTC')
        position: Current position
        quote_amount: Amount of quote currency to spend (BTC or USD)
        current_price: Current market price
        trade_type: 'initial' or 'dca' or strategy-specific type
        signal_data: Optional signal metadata
        commit_on_error: If True, commit errors to DB (for DCA orders).
                       If False, don't commit errors (for base orders - let rollback work)
        client_order_id: Optional stable exchange idempotency identity.

    Returns:
        Trade record (for market orders only; limit orders return None)
    """
    client_order_id = _resolve_buy_order_identity(
        bot, position, client_order_id, entry_authorization,
    )
    quote_currency = get_quote_currency(product_id)

    # Check if shutdown is in progress - reject new orders
    if shutdown_manager.is_shutting_down:
        logger.warning(f"Rejecting order for {product_id} - shutdown in progress")
        raise RuntimeError("Cannot place orders - shutdown in progress")

    existing_trade = await _find_existing_paper_buy_replay(
        db, exchange, bot, product_id, client_order_id, entry_authorization,
    )
    if existing_trade is not None:
        return existing_trade

    # New capital deployment: defer when the pair watchdog budget can't cover
    # a safe submit + fill reconcile + booking (exits never defer — BUY-only gate).
    if buy_budget_exhausted():
        raise ValueError(
            f"Buy deferred for {product_id}: insufficient pair time budget "
            f"for safe order finalize"
        )

    config: Dict = position.strategy_config_snapshot or {}

    # Resolve the entry/safety execution mode (per-deal override wins over the
    # frozen snapshot). "limit" posts at current price; "post_only_limit" joins
    # the bid (maker-guaranteed); "market" falls through to immediate execution.
    is_base_order = trade_type == "initial"
    is_safety_order = trade_type.startswith("safety_order")
    if is_base_order or is_safety_order:
        leg = "base_execution_type" if is_base_order else "dca_execution_type"
        exec_type = resolve_execution_type(position, config, leg)
        if exec_type in (LIMIT, POST_ONLY_LIMIT):
            post_only = exec_type == POST_ONLY_LIMIT
            if post_only:
                ticker = await exchange.get_ticker(product_id)
                limit_price = passive_limit_price("BUY", ticker)
                if limit_price is None:
                    # No bid to rest a maker buy on. We must NOT return None here:
                    # the caller treats None as "limit order placed (pending fill)"
                    # and would leave a brand-new position open+empty forever (and
                    # blocking future entries via the concurrent-deal cap). Raise so
                    # the caller marks a new position failed / a DCA skip continues.
                    raise ValueError(
                        f"post_only_limit: no bid available for {product_id} to place a maker buy"
                    )
            else:
                limit_price = current_price
            label = "base" if is_base_order else "DCA"
            logger.info(
                f"  Placing {'post-only ' if post_only else ''}limit {label} buy: "
                f"{quote_amount:.8f} {quote_currency} @ {limit_price:.8f}"
            )
            order_identity_kwargs = (
                {"entry_authorization": entry_authorization}
                if entry_authorization is not None
                else ({"client_order_id": client_order_id} if client_order_id is not None else {})
            )
            await execute_limit_buy(
                db=db,
                exchange=exchange,
                trading_client=trading_client,
                bot=bot,
                product_id=product_id,
                position=position,
                quote_amount=quote_amount,
                limit_price=limit_price,
                trade_type=trade_type,
                signal_data=signal_data,
                post_only=post_only,
                **order_identity_kwargs,
            )
            return None

    # Execute market order (immediate execution)
    # Validate order meets minimum size requirements
    await _validate_and_reject(
        db=db,
        bot=bot,
        product_id=product_id,
        position=position,
        quote_amount=quote_amount,
        current_price=current_price,
        trade_type=trade_type,
        commit_on_error=commit_on_error,
        exchange=exchange,
    )

    async def _finalize_market_buy():
        """Submit → reconcile → record → commit. Runs cancel-safe: a pair/bot
        watchdog cancellation mid-span must not orphan the live order."""
        if entry_authorization is not None:
            await entry_authorization.begin_submission()
        order_identity_kwargs = (
            {"client_order_id": client_order_id} if client_order_id is not None else {}
        )
        order_id, actual_base_amount, actual_quote_amount, actual_price, fee_quote = (
            await _submit_buy_market_order(
                db=db,
                exchange=exchange,
                trading_client=trading_client,
                bot=bot,
                product_id=product_id,
                position=position,
                quote_amount=quote_amount,
                current_price=current_price,
                trade_type=trade_type,
                commit_on_error=commit_on_error,
                **order_identity_kwargs,
            )
        )

        # A buy may only be booked from a confirmed fill. If the exchange reported
        # nothing filled, do NOT write a $0 trade or advance the position — that
        # leaves an empty "open" base-order position (0 coins) or a no-op DCA on the
        # books. Cancel the stray order, flag it, and raise so the caller's existing
        # handling runs: a new position is marked failed; a DCA add is logged and the
        # bot cycle continues. (Mirror of the sell/short unconfirmed-fill guard.)
        if actual_base_amount <= 0 or actual_quote_amount <= 0:
            await _handle_unconfirmed_buy(
                db=db, exchange=exchange, position=position,
                order_id=order_id, product_id=product_id, trade_type=trade_type,
            )
            raise ValueError(
                f"Buy for {product_id} (order {order_id}) did not confirm a fill "
                f"— not booking."
            )

        if client_order_id is not None:
            existing_trade = await _find_existing_stable_buy_trade(db, bot, order_id)
            if existing_trade is not None:
                if entry_authorization is not None:
                    await entry_authorization.finish_booked()
                logger.info("Stable order replay found existing trade for %s", product_id)
                return (
                    existing_trade, order_id, actual_base_amount,
                    actual_quote_amount, actual_price, True,
                )

        # Record trade with ACTUAL filled amounts from exchange
        booked = await _create_buy_trade_record(
            db=db,
            position=position,
            order_id=order_id,
            actual_base_amount=actual_base_amount,
            actual_quote_amount=actual_quote_amount,
            actual_price=actual_price,
            fee_quote=fee_quote,
            trade_type=trade_type,
            signal_data=signal_data,
        )
        if entry_authorization is not None:
            await entry_authorization.finish_booked()
        return booked, order_id, actual_base_amount, actual_quote_amount, actual_price, False

    trade, order_id, actual_base_amount, actual_quote_amount, actual_price, replayed = (
        await run_order_finalize(
            _finalize_market_buy(), label=f"market buy {product_id} ({trade_type})",
        )
    )

    # === NON-CRITICAL OPERATIONS BELOW ===
    # These can fail without losing the trade record
    if not replayed:
        await _post_buy_operations(
            db=db,
            exchange=exchange,
            trading_client=trading_client,
            bot=bot,
            product_id=product_id,
            position=position,
            order_id=order_id,
            actual_base_amount=actual_base_amount,
            actual_quote_amount=actual_quote_amount,
            actual_price=actual_price,
            trade_type=trade_type,
        )

    return trade


async def execute_limit_buy(
    db: AsyncSession,
    exchange: ExchangeClient,
    trading_client: TradingClient,
    bot: Bot,
    product_id: str,
    position: Position,
    quote_amount: float,
    limit_price: float,
    trade_type: str,
    signal_data: Optional[Dict[str, Any]] = None,
    post_only: bool = False,
    client_order_id: Optional[str] = None,
    entry_authorization: Any = None,
) -> PendingOrder:
    """
    Place a limit buy order and track it in pending_orders table

    Args:
        db: Database session
        exchange: Exchange client instance (CEX or DEX)
        trading_client: TradingClient instance
        bot: Bot instance
        product_id: Trading pair (e.g., 'ETH-BTC')
        position: Current position
        quote_amount: Amount of quote currency to spend (BTC or USD)
        limit_price: Target price for the limit order
        trade_type: 'safety_order_1', 'safety_order_2', etc.
        signal_data: Optional signal metadata
        client_order_id: Optional stable exchange idempotency identity.

    Returns:
        PendingOrder record
    """
    client_order_id = _resolve_buy_order_identity(
        bot, position, client_order_id, entry_authorization,
    )
    quote_currency = get_quote_currency(product_id)

    if client_order_id is not None and await exchange_is_paper(exchange):
        existing_pending = await _find_existing_stable_pending_order(
            db, bot, f"paper-{client_order_id}",
        )
        if existing_pending is not None:
            if entry_authorization is not None:
                await entry_authorization.begin_submission()
                await entry_authorization.finish_booked()
            logger.info("Stable paper replay found existing pending order for %s", product_id)
            return existing_pending

    # New capital deployment: defer when the pair watchdog budget can't cover
    # a safe placement + booking (exits never defer — this is a BUY-only gate).
    if buy_budget_exhausted():
        raise ValueError(
            f"Buy deferred for {product_id}: insufficient pair time budget "
            f"for safe order finalize"
        )

    # Calculate base amount at limit price
    base_amount = quote_amount / limit_price

    async def _finalize_limit_buy() -> PendingOrder:
        """Place → record PendingOrder → commit. Cancel-safe: a watchdog
        cancellation between placement and commit must not orphan the order."""
        try:
            if entry_authorization is not None:
                await entry_authorization.begin_submission()
            order_identity_kwargs = (
                {"client_order_id": client_order_id} if client_order_id is not None else {}
            )
            order_response = await trading_client.buy_limit(
                product_id=product_id, limit_price=limit_price, quote_amount=quote_amount,
                post_only=post_only,
                **order_identity_kwargs,
            )

            # Check for PropGuard safety block
            propguard_reason = propguard_block_reason(order_response)
            if propguard_reason:
                raise ValueError(propguard_reason)

            order_id = extract_order_id(order_response)

            if not order_id:
                raise ValueError("No order_id returned from exchange")

            if client_order_id is not None:
                existing_pending = await _find_existing_stable_pending_order(db, bot, order_id)
                if existing_pending is not None:
                    if entry_authorization is not None:
                        await entry_authorization.finish_booked()
                    logger.info("Stable order replay found existing pending order for %s", product_id)
                    return existing_pending

        except Exception as e:
            logger.error(f"Error placing limit buy order: {e}")
            raise

        # Create PendingOrder record
        record = build_pending_order(
            position=position, bot=bot, order_id=order_id, product_id=product_id,
            side="BUY", limit_price=limit_price, quote_amount=quote_amount,
            base_amount=base_amount, trade_type=trade_type, is_post_only=post_only,
        )

        db.add(record)
        await db.commit()
        await db.refresh(record)

        if entry_authorization is not None:
            await entry_authorization.finish_booked()

        logger.info(
            f"Placed limit buy order: {quote_amount:.8f} {quote_currency} @ {limit_price:.8f} (Order ID: {order_id})"
        )
        return record

    return await run_order_finalize(
        _finalize_limit_buy(), label=f"limit buy {product_id} ({trade_type})",
    )
