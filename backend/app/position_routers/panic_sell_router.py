"""
Panic Sell Router — Account-wide emergency liquidation.

POST /panic-sell
    Initiate panic sell (returns task_id immediately).
GET  /panic-sell-status/{task_id}
    Poll progress.
"""
import asyncio
from app.utils.timeutil import utcnow
import logging
import uuid
from typing import Dict, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Perm, get_current_user, require_permission
from app.auth.mfa_verification import verify_mfa
from app.database import get_db
from app.models.auth import User
from app.models.trading import Account, Bot, BotRebalancerGroup
from app.models.trading_activity import Position
from app.services.account.account_access import manager_account_ids
from app.services.exchange_service import get_exchange_client_for_account
from app.services.portfolio_conversion_service import (
    SUPPORTED_TARGET_CURRENCIES,
    run_portfolio_conversion,
)
from app.services.rebalance import rebalance_monitor
from app.services.rebalance import rebalancer_gates
from app.trading_engine.ladder_exit import cancel_steps_if_position_closed, exit_size_override, prepare_market_exit

logger = logging.getLogger(__name__)
router = APIRouter()

# ── In-memory progress tracking (mirrors portfolio_conversion_service pattern) ─
_panic_tasks: Dict[str, Dict] = {}


class PanicSellRequest(BaseModel):
    account_id: int
    action: Literal["cancel", "sell"]
    target_currency: Optional[Literal["USD", "USDC", "USDT", "BTC", "ETH"]] = None
    stop_bots: bool = True
    stop_portfolio_rebalancer: bool = True
    stop_bot_rebalancer: bool = True
    stop_auto_buy: bool = True
    zero_min_balances: bool = True
    mfa_code: Optional[str] = None
    confirm: bool = False


def _init_task(task_id: str, user_id: int = None) -> None:
    _panic_tasks[task_id] = {
        "task_id": task_id,
        "user_id": user_id,
        "status": "running",
        "phase": "starting",
        "message": "Initializing...",
        "bots_stopped": 0,
        "positions_total": 0,
        "positions_current": 0,
        "positions_acted": 0,
        "positions_failed": 0,
        "portfolio_rebalancer_stopped": False,
        "bot_rebalancer_groups_stopped": 0,
        "auto_buy_stopped": False,
        "min_balances_zeroed": False,
        "conversion_task_id": None,
        "conversion_status_url": None,
        "errors": [],
        "progress_pct": 0,
        "started_at": utcnow().isoformat(),
        "completed_at": None,
    }


def _update_task(task_id: str, **kwargs) -> None:
    if task_id not in _panic_tasks:
        return
    task = _panic_tasks[task_id]
    task.update(kwargs)
    total = task.get("positions_total", 0)
    current = task.get("positions_current", 0)
    if total > 0:
        task["progress_pct"] = int((current / total) * 100)
    if kwargs.get("status") in ("completed", "failed"):
        task["completed_at"] = utcnow().isoformat()


@router.post("/panic-sell-send-mfa")
async def panic_sell_send_mfa(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE)),
):
    """Send a one-time MFA email code for panic sell confirmation.

    Returns the user's MFA method so the frontend can display the right prompt.
    If the user has TOTP, no email is sent — they use their authenticator app.
    """
    if current_user.mfa_enabled and current_user.totp_secret:
        return {"method": "totp"}

    if current_user.mfa_email_enabled:
        import random
        from app.models.auth import EmailVerificationToken
        # Invalidate old unused action_mfa tokens for this user
        old_result = await db.execute(
            select(EmailVerificationToken).where(
                EmailVerificationToken.user_id == current_user.id,
                EmailVerificationToken.token_type == "action_mfa",
                EmailVerificationToken.used_at.is_(None),
            )
        )
        for old_token in old_result.scalars().all():
            old_token.used_at = utcnow()

        verify_code = f"{random.randint(0, 999999):06d}"
        from datetime import timedelta
        mfa_email_token = EmailVerificationToken(
            user_id=current_user.id,
            token=str(uuid.uuid4()).replace("-", ""),
            verification_code=verify_code,
            token_type="action_mfa",
            expires_at=utcnow() + timedelta(minutes=10),
        )
        db.add(mfa_email_token)
        await db.commit()

        try:
            from app.services.email_service import send_mfa_verification_email
            send_mfa_verification_email(
                to=current_user.email,
                code=verify_code,
                link_url="",
                display_name=current_user.display_name or "",
            )
        except Exception as e:
            logger.error(f"Failed to send panic sell MFA email: {e}")

        email = current_user.email or ""
        at_idx = email.find("@")
        masked = email[:2] + "***" + email[at_idx:] if at_idx > 2 else email
        return {"method": "email", "masked_email": masked}

    # No MFA configured
    return {"method": "none"}


