"""
Market data API routes

Handles market data endpoints:
- Current ticker/price for products
- Batch price fetching
- Historical candle data
- Product listings
"""

import asyncio
from app.utils.timeutil import utcnow
import logging
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.exceptions import AppError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import SimpleCache
from app.utils.candle_utils import fill_candle_gaps
from app.coinbase_api.public_endpoints import bulk_prices_for_products
from app.coinbase_api.public_request_health import CALLER_ROUTER, with_caller
from app.exchange_clients.coinbase_unified_client import CoinbaseClient
from app.config import settings
from app.constants import CANDLE_CACHE_TTL, CANDLE_CACHE_DEFAULT_TTL
from app.database import get_db
from app.market_stream.models import is_valid_product_id
from app.models import Account
from app.auth.dependencies import get_current_user
from app.services.exchange_service import get_exchange_client_for_account

logger = logging.getLogger(__name__)

# Tradeable quote currencies for product filtering (frozenset for O(1) lookup)
_TRADEABLE_QUOTES = frozenset({"USD", "USDC", "BTC", "USDT", "ETH"})

# /prices/batch is public: cap the per-product ticker fallback so one request can't
# fan out hundreds of exchange calls against the rate budget the trader shares.
MAX_BATCH_TICKER_FALLBACK = 20

# /prices/batch is public: cap the number of products accepted per request so an
# anonymous caller can't force parsing/allocation work with an arbitrarily long
# comma-separated string.
MAX_BATCH_PRODUCTS = 200

# Native Coinbase candle intervals (in seconds). Module-level so both the
# public route's input validation and the fetch logic share one source of truth.
NATIVE_CANDLE_INTERVALS = {
    "ONE_MINUTE": 60,
    "FIVE_MINUTE": 300,
    "FIFTEEN_MINUTE": 900,
    "THIRTY_MINUTE": 1800,
    "ONE_HOUR": 3600,
    "TWO_HOUR": 7200,
    "SIX_HOUR": 21600,
    "ONE_DAY": 86400,
}

# Synthetic intervals aggregated from native ones.
SYNTHETIC_CANDLE_INTERVALS = {
    "THREE_MINUTE": {"base": "ONE_MINUTE", "factor": 3},
    "TWO_DAY": {"base": "ONE_DAY", "factor": 2},
    "THREE_DAY": {"base": "ONE_DAY", "factor": 3},
    "ONE_WEEK": {"base": "ONE_DAY", "factor": 7},
    "TWO_WEEK": {"base": "ONE_DAY", "factor": 14},
    "ONE_MONTH": {"base": "ONE_DAY", "factor": 30},
}

_ALLOWED_CANDLE_GRANULARITIES = frozenset(NATIVE_CANDLE_INTERVALS) | frozenset(SYNTHETIC_CANDLE_INTERVALS)

# Cache for expensive market data (product listings don't change often)
_market_data_cache = SimpleCache()

# Cache for candle data (shared across all users — candles are public)
_candle_cache = SimpleCache()

router = APIRouter(prefix="/api", tags=["market_data"])


async def get_coinbase(db: AsyncSession = Depends(get_db)) -> CoinbaseClient:
    """
    Get Coinbase client for market data.

    Priority: system credentials > public API > user account fallback.
    Market data doesn't need user-specific credentials, so avoid
    using a random user's account (multi-user isolation).
    """
    # 1. Prefer system credentials (not tied to any user)
    if settings.coinbase_api_key and settings.coinbase_api_secret:
        return CoinbaseClient(
            api_key=settings.coinbase_api_key,
            api_secret=settings.coinbase_api_secret
        )

    # 2. Fall back to public (no-auth) API
    from app.coinbase_api.public_endpoints import PublicMarketDataClient
    return PublicMarketDataClient()


