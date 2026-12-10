"""
Position Actions Router

Handles basic position actions: cancel, force-close, and update settings.
"""

import logging
from app.utils.timeutil import utcnow
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Bot, Position, User
from app.position_routers.helpers import compute_resize_budget
from app.auth.dependencies import require_permission, Perm
from app.schemas.position import UpdatePositionSettingsRequest
from app.services.account.account_access import manager_account_ids
from app.services.exchange_service import get_exchange_client_for_account
from app.services.limit_close_service import place_limit_close

from app.trading_engine.position_close_service import close_position_at_market, is_closed_as_dust

logger = logging.getLogger(__name__)
router = APIRouter()


async def _writable_account_ids(db, current_user_id: int):
    """Account IDs the user can write to: owned + manager membership."""
    return await manager_account_ids(db, current_user_id)


@router.post("/{position_id}/cancel")
async def cancel_position(
    position_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE))
):
    """Cancel a position without selling (leave balances as-is)"""
    try:
        query = select(Position).where(Position.id == position_id)

        user_account_ids = await _writable_account_ids(db, current_user.id)
        if user_account_ids:
            query = query.where(Position.account_id.in_(user_account_ids))
        else:
            raise HTTPException(status_code=404, detail="Position not found")

        result = await db.execute(query)
        position = result.scalars().first()

        if not position:
            raise HTTPException(status_code=404, detail="Position not found")

        if position.status != "open":
            raise HTTPException(status_code=400, detail="Position is not open")

        # Cancel resting entry/exit limits on the exchange so they cannot fill
        # after the deal is marked cancelled in the DB (parity with cancel-all).
        from app.services.pending_order_cancel import (
            cancel_pending_orders_on_exchange,
            cancel_position_limit_close,
        )
        had_limit_order = bool(position.closing_via_limit and position.limit_close_order_id)
        original_limit_state = (position.closing_via_limit, position.limit_close_order_id)
        try:
            exchange = await get_exchange_client_for_account(db, position.account_id)
            if exchange is not None:
                cancellation = await cancel_pending_orders_on_exchange(
                    db, exchange, position_ids=[position.id], mark_cancelled=True,
                )
                await db.refresh(position)  # ladder fills booked during cancel may have closed it
                limit_cancelled = True
                if had_limit_order:
                    try:
                        limit_cancelled = await cancel_position_limit_close(exchange, position)
                    except Exception as exc:
                        limit_cancelled = False
                        logger.warning(
                            "cancel_position: limit-close cancel failed for position %s: %s",
                            position_id, exc,
                        )

                failed_orders = cancellation.get("failed", 0)
                if failed_orders or (had_limit_order and not limit_cancelled):
                    if had_limit_order and not limit_cancelled:
                        # Preserve the live limit-order reference on failure while committing
                        # only helper-confirmed order statuses; rolling back would erase those.
                        position.closing_via_limit, position.limit_close_order_id = original_limit_state
                    await db.commit()
                    reasons = []
                    if failed_orders:
                        reasons.append(f"{failed_orders} resting order(s)")
                    if had_limit_order and not limit_cancelled:
                        reasons.append(f"limit-close order {original_limit_state[1]}")
                    if position.status == "open":
                        prefix = "Position remains open, but"
                    else:
                        prefix = "Position was closed by filled orders, but"
                    raise HTTPException(
                        status_code=502,
                        detail=f"{prefix} {', '.join(reasons)} could not be confirmed cancelled.",
                    )

                if position.status != "open":
                    await db.commit()
                    return {
                        "outcome": "already_closed",
                        "message": f"Position {position_id} was already closed by filled limit-ladder steps",
                    }
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning(
                "cancel_position: exchange cancel failed for position %s: %s",
                position_id, exc,
            )
            await db.rollback()
            raise HTTPException(
                status_code=502,
                detail="Could not confirm cancellation of resting orders; position remains open.",
            ) from exc

        position.status = "cancelled"
        position.closed_at = utcnow()

        await db.commit()

        return {"outcome": "cancelled", "message": f"Position {position_id} cancelled successfully"}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/{position_id}/force-close")
