"""
Portfolio Service

Provides portfolio calculation functions for CEX and DEX accounts,
balance retrieval, and portfolio conversion orchestration.
"""

import asyncio
import logging
from app.utils.timeutil import utcnow
from typing import Optional

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ExchangeUnavailableError, NotFoundError

from app.cache import api_cache, portfolio_cache
from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.encryption import decrypt_value, is_encrypted
from app.exchange_clients.factory import create_exchange_client, ExchangeClientConfig, CoinbaseCredentials
from app.models import Account, Bot, PendingOrder, Position, User
from app.services.account.account_access import (
    accessible_accounts_filter,
    owned_account_ids,
)
from app.services.dex_wallet_service import dex_wallet_service
from app.services.exchange_service import get_exchange_client_for_account
from app.services.portfolio_calculations import (
    BalanceBreakdownParams,
    _apply_asset_pnl_to_holdings,
    _build_portfolio_holdings,
    _compute_balance_breakdown,
    _compute_position_pnl,
    aggregate_pnl_rows,
    compute_untracked_usd,
)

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


async def get_cex_portfolio(
    account: Account,
    db: AsyncSession,
    get_coinbase_for_account_func,
    force_fresh: bool = False,
    include_details: bool = True,
) -> dict:
    """
    Get portfolio for a CEX (Coinbase) account.

    Uses Coinbase's portfolio breakdown which returns USD values for every
    position in a single API call — no individual price fetches needed.
    """
    cache_key = f"portfolio_acct_{account.id}"

    if not force_fresh:
        # Check in-memory cache first (25s TTL — expires before 30s frontend poll)
        cached = await api_cache.get(cache_key)
        if cached is not None:
            logger.debug(f"Using cached portfolio response for account {account.id}")
            return cached

        # Check persistent cache (survives restarts). Keyed by account.id — a
        # user owns multiple accounts, so keying by user_id would let one
        # account's portfolio overwrite/serve another's.
        persistent = await portfolio_cache.get(f"acct_{account.id}")
        if persistent is not None:
            await api_cache.set(cache_key, persistent, 25)
            logger.info(f"Serving persistent portfolio cache for account {account.id}")
            return persistent

    coinbase = await get_coinbase_for_account_func(account)

    # Single API call: breakdown has USD values for every position
    breakdown = await coinbase.get_portfolio_breakdown()
    spot_positions = breakdown.get("spot_positions", [])

    # Get BTC/USD price for BTC value column (uses cache, very fast)
    btc_usd_price = await coinbase.get_btc_usd_price()

    if not include_details:
        (_, total_usd_value, total_btc_value, _, _, _, _) = _build_portfolio_holdings(
            spot_positions,
            btc_usd_price,
            [],
        )
        result = {
            "total_usd_value": total_usd_value,
            "total_btc_value": total_btc_value,
            "btc_usd_price": btc_usd_price,
            "account_id": account.id,
            "account_name": account.name,
            "account_type": "cex",
            "is_dex": False,
            "holdings": [],
            "holdings_count": 0,
        }
        return result

    # Get open positions for this account (needed for "in deals" amounts)
    positions_query = select(Position).where(
        Position.status == "open",
        Position.account_id == account.id
    )
    positions_result = await db.execute(positions_query)
    open_positions = positions_result.scalars().all()

    # Build portfolio holdings from breakdown data
    (
        portfolio_holdings, total_usd_value, total_btc_value,
        actual_usd_balance, actual_usdc_balance, actual_btc_balance,
        breakdown_prices,
    ) = _build_portfolio_holdings(spot_positions, btc_usd_price, open_positions)

    # Compute unrealized PnL and apply to holdings
    asset_pnl = _compute_position_pnl(open_positions, breakdown_prices, btc_usd_price)
    _apply_asset_pnl_to_holdings(portfolio_holdings, asset_pnl)

    portfolio_holdings.sort(key=lambda x: x["usd_value"], reverse=True)

    # Get balance breakdown for this account's bots (strictly scoped)
    bots_query = select(Bot).where(Bot.account_id == account.id)
    bots_result = await db.execute(bots_query)
    account_bots = bots_result.scalars().all()

    total_reserved_btc = sum(bot.reserved_btc_balance for bot in account_bots)
    total_reserved_usd = sum(bot.reserved_usd_balance for bot in account_bots)

    balance_breakdown = _compute_balance_breakdown(BalanceBreakdownParams(
        account_bots=account_bots, open_positions=open_positions,
        actual_btc=actual_btc_balance, actual_usd=actual_usd_balance,
        actual_usdc=actual_usdc_balance, total_reserved_btc=total_reserved_btc,
        total_reserved_usd=total_reserved_usd,
        breakdown_prices=breakdown_prices, btc_usd_price=btc_usd_price,
    ))

    # Calculate realized PnL (strictly scoped to this account)
    pnl_all_time, pnl_today = await _query_closed_pnl(db, [account.id])

    result = {
        "total_usd_value": total_usd_value,
        "total_btc_value": total_btc_value,
        "btc_usd_price": btc_usd_price,
        "holdings": portfolio_holdings,
        "holdings_count": len(portfolio_holdings),
        "balance_breakdown": balance_breakdown,
        "pnl": {
            "today": pnl_today,
            "all_time": pnl_all_time,
        },
        "account_id": account.id,
        "account_name": account.name,
        "account_type": "cex",
        "is_dex": False,
    }

    # Cache in-memory (25s — expires before 30s frontend poll) and persist to disk
    await api_cache.set(cache_key, result, 25)
    await portfolio_cache.save(f"acct_{account.id}", result)  # account-scoped, not user-scoped
    return result


