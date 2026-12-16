"""
Budget Calculator for Bidirectional Bots

Calculates available capital considering bidirectional bot reservations.
Ensures that BTC acquired from longs and USD from shorts remain reserved.
"""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Bot

logger = logging.getLogger(__name__)


async def calculate_available_usd(
    db: AsyncSession,
    raw_usd_balance: float,
    current_btc_price: float,
    account_id: int = None,
    exclude_bot_id: int = None
) -> float:
    """
    Calculate available USD after accounting for bidirectional bot reservations.

    This ensures other bots can't use:
    - USD initially reserved for longs
    - BTC acquired from long positions (valued in USD - needs to be sold later)
    - USD received from short positions (needs to buy back BTC)

    CRITICAL: Only considers reservations from bots on the SAME account.
    Paper trading reservations don't affect live trading and vice versa.

    Args:
        db: Database session
        raw_usd_balance: Raw USD balance from exchange
        current_btc_price: Current BTC/USD price
        account_id: Account ID to filter by (REQUIRED to separate live/paper)
        exclude_bot_id: Optional bot ID to exclude (when creating/updating a bot)

    Returns:
        Available USD for other bots on this account
    """
    if account_id is None:
        raise ValueError(
            "calculate_available_usd requires account_id — refusing unscoped "
            "reservation sum (cross-account contamination guard)"
        )

    # Get all active bidirectional bots FOR THIS ACCOUNT ONLY
    from app.models import Account

    query = (
        select(Bot)
        .join(Account, Bot.account_id == Account.id)
        # get_total_reserved_usd() iterates bot.positions; eager-load it so the
        # async session doesn't lazy-load (raises MissingGreenlet) per bot.
        .options(selectinload(Bot.positions))
        .where(
            Bot.is_active.is_(True),
            Bot.account_id == account_id,  # CRITICAL: Same account only
            Bot.strategy_config.op('->>')('enable_bidirectional') == 'true'
        )
    )
    if exclude_bot_id:
        query = query.where(Bot.id != exclude_bot_id)

    result = await db.execute(query)
    bidirectional_bots = result.scalars().all()

    # Calculate total reserved USD
    total_reserved = 0.0
    for bot in bidirectional_bots:
        bot_reserved = bot.get_total_reserved_usd(current_btc_price)
        total_reserved += bot_reserved
        logger.debug(
            f"Bot {bot.id} ({bot.name}) reserves ${bot_reserved:.2f} USD "
            f"(initial: ${bot.reserved_usd_for_longs:.2f})"
        )

    available = raw_usd_balance - total_reserved

    logger.info(
        f"USD availability: ${raw_usd_balance:.2f} raw - ${total_reserved:.2f} reserved "
        f"= ${available:.2f} available"
    )

    return max(0.0, available)


