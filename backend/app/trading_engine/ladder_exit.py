"""Limit-ladder exit — rest N limit SELL orders when the book is too thin for a market TP.

Opt-in (``thin_book_exit_mode == "limit_ladder"``). When the slippage guard blocks a
take-profit market sell ONLY for depth, the position's remaining base is split across
resting GTC limit sells priced from ``book_depth_guard.sell_floor`` upward. Each order is a
``PendingOrder`` (trade_type ``ladder_step_N``, side SELL) so the existing cancel paths
(``cancel_pending_orders_on_exchange``) cover it; fills are booked as ``partial_sell`` /
final close through ``sell_bookkeeping`` by ``services/monitors/ladder_order_monitor.py``.
"""

import logging
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select, update

from app.models import PendingOrder, Position, Trade
from app.services.order_validation import get_product_minimums
from app.trading_engine.book_depth_guard import _fmt_price, fetch_sell_book, sell_floor
from app.trading_engine.cancel_safe import run_order_finalize
from app.trading_engine.order_submit import build_pending_order, extract_order_id, propguard_block_reason
from app.trading_engine.sell_bookkeeping import _create_sell_trade_record
from app.utils.timeutil import utcnow

logger = logging.getLogger(__name__)

LADDER_MODE = "limit_ladder"
LADDER_TRADE_TYPE_PREFIX = "ladder_step"
OPEN_STATUSES = ("pending", "partially_filled")
_CANCELLED_STATUSES = ("canceled", "cancelled", "expired", "failed", "orphaned")
DEFAULT_STEPS, MIN_STEPS, MAX_STEPS = 3, 2, 5
DEFAULT_STEP_PCT = 0.5
ALREADY_RESTING_MSG = "Limit ladder already resting"


def ladder_params(config: Dict[str, Any]) -> Tuple[int, float]:
    """(steps, step_pct) from a strategy config, defaulted and clamped to 2-5 steps."""
    try:
        steps = int(config.get("thin_book_ladder_steps") or DEFAULT_STEPS)
    except (TypeError, ValueError):
        steps = DEFAULT_STEPS
    try:
        pct = float(config.get("thin_book_ladder_step_pct") or DEFAULT_STEP_PCT)
    except (TypeError, ValueError):
        pct = DEFAULT_STEP_PCT
    return max(MIN_STEPS, min(MAX_STEPS, steps)), pct


