"""Public Coinbase endpoint wrappers (T-prod-pool-leak-v3643).

Split out of public_market_data.py so that module stays under the
file-size cap; re-exported there, so every existing import path keeps
working. Shared request/cache/dead-product helpers are imported lazily
inside the functions to avoid a module import cycle.
"""

import logging
from typing import Any, Dict, List

import httpx

from app.cache import api_cache
from app.constants import (
    NEGATIVE_CACHE_TTL,
    PRICE_CACHE_TTL,
    PRODUCT_STATS_CACHE_TTL,
    get_usd_equivalent_pair_price,
)

logger = logging.getLogger(__name__)


async def get_candles(
    product_id: str,
    start: int,
    end: int,
    granularity: str = "FIVE_MINUTE",
) -> List[Dict[str, Any]]:
    """Fetch candles, preserving the legacy not-found-to-empty behavior."""
    from app.coinbase_api.public_market_data import CandleCoverageUnavailable

    try:
        return await get_candles_strict(product_id, start, end, granularity)
    except CandleCoverageUnavailable as exc:
        if exc.not_found:
            return []
        raise


async def get_candles_strict(
    product_id: str,
    start: int,
    end: int,
    granularity: str = "FIVE_MINUTE",
    *,
    retry_on_failure: bool = True,
    notify_rate_limit: bool = True,
    priority: bool = False,
) -> List[Dict[str, Any]]:
    """Fetch candles only when Coinbase authoritatively describes the window."""
    from app.coinbase_api import public_market_data as _pmd

    cache_key = f"candles_{product_id}_{granularity}"

    if await api_cache.is_not_found(cache_key):
        raise _pmd.CandleCoverageUnavailable(
            f"Public candles unavailable for {product_id}/{granularity} (negative cached)",
            not_found=True,
        )

    dead_kind = _pmd.is_product_dead(product_id)
    if dead_kind is not None:
        _pmd._raise_dead_product(product_id, "candles", dead_kind, granularity=granularity)

    try:
        params = {
            "start": str(start),
            "end": str(end),
            "granularity": granularity,
        }
        request_kwargs = {
            "retry_on_failure": retry_on_failure,
            "notify_rate_limit": notify_rate_limit,
        }
        if priority:
            request_kwargs["priority"] = True
        result = await _pmd._public_request(
            f"/api/v3/brokerage/market/products/{product_id}/candles",
            params=params,
            **request_kwargs,
        )
        # A successful upstream answer means the pair is (re-)listed.
        _pmd.clear_product_dead(product_id)
        if not isinstance(result, dict) or not isinstance(result.get("candles"), list):
            raise _pmd.CandleCoverageUnavailable(
                f"Public candles response for {product_id}/{granularity} did not contain a candles list"
            )
        candles = result["candles"]
        if not candles:
            logger.warning(
                "Public empty candles response (200 no candles) for %s/%s window %s-%s",
                product_id, granularity, start, end,
            )
        return candles
    except httpx.HTTPStatusError as exc:
        if _pmd._is_dead_product_answer(exc.response.status_code, exc.response.text, product_id):
            _pmd.note_product_dead(
                product_id,
                "invalid_argument" if exc.response.status_code == 400 else "not_found",
            )
        if exc.response.status_code == 404:
            await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
            logger.warning(
                "Public candles 404 for %s/%s (unsupported or delisted) — negative cached",
                product_id, granularity,
            )
            raise _pmd.CandleCoverageUnavailable(
                f"Public candles 404 for {product_id}/{granularity}",
                not_found=True,
            ) from exc
        raise


# ---------------------------------------------------------------------------
# Product stats (24h)
# ---------------------------------------------------------------------------


async def get_product_stats(product_id: str) -> Dict[str, Any]:
    """
    24-hour stats extracted from the product endpoint (cached 10 min).
    """
    from app.coinbase_api import public_market_data as _pmd

    cache_key = f"stats_{product_id}"
    cached = await api_cache.get(cache_key)
    if cached is not None:
        return cached

    result = await _pmd.get_product(product_id)

    # volume_24h is BASE units; thresholds (min_daily_volume) are QUOTE
    # currency per the UI. Prefer the exchange's quote estimate, falling
    # back to base volume * last price when the estimate is absent.
    base_volume = float(result.get("volume_24h", 0) or 0)
    quote_volume = result.get("approximate_quote_24h_volume")
    try:
        quote_volume = float(quote_volume) if quote_volume is not None else None
    except (TypeError, ValueError):
        quote_volume = None
    if quote_volume is None:
        try:
            quote_volume = base_volume * float(result.get("price", 0) or 0)
        except (TypeError, ValueError):
            quote_volume = 0.0

    stats = {
        "volume_24h": base_volume,
        "quote_volume_24h": quote_volume,
        "volume_percentage_change_24h": float(
            result.get("volume_percentage_change_24h", 0)
        ),
        "price_percentage_change_24h": float(
            result.get("price_percentage_change_24h", 0)
        ),
    }

    await api_cache.set(cache_key, stats, PRODUCT_STATS_CACHE_TTL)
    return stats


# ---------------------------------------------------------------------------
# Order book (Level 2)
# ---------------------------------------------------------------------------