async def get_dex_portfolio(
    account: Account,
    db: AsyncSession,
    get_coinbase_for_account_func,
) -> dict:
    """
    Get portfolio for a DEX (wallet) account.

    Args:
        account: The DEX account to get portfolio for
        db: Database session
        get_coinbase_for_account_func: Function to create a Coinbase client for an account

    Returns:
        Dict with portfolio data including holdings and balances
    """
    # Get ETH/USD price for valuations (from same user's CEX account or fallback)
    try:
        # Find a CEX account belonging to the same user for price data
        cex_result = await db.execute(
            select(Account).where(
                Account.user_id == account.user_id,
                Account.type == "cex",
                Account.is_active.is_(True)
            ).order_by(Account.is_default.desc(), Account.created_at)
            .limit(1)
        )
        cex_account = cex_result.scalar_one_or_none()

        if cex_account and cex_account.api_key_name and cex_account.api_private_key:
            coinbase = await get_coinbase_for_account_func(cex_account)
            eth_usd_price = await coinbase.get_current_price("ETH-USD")
            btc_usd_price = await coinbase.get_btc_usd_price()
        else:
            raise ValueError("No CEX account available for price data")
    except Exception:
        # Fallback prices if Coinbase is not available
        # No live price source — surface missing data as zero-valued rather than a stale
        # hardcoded guess that silently misvalues the portfolio (rule 13 spirit).
        logger.warning("DEX portfolio: price fetch failed; reporting prices as unavailable (0)", exc_info=True)
        eth_usd_price = 0.0
        btc_usd_price = 0.0

    # Fetch wallet portfolio from blockchain
    portfolio = await dex_wallet_service.get_wallet_portfolio(
        chain_id=account.chain_id or 1,
        wallet_address=account.wallet_address or "",
        rpc_url=account.rpc_url,
        include_tokens=True,
    )

    if portfolio.error:
        logger.warning(f"Error fetching DEX portfolio: {portfolio.error}")

    # Format for API response (includes CoinGecko price fetching)
    formatted = await dex_wallet_service.format_portfolio_for_api(
        portfolio,
        eth_usd_price=eth_usd_price,
        btc_usd_price=btc_usd_price,
    )

    # Add account info and PnL placeholders
    formatted["account_id"] = account.id
    formatted["account_name"] = account.name
    formatted["account_type"] = "dex"
    formatted["pnl"] = {
        "today": {"usd": 0.0, "btc": 0.0, "eth": 0.0},
        "all_time": {"usd": 0.0, "btc": 0.0, "eth": 0.0},
    }
    formatted["balance_breakdown"] = {
        "eth": {
            "total": float(portfolio.native_balance),
            "reserved_by_bots": 0.0,
            "in_open_positions": 0.0,
            "free": float(portfolio.native_balance),
        }
    }

    return formatted


