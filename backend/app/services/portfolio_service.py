"""
Portfolio Service

Provides portfolio calculation functions for CEX and DEX accounts,
balance retrieval, and portfolio conversion orchestration.
"""

import logging
from app.utils.timeutil import utcnow
from typing import Optional

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ExchangeUnavailableError

from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.encryption import decrypt_value, is_encrypted
from app.exchange_clients.factory import create_exchange_client, ExchangeClientConfig, CoinbaseCredentials
from app.models import Account, Position
from app.services.portfolio_calculations import aggregate_pnl_rows

logger = logging.getLogger(__name__)


async def _query_closed_pnl(db: AsyncSession, account_ids) -> tuple:
    """Aggregate realized PnL (all-time + today) for the given account id(s).

    Sums ``profit_quote`` in SQL grouped by ``product_id``, so the result set is
    one row per distinct trading pair — not one row per closed position. This
    bounds the work by the (small) number of pairs an account trades instead of
    its entire, ever-growing trade history, which previously had to be loaded
    into memory and summed on every portfolio fetch.
    """
    zero = ({"usd": 0.0, "btc": 0.0, "usdc": 0.0}, {"usd": 0.0, "btc": 0.0, "usdc": 0.0})
    if not account_ids:
        return zero

    start_of_today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    today_sum = func.sum(
        case((Position.closed_at >= start_of_today, Position.profit_quote), else_=0.0)
    )
    query = (
        select(Position.product_id, func.sum(Position.profit_quote), today_sum)
        .where(
            Position.status == "closed",
            Position.account_id.in_(account_ids),
            Position.profit_quote.isnot(None),
        )
        .group_by(Position.product_id)
    )
    rows = (await db.execute(query)).all()
    return aggregate_pnl_rows(rows)


async def get_user_paper_account(db: AsyncSession, user_id: int) -> Optional[Account]:
    """Get user's paper trading account if they have no live CEX account."""
    live_result = await db.execute(
        select(Account).where(
            Account.user_id == user_id,
            Account.type == "cex",
            Account.is_active.is_(True),
            Account.is_paper_trading.is_not(True)
        ).limit(1)
    )
    if live_result.scalar_one_or_none():
        return None

    paper_result = await db.execute(
        select(Account).where(
            Account.user_id == user_id,
            Account.is_paper_trading.is_(True),
            Account.is_active.is_(True),
        ).limit(1)
    )
    return paper_result.scalar_one_or_none()


async def get_coinbase_from_db(db: AsyncSession, user_id: int) -> CoinbaseClient:
    """Primary/default live CEX client for a user (legacy helper).

    **Do not use for account-specific work.** Prefer
    ``get_exchange_client_for_account(db, account.id)`` or
    ``get_coinbase_for_account(account)`` whenever an Account is already known.
    This returns only the user's default (or first) live CEX account and will
    silently wrong-foot multi-account flows if misused.
    """
    logger.debug(
        "get_coinbase_from_db: primary CEX only for user_id=%s "
        "(prefer get_exchange_client_for_account when account is known)",
        user_id,
    )
    query = select(Account).where(
        Account.type == "cex",
        Account.is_active.is_(True),
        Account.is_paper_trading.is_not(True)
    )
    if user_id:
        query = query.where(Account.user_id == user_id)
    query = query.order_by(Account.is_default.desc(), Account.created_at).limit(1)
    result = await db.execute(query)
    account = result.scalar_one_or_none()

    if not account:
        raise ExchangeUnavailableError(
            "No Coinbase account configured. Please add your API credentials in Settings."
        )

    if not account.api_key_name or not account.api_private_key:
        raise ExchangeUnavailableError(
            "Coinbase account missing API credentials. Please update in Settings."
        )

    private_key = account.api_private_key
    if is_encrypted(private_key):
        private_key = decrypt_value(private_key)

    client = create_exchange_client(ExchangeClientConfig(
        exchange_type="cex",
        coinbase=CoinbaseCredentials(
            key_name=account.api_key_name,
            private_key=private_key,
            # Scope the client to this account so calculate_market_budget()
            # filters open positions to this account's bots and uses an
            # account-isolated cache key. Without it the budget/soft-ceiling
            # math sums USD-quoted positions across ALL accounts and users.
            account_id=account.id,
        ),
    ))

    if not client:
        raise ExchangeUnavailableError(
            "Failed to create Coinbase client. Please check your API credentials."
        )

    return client


def available_from_wallet(balance: float, reserved_in_pending_orders: float) -> float:
    """Authoritative 'available to deploy' for a quote currency held in the wallet.

    Available = live wallet balance minus only what's earmarked for UNFILLED orders.
    Open positions are deliberately NOT subtracted: when a position buys its coin the
    quote is spent OUT of the wallet immediately, so the live ``balance`` already
    reflects that — subtracting the position's spend again would double-count it (the
    bug behind the Overall-stats panel showing less available USD than the wallet
    actually holds). Pending limit BUYs, by contrast, still sit in the wallet but are
    committed, so they ARE subtracted. Floored at zero.
    """
    return max(0.0, balance - reserved_in_pending_orders)