@router.post("/panic-sell")
async def panic_sell(
    request: PanicSellRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_permission(Perm.POSITIONS_WRITE, Perm.BOTS_WRITE)),
):
    """Initiate account-wide panic sell. Returns task_id immediately."""
    if not request.confirm:
        raise HTTPException(status_code=400, detail="confirm must be true")

    if request.target_currency and request.target_currency not in SUPPORTED_TARGET_CURRENCIES:
        raise HTTPException(
            status_code=400,
            detail=f"target_currency must be one of: {', '.join(sorted(SUPPORTED_TARGET_CURRENCIES))}",
        )

    # Verify MFA before taking any action
    await verify_mfa(db, current_user, request.mfa_code)

    account_ids = await manager_account_ids(db, current_user.id)
    if request.account_id not in account_ids:
        raise HTTPException(status_code=403, detail="Not authorized for this account")

    task_id = str(uuid.uuid4())
    _init_task(task_id, user_id=current_user.id)

    background_tasks.add_task(
        _run_panic_sell,
        task_id=task_id,
        account_id=request.account_id,
        action=request.action,
        target_currency=request.target_currency,
        stop_bots=request.stop_bots,
        stop_portfolio_rebalancer=request.stop_portfolio_rebalancer,
        stop_bot_rebalancer=request.stop_bot_rebalancer,
        stop_auto_buy=request.stop_auto_buy,
        zero_min_balances=request.zero_min_balances,
        user_id=current_user.id,
    )

    return {
        "task_id": task_id,
        "message": "Panic sell initiated",
        "status_url": f"/api/positions/panic-sell-status/{task_id}",
    }


@router.get("/panic-sell-status/{task_id}")
async def get_panic_sell_status(
    task_id: str,
    current_user: User = Depends(get_current_user),
):
    """Poll panic sell progress."""
    progress = _panic_tasks.get(task_id)
    if not progress:
        raise HTTPException(status_code=404, detail="Task not found")
    if progress.get("user_id") and progress["user_id"] != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized for this task")
    return progress


async def _run_panic_sell(
    task_id: str,
    account_id: int,
    action: str,
    target_currency: Optional[str],
    stop_bots: bool,
    stop_portfolio_rebalancer: bool,
    stop_bot_rebalancer: bool,
    stop_auto_buy: bool,
    zero_min_balances: bool,
    user_id: int,
) -> None:
    """Background worker: opens a fresh DB session and runs all phases."""
    try:
        async for db in get_db():
            await _execute_panic_sell(
                db, task_id, account_id, action, target_currency,
                stop_bots, stop_portfolio_rebalancer, stop_bot_rebalancer,
                stop_auto_buy, zero_min_balances, user_id,
            )
            break
    except Exception as e:
        logger.error(f"Panic sell task {task_id} failed: {e}")
        _update_task(task_id, status="failed", message=f"Panic sell failed: {str(e)}")


