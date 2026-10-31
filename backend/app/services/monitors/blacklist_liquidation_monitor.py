"""Auto-liquidate open positions in blacklisted coins (per-account opt-in).

Runs on the trader role every few minutes. For each active account with
``auto_liquidate_blacklisted`` ON it market-closes OPEN long positions whose
base coin's effective blacklist row is a true blacklist (see
``is_liquidation_eligible``), through the same close service the manual
force-close endpoint uses. Paper and real accounts alike. One failing
position never stops the others.
"""

import logging
from typing import List, Optional

from sqlalchemy import select

from app.database import async_session_maker as _default_session_maker
from app.models import Account, Bot, Position
from app.services.coin_category_filter import (
    effective_blacklist_entries,
    get_account_exchange,
    is_liquidation_eligible,
)
from app.services.exchange_service import get_exchange_client_for_account
from app.trading_engine.position_close_service import close_position_at_market

logger = logging.getLogger(__name__)

EXIT_REASON = "blacklisted"


def _base_symbol(product_id: str) -> str:
    return (product_id or "").split("-")[0].upper()


async def _eligible_position_ids(db, account_id: int, user_id: int) -> List[int]:
    """Ids of open long positions of the account whose coin is a true blacklist for its owner."""
    result = await db.execute(
        select(Position.id, Position.product_id).where(
            Position.account_id == account_id,
            Position.status == "open",
            Position.direction != "short",
        )
    )
    rows = result.all()
    if not rows:
        return []
    exchange_name = await get_account_exchange(db, account_id)
    entries = await effective_blacklist_entries(
        db, {_base_symbol(product_id) for _id, product_id in rows}, user_id, exchange_name,
    )
    return [
        pid for pid, product_id in rows
        if (row := entries.get(_base_symbol(product_id))) is not None and is_liquidation_eligible(row)
    ]


async def _liquidate_one(db, account_id: int, position_id: int, exchange) -> bool:
    """Close one position; re-reads it fresh so an earlier rollback cannot leave stale state."""
    position = (
        await db.execute(
            select(Position).where(Position.id == position_id, Position.account_id == account_id)
        )
    ).scalars().first()
    if position is None or position.status != "open":
        return False
    bot = (await db.execute(select(Bot).where(Bot.id == position.bot_id))).scalars().first()
    if bot is None:
        logger.error("Blacklist liquidation: account %s position %s has no bot; skipped", account_id, position_id)
        return False
    coin = _base_symbol(position.product_id)
    await close_position_at_market(db, exchange, position, bot, EXIT_REASON)
    closed = position.status == "closed"
    logger.warning(
        "BLACKLIST LIQUIDATION: account=%s position=%s coin=%s reason=%s closed=%s",
        account_id, position_id, coin, EXIT_REASON, closed,
    )
    if not closed:  # e.g. all base reserved by resting ladder steps whose cancel failed
        logger.warning(
            "BLACKLIST LIQUIDATION: account=%s position=%s coin=%s NOT closed (base may be reserved by "
            "resting limit orders); will retry next cycle", account_id, position_id, coin,
        )
    return closed


async def liquidate_account(db, account_id: int, user_id: int) -> int:
    """Close every eligible position of one toggled account; returns count closed."""
    position_ids = await _eligible_position_ids(db, account_id, user_id)
    if not position_ids:
        return 0
    exchange = await get_exchange_client_for_account(db, account_id)
    if exchange is None:
        logger.error("Blacklist liquidation: no exchange client for account %s; skipped", account_id)
        return 0
    closed = 0
    for position_id in position_ids:
        try:
            if await _liquidate_one(db, account_id, position_id, exchange):
                closed += 1
        except Exception:
            logger.exception(
                "BLACKLIST LIQUIDATION FAILED: account=%s position=%s", account_id, position_id,
            )
            await db.rollback()
    return closed


async def run_blacklist_liquidation_once(session_maker: Optional[object] = None) -> int:
    """One pass over all toggled accounts (APScheduler entry point)."""
    sm = session_maker or _default_session_maker
    total = 0
    async with sm() as db:
        result = await db.execute(
            select(Account.id, Account.user_id).where(
                Account.auto_liquidate_blacklisted.is_(True), Account.is_active.is_(True),
            )
        )
        accounts = [(row[0], row[1]) for row in result.fetchall()]
    for account_id, user_id in accounts:
        try:
            async with sm() as db:
                total += await liquidate_account(db, account_id, user_id)
        except Exception:
            logger.exception("Blacklist liquidation failed for account %s", account_id)
    return total