async def get_generic_cex_portfolio(
    account: Account,
    db: AsyncSession,
) -> dict:
    """
    Build a portfolio view for non-Coinbase CEX accounts (ByBit, MT5).

    Uses the exchange adapter's get_accounts() for balances and
    the database for position-level P&L.
    """
    from app.services.exchange_service import get_exchange_client_for_account

    exchange = await get_exchange_client_for_account(db, account.id)
    if not exchange:
        raise ExchangeUnavailableError(
            "Could not connect to exchange. Check API credentials."
        )

    # Get balances from the exchange
    try:
        coin_accounts = await exchange.get_accounts()
    except Exception as e:
        logger.error(f"Failed to fetch balances for account {account.id}: {e}")
        raise ExchangeUnavailableError(
            "Failed to fetch balances from exchange."
        )

    # Get BTC/USD price for valuations
    try:
        btc_usd_price = await exchange.get_btc_usd_price()
    except Exception:
        logger.warning("get_generic_cex_portfolio: BTC/USD price fetch failed; reporting as unavailable (0)",
                       exc_info=True)
        btc_usd_price = 0.0  # no live price source — surface as missing, not a stale guess

    # Build holdings from coin balances
    portfolio_holdings = []
    total_usd_value = 0.0
    total_btc_value = 0.0

    # Pre-fetch USD prices for every non-stable, non-BTC holding concurrently —
    # was a serial get_current_price per altcoin (N exchange round-trips).
    priced_currencies = sorted({
        coin_acct.get("currency", "")
        for coin_acct in coin_accounts
        if coin_acct.get("currency", "") not in ("USD", "USDC", "USDT", "BTC")
        and coin_acct.get("currency", "")
        and (float(coin_acct.get("available_balance", {}).get("value", "0"))
             + float(coin_acct.get("hold", {}).get("value", "0"))) >= 0.000001
    })

    async def _price_for(currency: str):
        try:
            return currency, await exchange.get_current_price(f"{currency}-USD")
        except Exception:
            return currency, None  # unpriceable — skipped below

    altcoin_prices = dict(await asyncio.gather(*[_price_for(c) for c in priced_currencies]))

    for coin_acct in coin_accounts:
        currency = coin_acct.get("currency", "")
        avail_val = coin_acct.get("available_balance", {}).get("value", "0")
        hold_val = coin_acct.get("hold", {}).get("value", "0")
        available = float(avail_val)
        hold = float(hold_val)
        total_balance = available + hold

        if total_balance < 0.000001:
            continue

        # Calculate USD value
        usd_value = 0.0
        btc_value = 0.0
        current_price_usd = 0.0

        if currency in ("USD", "USDC", "USDT"):
            usd_value = total_balance
            btc_value = total_balance / btc_usd_price if btc_usd_price > 0 else 0
            current_price_usd = 1.0
        elif currency == "BTC":
            usd_value = total_balance * btc_usd_price
            btc_value = total_balance
            current_price_usd = btc_usd_price
        else:
            # Use the concurrently pre-fetched price; skip coins we can't price.
            price = altcoin_prices.get(currency)
            if price and price > 0:
                current_price_usd = price
                usd_value = total_balance * price
                btc_value = usd_value / btc_usd_price if btc_usd_price > 0 else 0
            else:
                continue

        if usd_value < 0.01:
            continue

        total_usd_value += usd_value
        total_btc_value += btc_value

        portfolio_holdings.append({
            "asset": currency,
            "total_balance": total_balance,
            "available": available,
            "hold": hold,
            "current_price_usd": current_price_usd,
            "usd_value": usd_value,
            "btc_value": btc_value,
            "percentage": 0.0,
            "unrealized_pnl_usd": 0.0,
            "unrealized_pnl_percentage": 0.0,
        })

    # Also include equity from exchange if available (unrealized PnL)
    try:
        equity = await exchange.get_equity()
        if equity > total_usd_value:
            unrealized = equity - total_usd_value
            total_usd_value = equity
            total_btc_value = equity / btc_usd_price if btc_usd_price > 0 else 0
            if portfolio_holdings:
                portfolio_holdings[0]["unrealized_pnl_usd"] = unrealized
    except (AttributeError, NotImplementedError):
        pass  # not all adapters have get_equity
    except Exception as e:
        # An adapter that HAS get_equity failing is a real valuation problem
        logger.warning(f"get_equity failed for account {account.id}: {e}")

    # Calculate percentages
    for holding in portfolio_holdings:
        if total_usd_value > 0:
            holding["percentage"] = (holding["usd_value"] / total_usd_value) * 100

    portfolio_holdings.sort(key=lambda x: x["usd_value"], reverse=True)

    # Get open positions for this account (strictly scoped). Closed-position P&L
    # is computed via a bounded SQL aggregate below — never load the full,
    # ever-growing closed history into memory.
    positions_q = select(Position).where(
        Position.status == "open",
        Position.account_id == account.id,
    )
    open_result = await db.execute(positions_q)
    open_positions = open_result.scalars().all()

    # Tally in-positions value
    total_in_positions_usd = 0.0
    total_in_positions_btc = 0.0
    for pos in open_positions:
        quote = pos.get_quote_currency()
        if quote in ("USD", "USDC", "USDT"):
            total_in_positions_usd += pos.total_quote_spent
        else:
            total_in_positions_btc += pos.total_quote_spent

    # Realized P&L via a bounded SQL aggregate (one row per pair, not per closed
    # position) — same source of truth the Coinbase path uses.
    pnl_all_time, pnl_today = await _query_closed_pnl(db, [account.id])

    # Bot reservations
    bots_q = select(Bot).where(Bot.account_id == account.id)
    bots_result = await db.execute(bots_q)
    account_bots = bots_result.scalars().all()
    total_reserved_btc = sum(b.reserved_btc_balance for b in account_bots)
    total_reserved_usd = sum(b.reserved_usd_balance for b in account_bots)

    return {
        "total_usd_value": total_usd_value,
        "total_btc_value": total_btc_value,
        "btc_usd_price": btc_usd_price,
        "holdings": portfolio_holdings,
        "holdings_count": len(portfolio_holdings),
        "balance_breakdown": {
            "btc": {
                "total": total_btc_value,
                "reserved_by_bots": total_reserved_btc,
                "in_open_positions": total_in_positions_btc,
                "free": max(0.0, total_btc_value - total_reserved_btc - total_in_positions_btc),
            },
            "usd": {
                "total": total_usd_value,
                "reserved_by_bots": total_reserved_usd,
                "in_open_positions": total_in_positions_usd,
                "free": max(0.0, total_usd_value - total_reserved_usd - total_in_positions_usd),
            },
            "usdc": {
                "total": 0.0,
                "reserved_by_bots": 0.0,
                "in_open_positions": 0.0,
                "free": 0.0,
            },
        },
        "pnl": {
            "today": pnl_today,
            "all_time": pnl_all_time,
        },
        "account_id": account.id,
        "account_name": account.name,
        "account_type": "cex",
        "is_dex": False,
    }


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


