"""
Paper Trading Account Management Router

Provides API endpoints for managing virtual paper trading accounts:
- View paper account balances
- Make virtual deposits in any currency
- Reset account to default amounts
"""

import json
import logging
from typing import Tuple

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.exchange_clients.paper_balance_locking import (
    balance_write_lock,
    lock_account_row,
)
from app.models import Account
from app.services.account.account_value_summary_service import (
    invalidate_account_value_summary_cache,
)
from app.auth.dependencies import get_current_user, require_permission, Perm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/paper-trading", tags=["paper-trading"])

# Default paper trading balances
DEFAULT_PAPER_BALANCES = {
    "BTC": 1.0,
    "ETH": 10.0,
    "USD": 100000.0,
    "USDC": 0.0,
    "USDT": 0.0
}


def _parse_paper_balances(raw) -> dict:
    """Decode a paper_balances JSON column, falling back to the defaults."""
    if raw:
        return json.loads(raw)
    return DEFAULT_PAPER_BALANCES.copy()


async def _reload_paper_balances(db: AsyncSession, account_id: int) -> Tuple[Account, dict]:
    """Re-read the balances for an account under the database row lock.

    ``lock_account_row`` is a real ``SELECT ... FOR UPDATE`` (a plain SELECT
    on SQLite). It serializes writers ACROSS OS processes, which is what
    production needs: this router is served by PROCESS_ROLE=web while
    PROCESS_ROLE=trader mutates the same column through PaperTradingClient
    during order fills. A threading.Lock cannot span two OS processes, so
    without the row lock a web deposit racing a trader fill still loses an
    update.

    The row lock is taken on the request's own session, so it is held by this
    request's transaction until the ``await db.commit()`` that writes the
    mutated blob -- a lock released before that write would protect nothing.

    ``populate_existing`` (applied inside ``lock_account_row``) is REQUIRED,
    not decorative: the caller has already SELECTed this Account above (to
    resolve the id that keys the lock), so the row is in the session's
    identity map with a stale ``paper_balances``. A plain re-SELECT returns
    that same stale instance without refreshing its columns, silently
    reintroducing the very lost update the lock prevents.
    """
    fresh = await lock_account_row(db, account_id)
    if fresh is None:
        raise HTTPException(status_code=404, detail="Paper trading account not found")
    return fresh, _parse_paper_balances(fresh.paper_balances)


@router.get("/balance")
async def get_paper_balance(
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """
    Get paper trading account balance for current user.

    Returns virtual balances for all supported currencies.
    """
    # Fetch paper trading account for this user
    result = await db.execute(
        select(Account).where(
            Account.user_id == current_user.id,
            Account.is_paper_trading.is_(True)
        )
    )
    paper_account = result.scalar_one_or_none()

    if not paper_account:
        raise HTTPException(status_code=404, detail="Paper trading account not found")

    # Parse JSON balances
    if paper_account.paper_balances:
        balances = json.loads(paper_account.paper_balances)
    else:
        balances = DEFAULT_PAPER_BALANCES
        # Save default balances if none exist
        paper_account.paper_balances = json.dumps(DEFAULT_PAPER_BALANCES)
        await db.commit()

    return {
        "account_id": paper_account.id,
        "account_name": paper_account.name,
        "balances": balances,
        "is_paper_trading": True
    }


@router.post("/deposit")
async def deposit_to_paper_account(
    currency: str,
    amount: float,
    current_user=Depends(require_permission(Perm.ACCOUNTS_WRITE)),
    db: AsyncSession = Depends(get_db)
):
    """
    Make a virtual deposit to paper trading account.

    Args:
        currency: Currency code (BTC, ETH, USD, USDC, USDT)
        amount: Amount to deposit (must be positive)

    Returns updated balances.
    """
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Deposit amount must be positive")

    currency = currency.upper()
    supported_currencies = ["BTC", "ETH", "USD", "USDC", "USDT"]

    if currency not in supported_currencies:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported currency. Supported: {', '.join(supported_currencies)}"
        )

    # Fetch paper trading account (to resolve the id that keys the lock)
    result = await db.execute(
        select(Account).where(
            Account.user_id == current_user.id,
            Account.is_paper_trading.is_(True)
        )
    )
    paper_account = result.scalar_one_or_none()

    if not paper_account:
        raise HTTPException(status_code=404, detail="Paper trading account not found")

    # Serialize the whole read-modify-write against every other writer of this
    # column — the trader's PaperTradingClient uses this same lock. Without it,
    # a concurrent deposit/withdrawal (or a trader order fill) reads the same
    # starting balance and the second write silently discards the first.
    # balance_write_lock applies the dialect split: the process-local lock on
    # SQLite (no row-level locking there), nothing on PostgreSQL, where the
    # row lock taken below is the guard. Taking both on PostgreSQL deadlocks.
    async with balance_write_lock(db, paper_account.id):
        # Re-read under the lock: the row loaded above may already be stale.
        paper_account, balances = await _reload_paper_balances(db, paper_account.id)

        # Add deposit
        current_balance = balances.get(currency, 0.0)
        balances[currency] = current_balance + amount

        # Save updated balances
        paper_account.paper_balances = json.dumps(balances)
        await db.commit()

    await invalidate_account_value_summary_cache(paper_account.id)
    logger.info(
        f"Paper trading deposit: user_id={current_user.id}, "
        f"currency={currency}, amount={amount}, "
        f"new_balance={balances[currency]}"
    )

    return {
        "success": True,
        "currency": currency,
        "deposited": amount,
        "new_balance": balances[currency],
        "balances": balances
    }