async def _execute_panic_sell(
    db,
    task_id: str,
    account_id: int,
    action: str,
    target_currency: Optional[str],
    stop_bots: bool,
    stop_portfolio_rebalancer: bool,
    stop_bot_rebalancer: bool,
    stop_auto_buy: bool,
    zero_min_balances: bool,
    user_id: int,
) -> None:
    """Execute all phases of the panic sell on the provided DB session."""
    from app.services.realmoney_audit import set_subsystem
    set_subsystem("panic_sell")
    errors: List[str] = []

    bots_stopped = 0
    if stop_bots:
        bots_stopped = await _phase_stop_bots(db, task_id, account_id, errors)

    automation = await _phase_disable_automation(
        db, task_id, account_id,
        stop_portfolio_rebalancer=stop_portfolio_rebalancer,
        stop_bot_rebalancer=stop_bot_rebalancer,
        stop_auto_buy=stop_auto_buy,
        zero_min_balances=zero_min_balances,
        errors=errors,
    )

    positions_acted, total, aborted = await _phase_close_positions(
        db, task_id, account_id, action, errors
    )
    if aborted:
        return

    conversion_task_id = await _phase_trigger_conversion(
        task_id, account_id, action, target_currency, user_id
    )

    # ── Complete ────────────────────────────────────────────────────────────
    verb = "cancelled" if action == "cancel" else "sold"
    logger.warning(
        f"🚨 PANIC SELL task {task_id}: action={action}, "
        f"bots_stopped={bots_stopped}, positions={positions_acted}/{total}, "
        f"rebalancer={'stopped' if automation['portfolio_rebalancer_stopped'] else 'kept'}, "
        f"auto_buy={'stopped' if automation['auto_buy_stopped'] else 'kept'}, "
        f"min_balances={'zeroed' if automation['min_balances_zeroed'] else 'kept'}"
    )

    _update_task(
        task_id,
        status="completed",
        phase="completed",
        message=(
            f"Complete: {bots_stopped} bots stopped, "
            f"{positions_acted} positions {verb}"
            + (f", converting to {target_currency}" if conversion_task_id else "")
        ),
        errors=errors,
        positions_current=total,
    )


async def _phase_stop_bots(db, task_id: str, account_id: int, errors: List[str]) -> int:
    """Phase 1: Stop all active bots (and cancel their resting orders)."""
    bots_stopped = 0
    _update_task(task_id, phase="stopping_bots", message="Stopping all active bots...")
    bots_result = await db.execute(
        select(Bot).where(Bot.account_id == account_id, Bot.is_active.is_(True))
    )
    active_bots = list(bots_result.scalars().all())
    now = utcnow()
    for bot in active_bots:
        try:
            if bot.last_started_at:
                elapsed = (now - bot.last_started_at).total_seconds()
                bot.total_running_seconds = (bot.total_running_seconds or 0.0) + elapsed
            bot.is_active = False
            bot.last_started_at = None
            bot.updated_at = now
            bots_stopped += 1
        except Exception as e:
            errors.append(f"Failed to stop bot {bot.id}: {str(e)}")
    # Cancel resting orders immediately when bots stop — do not wait for
    # the position sell/cancel phase (which may fail or skip bots with no
    # open positions).
    if active_bots:
        try:
            from app.services.pending_order_cancel import cancel_pending_for_bots
            await cancel_pending_for_bots(db, active_bots)
        except Exception as e:
            errors.append(f"Failed to cancel pending orders for stopped bots: {e}")
    await db.commit()
    _update_task(task_id, bots_stopped=bots_stopped)
    return bots_stopped


async def _phase_disable_automation(
    db,
    task_id: str,
    account_id: int,
    *,
    stop_portfolio_rebalancer: bool,
    stop_bot_rebalancer: bool,
    stop_auto_buy: bool,
    zero_min_balances: bool,
    errors: List[str],
) -> dict:
    """Phase 2: Disable rebalancers, auto-buy, zero reserves.

    Must happen BEFORE position closing so rebalancers can't buy into other
    bases while sells are executing.
    """
    portfolio_rebalancer_stopped = False
    bot_rebalancer_groups_stopped = 0
    auto_buy_stopped = False
    min_balances_zeroed = False

    _update_task(task_id, phase="stopping_rebalancers", message="Disabling rebalancers and auto-buy...")

    account_needs_update = stop_portfolio_rebalancer or stop_auto_buy or zero_min_balances
    if account_needs_update:
        account_result = await db.execute(select(Account).where(Account.id == account_id))
        account = account_result.scalars().first()
        if account:
            if stop_portfolio_rebalancer and account.rebalance_enabled:
                account.rebalance_enabled = False
                portfolio_rebalancer_stopped = True
                # Clear in-memory gate state so bots aren't blocked by stale
                # rebalancer data (same fix as v2.167.0 for the settings endpoint).
                rebalance_monitor.clear_account_gate_data(account.id)
                await rebalancer_gates.clear_rebalancer_gates_for_account(db, account.id)

            if stop_auto_buy:
                account.auto_buy_enabled = False
                account.auto_buy_usd_enabled = False
                account.auto_buy_usdc_enabled = False
                account.auto_buy_usdt_enabled = False
                auto_buy_stopped = True

            if zero_min_balances:
                account.min_balance_usd = 0.0
                account.min_balance_btc = 0.0
                account.min_balance_eth = 0.0
                account.min_balance_usdc = 0.0
                account.min_balance_usdt = 0.0
                min_balances_zeroed = True

        try:
            await db.commit()
        except Exception as e:
            errors.append(f"Failed to update account settings: {str(e)}")

    if stop_bot_rebalancer:
        try:
            groups_result = await db.execute(
                select(BotRebalancerGroup).where(
                    BotRebalancerGroup.account_id == account_id,
                    BotRebalancerGroup.enabled.is_(True),
                )
            )
            groups = groups_result.scalars().all()
            for group in groups:
                group.enabled = False
                bot_rebalancer_groups_stopped += 1
            await db.commit()
        except Exception as e:
            errors.append(f"Failed to stop bot rebalancer groups: {str(e)}")

    _update_task(
        task_id,
        portfolio_rebalancer_stopped=portfolio_rebalancer_stopped,
        bot_rebalancer_groups_stopped=bot_rebalancer_groups_stopped,
        auto_buy_stopped=auto_buy_stopped,
        min_balances_zeroed=min_balances_zeroed,
    )
    return {
        "portfolio_rebalancer_stopped": portfolio_rebalancer_stopped,
        "bot_rebalancer_groups_stopped": bot_rebalancer_groups_stopped,
        "auto_buy_stopped": auto_buy_stopped,
        "min_balances_zeroed": min_balances_zeroed,
    }