async def force_close_position(
    position_id: int,
    skip_slippage_guard: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE))
):
    """Force close a position at current market price"""
    try:
        query = select(Position).where(Position.id == position_id)

        user_account_ids = await _writable_account_ids(db, current_user.id)
        if user_account_ids:
            query = query.where(Position.account_id.in_(user_account_ids))
        else:
            raise HTTPException(status_code=404, detail="Position not found")

        result = await db.execute(query)
        position = result.scalars().first()

        if not position:
            raise HTTPException(status_code=404, detail="Position not found")

        if position.status != "open":
            raise HTTPException(status_code=400, detail="Position is not open")

        # Get the bot associated with this position
        bot_query = select(Bot).where(Bot.id == position.bot_id)
        bot_result = await db.execute(bot_query)
        bot = bot_result.scalars().first()

        if not bot:
            raise HTTPException(status_code=404, detail="Bot not found for this position")

        # Get the correct exchange client for this position's account
        # (paper trading positions need PaperTradingClient, not the real Coinbase client)
        exchange = await get_exchange_client_for_account(db, position.account_id)
        if not exchange:
            raise HTTPException(
                status_code=503,
                detail="Could not create exchange client for this position's account."
            )

        # Get current price for the position's product
        current_price = await exchange.get_current_price(position.product_id)

        # Slippage guard — warn user if slippage will erode profit
        config = position.strategy_config_snapshot or {}
        if config.get("slippage_guard", False) and not skip_slippage_guard:
            from app.trading_engine.book_depth_guard import check_sell_slippage
            proceed, guard_reason = await check_sell_slippage(
                exchange, position.product_id, position, config
            )
            if not proceed:
                return {
                    "slippage_warning": guard_reason,
                    "requires_confirmation": True,
                }

        trade, profit_quote, profit_percentage = await close_position_at_market(
            db, exchange, position, bot, "manual", current_price=current_price,
        )

        # A dust close (nothing sellable) books no fill but closes the deal:
        # that is success, not a failed force-close.
        if trade is None and not is_closed_as_dust(trade, position):
            raise HTTPException(
                status_code=409,
                detail="Could not close: no market fill was produced and the position is still open "
                       "(its base may be reserved by resting limit orders that could not be cancelled). "
                       "Retry shortly or use Limit Close.",
            )

        return {
            "message": f"Position {position_id} closed successfully",
            "profit_quote": profit_quote,
            "profit_percentage": profit_percentage,
        }
    except HTTPException:
        raise
    except Exception as e:
        # Coinbase puts a market into "limit only mode" ahead of a delisting/
        # suspension, where MARKET orders are rejected with a 400. Surface a
        # clear, actionable message instead of a generic 500 so the user knows
        # to use a limit close rather than thinking the app is broken.
        body = ""
        resp = getattr(e, "response", None)
        if resp is not None:
            try:
                body = resp.text or ""
            except Exception:
                body = ""
        if "limit only" in (str(e) + body).lower():
            # Market is limit-only (pre-delisting) — auto-fall back to a
            # marketable limit close at the best bid so the close still works.
            # The market sell was rejected at the *exchange* (before any trade was
            # recorded), so `position`/`exchange` are intact and there's no
            # partial DB state to discard.
            logger.warning(
                f"Position {position_id}: market close rejected (limit-only) — "
                f"attempting marketable-limit-close fallback"
            )
            try:
                ticker = await exchange.get_ticker(position.product_id)
                best_bid = float(ticker.get("best_bid") or ticker.get("bid") or 0)
                if best_bid <= 0:
                    raise ValueError("no bid available for a limit fallback")
                position.exit_reason = "manual"
                # is_manual=False so the monitor may chase the bid to ensure it fills.
                order_id = await place_limit_close(db, exchange, position, best_bid, is_manual=False)
                await db.commit()
                return {
                    "message": "Market is in limit-only mode (pre-delisting) — placed a limit close "
                               "at the bid; it should fill shortly.",
                    "order_id": order_id,
                    "limit_price": best_bid,
                    "fallback": "limit_only_limit_close",
                }
            except Exception as fb:
                logger.warning(f"Position {position_id}: limit-only auto-fallback failed: {fb}")
                raise HTTPException(
                    status_code=409,
                    detail="This market is in limit-only mode (common before a delisting) and an "
                           "automatic limit fallback couldn't be placed — try 'Limit Close' manually.",
                )
        logger.error(f"Error force-closing position {position_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.patch("/{position_id}/settings")
async def update_position_settings(
    position_id: int,
    settings: UpdatePositionSettingsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE))
):
    """
    Update position settings (deal editing).

    This updates the strategy_config_snapshot for an open position,
    allowing users to modify take profit, max safety orders, etc.
    without affecting the bot's default configuration.
    """
    try:
        from sqlalchemy.orm import selectinload

        query = select(Position).options(selectinload(Position.trades)).where(
            Position.id == position_id
        )

        user_account_ids = await _writable_account_ids(db, current_user.id)
        if user_account_ids:
            query = query.where(Position.account_id.in_(user_account_ids))
        else:
            raise HTTPException(status_code=404, detail="Position not found")

        result = await db.execute(query)
        position = result.scalars().first()

        if not position:
            raise HTTPException(status_code=404, detail="Position not found")

        if position.status != "open":
            raise HTTPException(status_code=400, detail="Can only update settings for open positions")

        if settings.add_grace_orders is not None and settings.max_safety_orders is not None:
            raise HTTPException(
                status_code=400,
                detail="ambiguous: add_grace_orders cannot be combined with a changed max_safety_orders")

        if settings.add_grace_orders is not None and settings.grace_safety_orders is not None:
            raise HTTPException(
                status_code=400,
                detail="ambiguous: add_grace_orders cannot be combined with grace_safety_orders; "
                       "send one or the other")

        # Current config snapshot. An empty or NULL snapshot is seeded from the bot's
        # strategy_config so the other bot keys survive the edit.
        config = position.strategy_config_snapshot
        if not config:
            seed_bot = None
            if position.bot_id:
                seed_bot = (await db.execute(select(Bot).where(Bot.id == position.bot_id))).scalars().first()
            if seed_bot:
                from app.services.strategy_config import build_effective_strategy_config

                # The config the engine uses for a deal with no snapshot (split budget applied).
                config = build_effective_strategy_config(seed_bot, None)
                config.pop("user_id", None)
            else:
                config = {}

        # Track what was updated
        updated_fields = []

        # Update only the fields that were provided
        if settings.take_profit_percentage is not None:
            old_value = config.get("take_profit_percentage")
            config["take_profit_percentage"] = settings.take_profit_percentage
            updated_fields.append(f"take_profit_percentage: {old_value} → {settings.take_profit_percentage}")

        if settings.max_safety_orders is not None:
            old_value = config.get("max_safety_orders")
            config["max_safety_orders"] = settings.max_safety_orders
            updated_fields.append(f"max_safety_orders: {old_value} → {settings.max_safety_orders}")

        if settings.trailing_take_profit is not None:
            old_value = config.get("trailing_take_profit")
            config["trailing_take_profit"] = settings.trailing_take_profit
            updated_fields.append(f"trailing_take_profit: {old_value} → {settings.trailing_take_profit}")

        if settings.trailing_tp_deviation is not None:
            old_value = config.get("trailing_tp_deviation")
            config["trailing_tp_deviation"] = settings.trailing_tp_deviation
            updated_fields.append(f"trailing_tp_deviation: {old_value} → {settings.trailing_tp_deviation}")

        if settings.stop_loss_enabled is not None:
            old_value = config.get("stop_loss_enabled")
            config["stop_loss_enabled"] = settings.stop_loss_enabled
            updated_fields.append(f"stop_loss_enabled: {old_value} → {settings.stop_loss_enabled}")

        if settings.stop_loss_percentage is not None:
            old_value = config.get("stop_loss_percentage")
            config["stop_loss_percentage"] = settings.stop_loss_percentage
            updated_fields.append(f"stop_loss_percentage: {old_value} → {settings.stop_loss_percentage}")

        grace_info = {}
        if settings.add_grace_orders is not None:
            from app.services.bot_validation_service import SO_PREVIEW_MAX_COUNT

            old_grace = int(config.get("grace_safety_orders", 0) or 0)
            new_grace = old_grace + settings.add_grace_orders
            ceiling = int(config.get("max_safety_orders", 5) or 0) + new_grace
            if ceiling > SO_PREVIEW_MAX_COUNT:
                raise HTTPException(
                    status_code=400,
                    detail=f"safety order ceiling {ceiling} exceeds the maximum of {SO_PREVIEW_MAX_COUNT}")
            config["grace_safety_orders"] = new_grace
            updated_fields.append(f"grace_safety_orders: {old_grace} → {new_grace}")
            grace_info = {"grace_safety_orders": new_grace, "safety_order_ceiling": ceiling}

        if settings.grace_safety_orders is not None:
            from app.services.bot_validation_service import SO_PREVIEW_MAX_COUNT

            old_grace = int(config.get("grace_safety_orders", 0) or 0)
            new_grace = settings.grace_safety_orders
            ceiling = int(config.get("max_safety_orders", 5) or 0) + new_grace
            if ceiling > SO_PREVIEW_MAX_COUNT:
                raise HTTPException(
                    status_code=400,
                    detail=f"safety order ceiling {ceiling} exceeds the maximum of {SO_PREVIEW_MAX_COUNT}")
            config["grace_safety_orders"] = new_grace
            updated_fields.append(f"grace_safety_orders: {old_grace} → {new_grace}")
            grace_info = {"grace_safety_orders": new_grace, "safety_order_ceiling": ceiling}

        if not updated_fields:
            raise HTTPException(status_code=400, detail="No settings provided to update")

        # Update the config snapshot — must use flag_modified because
        # SQLAlchemy doesn't detect in-place mutations on JSON columns
        position.strategy_config_snapshot = config
        flag_modified(position, "strategy_config_snapshot")

        # Recommend (never silently write) a resized budget when a
        # budget-math field changed. max_safety_orders is the only per-deal
        # editable field that feeds the planned-budget math in
        # compute_resize_budget; grace orders are deliberately excluded (grace
        # never counts toward planned budget). The caller applies the
        # recommendation explicitly via POST /{position_id}/resize-budget.
        budget_math_changed = settings.max_safety_orders is not None
        resize_info: dict = {}
        if budget_math_changed:
            bot = None
            if position.bot_id:
                bot_result = await db.execute(select(Bot).where(Bot.id == position.bot_id))
                bot = bot_result.scalars().first()

            old_budget = position.max_quote_allowed or 0.0
            recommended = compute_resize_budget(position, bot)

            if recommended > 0 and abs(old_budget - recommended) >= 0.000000015:
                resize_info = {
                    "budget_recommendation": {
                        "old_budget": old_budget,
                        "recommended_budget": recommended,
                    },
                }
                logger.info(
                    f"Position #{position_id} budget recommendation: "
                    f"{old_budget:.8f} → {recommended:.8f} (awaiting Apply)"
                )

        await db.commit()

        logger.info(f"Updated position #{position_id} settings: {', '.join(updated_fields)}")

        return {
            "message": f"Position {position_id} settings updated successfully",
            "updated_fields": updated_fields,
            "new_config": config,
            **resize_info,
            **grace_info,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating position settings: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/{position_id}/resize-budget")
async def resize_position_budget(
    position_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE)),
):
    """Recalculate and update a position's max_quote_allowed to reflect true max deal cost."""
    try:
        from sqlalchemy.orm import selectinload

        query = select(Position).options(selectinload(Position.trades)).where(
            Position.id == position_id
        )

        user_account_ids = await _writable_account_ids(db, current_user.id)
        if user_account_ids:
            query = query.where(Position.account_id.in_(user_account_ids))
        else:
            raise HTTPException(status_code=404, detail="Position not found")

        result = await db.execute(query)
        position = result.scalars().first()

        if not position:
            raise HTTPException(status_code=404, detail="Position not found")
        if position.status != "open":
            raise HTTPException(status_code=400, detail="Position is not open")

        # Load bot for fallback config
        bot = None
        if position.bot_id:
            bot_result = await db.execute(select(Bot).where(Bot.id == position.bot_id))
            bot = bot_result.scalars().first()

        old_max = position.max_quote_allowed or 0.0
        new_max = compute_resize_budget(position, bot)

        if new_max <= 0:
            raise HTTPException(
                status_code=400,
                detail="Could not compute max deal cost — no base order size found",
            )

        position.max_quote_allowed = new_max
        await db.commit()

        # Determine quote currency from product_id
        parts = position.product_id.split("-") if position.product_id else []
        quote_currency = parts[1] if len(parts) >= 2 else "BTC"

        logger.info(
            f"Resized position #{position_id} budget: {old_max:.8f} → {new_max:.8f} {quote_currency}"
        )

        return {
            "message": f"Position {position_id} budget resized",
            "position_id": position_id,
            "old_max": old_max,
            "new_max": new_max,
            "quote_currency": quote_currency,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error resizing position budget: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.post("/resize-all-budgets")
async def resize_all_budgets(
    account_id: Optional[int] = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE)),
):
    """Recalculate and update max_quote_allowed for open positions.

    If account_id is provided, only resize positions for that account.
    Otherwise, resize positions across all user accounts.
    """
    try:
        from sqlalchemy.orm import selectinload

        query = select(Position).options(selectinload(Position.trades)).where(
            Position.status == "open"
        )

        writable_ids = await _writable_account_ids(db, current_user.id)
        if account_id is not None:
            if account_id not in writable_ids:
                raise HTTPException(status_code=404, detail="Account not found")
            query = query.where(Position.account_id == account_id)
        else:
            # Always scope to the caller's writable accounts. If they have none,
            # match nothing ([-1] is an impossible account_id) instead of falling
            # through to a global rewrite.
            query = query.where(Position.account_id.in_(writable_ids or [-1]))

        result = await db.execute(query)
        positions = result.scalars().all()

        # Pre-load bots for all positions
        bot_ids = {p.bot_id for p in positions if p.bot_id}
        bots_map = {}
        if bot_ids:
            bots_result = await db.execute(select(Bot).where(Bot.id.in_(bot_ids)))
            bots_map = {b.id: b for b in bots_result.scalars().all()}

        results = []
        updated_count = 0

        for position in positions:
            bot = bots_map.get(position.bot_id) if position.bot_id else None
            old_max = position.max_quote_allowed or 0.0
            new_max = compute_resize_budget(position, bot)

            if new_max > 0:
                # Skip if budget is effectively unchanged (within 1 satoshi)
                if abs(old_max - new_max) < 0.000000015:
                    continue
                position.max_quote_allowed = new_max
                updated_count += 1
                results.append({
                    "id": position.id,
                    "pair": position.product_id,
                    "old_max": old_max,
                    "new_max": new_max,
                })
            else:
                results.append({
                    "id": position.id,
                    "pair": position.product_id,
                    "old_max": old_max,
                    "new_max": old_max,
                    "skipped": "Could not compute base order size",
                })

        await db.commit()

        logger.info(f"Resized budgets for {updated_count}/{len(positions)} open positions")

        if updated_count == 0 and not results:
            message = f"All {len(positions)} positions already have correct budgets"
        else:
            message = f"Resized {updated_count} of {len(positions)} open positions"

        return {
            "message": message,
            "updated_count": updated_count,
            "total_count": len(positions),
            "results": results,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error resizing all budgets: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")
