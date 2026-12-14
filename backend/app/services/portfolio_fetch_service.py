"""
Per-exchange portfolio fetchers — Coinbase CEX, DEX wallets, generic CEX, paper accounts.
"""

import asyncio
import copy
import functools
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.exceptions import ExchangeUnavailableError
from app.cache import api_cache, portfolio_cache
from app.models import Account, Bot, Position
from app.services.dex_wallet_service import dex_wallet_service
from app.services.paper_valuation_service import build_paper_holdings_and_totals
from app.services.portfolio_service import _query_closed_pnl
from app.services.portfolio_calculations import (
    BalanceBreakdownParams,
    _apply_asset_pnl_to_holdings,
    _build_portfolio_holdings,
    _compute_balance_breakdown,
    _compute_position_pnl,
)
from app.utils.swr_cache import swr_get, swr_peek

logger = logging.getLogger(__name__)

# DEX portfolio result cache (balances and prices on a wallet move slowly; a live
# read costs 10-38 s). Fresh values are served as-is; for DEX_PORTFOLIO_STALE_SECONDS
# after that the last good value is served while ONE background refresh runs.
DEX_PORTFOLIO_FRESH_SECONDS = 45
DEX_PORTFOLIO_STALE_SECONDS = 600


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


@dataclass(frozen=True)
class _DexLive:
    """What one live DEX read produced; this (not the account-specific response) is cached."""

    formatted: dict
    native_balance: float
    timings: dict


def _dex_cache_key(account_id: int, chain_id: int, wallet_address: str, rpc_url: Optional[str]) -> str:
    """Cache key for one account's DEX portfolio.

    Scoped to the account (rule 12) and to everything that changes what is read, so
    editing the wallet, chain or RPC misses the old entry. The RPC URL can embed a
    provider API key, so only a hash of it goes into the key.
    """
    rpc_fingerprint = hashlib.sha256((rpc_url or "").encode()).hexdigest()[:16]
    return f"portfolio_dex:{account_id}:{chain_id}:{(wallet_address or '').lower()}:{rpc_fingerprint}"


def _log_dex_timing(account_id: int, cache: str, total_ms: int, timings: Optional[dict] = None) -> None:
    """One structured INFO line per DEX portfolio request (never wallet, RPC URL or keys)."""
    parts = [f"account_id={account_id}", f"cache={cache}", f"total_ms={total_ms}"]
    if timings:
        parts.extend(f"{name}={value}" for name, value in timings.items())
    logger.info("dex_portfolio_timing %s", " ".join(parts))


async def _resolve_dex_price_client(user_id: int, db: AsyncSession, get_coinbase_for_account_func):
    """Build the Coinbase client used for ETH/BTC prices from the user's CEX account.

    Runs on the request's own session BEFORE any (possibly background) live read, so
    the cached fetch never holds the request session. Return the client and lookup
    success separately so a temporary failure cannot poison the cache.
    """
    try:
        cex_result = await db.execute(
            select(Account).where(
                Account.user_id == user_id,
                Account.type == "cex",
                Account.is_active.is_(True)
            ).order_by(Account.is_default.desc(), Account.created_at)
            .limit(1)
        )
        cex_account = cex_result.scalar_one_or_none()
        if cex_account and cex_account.api_key_name and cex_account.api_private_key:
            client = await get_coinbase_for_account_func(cex_account)
            return client, client is not None
        logger.warning(
            "DEX portfolio: no CEX account with credentials for price data; reporting prices as unavailable (0)"
        )
    except Exception:
        logger.warning("DEX portfolio: price fetch failed; reporting prices as unavailable (0)", exc_info=True)
        return None, False
    return None, True  # No configured price source is a valid wallet-only read.


async def _fetch_dex_reference_prices(coinbase) -> tuple:
    """ETH/USD and BTC/USD for valuations; (0.0, 0.0) when unavailable.

    No live price source means surface missing data as zero-valued rather than a stale
    hardcoded guess that silently misvalues the portfolio (rule 13 spirit).
    """
    if coinbase is None:
        return 0.0, 0.0
    try:
        eth_usd_price = await coinbase.get_current_price("ETH-USD")
        btc_usd_price = await coinbase.get_btc_usd_price()
        return eth_usd_price, btc_usd_price
    except Exception:
        logger.warning("DEX portfolio: price fetch failed; reporting prices as unavailable (0)", exc_info=True)
        return 0.0, 0.0


