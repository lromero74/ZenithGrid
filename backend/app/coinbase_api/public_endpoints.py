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
from app.constants import NEGATIVE_CACHE_TTL, PRODUCT_STATS_CACHE_TTL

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
        from app.coinbase_api import public_market_data as _pmd

        return await _pmd.get_current_price(product_id)

    async def get_btc_usd_price(self) -> float:
        from app.coinbase_api import public_market_data as _pmd

        return await _pmd.get_btc_usd_price()

    async def get_eth_usd_price(self) -> float:
        from app.coinbase_api import public_market_data as _pmd

        return await _pmd.get_eth_usd_price()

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