@router.get("/ticker/{product_id}")
@with_caller(CALLER_ROUTER)
async def get_ticker(product_id: str, coinbase: CoinbaseClient = Depends(get_coinbase)):
    """Get current ticker/price for a product"""
    if not is_valid_product_id(product_id):
        raise HTTPException(status_code=400, detail="Invalid product_id")
    try:
        # Use get_current_price() which properly calculates mid-price from best_bid/best_ask
        current_price = await coinbase.get_current_price(product_id)

        return {
            "product_id": product_id,
            "price": current_price,
            "time": utcnow().isoformat(),
        }
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/prices/batch")
@with_caller(CALLER_ROUTER)
async def get_prices_batch(products: str, coinbase: CoinbaseClient = Depends(get_coinbase)):
    """
    Get current prices for multiple products in a single request

    Args:
        products: Comma-separated list of product IDs (e.g., "ETH-BTC,AAVE-BTC,ALGO-BTC")

    Returns:
        Dict mapping product_id to price
    """
    try:
        product_list = list(dict.fromkeys(p.strip() for p in products.split(",") if p.strip()))

        if not product_list:
            raise HTTPException(status_code=400, detail="No products specified")

        if len(product_list) > MAX_BATCH_PRODUCTS:
            raise HTTPException(
                status_code=400,
                detail=f"Too many products requested (max {MAX_BATCH_PRODUCTS})",
            )

        invalid = [p for p in product_list if not is_valid_product_id(p)]
        if invalid:
            raise HTTPException(status_code=400, detail=f"Invalid product_id: {invalid[0]}")

        prices = await bulk_prices_for_products(product_list)
        missing_products = [p for p in product_list if p not in prices][:MAX_BATCH_TICKER_FALLBACK]

        # Fall back to per-product ticker calls only for products missing from
        # the bulk public list, keeping the common path to one cached API fetch.
        async def fetch_price(product_id: str):
            try:
                price = await coinbase.get_current_price(product_id)
                return (product_id, price)
            except Exception as e:
                logger.warning(f"Failed to fetch price for {product_id}: {e}")
                return (product_id, None)

        if missing_products:
            results = await asyncio.gather(*[fetch_price(p) for p in missing_products])
            prices.update({product_id: price for product_id, price in results if price is not None})

        return {
            "prices": prices,
            "time": utcnow().isoformat(),
        }
    except (HTTPException, AppError):
        raise
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


# Coinbase answers at most ~300 candles per request window (wider windows
# 400), so deep history pages backwards in <=300-candle windows.
_NATIVE_PAGE_SIZE = 300