async def get_account_balances(
    db: AsyncSession, current_user: User, account_id: int = None,
) -> dict:
    """
    Get account balances with capital reservation tracking.

    Returns balances from exchange, reserved capital in open positions
    and pending orders, and available balance for new bots.
    """
    import json

    if account_id:
        # Pinned: any accessible account (spouse viewing shared account OK)
        account_result = await db.execute(
            select(Account).where(Account.id == account_id, accessible_accounts_filter(current_user.id))
        )
        account = account_result.scalar_one_or_none()
        if not account:
            raise NotFoundError("Account not found")
    else:
        # Default = owned CEX only (never a membership-shared account)
        account_result = await db.execute(
            select(Account).where(
                Account.user_id == current_user.id,
                Account.type == "cex",
                Account.is_active.is_(True),
            ).order_by(Account.is_default.desc(), Account.created_at)
            .limit(1)
        )
        account = account_result.scalar_one_or_none()
        if not account:
            raise NotFoundError("No active account found")

    if account.is_paper_trading:
        if account.paper_balances:
            balances = json.loads(account.paper_balances)
        else:
            balances = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}

        btc_balance = balances.get("BTC", 0.0)
        eth_balance = balances.get("ETH", 0.0)
        usd_balance = balances.get("USD", 0.0)
        usdc_balance = balances.get("USDC", 0.0)
        usdt_balance = balances.get("USDT", 0.0)

        from app.coinbase_api.public_market_data import (
            get_btc_usd_price as get_public_btc_price,
            get_current_price as get_public_price,
        )
        current_price = await get_public_price("ETH-BTC")
        btc_usd_price = await get_public_btc_price()
    else:
        # MUST use THIS account's client — never the user's default CEX.
        # get_coinbase_from_db(user_id) returns the first/default account and
        # would pair the wrong wallet with this account's reserved positions.
        coinbase = await get_exchange_client_for_account(db, account.id)
        if coinbase is None:
            raise ExchangeUnavailableError(
                f"No exchange client for account {account.id}"
            )
        # Independent balance/price reads — fan out to cut ~7 serial RTTs to ~1.
        (
            btc_balance,
            eth_balance,
            usd_balance,
            usdc_balance,
            usdt_balance,
            current_price,
            btc_usd_price,
        ) = await asyncio.gather(
            coinbase.get_btc_balance(),
            coinbase.get_eth_balance(),
            coinbase.get_usd_balance(),
            coinbase.get_usdc_balance(),
            coinbase.get_usdt_balance(),
            coinbase.get_current_price(),
            coinbase.get_btc_usd_price(),
        )

    # Reserved capital in open positions (by quote currency)
    positions_result = await db.execute(
        select(Position).where(
            Position.status == "open",
            Position.account_id == account.id
        )
    )
    open_positions = positions_result.scalars().all()

    reserved_in_positions = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}
    for pos in open_positions:
        if pos.product_id and "-" in pos.product_id:
            quote_currency = pos.product_id.split("-")[1]
            if quote_currency in reserved_in_positions and pos.total_quote_spent:
                reserved_in_positions[quote_currency] += pos.total_quote_spent

    # Reserved capital in pending orders
    bots_result = await db.execute(
        select(Bot).where(Bot.account_id == account.id)
    )
    account_bots = bots_result.scalars().all()
    bot_ids = [bot.id for bot in account_bots]

    if bot_ids:
        pending_result = await db.execute(
            select(PendingOrder).where(
                PendingOrder.status == "pending",
                PendingOrder.bot_id.in_(bot_ids)
            )
        )
        pending_orders = pending_result.scalars().all()
    else:
        pending_orders = []

    reserved_in_pending_orders = {"BTC": 0.0, "ETH": 0.0, "USD": 0.0, "USDC": 0.0, "USDT": 0.0}
    for order in pending_orders:
        if order.side == "BUY" and order.product_id and "-" in order.product_id:
            quote_currency = order.product_id.split("-")[1]
            if quote_currency in reserved_in_pending_orders and order.reserved_amount_quote:
                reserved_in_pending_orders[quote_currency] += order.reserved_amount_quote
        elif order.side == "SELL" and order.product_id and "-" in order.product_id:
            base_currency = order.product_id.split("-")[0]
            if base_currency in reserved_in_pending_orders and order.reserved_amount_base:
                reserved_in_pending_orders[base_currency] += order.reserved_amount_base

    # Available = wallet minus pending-order earmarks only. Open positions already
    # spent their quote out of the wallet, so they must NOT be subtracted again
    # (see available_from_wallet). reserved_in_positions is still returned below for
    # the informational "In Pos." column.
    available_btc = available_from_wallet(btc_balance, reserved_in_pending_orders["BTC"])
    available_eth = available_from_wallet(eth_balance, reserved_in_pending_orders["ETH"])
    available_usd = available_from_wallet(usd_balance, reserved_in_pending_orders["USD"])
    available_usdc = available_from_wallet(usdc_balance, reserved_in_pending_orders["USDC"])
    available_usdt = available_from_wallet(usdt_balance, reserved_in_pending_orders["USDT"])

    total_btc_value = btc_balance + (eth_balance * current_price)
    total_usd_value = (total_btc_value * btc_usd_price) + usd_balance + usdc_balance + usdt_balance

    # USD value of wallet coins not backed by an open position (and not already a
    # row in the Balances table). Surfacing this lets the panel reconcile —
    # otherwise Account Value silently exceeds cost-basis "In Pos." + Available.
    # Cache-only: never call get_cex_portfolio here (that was a nested exchange
    # pull on cold cache and undid the balance gather win). Missing cache → 0
    # with untracked_usd_available=False so the UI does not treat 0 as definitive.
    untracked_usd = 0.0
    untracked_usd_available = False
    if not account.is_paper_trading and account.type == "cex":
        try:
            portfolio = await api_cache.get(f"portfolio_acct_{account.id}")
            if portfolio is None:
                portfolio = await portfolio_cache.get(f"acct_{account.id}")
            if portfolio is not None:
                untracked_usd = compute_untracked_usd(portfolio.get("holdings", []))
                untracked_usd_available = True
        except Exception:
            logger.debug("untracked_usd computation failed", exc_info=True)

    return {
        "btc": btc_balance, "eth": eth_balance, "usd": usd_balance,
        "usdc": usdc_balance, "usdt": usdt_balance,
        "reserved_in_positions": reserved_in_positions,
        "reserved_in_pending_orders": reserved_in_pending_orders,
        "available_btc": available_btc, "available_eth": available_eth,
        "available_usd": available_usd, "available_usdc": available_usdc,
        "available_usdt": available_usdt,
        "eth_value_in_btc": eth_balance * current_price,
        "total_btc_value": total_btc_value,
        "current_eth_btc_price": current_price,
        "btc_usd_price": btc_usd_price,
        "total_usd_value": total_usd_value,
        "untracked_usd": untracked_usd,
        "untracked_usd_available": untracked_usd_available,
    }