async def _fetch_dex_portfolio_live(
    reason: str,
    *,
    account_id: int,
    chain_id: int,
    wallet_address: str,
    rpc_url: Optional[str],
    coinbase,
    client_lookup_ok: bool,
) -> tuple:
    """One uncached read of a DEX wallet: prices, balances, valuation. Takes primitives only
    (never the request session) because the shared fetch can outlive the request."""

    def _ms(start: float, end: float) -> int:
        return int((end - start) * 1000)

    t0 = time.perf_counter()
    eth_usd_price, btc_usd_price = await _fetch_dex_reference_prices(coinbase)
    t1 = time.perf_counter()

    portfolio = await dex_wallet_service.get_wallet_portfolio(
        chain_id=chain_id,
        wallet_address=wallet_address,
        rpc_url=rpc_url,
        include_tokens=True,
    )
    t2 = time.perf_counter()

    if portfolio.error:
        logger.warning(f"Error fetching DEX portfolio: {portfolio.error}")

    # Format for API response (includes CoinGecko price fetching)
    formatted = await dex_wallet_service.format_portfolio_for_api(
        portfolio,
        eth_usd_price=eth_usd_price,
        btc_usd_price=btc_usd_price,
    )
    t3 = time.perf_counter()

    timings = {
        "coinbase_ms": _ms(t0, t1),
        "balance_ms": _ms(t1, t2),
        "price_ms": _ms(t2, t3),
        "tokens": len(portfolio.token_balances),
    }
    if reason == "refresh":
        # No request is waiting on a background refresh, so it logs its own line.
        _log_dex_timing(account_id, "refresh", _ms(t0, t3), timings)
    live = _DexLive(formatted=formatted, native_balance=float(portfolio.native_balance), timings=timings)
    # A wallet read that reported an error is returned to a waiting caller (as before)
    # but never cached and never replaces a last good value.
    prices_ok = client_lookup_ok and (coinbase is None or (eth_usd_price > 0 and btc_usd_price > 0))
    return live, prices_ok and not portfolio.error


def _build_dex_response(account: Account, live: _DexLive) -> dict:
    """Per-request response: the cached read plus this account's own name/PnL placeholders."""
    formatted = copy.deepcopy(live.formatted)
    formatted["account_id"] = account.id
    formatted["account_name"] = account.name
    formatted["account_type"] = "dex"
    formatted["pnl"] = {
        "today": {"usd": 0.0, "btc": 0.0, "eth": 0.0},
        "all_time": {"usd": 0.0, "btc": 0.0, "eth": 0.0},
    }
    formatted["balance_breakdown"] = {
        "eth": {
            "total": live.native_balance,
            "reserved_by_bots": 0.0,
            "in_open_positions": 0.0,
            "free": live.native_balance,
        }
    }
    return formatted


async def get_dex_portfolio(
    account: Account,
    db: AsyncSession,
    get_coinbase_for_account_func,
) -> dict:
    """
    Get portfolio for a DEX (wallet) account.

    A live read takes 10-38 s, so results are cached per account with single-flight
    and stale-while-revalidate (see app.utils.swr_cache): concurrent cold callers
    share one read, and a stale value is served at once while one background refresh
    runs. A failed refresh keeps the last good value; errors are never cached.

    Args:
        account: The DEX account to get portfolio for
        db: Database session
        get_coinbase_for_account_func: Function to create a Coinbase client for an account

    Returns:
        Dict with portfolio data including holdings and balances
    """
    started = time.perf_counter()
    account_id = account.id
    key = _dex_cache_key(account_id, account.chain_id or 1, account.wallet_address or "", account.rpc_url)

    live, state = await swr_peek(key)
    if state == "fresh":
        status = "hit"
    else:
        # A live read is needed (cold) or wanted (stale): resolve what it needs from
        # the request session now, then let the read run without it.
        coinbase, client_lookup_ok = await _resolve_dex_price_client(
            account.user_id, db, get_coinbase_for_account_func
        )
        fetch = functools.partial(
            _fetch_dex_portfolio_live,
            account_id=account_id,
            chain_id=account.chain_id or 1,
            wallet_address=account.wallet_address or "",
            rpc_url=account.rpc_url,
            coinbase=coinbase,
            client_lookup_ok=client_lookup_ok,
        )
        live, status = await swr_get(
            key, fetch,
            fresh_seconds=DEX_PORTFOLIO_FRESH_SECONDS,
            stale_seconds=DEX_PORTFOLIO_STALE_SECONDS,
            label=f"dex_portfolio account_id={account_id}",
        )

    _log_dex_timing(
        account_id, status, int((time.perf_counter() - started) * 1000),
        live.timings if status == "miss" else None,
    )
    return _build_dex_response(account, live)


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


async def _get_paper_portfolio(client) -> dict:
    """Build portfolio data for a paper trading account.

    Delegates to the shared bounded-concurrency valuation path
    (paper_valuation_service.build_paper_holdings_and_totals) instead of
    re-pricing every balance with its own serial per-currency fetch.
    Regression: this used to try a COIN-BTC then COIN-USD lookup, one at a
    time, for every currency the account had ever held — confirmed live on
    fedora.local at 155s for a demo account with 267 distinct balances.
    """
    result = await build_paper_holdings_and_totals(client.account)
    result["is_paper_trading"] = True
    return result