async def _phase_close_positions(
    db, task_id: str, account_id: int, action: str, errors: List[str],
) -> tuple:
    """Phase 3: Cancel or sell all open positions.

    Returns (positions_acted, total, aborted); aborted=True means the task was
    marked failed (no exchange client) and the caller must stop.
    """
    _update_task(task_id, phase="closing_positions", message="Loading open positions...")
    positions_result = await db.execute(
        select(Position).where(
            Position.account_id == account_id,
            Position.status == "open",
        )
    )
    positions = positions_result.scalars().all()
    total = len(positions)
    _update_task(task_id, positions_total=total, message=f"Closing {total} positions...")

    if action == "cancel":
        positions_acted = await _close_positions_by_cancel(
            db, task_id, account_id, positions, total, errors
        )
    elif action == "sell":
        acted = await _close_positions_by_sell(
            db, task_id, account_id, positions, total, errors
        )
        if acted is None:  # no exchange client — task already marked failed
            return 0, total, True
        positions_acted = acted
    else:
        positions_acted = 0

    return positions_acted, total, False


async def _close_positions_by_cancel(
    db, task_id: str, account_id: int, positions, total: int, errors: List[str],
) -> int:
    """Cancel path: cancel resting orders + mark every open position cancelled."""
    positions_acted = 0
    positions_failed = 0
    from app.services.pending_order_cancel import (
        cancel_pending_orders_on_exchange,
        cancel_position_limit_close,
    )

    exchange = await get_exchange_client_for_account(db, account_id)
    pos_ids = [p.id for p in positions]
    if exchange is not None and pos_ids:
        try:
            await cancel_pending_orders_on_exchange(
                db, exchange, position_ids=pos_ids, mark_cancelled=True,
            )
        except Exception as e:
            errors.append(f"Cancel open orders failed: {e}")
        for position in positions:
            try:
                await db.refresh(position)  # ladder fills may have been booked (even by another session)
                await cancel_position_limit_close(exchange, position)
            except Exception as e:
                errors.append(f"Cancel limit close #{position.id}: {e}")

    now = utcnow()
    for idx, position in enumerate(positions, 1):
        try:
            if position.status == "open":  # never overwrite a position closed by ladder fills
                position.status = "cancelled"
                position.closed_at = now
            positions_acted += 1
        except Exception as e:
            positions_failed += 1
            errors.append(f"Cancel #{position.id}: {str(e)}")
        _update_task(
            task_id,
            positions_current=idx,
            positions_acted=positions_acted,
            positions_failed=positions_failed,
            message=f"Cancelling {idx}/{total}...",
        )
    await db.commit()
    return positions_acted