async def _get_paper_portfolio(client, btc_usd_price: float) -> dict:
    """Build portfolio data for a paper trading account."""
    altcoin_btc_prices = {}
    for currency in client.balances:
        if currency in ("BTC", "USD", "USDC", "USDT"):
            continue
        try:
            price = await client.get_current_price(f"{currency}-BTC")
            if price is not None:
                altcoin_btc_prices[currency] = price
                continue
        except Exception:
            logger.debug("Paper portfolio: %s-BTC price lookup failed", currency, exc_info=True)
        try:
            usd_price = await client.get_current_price(f"{currency}-USD")
            if usd_price is not None and btc_usd_price > 0:
                altcoin_btc_prices[currency] = usd_price / btc_usd_price
                continue
        except Exception:
            logger.debug("Paper portfolio: %s-USD price lookup failed", currency, exc_info=True)
        altcoin_btc_prices[currency] = 0.0

    holdings = []
    total_btc = 0.0
    total_usd = 0.0
    for currency, balance in client.balances.items():
        if balance > 0:
            if currency == "BTC":
                btc_value = balance
                usd_value = balance * btc_usd_price
                price_usd = btc_usd_price
            elif currency in ("USD", "USDC", "USDT"):
                btc_value = balance / btc_usd_price if btc_usd_price > 0 else 0.0
                usd_value = balance
                price_usd = 1.0
            else:
                btc_price = altcoin_btc_prices.get(currency, 0.0)
                btc_value = balance * btc_price
                usd_value = btc_value * btc_usd_price
                price_usd = btc_price * btc_usd_price

            total_btc += btc_value
            total_usd += usd_value
            holdings.append({
                "asset": currency, "total_balance": balance,
                "available": balance, "hold": 0.0,
                "current_price_usd": price_usd, "usd_value": usd_value,
                "btc_value": btc_value, "percentage": 0.0,
            })

    for h in holdings:
        if total_usd > 0:
            h["percentage"] = (h["usd_value"] / total_usd) * 100

    return {
        "holdings": holdings, "holdings_count": len(holdings),
        "total_usd_value": total_usd, "total_btc_value": total_btc,
        "btc_usd_price": btc_usd_price, "is_paper_trading": True,
    }


