"""Portfolio valuation prices must not come from a stale bulk cache (T-py-portfolio-price-staleness).

Prices for holdings come from bulk_prices_for_products(), which read list_products() cached for
an hour. Valuation may now reuse a price for at most VALUATION_PRODUCTS_TTL_SECONDS (60 s), and
concurrent valuations share one upstream fetch (single-flight).
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app import cache as app_cache
from app.cache import api_cache
from app.coinbase_api import public_endpoints
from app.coinbase_api import public_market_data as pmd

T0 = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


class Upstream:
    """Fake Coinbase product list: the EUL price changes on every upstream call we allow."""

    def __init__(self):
        self.price = "0.914"
        self.calls = 0

    async def __call__(self, endpoint, params=None, **kwargs):
        assert endpoint == "/api/v3/brokerage/market/products"
        self.calls += 1
        return {"products": [{"product_id": "EUL-USD", "price": self.price}]}


@pytest.fixture
def world(monkeypatch):
    clock = Clock()
    upstream = Upstream()
    monkeypatch.setattr(app_cache, "utcnow", clock)
    monkeypatch.setattr(pmd, "_public_request", upstream)
    asyncio.run(api_cache.delete(pmd.VALUATION_PRODUCTS_CACHE_KEY))
    asyncio.run(api_cache.delete("public_all_products"))
    yield clock, upstream
    asyncio.run(api_cache.delete(pmd.VALUATION_PRODUCTS_CACHE_KEY))
    asyncio.run(api_cache.delete("public_all_products"))


def price(async_call):
    return asyncio.run(async_call())["EUL-USD"]


def test_a_price_older_than_five_minutes_is_not_served_for_valuation(world):
    clock, upstream = world
    assert price(lambda: public_endpoints.bulk_prices_for_products(["EUL-USD"])) == 0.914
    clock.now = T0 + timedelta(seconds=301)
    upstream.price = "0.921"  # the live price has moved
    assert price(lambda: public_endpoints.bulk_prices_for_products(["EUL-USD"])) == 0.921


def test_a_fresh_price_under_sixty_seconds_is_reused_without_refetch(world):
    clock, upstream = world
    assert price(lambda: public_endpoints.bulk_prices_for_products(["EUL-USD"])) == 0.914
    clock.now = T0 + timedelta(seconds=30)
    upstream.price = "0.921"
    assert price(lambda: public_endpoints.bulk_prices_for_products(["EUL-USD"])) == 0.914
    assert upstream.calls == 1


def test_concurrent_valuations_share_one_upstream_fetch(world):
    clock, upstream = world

    async def burst():
        return await asyncio.gather(*[public_endpoints.bulk_prices_for_products(["EUL-USD"]) for _ in range(8)])
    results = asyncio.run(burst())
    assert all(r == {"EUL-USD": 0.914} for r in results)
    assert upstream.calls == 1