async def get_product_book(product_id: str, limit: int = 50) -> Dict[str, Any]:
    """Fetch the Level 2 order book (ported from the retired authed module).

    Returns a dict with 'pricebook' containing bids and asks arrays.
    Cached briefly — the book changes rapidly.
    """
    from app.coinbase_api import public_market_data as _pmd

    cache_key = f"orderbook_{product_id}_{limit}"

    async def _fetch() -> Dict[str, Any]:
        return await _pmd._public_request(
            "/api/v3/brokerage/market/product_book",
            params={"product_id": product_id, "limit": str(limit)},
        )

    return await api_cache.get_or_fetch(cache_key, _fetch, 2)


# ---------------------------------------------------------------------------
# PublicMarketDataClient — duck-types CoinbaseClient for market_data_router
# ---------------------------------------------------------------------------


class PublicMarketDataClient:
    """
    Drop-in replacement for CoinbaseClient that uses only public endpoints.

    Implements the subset of methods used by market_data_router.py so that
    ``get_coinbase()`` can return this when no credentials are available.
    (Moved here from public_market_data with the endpoint wrappers so that
    module keeps zero references to this module — see module docstring.)
    """

    async def list_products(self, bypass_cache: bool = False) -> List[Dict[str, Any]]:
        from app.coinbase_api import public_market_data as _pmd

        return await _pmd.list_products(bypass_cache=bypass_cache)

    async def get_current_price(self, product_id: str = "ETH-BTC") -> float:
        return await get_current_price(product_id)

    async def get_btc_usd_price(self) -> float:
        return await get_btc_usd_price()

    async def get_eth_usd_price(self) -> float:
        return await get_eth_usd_price()

    async def get_candles(
        self,
        product_id: str,
        start: int,
        end: int,
        granularity: str = "FIVE_MINUTE",
    ) -> List[Dict[str, Any]]:
        return await get_candles(product_id, start, end, granularity)

    async def get_product_book(
        self, product_id: str, limit: int = 50
    ) -> Dict[str, Any]:
        return await get_product_book(product_id, limit=limit)


# ---------------------------------------------------------------------------
# Bulk price resolution
# ---------------------------------------------------------------------------


async def bulk_prices_for_products(product_ids: List[str]) -> Dict[str, float]:
    """Resolve current prices for many products in one cached fetch.

    Uses the 1-hour-cached ``list_products()`` endpoint to get ALL Coinbase
    product prices, then filters to the requested IDs. Replaces the naive
    pattern of N serial ``get_current_price(pid)`` calls, each of which
    pays a ~150ms rate-limit lock on the authenticated ticker endpoint —
    on cold cache that pattern costs 11+ seconds for 74 products.

    Behavior:
      * Empty input → ``{}`` with NO upstream call.
      * Products missing from the bulk list → silently omitted. Caller
        must fall back (e.g. use ``position.average_buy_price``).
      * Products with price=0 / empty / missing → filtered out. A zero
        price would poison downstream valuation math, so treat it as
        "no price available" just like a missing product.
      * Any exception from ``list_products()`` → ``{}``. The caller's
        fallback path keeps the endpoint responsive on Coinbase outages.

    Returns: ``{product_id: price_float}`` for products with valid prices.
    """
    from app.coinbase_api import public_market_data as _pmd

    if not product_ids:
        return {}

    try:
        products = await _pmd.list_products_for_valuation()
    except Exception:
        logger.exception("bulk_prices_for_products: list_products failed")
        return {}

    wanted = set(product_ids)
    prices: Dict[str, float] = {}
    for p in products:
        pid = p.get("product_id")
        if not pid or pid not in wanted:
            continue
        raw = p.get("price")
        if raw in (None, "", 0, "0"):
            continue
        try:
            price = float(raw)
        except (TypeError, ValueError):
            continue
        if price > 0:
            prices[pid] = price
    return prices


# ---------------------------------------------------------------------------
# Current price (mid-price from bid/ask, cached)
# ---------------------------------------------------------------------------


async def get_current_price(product_id: str) -> float:
    """
    Return the mid-price for *product_id* (cached for PRICE_CACHE_TTL seconds).

    Falls back to most-recent trade price if bid/ask unavailable.
    """
    from app.coinbase_api import public_market_data as _pmd

    stable_price = get_usd_equivalent_pair_price(product_id)
    if stable_price is not None:
        return stable_price

    cache_key = f"price_{product_id}"

    if await api_cache.is_not_found(cache_key):
        raise ValueError(f"{product_id} not found (negative cached)")

    async def fetch_price() -> float:
        if await api_cache.is_not_found(cache_key):
            raise ValueError(f"{product_id} not found (negative cached)")
        try:
            ticker = await _pmd.get_ticker(product_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                await api_cache.mark_not_found(cache_key, NEGATIVE_CACHE_TTL)
            raise

        best_bid = float(ticker.get("best_bid", 0))
        best_ask = float(ticker.get("best_ask", 0))

        if best_bid > 0 and best_ask > 0:
            price = (best_bid + best_ask) / 2.0
        else:
            trades = ticker.get("trades", [])
            if trades:
                price = float(trades[0].get("price", 0))
            else:
                price = 0.0

        if price <= 0:
            raise ValueError(
                f"Invalid/missing price for {product_id} (got {price}); refusing to return 0.0"
            )

        return price

    return await api_cache.get_or_fetch(cache_key, fetch_price, PRICE_CACHE_TTL)


async def get_btc_usd_price() -> float:
    """Convenience: BTC-USD mid-price."""
    return await get_current_price("BTC-USD")


async def get_eth_usd_price() -> float:
    """Convenience: ETH-USD mid-price."""
    return await get_current_price("ETH-USD")