def _merge_account_portfolios(parts: list) -> dict:
    """Merge per-account portfolio dicts into one user-level view.

    Holdings are summed by asset; totals and PnL are summed. Each part must
    already be account-scoped (from ``get_cex_portfolio`` / paper helpers).
    """
    by_asset: dict = {}
    total_usd = 0.0
    total_btc = 0.0
    btc_usd_price = 0.0
    pnl_today = {"usd": 0.0, "btc": 0.0, "usdc": 0.0}
    pnl_all = {"usd": 0.0, "btc": 0.0, "usdc": 0.0}
    account_ids: list = []

    for part in parts:
        aid = part.get("account_id")
        if aid is not None:
            account_ids.append(aid)
        total_usd += float(part.get("total_usd_value") or 0.0)
        total_btc += float(part.get("total_btc_value") or 0.0)
        if part.get("btc_usd_price"):
            btc_usd_price = float(part["btc_usd_price"])
        for side, dest in (
            ("today", pnl_today),
            ("all_time", pnl_all),
        ):
            src = (part.get("pnl") or {}).get(side) or {}
            for k in dest:
                dest[k] += float(src.get(k) or 0.0)
        for h in part.get("holdings") or []:
            asset = h.get("asset") or ""
            if not asset:
                continue
            if asset not in by_asset:
                by_asset[asset] = {
                    "asset": asset,
                    "total_balance": 0.0,
                    "available": 0.0,
                    "in_positions": 0.0,
                    "hold": 0.0,
                    "usd_value": 0.0,
                    "btc_value": 0.0,
                    "current_price_usd": float(h.get("current_price_usd") or 0.0),
                    "unrealized_pnl_usd": 0.0,
                    "unrealized_pnl_percentage": 0.0,
                    "percentage": 0.0,
                }
            row = by_asset[asset]
            for key in (
                "total_balance", "available", "in_positions", "hold",
                "usd_value", "btc_value", "unrealized_pnl_usd",
            ):
                # accept legacy "total" alias from partial fixtures
                src = h.get(key)
                if src is None and key == "total_balance":
                    src = h.get("total")
                row[key] = float(row.get(key) or 0.0) + float(src or 0.0)
            if h.get("current_price_usd"):
                row["current_price_usd"] = float(h["current_price_usd"])

    holdings = list(by_asset.values())
    for h in holdings:
        h["percentage"] = (h["usd_value"] / total_usd * 100.0) if total_usd > 0 else 0.0
        cost = float(h.get("usd_value") or 0.0) - float(h.get("unrealized_pnl_usd") or 0.0)
        if cost > 0 and h.get("unrealized_pnl_usd"):
            h["unrealized_pnl_percentage"] = (
                float(h["unrealized_pnl_usd"]) / cost * 100.0
            )
    holdings.sort(key=lambda x: x["usd_value"], reverse=True)

    return {
        "total_usd_value": total_usd,
        "total_btc_value": total_btc,
        "btc_usd_price": btc_usd_price,
        "holdings": holdings,
        "holdings_count": len(holdings),
        "pnl": {"today": pnl_today, "all_time": pnl_all},
        "scope": "owned_accounts",
        "account_ids": account_ids,
        "is_paper_trading": False,
    }