@router.post("/reset")
async def reset_paper_account(
    current_user=Depends(require_permission(Perm.ACCOUNTS_WRITE)),
    db: AsyncSession = Depends(get_db)
):
    """
    Reset paper trading account to default balances and wipe all history.

    This will:
    - Reset balances to defaults (BTC: 1.0, ETH: 10.0, USD: 100,000.0)
    - Delete all paper trading positions (history)
    - Delete all paper trading trades
    - Cancel and delete all pending orders
    - Reset deal numbers (they'll restart from 1)

    Default amounts:
    - BTC: 1.0
    - ETH: 10.0
    - USD: 100,000.0
    - USDC: 0.0
    - USDT: 0.0

    Returns updated balances.
    """
    from app.models import Bot, PendingOrder, Position

    # Fetch paper trading account
    result = await db.execute(
        select(Account).where(
            Account.user_id == current_user.id,
            Account.is_paper_trading.is_(True)
        )
    )
    paper_account = result.scalar_one_or_none()

    if not paper_account:
        raise HTTPException(status_code=404, detail="Paper trading account not found")

    # Get all bots using this paper account
    bots_result = await db.execute(
        select(Bot).where(Bot.account_id == paper_account.id)
    )
    paper_bots = bots_result.scalars().all()
    bot_ids = [bot.id for bot in paper_bots]

    # Fetch positions and pending orders once each — the same objects serve
    # both the deletion counts and the ORM deletes (cascades handle trades).
    positions_result = await db.execute(
        select(Position).where(Position.account_id == paper_account.id)
    )
    positions = positions_result.scalars().all()
    position_count = len(positions)

    pending_orders = []
    if bot_ids:
        pending_orders_result = await db.execute(
            select(PendingOrder).where(PendingOrder.bot_id.in_(bot_ids))
        )
        pending_orders = pending_orders_result.scalars().all()
    pending_count = len(pending_orders)

    # Delete all positions (cascade will delete trades)
    for position in positions:
        await db.delete(position)

    # Delete all pending orders for paper bots
    for order in pending_orders:
        await db.delete(order)

    # Reset balances to defaults
    paper_account.paper_balances = json.dumps(DEFAULT_PAPER_BALANCES)

    await db.commit()

    await invalidate_account_value_summary_cache(paper_account.id)
    logger.info(
        f"Paper trading account reset: user_id={current_user.id}, "
        f"account_id={paper_account.id}, "
        f"deleted {position_count} positions, {pending_count} pending orders"
    )

    return {
        "success": True,
        "message": "Paper trading account reset to default balances and history wiped",
        "balances": DEFAULT_PAPER_BALANCES,
        "deleted": {
            "positions": position_count,
            "pending_orders": pending_count
        }
    }


@router.post("/withdraw")
async def withdraw_from_paper_account(
    currency: str,
    amount: float,
    current_user=Depends(require_permission(Perm.ACCOUNTS_WRITE)),
    db: AsyncSession = Depends(get_db)
):
    """
    Make a virtual withdrawal from paper trading account.

    Args:
        currency: Currency code (BTC, ETH, USD, USDC, USDT)
        amount: Amount to withdraw (must be positive)

    Returns updated balances.
    """
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Withdrawal amount must be positive")

    currency = currency.upper()
    supported_currencies = ["BTC", "ETH", "USD", "USDC", "USDT"]

    if currency not in supported_currencies:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported currency. Supported: {', '.join(supported_currencies)}"
        )

    # Fetch paper trading account (to resolve the id that keys the lock)
    result = await db.execute(
        select(Account).where(
            Account.user_id == current_user.id,
            Account.is_paper_trading.is_(True)
        )
    )
    paper_account = result.scalar_one_or_none()

    if not paper_account:
        raise HTTPException(status_code=404, detail="Paper trading account not found")

    # Serialize the whole check-then-debit against every other writer of this
    # column — the trader's PaperTradingClient uses this same lock. Without it,
    # two concurrent withdrawals both pass the sufficient-funds check on the
    # same stale balance and the account is overdriven into the negative.
    # Same dialect split as the deposit path (see balance_write_lock).
    async with balance_write_lock(db, paper_account.id):
        # Re-read under the lock: the balance check and the debit must both see
        # the state left by the previous writer.
        paper_account, balances = await _reload_paper_balances(db, paper_account.id)

        # Check sufficient funds
        current_balance = balances.get(currency, 0.0)
        if current_balance < amount:
            raise HTTPException(
                status_code=400,
                detail=f"Insufficient {currency}. Available: {current_balance}, Requested: {amount}"
            )

        # Subtract withdrawal
        balances[currency] = current_balance - amount

        # Save updated balances
        paper_account.paper_balances = json.dumps(balances)
        await db.commit()

    await invalidate_account_value_summary_cache(paper_account.id)
    logger.info(
        f"Paper trading withdrawal: user_id={current_user.id}, "
        f"currency={currency}, amount={amount}, "
        f"new_balance={balances[currency]}"
    )

    return {
        "success": True,
        "currency": currency,
        "withdrawn": amount,
        "new_balance": balances[currency],
        "balances": balances
    }