async def _fetch_native_candles_paged(
    coinbase: CoinbaseClient,
    product_id: str,
    interval: str,
    seconds: int,
    end_time: int,
    limit: int,
) -> list:
    """Fetch up to `limit` candles ending at `end_time`, oldest-first returned.

    Walks backwards from `end_time` in <=300-candle windows sized to the
    candles still needed, stitching pages oldest-first and deduping
    boundary overlaps. A short page is a hole (no-trade gap), not the end
    of history, so the walk continues past it -- even an empty window is
    skipped rather than stopping the walk. Only the limit (or the page
    budget it implies) stops the walk. Returns ascending candles
    (exchange returns them newest-first).
    """
    pages = max(1, -(-limit // _NATIVE_PAGE_SIZE))
    stitched: list = []
    seen: set = set()
    end = end_time
    for _ in range(pages):
        # Ask only for what is still needed: a 50-candle ask must not
        # pull a 300-candle first window.
        window = min(_NATIVE_PAGE_SIZE, limit - len(stitched))
        start = end - seconds * window
        chunk = await coinbase.get_candles(
            product_id=product_id, start=start, end=end, granularity=interval
        )
        if not chunk:
            # Empty window: skip it and keep walking -- it may be a hole
            # with older history behind it. Progress is guaranteed: the
            # skipped window lies strictly behind the new end.
            end = start - seconds
            continue
        chunk = sorted(chunk, key=lambda c: int(c["start"]))
        fresh = [c for c in chunk if int(c["start"]) not in seen]
        for c in fresh:
            seen.add(int(c["start"]))
        stitched = fresh + stitched
        if len(stitched) >= limit:
            break
        # min() guards an exchange that ignores the window: end must move
        # strictly backwards every iteration so the walk always terminates.
        end = min(int(chunk[0]["start"]), end) - seconds
    return stitched[-limit:] if len(stitched) > limit else stitched


@router.get("/candles")
@with_caller(CALLER_ROUTER)
async def get_candles(
    product_id: str = "ETH-BTC",
    granularity: Optional[str] = None,
    limit: int = Query(300, ge=1, le=1000),
    coinbase: CoinbaseClient = Depends(get_coinbase),
):
    """
    Get historical candle data for charting

    Args:
        product_id: Trading pair (default: ETH-BTC)
        granularity: Candle interval - ONE_MINUTE, FIVE_MINUTE, FIFTEEN_MINUTE,
                     THIRTY_MINUTE, ONE_HOUR, TWO_HOUR, SIX_HOUR, ONE_DAY,
                     THREE_MINUTE*, TWO_DAY*, THREE_DAY*, ONE_WEEK*, TWO_WEEK*, ONE_MONTH*
                     (* = synthetic, aggregated from native intervals)
        limit: Number of candles to fetch (default: 300)
    """
    if not is_valid_product_id(product_id):
        raise HTTPException(status_code=400, detail="Invalid product_id")
    if granularity is not None and granularity not in _ALLOWED_CANDLE_GRANULARITIES:
        raise HTTPException(status_code=400, detail=f"Invalid granularity: {granularity}")

    try:
        interval = granularity or settings.candle_interval

        # Check cache first — candle data is public, shared across all users
        cache_key = f"candles:{product_id}:{interval}:{limit}"
        cached = await _candle_cache.get(cache_key)
        if cached is not None:
            return cached

        native_intervals = NATIVE_CANDLE_INTERVALS
        synthetic_intervals = SYNTHETIC_CANDLE_INTERVALS

        # Check if this is a synthetic interval
        if interval in synthetic_intervals:
            synth = synthetic_intervals[interval]
            base_interval = synth["base"]
            factor = synth["factor"]
            base_seconds = native_intervals[base_interval]

            # Coinbase max is ~300 candles per request
            # Cap synthetic candle count based on what we can fetch in one request
            max_base_candles = 300
            max_synthetic_candles = max_base_candles // factor
            effective_limit = min(limit, max_synthetic_candles)

            # Fetch base candles
            fetch_count = effective_limit * factor + factor
            end_time = int(time.time())
            start_time = end_time - (base_seconds * fetch_count)

            base_candles = await coinbase.get_candles(
                product_id=product_id, start=start_time, end=end_time, granularity=base_interval
            )

            # Sort chronologically for aggregation
            base_candles = list(reversed(base_candles))

            # Fill quiet-minute holes first so short chunks are not dropped
            # below (Coinbase omits buckets with no trades).
            base_candles = fill_candle_gaps(base_candles, base_seconds, fetch_count)

            # Aggregate candles
            aggregated = []
            for i in range(0, len(base_candles) - factor + 1, factor):
                chunk = base_candles[i:i + factor]
                if len(chunk) == factor:
                    aggregated.append({
                        "time": int(chunk[0]["start"]),
                        "open": float(chunk[0]["open"]),
                        "high": max(float(c["high"]) for c in chunk),
                        "low": min(float(c["low"]) for c in chunk),
                        "close": float(chunk[-1]["close"]),
                        "volume": sum(float(c["volume"]) for c in chunk),
                    })

            # Return only the effective limit
            formatted_candles = aggregated[-effective_limit:] if len(aggregated) > effective_limit else aggregated

        else:
            # Native interval - page backwards so no single window spans
            # more than ~300 candles (Coinbase 400s wider windows).
            seconds = native_intervals.get(interval, 300)
            end_time = int(time.time())
            candles = await _fetch_native_candles_paged(
                coinbase, product_id, interval, seconds, end_time, limit
            )

            # Format: {"start": timestamp, "low": str, "high": str, "open": str, "close": str, "volume": str}
            # Fill quiet-period holes (buckets with no trades are omitted by
            # the exchange) so thin pairs render a continuous chart.
            candles = fill_candle_gaps(candles, seconds, limit)
            formatted_candles = []
            for candle in candles:  # Already chronological after the fill above
                formatted_candles.append(
                    {
                        "time": int(candle["start"]),
                        "open": float(candle["open"]),
                        "high": float(candle["high"]),
                        "low": float(candle["low"]),
                        "close": float(candle["close"]),
                        "volume": float(candle["volume"]),
                    }
                )

        result = {"candles": formatted_candles, "interval": interval, "product_id": product_id}

        # Cache with per-timeframe TTL (same as backend monitor uses)
        cache_ttl = CANDLE_CACHE_TTL.get(interval, CANDLE_CACHE_DEFAULT_TTL)
        await _candle_cache.set(cache_key, result, cache_ttl)

        return result
    except Exception as e:
        logger.error(f"Failed to fetch candles: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/products")
async def get_products(
    account_id: Optional[int] = Query(None, description="Account ID to fetch products for"),
    force_refresh: bool = Query(False, description="Bypass cache and fetch fresh from exchange"),
    coinbase: CoinbaseClient = Depends(get_coinbase),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """Get all available trading products for an exchange account"""
    # Verify account access before entering the broad try/except (HTTPException
    # must not be swallowed and converted to 500).
    if account_id is not None:
        from app.services.account.account_access import accessible_accounts_filter
        acct_result = await db.execute(
            select(Account).where(
                Account.id == account_id,
                accessible_accounts_filter(current_user.id),
            )
        )
        if not acct_result.scalar_one_or_none():
            raise HTTPException(status_code=404, detail="Account not found")

    try:
        # Use account-specific exchange client if provided
        exchange = None
        if account_id is not None:

            exchange = await get_exchange_client_for_account(db, account_id)
            if exchange:
                products = await exchange.list_products(bypass_cache=force_refresh)
            else:
                logger.warning(f"Account {account_id} client unavailable, falling back to default")
                products = await coinbase.list_products(bypass_cache=force_refresh)
        else:
            products = await coinbase.list_products(bypass_cache=force_refresh)

        # Filter to only tradeable pairs (USD, USDC, USDT, ETH, BTC)
        filtered_products = []
        for product in products:
            product_id = product.get("product_id", "")
            status = product.get("status", "")

            # Only include online/active products
            # Coinbase uses "online", ByBit uses "Trading"
            if status not in ("online", "Trading"):
                continue

            # Only include USD, USDC, and BTC pairs
            parts = product_id.rsplit("-", 1)
            if len(parts) == 2 and parts[1] in _TRADEABLE_QUOTES:
                # Coinbase uses *_id suffix, ByBit uses plain names
                base_currency = (
                    product.get("base_currency_id", "")
                    or product.get("base_currency", "")
                )
                quote_currency = (
                    product.get("quote_currency_id", "")
                    or product.get("quote_currency", "")
                )

                filtered_products.append(
                    {
                        "product_id": product_id,
                        "base_currency": base_currency,
                        "quote_currency": quote_currency,
                        "display_name": product.get("display_name", product_id),
                    }
                )

        # Sort: BTC-USD first, then alphabetically
        def sort_key(p):
            if p["product_id"] == "BTC-USD":
                return "0"
            elif p["quote_currency"] == "USD":
                return "1_" + p["product_id"]
            elif p["quote_currency"] == "USDC":
                return "2_" + p["product_id"]
            elif p["quote_currency"] == "USDT":
                return "3_" + p["product_id"]
            elif p["quote_currency"] == "ETH":
                return "4_" + p["product_id"]
            else:  # BTC pairs
                return "5_" + p["product_id"]

        filtered_products.sort(key=sort_key)

        return {"products": filtered_products, "count": len(filtered_products)}
    except Exception:
        logger.exception("Unhandled error — returning 500")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/coins")
async def get_unique_coins(coinbase: CoinbaseClient = Depends(get_coinbase)):
    """
    Get unique coins (base currencies) available across all markets.

    Returns coins that trade on USD, USDC, USDT, ETH, or BTC markets.
    Each coin appears once regardless of how many markets it trades on.
    Cached for 10 minutes — product listings rarely change.
    """
    try:
        cached = await _market_data_cache.get("unique_coins")
        if cached is not None:
            return cached

        products = await coinbase.list_products()

        # Track unique coins and which markets they trade on
        coins: dict[str, dict] = {}

        for product in products:
            product_id = product.get("product_id", "")
            status = product.get("status", "")

            # Only include online/active products
            if status != "online":
                continue

            # Only include tradeable pairs
            parts = product_id.rsplit("-", 1)
            quote = parts[1] if len(parts) == 2 and parts[1] in _TRADEABLE_QUOTES else None

            if not quote:
                continue

            base_currency = product.get("base_currency_id", "")

            # Skip BTC itself (it's a quote currency, not tradeable as base on BTC market)
            if base_currency == "BTC" and quote == "BTC":
                continue

            if base_currency not in coins:
                coins[base_currency] = {
                    "symbol": base_currency,
                    "markets": [],
                    "product_ids": [],
                }

            coins[base_currency]["markets"].append(quote)
            coins[base_currency]["product_ids"].append(product_id)

        # Convert to list and sort alphabetically
        coin_list = sorted(coins.values(), key=lambda c: c["symbol"])

        result = {
            "coins": coin_list,
            "count": len(coin_list),
        }
        await _market_data_cache.set("unique_coins", result, ttl_seconds=600)
        return result
    except Exception as e:
        logger.error(f"Error fetching unique coins: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/product-precision/{product_id}")
async def get_product_precision(product_id: str):
    """
    Get precision data for a specific product from product_precision.json

    Returns quote_increment, quote_decimals, and base_increment
    """
    try:
        from app.product_precision import get_precision_data

        precision_data = get_precision_data()

        if product_id not in precision_data:
            # Return defaults based on quote currency
            quote_currency = product_id.split("-")[1] if "-" in product_id else "BTC"
            if quote_currency == "USD":
                return {
                    "product_id": product_id,
                    "quote_increment": "0.01",
                    "quote_decimals": 2,
                    "base_increment": "0.00000001",
                }
            else:
                return {
                    "product_id": product_id,
                    "quote_increment": "0.00000001",
                    "quote_decimals": 8,
                    "base_increment": "0.00000001",
                }

        product_data = precision_data[product_id]
        return {
            "product_id": product_id,
            "quote_increment": product_data.get("quote_increment", "0.00000001"),
            "quote_decimals": product_data.get("quote_decimals", 8),
            "base_increment": product_data.get("base_increment", "0.00000001"),
        }

    except Exception as e:
        logger.error(f"Error fetching product precision for {product_id}: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/orderbook/{product_id}")
@with_caller(CALLER_ROUTER)
async def get_orderbook(
    product_id: str,
    limit: int = Query(25, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Get order book (Level 2) depth data for a product.

    Args:
        product_id: Trading pair (e.g., "ETH-BTC")
        limit: Number of price levels on each side (default: 25, max: 100)

    Returns:
        bids: Array of [price, size] sorted by price descending (best bid first)
        asks: Array of [price, size] sorted by price ascending (best ask first)
    """
    try:
        if limit > 100:
            limit = 100

        # Order book requires authenticated API access (public API doesn't support it)
        # Try user's real CEX account first, then paper account's real_client, then any system account
        result = await db.execute(
            select(Account).where(
                Account.user_id == current_user.id,
                Account.type == "cex",
                Account.is_active.is_(True),
                Account.is_paper_trading.is_not(True),
            ).order_by(Account.is_default.desc(), Account.created_at).limit(1)
        )
        account = result.scalar_one_or_none()

        if not account:
            # User has no real CEX account — try their paper account (delegates to real_client)
            paper_result = await db.execute(
                select(Account).where(
                    Account.user_id == current_user.id,
                    Account.type == "cex",
                    Account.is_active.is_(True),
                    Account.is_paper_trading.is_(True),
                ).limit(1)
            )
            paper_account = paper_result.scalar_one_or_none()
            if paper_account:
                paper_client = await get_exchange_client_for_account(db, paper_account.id)
                if paper_client and hasattr(paper_client, 'real_client') and paper_client.real_client:
                    account = paper_account  # Use paper account — its real_client has API creds

        # Note: we used to fall back to "any active real CEX account in the system"
        # as a last resort. That consumed the API rate budget of some
        # unrelated user to satisfy a stranger's request — exposing that
        # user to rate-limit exhaustion caused by strangers' activity.
        # Removed in v2.166.6 per the multiuser-security audit.
        if not account:
            raise HTTPException(
                status_code=503,
                detail=(
                    "No exchange account configured for order-book lookup. "
                    "Add a Coinbase CEX account in Settings."
                ),
            )

        coinbase = await get_exchange_client_for_account(db, account.id)
        if not coinbase:
            raise HTTPException(status_code=503, detail="Could not create exchange client")

        book = await coinbase.get_product_book(product_id, limit=limit)

        # Coinbase returns nested pricebook structure
        pricebook = book.get("pricebook", {})
        bids_raw = pricebook.get("bids", [])
        asks_raw = pricebook.get("asks", [])

        # Format bids and asks as [price, size] arrays
        bids = []
        for bid in bids_raw:
            price = float(bid.get("price", 0))
            size = float(bid.get("size", 0))
            if price > 0 and size > 0:
                bids.append([price, size])

        asks = []
        for ask in asks_raw:
            price = float(ask.get("price", 0))
            size = float(ask.get("size", 0))
            if price > 0 and size > 0:
                asks.append([price, size])

        return {
            "product_id": product_id,
            "bids": bids,
            "asks": asks,
            "time": utcnow().isoformat(),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching orderbook for {product_id}: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/market/btc-usd-price")
@with_caller(CALLER_ROUTER)
async def get_btc_usd_price(coinbase: CoinbaseClient = Depends(get_coinbase)):
    """
    Get current BTC/USD price.

    Used for converting BTC values to USD for display purposes.
    """
    try:
        price = await coinbase.get_btc_usd_price()
        return {
            "price": price,
            "time": utcnow().isoformat(),
        }
    except Exception as e:
        logger.error(f"Error fetching BTC/USD price: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")


@router.get("/market/eth-usd-price")
@with_caller(CALLER_ROUTER)
async def get_eth_usd_price(coinbase: CoinbaseClient = Depends(get_coinbase)):
    """
    Get current ETH/USD price.

    Used for converting ETH values to USD for display purposes.
    """
    try:
        price = await coinbase.get_eth_usd_price()
        return {
            "price": price,
            "time": utcnow().isoformat(),
        }
    except Exception as e:
        logger.error(f"Error fetching ETH/USD price: {e}")
        raise HTTPException(status_code=500, detail="An internal error occurred")