async def get_account_portfolio_data(
    db: AsyncSession, current_user: User, force_fresh: bool = False,
) -> dict:
    """User-level portfolio: merge **owned** live CEX accounts only.

    Shared memberships (spouse observe/manage) are access grants — they must
    not be summed into “my wealth.” Shared accounts are viewed on their own
    account page. Multi-account ownership under one user still merges.
    """
    from app.services.exchange_service import get_coinbase_for_account

    # Cache keyed by user_id — owned-only merge is personal wealth.
    cache_key = f"portfolio_user_{current_user.id}"

    if not force_fresh:
        cached = await api_cache.get(cache_key)
        if cached is not None:
            logger.debug("Using cached portfolio response")
            return cached

        persistent = await portfolio_cache.get(f"user_{current_user.id}")
        if persistent is not None:
            await api_cache.set(cache_key, persistent, 60)
            logger.info("Serving persistent portfolio cache while fresh data loads")
            return persistent

    # Owned accounts only — never membership-shared accounts
    owner_account_ids = await owned_account_ids(db, current_user.id)
    live_accounts: list = []
    paper_accounts: list = []
    if owner_account_ids:
        acc_result = await db.execute(
            select(Account).where(
                Account.id.in_(owner_account_ids),
                Account.is_active.is_(True),
            )
        )
        for acc in acc_result.scalars().all():
            if acc.is_paper_trading:
                paper_accounts.append(acc)
            elif acc.type == "cex":
                live_accounts.append(acc)

    # Paper-only users (no live CEX of their own)
    if not live_accounts:
        paper_account = paper_accounts[0] if paper_accounts else await get_user_paper_account(
            db, current_user.id,
        )
        if paper_account and paper_account.user_id == current_user.id:
            client = await get_exchange_client_for_account(db, paper_account.id)
            if client and hasattr(client, "balances"):
                btc_usd_price = 0.0
                try:
                    btc_usd_price = await client.get_btc_usd_price()
                except Exception:
                    logger.warning(
                        "Paper portfolio: BTC/USD price lookup failed", exc_info=True,
                    )
                result = await _get_paper_portfolio(client, btc_usd_price)
                result["scope"] = "paper_only"
                result["account_ids"] = [paper_account.id]
                await api_cache.set(cache_key, result, 60)
                await portfolio_cache.save(f"user_{current_user.id}", result)
                return result
        empty = {
            "holdings": [], "holdings_count": 0,
            "total_usd_value": 0, "total_btc_value": 0,
            "btc_usd_price": 0, "is_paper_trading": True,
            "scope": "empty", "account_ids": [],
        }
        return empty

    # Merge each owned live CEX account's own portfolio.
    # A=1: use the request session (no concurrency hazard).
    # A>1: isolated sessions per account so gather never shares AsyncSession.
    parts: list = []
    if len(live_accounts) == 1:
        acc = live_accounts[0]
        try:
            parts.append(await get_cex_portfolio(
                acc, db, get_coinbase_for_account, force_fresh=force_fresh,
            ))
        except Exception:
            logger.warning(
                "User portfolio: skip account %s (%s)", acc.id, acc.name, exc_info=True,
            )
    else:
        from app.database import async_session_maker

        async def _fetch_one(acc: Account):
            async with async_session_maker() as session:
                return await get_cex_portfolio(
                    acc, session, get_coinbase_for_account, force_fresh=force_fresh,
                )

        gathered = await asyncio.gather(
            *(_fetch_one(acc) for acc in live_accounts),
            return_exceptions=True,
        )
        for acc, part in zip(live_accounts, gathered):
            if isinstance(part, BaseException):
                logger.warning(
                    "User portfolio: skip account %s (%s): %s",
                    acc.id, acc.name, part, exc_info=part,
                )
            else:
                parts.append(part)

    if not parts:
        raise ExchangeUnavailableError(
            "No Coinbase portfolio data available for owned accounts."
        )

    result = _merge_account_portfolios(parts)
    # Balance breakdown: owned accounts only
    open_pos = (
        await db.execute(
            select(Position).where(
                Position.status == "open",
                Position.account_id.in_(owner_account_ids),
            )
        )
    ).scalars().all()
    all_bots = (
        await db.execute(
            select(Bot).where(Bot.account_id.in_(owner_account_ids))
        )
    ).scalars().all()
    actual_btc = sum(
        float(h.get("total_balance") or 0.0)
        for h in result["holdings"] if h.get("asset") == "BTC"
    )
    actual_usd = sum(
        float(h.get("total_balance") or 0.0)
        for h in result["holdings"] if h.get("asset") == "USD"
    )
    actual_usdc = sum(
        float(h.get("total_balance") or 0.0)
        for h in result["holdings"] if h.get("asset") == "USDC"
    )
    breakdown_prices = {
        h["asset"]: float(h.get("current_price_usd") or 0.0)
        for h in result["holdings"]
        if h.get("asset")
    }
    result["balance_breakdown"] = _compute_balance_breakdown(BalanceBreakdownParams(
        account_bots=list(all_bots),
        open_positions=list(open_pos),
        actual_btc=actual_btc,
        actual_usd=actual_usd,
        actual_usdc=actual_usdc,
        total_reserved_btc=sum(b.reserved_btc_balance or 0.0 for b in all_bots),
        total_reserved_usd=sum(b.reserved_usd_balance or 0.0 for b in all_bots),
        breakdown_prices=breakdown_prices,
        btc_usd_price=result["btc_usd_price"],
    ))

    logger.info(
        "Portfolio summary (owned merge): %s account(s) -> %s holdings ($%.2f total)",
        len(parts), result["holdings_count"], result["total_usd_value"],
    )

    await api_cache.set(cache_key, result, 60)
    await portfolio_cache.save(f"user_{current_user.id}", result)
    return result