def plan_ladder_steps(
    floor_price: float, total_base: float, steps: int, step_pct: float,
    base_increment: float, quote_increment: float, min_base: float, min_quote: float,
) -> List[Tuple[float, float]]:
    """[(price, base_size)] for up to ``steps`` resting sells; [] if nothing is placeable.

    Prices: floor, floor*(1+pct), floor*(1+2*pct)... rounded UP to the quote increment (never
    below the floor). Sizes: even split floored to the base increment, the last step takes the
    remainder. Steps merge (fewer, larger) until every step meets the base and notional minimums.
    """
    if floor_price <= 0 or total_base <= 0:
        return []
    inc = Decimal(str(base_increment)) or Decimal("0.00000001")
    qinc = Decimal(str(quote_increment))
    floor, pct = Decimal(str(floor_price)), Decimal(str(step_pct)) / 100
    total = (Decimal(str(total_base)) // inc) * inc
    for n in range(max(1, steps), 0, -1):
        each = (total / n // inc) * inc
        sizes = [each] * (n - 1) + [total - each * (n - 1)]
        prices = []
        for i in range(n):
            price = floor * (1 + i * pct)
            if qinc > 0:
                price = (price / qinc).to_integral_value(rounding=ROUND_CEILING) * qinc
            prices.append(price)
        if all(q >= Decimal(str(min_base)) and q > 0 and q * p >= Decimal(str(min_quote))
               for q, p in zip(sizes, prices)):
            return [(float(p), float(q)) for p, q in zip(prices, sizes)]
    return []


def _is_ladder():
    return PendingOrder.trade_type.like(f"{LADDER_TRADE_TYPE_PREFIX}%")


async def has_active_ladder(db: Any, position_id: int) -> bool:
    """True while any ladder step of this position is still resting."""
    row = (await db.execute(
        select(PendingOrder.id).where(
            PendingOrder.position_id == position_id, _is_ladder(),
            PendingOrder.status.in_(OPEN_STATUSES),
        ).limit(1)
    )).first()
    return row is not None


async def get_reserved_base(db: Any, position_id: int) -> float:
    """Base still reserved by this position's resting ladder steps (unfilled remainder)."""
    rows = (await db.execute(
        select(PendingOrder).where(
            PendingOrder.position_id == position_id, _is_ladder(),
            PendingOrder.status.in_(OPEN_STATUSES),
        )
    )).scalars().all()
    return sum(max(0.0, float(r.base_amount or 0) - float(r.filled_base_amount or 0)) for r in rows)


def _fmt_size(size: float) -> str:
    return format(Decimal(str(size)).normalize(), "f")


async def _plan_for_position(exchange: Any, position: Any, config: Dict[str, Any]):
    """(plan, floor_price, message): plan is [] when placement must pause."""
    try:
        book = await fetch_sell_book(exchange, position.product_id)
        bids = book.get("pricebook", book).get("bids", [])
        if not bids:
            return [], 0.0, "Limit ladder paused: no bids"
        floor = sell_floor(position, config, float(bids[0]["price"]))
        if floor is None:
            return [], 0.0, "Limit ladder paused: no sell floor"
        mins = await get_product_minimums(exchange, position.product_id)
    except Exception as e:
        return [], 0.0, f"Limit ladder paused: book/minimums unavailable ({e})"
    steps, pct = ladder_params(config)
    plan = plan_ladder_steps(
        floor.min_price, float(position.total_base_acquired or 0.0), steps, pct,
        float(mins.get("base_increment") or 0.00000001), float(mins.get("quote_increment") or 0),
        float(mins["base_min_size"]), float(mins.get("quote_min_size") or 0),
    )
    if not plan:
        return [], floor.min_price, (
            f"Limit ladder paused: remaining base below exchange minimums at floor {_fmt_price(floor.min_price)}")
    return plan, floor.min_price, ""


async def place_ladder_exit(
    db: Any, exchange: Any, bot: Any, position: Any, config: Dict[str, Any],
) -> Tuple[bool, str]:
    """Rest the ladder for a depth-blocked TP. Returns (placed, message).

    Idempotent: a position with a resting ladder is never re-laddered. A failure on step k
    keeps steps 1..k-1 tracked; the unplaced remainder stays on the position (no base is stranded
    — the next TP cycle after the ladder drains re-evaluates it).
    """
    if await has_active_ladder(db, position.id):
        return False, ALREADY_RESTING_MSG
    plan, floor_price, msg = await _plan_for_position(exchange, position, config)
    if not plan:
        return False, msg
    batch_ts = utcnow()  # shared created_at identifies this ladder "generation"
    placed = 0
    for i, (price, size) in enumerate(plan, start=1):
        try:
            await run_order_finalize(
                _place_step(db, exchange, bot, position, i, price, size, batch_ts),
                label=f"ladder step {i} {position.product_id} (position {position.id})",
            )
            placed += 1
        except Exception as e:
            logger.warning("Ladder step %s/%s failed for position %s: %s", i, len(plan), position.id, e)
            break
    if placed == 0:
        return False, "Limit ladder paused: exchange rejected the first step"
    return True, (f"Limit ladder: {placed}/{len(plan)} resting sells from {_fmt_price(plan[0][0])} "
                  f"(floor {_fmt_price(floor_price)})")


async def _place_step(db, exchange, bot, position, index, price, size, batch_ts) -> PendingOrder:
    resp = await exchange.create_limit_order(
        product_id=position.product_id, side="SELL", limit_price=price,
        size=_fmt_size(size),
    )  # no time_in_force: not every client accepts it; the default is GTC everywhere
    reason = propguard_block_reason(resp) if isinstance(resp, dict) else None
    if reason:
        raise ValueError(reason)
    order_id = extract_order_id(resp)
    if not order_id:
        raise ValueError("No order_id returned from exchange")
    record = build_pending_order(
        position=position, bot=bot, order_id=order_id, product_id=position.product_id, side="SELL",
        limit_price=price, quote_amount=price * size, base_amount=size,
        trade_type=f"{LADDER_TRADE_TYPE_PREFIX}_{index}",
    )
    record.created_at = batch_ts
    record.remaining_base_amount = size
    record.reserved_amount_base = size
    record.fills = []
    record.is_manual = False
    db.add(record)
    await db.commit()
    return record


async def _lock_and_refresh(db: Any, pending: PendingOrder, position: Position) -> None:
    """Re-read the step row (row-locked on Postgres) and its position from the DB.

    The monitor and the cancel paths reconcile the same row on separate sessions; whatever was
    loaded earlier may be stale. SQLite ignores FOR UPDATE, so the compare-and-set in
    ``reconcile_ladder_order`` is the actual guard; this just narrows the window.
    """
    await db.flush()  # the session is autoflush=False: keep unflushed edits across populate_existing
    for model, obj in ((PendingOrder, pending), (Position, position)):
        await db.execute(
            select(model).where(model.id == obj.id).with_for_update()
            .execution_options(populate_existing=True)
        )


async def reconcile_ladder_order(
    db: Any, exchange: Any, position: Any, pending: PendingOrder, order_data: Dict[str, Any],
) -> Optional[Any]:
    """Book any NEW fill of one ladder step and settle the step's status.

    Each new fill increment goes through ``_create_sell_trade_record`` (the same booking as a
    market sell): ``partial_sell`` while inventory remains, full close when the remainder is
    sub-lot/below exchange minimums or the last step fills. Replays are idempotent: only the
    delta over ``pending.filled_base_amount`` is booked, and the claim on that delta is an atomic
    compare-and-set on the row, so two concurrent reconciles (monitor + cancel path, separate
    sessions) can never both book it. Returns the Trade when one was booked.
    """
    await _lock_and_refresh(db, pending, position)
    status = str(order_data.get("status") or "").upper()
    filled = float(order_data.get("filled_size") or 0)
    value = float(order_data.get("filled_value") or 0)
    fees = float(order_data.get("total_fees") or 0)
    old_filled = float(pending.filled_base_amount or 0)
    new_base = filled - old_filled
    trade = None
    if new_base > 1e-12 and position.status == "open":
        claimed = await db.execute(
            update(PendingOrder)
            .where(PendingOrder.id == pending.id,
                   func.coalesce(PendingOrder.filled_base_amount, 0) == old_filled)
            .values(filled_base_amount=filled, filled_quote_amount=value)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            logger.info("Ladder order %s: fill already booked by a concurrent reconcile; skipping",
                        pending.order_id)
            await db.refresh(pending)
            return None
        new_quote = value - float(pending.filled_quote_amount or 0)
        new_fee = max(0.0, fees - sum(float(f.get("fee") or 0) for f in (pending.fills or [])))
        price = new_quote / new_base
        pending.fills = [*(pending.fills or []), {
            "base_amount": new_base, "quote_amount": new_quote, "fee": new_fee, "price": price,
            "timestamp": utcnow().isoformat()}]
        pending.filled_base_amount, pending.filled_quote_amount = filled, value
        pending.filled_price = value / filled
        pending.remaining_base_amount = max(0.0, float(pending.base_amount or 0) - filled)
        pending.status = "partially_filled"
        trade, profit, profit_pct = await _create_sell_trade_record(
            db, exchange, position, pending.order_id, position.product_id, new_base, new_quote,
            price, new_fee, {"exit_trigger_reason": "Limit ladder take-profit step"},
        )
        await _announce_fill(exchange, position, pending, new_base, new_quote, price, profit, profit_pct)
    if status == "FILLED":
        pending.status, pending.filled_at = "filled", utcnow()
    elif status in ("CANCELLED", "CANCELED", "EXPIRED", "FAILED"):
        pending.status = "canceled" if status.startswith("CANCEL") else status.lower()
        pending.canceled_at = utcnow()
    await db.commit()
    return trade


async def _announce_fill(exchange, position, pending, base, quote, price, profit, profit_pct) -> None:
    """Best-effort notification (the trade is already committed)."""
    try:
        from app.event_bus import (
            event_bus, ORDER_FILLED, OrderFilledPayload, POSITION_CLOSED, PositionClosedPayload,
        )
        from app.services.exchange_paper import exchange_is_paper
        paper = await exchange_is_paper(exchange)
        await event_bus.publish(ORDER_FILLED, OrderFilledPayload(
            position_id=position.id, user_id=position.user_id, product_id=position.product_id,
            fill_type="sell_order", quote_amount=quote, base_amount=base, price=price,
            profit=profit, profit_percentage=profit_pct, is_paper_trading=paper))
        if position.status == "closed":
            await event_bus.publish(POSITION_CLOSED, PositionClosedPayload(
                position_id=position.id, user_id=position.user_id, product_id=position.product_id,
                bot_id=position.bot_id, profit_quote=profit, profit_percentage=profit_pct))
    except Exception as e:
        logger.warning("Ladder fill notification failed (trade recorded): %s", e)


def _step_status(pending: PendingOrder) -> str:
    if pending.status == "filled":
        return "filled"
    if pending.status in _CANCELLED_STATUSES:
        return "cancelled"
    return "placed"


async def get_ladder_steps(db: Any, position_id: int) -> List[Dict[str, Any]]:
    """Latest ladder generation for a position: [{price, base_size, filled_base, status, created_at}] by price.

    status is placed | filled | cancelled. A generation whose every step was cancelled
    (abandoned ladder) is hidden.
    """
    rows = (await db.execute(
        select(PendingOrder).where(PendingOrder.position_id == position_id, _is_ladder())
        .order_by(PendingOrder.created_at.desc(), PendingOrder.id.desc())
    )).scalars().all()
    if not rows:
        return []
    latest: datetime = rows[0].created_at
    batch = [r for r in rows if r.created_at == latest]
    steps = [{
        "price": float(r.limit_price), "base_size": float(r.base_amount or 0.0),
        "filled_base": float(r.filled_base_amount or 0.0), "status": _step_status(r),
        "created_at": r.created_at,
    } for r in batch]
    if all(s["status"] == "cancelled" and s["filled_base"] == 0 for s in steps):
        return []
    return sorted(steps, key=lambda s: s["price"])


async def cancel_leftover_ladder_steps(db: Any, exchange: Any, position: Position) -> None:
    """A closed position must not leave resting ladder orders on the exchange."""
    try:
        # local import: services.pending_order_cancel imports this module lazily — keep deferred
        from app.services.pending_order_cancel import cancel_pending_orders_on_exchange
        await cancel_pending_orders_on_exchange(db, exchange, position_ids=[position.id], mark_cancelled=True)
        await db.commit()
    except Exception as e:
        logger.warning("Ladder: cancelling leftover steps of closed position %s failed: %s", position.id, e)


async def cancel_steps_if_position_closed(db: Any, exchange: Any, position: Position) -> None:
    """After a market exit: a position that closed (e.g. sub-lot remainder) must leave no resting step."""
    if position.status != "open" and await has_active_ladder(db, position.id):
        await cancel_leftover_ladder_steps(db, exchange, position)


async def prepare_market_exit(db: Any, exchange: Any, position: Position) -> Tuple[bool, float]:
    """Clear every resting exit order before a market exit. Returns ``(closed, free_base)``.

    The ONE entry for protective / force / failsafe / panic / bot-sell-all market exits. Cancels
    the position's resting orders (limit close + ladder steps, booking ladder fills before and
    after each cancel), refreshes the position from the DB, then reports:

    * ``closed`` - booked fills already closed the position: do NOT market-sell; report the
      position's real P&L (``position.profit_quote`` / ``profit_percentage``) and
      ``last_position_trade``.
    * ``free_base`` - base not reserved by a step that is still open (cancel failed). Sell at most
      this much (``exit_size_override``); 0 means hold and retry next cycle.
    """
    # local import: services.pending_order_cancel imports this module lazily — keep deferred
    from app.services.pending_order_cancel import cancel_pending_orders_on_exchange, cancel_position_limit_close
    try:
        await cancel_pending_orders_on_exchange(db, exchange, position_ids=[position.id], mark_cancelled=True)
    except Exception as e:
        logger.warning("Market exit: cancel resting orders for position %s failed: %s", position.id, e)
    try:
        await db.flush()
        await db.refresh(position)  # a concurrent session may have booked fills
    except Exception as e:
        logger.error("Market exit: refreshing position %s failed (state may be stale): %s", position.id, e)
    try:
        await cancel_position_limit_close(exchange, position)
    except Exception as e:
        logger.warning("Market exit: cancel limit-close for position %s failed: %s", position.id, e)
        position.closing_via_limit = False  # a dead limit-close must not block execute_sell(force_market)
        position.limit_close_order_id = None
    if position.status != "open":
        await cancel_leftover_ladder_steps(db, exchange, position)
        return True, 0.0
    reserved = await get_reserved_base(db, position.id)
    held = float(position.total_base_acquired or 0.0)
    if reserved > 0:
        logger.error("Position #%s: ladder cancel failed, %s base still reserved by resting steps",
                     position.id, reserved)
    return False, max(0.0, held - reserved)


def exit_size_override(position: Position, free_base: float) -> Optional[float]:
    """Base amount to cap the market sell at, or None when the whole position is free."""
    held = float(position.total_base_acquired or 0.0)
    return free_base if free_base < held - 1e-12 else None


async def last_position_trade(db: Any, position: Position) -> Optional[Trade]:
    """Most recent Trade booked on the position (the last ladder fill when a ladder closed it)."""
    return (await db.execute(
        select(Trade).where(Trade.position_id == position.id).order_by(Trade.id.desc()).limit(1)
    )).scalars().first()