async def calculate_available_btc(
    db: AsyncSession,
    raw_btc_balance: float,
    current_btc_price: float,
    account_id: int = None,
    exclude_bot_id: int = None
) -> float:
    """
    Calculate available BTC after accounting for bidirectional bot reservations.

    This ensures other bots can't use:
    - BTC initially reserved for shorts
    - BTC acquired from long positions (bought BTC, needs to be sold)
    - BTC equivalent of USD from shorts (got USD, needs to buy back BTC)

    CRITICAL: Only considers reservations from bots on the SAME account.
    Paper trading reservations don't affect live trading and vice versa.

    Args:
        db: Database session
        raw_btc_balance: Raw BTC balance from exchange
        current_btc_price: Current BTC/USD price
        account_id: Account ID to filter by (REQUIRED to separate live/paper)
        exclude_bot_id: Optional bot ID to exclude (when creating/updating a bot)

    Returns:
        Available BTC for other bots on this account
    """
    if account_id is None:
        raise ValueError(
            "calculate_available_btc requires account_id — refusing unscoped "
            "reservation sum (cross-account contamination guard)"
        )

    # Get all active bidirectional bots FOR THIS ACCOUNT ONLY
    from app.models import Account

    query = (
        select(Bot)
        .join(Account, Bot.account_id == Account.id)
        # get_total_reserved_btc() iterates bot.positions; eager-load it so the
        # async session doesn't lazy-load (raises MissingGreenlet) per bot.
        .options(selectinload(Bot.positions))
        .where(
            Bot.is_active.is_(True),
            Bot.account_id == account_id,  # CRITICAL: Same account only
            Bot.strategy_config.op('->>')('enable_bidirectional') == 'true'
        )
    )
    if exclude_bot_id:
        query = query.where(Bot.id != exclude_bot_id)

    result = await db.execute(query)
    bidirectional_bots = result.scalars().all()

    # Calculate total reserved BTC
    total_reserved = 0.0
    for bot in bidirectional_bots:
        bot_reserved = bot.get_total_reserved_btc(current_btc_price)
        total_reserved += bot_reserved
        logger.debug(
            f"Bot {bot.id} ({bot.name}) reserves {bot_reserved:.8f} BTC "
            f"(initial: {bot.reserved_btc_for_shorts:.8f})"
        )

    available = raw_btc_balance - total_reserved

    logger.info(
        f"BTC availability: {raw_btc_balance:.8f} raw - {total_reserved:.8f} reserved "
        f"= {available:.8f} available"
    )

    return max(0.0, available)


async def validate_bidirectional_budget(
    db: AsyncSession,
    bot: Bot,
    required_usd: float,
    required_btc: float,
    current_btc_price: float
) -> tuple[bool, str]:
    """
    Validate that sufficient USD and BTC are available for a bidirectional bot.

    Args:
        db: Database session
        bot: Bot instance being created/updated
        required_usd: USD needed for long side
        required_btc: BTC needed for short side
        current_btc_price: Current BTC/USD price

    Returns:
        (is_valid, error_message)
    """
    from app.services.exchange_service import get_exchange_client_for_account

    # Get exchange client for this bot's account
    try:
        exchange = await get_exchange_client_for_account(db, bot.account_id)
        if not exchange:
            return False, "No exchange client available for account"
    except Exception as e:
        return False, f"Failed to connect to exchange: {e}"

    # Get raw balances via the ABC per-currency balance methods. Never use
    # exchange.get_account(): every live client requires an account_id argument
    # there (and returns wallet details, not a currency map) — only the paper
    # client accepts a no-arg call, so that call always raised TypeError live.
    try:
        raw_usd = float(await exchange.get_usd_balance() or 0.0)
        for _stable_method in ("get_usdc_balance", "get_usdt_balance"):
            _stable_fn = getattr(exchange, _stable_method, None)
            if callable(_stable_fn):
                raw_usd += float(await _stable_fn() or 0.0)
        raw_btc = float(await exchange.get_btc_balance() or 0.0)
    except Exception as e:
        return False, f"Failed to fetch account balances: {e}"

    # Calculate available (excluding other bidirectional bots ON THIS ACCOUNT)
    # This ensures paper trading bots don't affect live trading and vice versa
    available_usd = await calculate_available_usd(
        db, raw_usd, current_btc_price,
        account_id=bot.account_id,  # CRITICAL: Filter by account
        exclude_bot_id=bot.id
    )
    available_btc = await calculate_available_btc(
        db, raw_btc, current_btc_price,
        account_id=bot.account_id,  # CRITICAL: Filter by account
        exclude_bot_id=bot.id
    )

    # Validate sufficiency
    if required_usd > available_usd:
        return False, (
            f"Insufficient USD for long side. "
            f"Need ${required_usd:.2f}, but only ${available_usd:.2f} available "
            f"(${raw_usd - available_usd:.2f} reserved by other bidirectional bots)"
        )

    if required_btc > available_btc:
        return False, (
            f"Insufficient BTC for short side. "
            f"Need {required_btc:.8f} BTC, but only {available_btc:.8f} BTC available "
            f"({raw_btc - available_btc:.8f} BTC reserved by other bidirectional bots)"
        )

    return True, ""