async def _panic_sell_one(db, exchange, bot, position, current_price: float) -> None:
    """Market-sell one position after clearing its resting exits (ladder-aware)."""
    from app.strategies import StrategyRegistry
    from app.trading_engine.trading_engine_v2 import StrategyTradingEngine

    strategy = StrategyRegistry.get_strategy(bot.strategy_type, bot.strategy_config)
    # Cancel every resting exit order (limit close + ladder, booking ladder fills) so none can race
    # the market sell; a ladder-closed position is not sold, a partial one sells only free base.
    closed, free_base = await prepare_market_exit(db, exchange, position)
    if closed:
        return
    if free_base <= 0:
        raise ValueError("ladder step cancel failed: all base still resting; retry later")
    override = exit_size_override(position, free_base)
    # Set exit_reason BEFORE execute_sell so panic-sold positions are
    # excluded from win rate denominator (bot_stats_service.py line 147)
    position.exit_reason = "manual"
    engine = StrategyTradingEngine(
        db=db, exchange=exchange, bot=bot,
        strategy=strategy, product_id=position.product_id,
    )
    await engine.execute_sell(
        position=position, current_price=current_price,
        signal_data={"_base_amount_override": override} if override is not None else None,
        force_market=True,  # bypass _validate_market_fallback profit check
    )
    await cancel_steps_if_position_closed(db, exchange, position)


async def _close_positions_by_sell(
    db, task_id: str, account_id: int, positions, total: int, errors: List[str],
):
    """Sell path: cancel resting limits then market-sell every open position.

    Returns positions_acted, or None when no exchange client exists (the task
    is marked failed here and the caller must abort).
    """
    positions_acted = 0
    positions_failed = 0
    from app.services.pending_order_cancel import cancel_pending_orders_on_exchange

    exchange = await get_exchange_client_for_account(db, account_id)
    if not exchange:
        _update_task(task_id, status="failed", message="No exchange client for account")
        return None

    bots_result = await db.execute(select(Bot).where(Bot.account_id == account_id))
    bots_map = {b.id: b for b in bots_result.scalars().all()}

    # Cancel resting entry/exit limits before market-selling so they cannot
    # race the market order (double-fill / insufficient funds).
    pos_ids = [p.id for p in positions]
    if pos_ids:
        try:
            await cancel_pending_orders_on_exchange(
                db, exchange, position_ids=pos_ids, mark_cancelled=True,
            )
        except Exception as e:
            errors.append(f"Cancel open orders failed: {e}")

    unique_products = list({p.product_id for p in positions if p.product_id})

    async def _get_price(product_id):
        try:
            return (product_id, await exchange.get_current_price(product_id))
        except Exception:
            return (product_id, None)

    price_results = await asyncio.gather(*[_get_price(pid) for pid in unique_products])
    price_map = {pid: price for pid, price in price_results if price is not None}

    for idx, position in enumerate(positions, 1):
        try:
            bot = bots_map.get(position.bot_id)
            if not bot:
                raise ValueError(f"Bot {position.bot_id} not found")
            current_price = price_map.get(position.product_id)
            if current_price is None:
                raise ValueError(f"No price for {position.product_id}")
            await _panic_sell_one(db, exchange, bot, position, current_price)
            positions_acted += 1
        except Exception as e:
            positions_failed += 1
            errors.append(f"Sell #{position.id} ({position.product_id}): {str(e)}")

        _update_task(
            task_id,
            positions_current=idx,
            positions_acted=positions_acted,
            positions_failed=positions_failed,
            message=f"Selling {idx}/{total}...",
        )
    return positions_acted


async def _phase_trigger_conversion(
    task_id: str,
    account_id: int,
    action: str,
    target_currency,
    user_id: int,
):
    """Phase 4: Trigger portfolio conversion (optional, sell only)."""
    conversion_task_id = None
    if action == "sell" and target_currency:
        _update_task(
            task_id, phase="converting",
            message=f"Starting portfolio conversion to {target_currency}..."
        )
        conversion_task_id = str(uuid.uuid4())
        asyncio.ensure_future(
            run_portfolio_conversion(
                task_id=conversion_task_id,
                account_id=account_id,
                target_currency=target_currency,
                user_id=user_id,
            )
        )
        _update_task(
            task_id,
            conversion_task_id=conversion_task_id,
            conversion_status_url=f"/api/account/conversion-status/{conversion_task_id}",
        )
    return conversion_task_id
