"""
Market data operations for Coinbase API
Handles products, prices, candles, and market statistics
"""

import logging
from typing import Any, Callable, Dict, List

import httpx

from app.cache import api_cache
from app.constants import (
    NEGATIVE_CACHE_TTL,
    PRICE_CACHE_TTL,
    PRODUCT_STATS_CACHE_TTL,
    get_usd_equivalent_pair_price,
)

logger = logging.getLogger(__name__)


async def list_products(request_func: Callable, bypass_cache: bool = False) -> List[Dict[str, Any]]:
    """Get all available products/trading pairs"""

    async def _fetch():
        result = await request_func("GET", "/api/v3/brokerage/products")
        return result.get("products", [])

    if bypass_cache:
        return await _fetch()

    # Single-flight: only one requester fetches when cache expires
    return await api_cache.get_or_fetch("all_products", _fetch, ttl_seconds=3600)


async def get_product(request_func: Callable, product_id: str = "ETH-BTC") -> Dict[str, Any]:
    """Get product details including volume_24h"""
    result = await request_func("GET", f"/api/v3/brokerage/products/{product_id}")
    # Coinbase API returns product data directly, not nested under "product" key
    return result


async def get_ticker(request_func: Callable, product_id: str = "ETH-BTC") -> Dict[str, Any]:
    """Get current ticker/price for a product"""
    cache_key = f"ticker_{product_id}"

    # Skip API call if we already know this product is delisted
    if await api_cache.is_not_found(cache_key):
        raise ValueError(f"{product_id} ticker not found (negative cached)")

    try:
        result = await request_func("GET", f"/api/v3/brokerage/products/{product_id}/ticker")
        return result
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
        raise


async def get_current_price(request_func: Callable, auth_type: str, product_id: str = "ETH-BTC") -> float:
    """
    Get current price (cached for 10s to reduce API spam)

    Uses single-flight pattern to prevent thundering herd when cache expires
    (multiple concurrent requests for the same price all trigger one fetch).

    CDP auth returns mid-price from best bid/ask.
    HMAC auth returns direct price field.
    """
    stable_price = get_usd_equivalent_pair_price(product_id)
    if stable_price is not None:
        return stable_price

    cache_key = f"price_{product_id}"

    if await api_cache.is_not_found(cache_key):
        raise ValueError(f"{product_id} not found (negative cached)")

    async def _fetch_price() -> float:
        try:
            ticker = await get_ticker(request_func, product_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
            raise

        if auth_type == "cdp":
            # CDP returns best_bid and best_ask, calculate mid-price
            best_bid = float(ticker.get("best_bid", 0))
            best_ask = float(ticker.get("best_ask", 0))

            if best_bid > 0 and best_ask > 0:
                price = (best_bid + best_ask) / 2.0
            else:
                # Fallback: use most recent trade price
                trades = ticker.get("trades", [])
                if trades:
                    price = float(trades[0].get("price", 0))
                else:
                    price = 0.0
        else:
            # HMAC returns price field directly
            if "price" not in ticker or not ticker.get("price"):
                logger.error(f"Ticker response for {product_id} missing price! Response: {ticker}")

            price = float(ticker.get("price", "0"))

            if price == 0.0:
                logger.warning(f"Price is 0.0 for {product_id}. Ticker response: {ticker}")

        if price <= 0:
            raise ValueError(
                f"Invalid/missing price for {product_id} (got {price}); refusing to return 0.0"
            )
        return price

    return await api_cache.get_or_fetch(cache_key, _fetch_price, PRICE_CACHE_TTL)


async def get_btc_usd_price(request_func: Callable, auth_type: str) -> float:
    """Get current BTC/USD price"""
    return await get_current_price(request_func, auth_type, "BTC-USD")


async def get_eth_usd_price(request_func: Callable, auth_type: str) -> float:
    """Get current ETH/USD price"""
    return await get_current_price(request_func, auth_type, "ETH-USD")


async def get_product_stats(request_func: Callable, product_id: str = "ETH-BTC") -> Dict[str, Any]:
    """
    Get 24-hour stats for a product including volume

    Returns dict with keys like:
    - volume_24h: 24h volume in quote currency
    - volume_percentage_change_24h: % change in volume
    - price_percentage_change_24h: % change in price
    """
    cache_key = f"stats_{product_id}"

    async def _fetch():
        result = await request_func("GET", f"/api/v3/brokerage/products/{product_id}")
        return {
            "volume_24h": float(result.get("volume_24h", 0)),
            "volume_percentage_change_24h": float(result.get("volume_percentage_change_24h", 0)),
            "price_percentage_change_24h": float(result.get("price_percentage_change_24h", 0)),
        }

    return await api_cache.get_or_fetch(cache_key, _fetch, PRODUCT_STATS_CACHE_TTL)


async def get_candles(
    request_func: Callable, product_id: str, start: int, end: int, granularity: str = "FIVE_MINUTE"
) -> List[Dict[str, Any]]:
    """Get historical candles/OHLCV data"""
    cache_key = f"candles_{product_id}_{granularity}"

    if await api_cache.is_not_found(cache_key):
        return []

    try:
        params = {"start": str(start), "end": str(end), "granularity": granularity}
        result = await request_func("GET", f"/api/v3/brokerage/products/{product_id}/candles", params=params)
        candles = result.get("candles", [])
        if not candles:
            logger.warning(
                "Empty candles response (200 no candles) for %s/%s window %s-%s",
                product_id, granularity, start, end,
            )
        return candles
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
            logger.warning(
                "Candles 404 for %s/%s (unsupported or delisted) — negative cached",
                product_id, granularity,
            )
            return []
        raise


async def get_product_book(
    request_func: Callable, product_id: str, limit: int = 50
) -> Dict[str, Any]:
    """
    Get order book (Level 2) for a product.

    Args:
        request_func: The authenticated request function
        product_id: Trading pair (e.g., "ETH-BTC")
        limit: Number of price levels to retrieve (default 50)

    Returns:
        Dict with 'pricebook' containing bids and asks arrays
    """
    cache_key = f"orderbook_{product_id}_{limit}"

    async def _fetch():
        return await request_func(
            "GET",
            "/api/v3/brokerage/product_book",
            params={"product_id": product_id, "limit": str(limit)}
        )

    # Cache for 2 seconds (order book changes rapidly)
    return await api_cache.get_or_fetch(cache_key, _fetch, 2)


async def test_connection(request_func: Callable) -> bool:
    """Test if API connection works"""
    try:
        from app.coinbase_api import account_balance_api

        await account_balance_api.get_accounts(request_func)
        return True
    except Exception as e:
        logger.error(f"Connection test failed: {e}")
        return False
