"""Tests for the central dead-product negative cache.

Retired pairs (GRT-BTC, COMP-BTC, FIL-BTC, BAT-BTC, OMNI-USD, IP-USD, IOTX-USD,
STORJ-USD) answer candles with HTTP 400 INVALID_ARGUMENT
'valid product_id is required' and tickers with 400 or 404. Without caching,
the monitor burns ~113 pointless requests/hour on them, each consuming a
shared rate-budget pacer slot.

The cache short-circuits repeat calls with NO HTTP and NO pacer slot while
raising/returning exactly what callers get today. Only the explicit dead
answers are cached: 429/5xx/timeouts/connection errors and 4xx for other
reasons never mark a product.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.coinbase_api import public_market_data as pmd
from app.coinbase_api.public_endpoints import get_candles, get_candles_strict
from app.coinbase_api.public_market_data import (
    CandleCoverageUnavailable,
    get_product,
    get_ticker,
)


@pytest.fixture(autouse=True)
async def clear_all_state():
    """Clear caches, pacer state, pool clients and the dead set per test."""
    from app.cache import api_cache

    await api_cache.clear()
    pmd._last_request_time = 0.0
    pmd._last_physical_request_time = 0.0
    pmd._next_physical_ticket = 0
    pmd._pending_physical_requests.clear()
    pmd._active_physical_tickets.clear()
    pmd._consecutive_priority_requests = 0
    pmd._public_rate_limit_cooldown_until = 0.0
    pmd._priority_request_waiters = 0
    pmd._PUBLIC_HTTP_CLIENTS.clear()
    pmd._REGISTERED_POOL_LOOPS.clear()
    with pmd._dead_product_lock:
        pmd._DEAD_PRODUCTS.clear()
    yield
    await api_cache.clear()
    with pmd._dead_product_lock:
        pmd._DEAD_PRODUCTS.clear()


DEAD_400_BODY = '{"error":"INVALID_ARGUMENT","error_details":"valid product_id is required"}'
OTHER_400_BODY = '{"error":"INVALID_ARGUMENT","error_details":"granularity is invalid"}'


def _error_client(status, body, calls):
    """AsyncClient double returning one HTTP error; counts GET calls."""
    mock_response = MagicMock(status_code=status, text=body)
    mock_response.raise_for_status = MagicMock(
        side_effect=httpx.HTTPStatusError(
            f"Client error '{status}' for url 'https://x'",
            request=MagicMock(), response=mock_response,
        )
    )
    mock_client = AsyncMock()

    async def _get(*args, **kwargs):
        calls.append((args, kwargs))
        return mock_response
    mock_client.get = _get
    return mock_client


def _ok_client(payload, calls):
    mock_response = MagicMock(status_code=200)
    mock_response.json.return_value = payload
    mock_response.raise_for_status = MagicMock()
    mock_client = AsyncMock()

    async def _get(*args, **kwargs):
        calls.append((args, kwargs))
        return mock_response
    mock_client.get = _get
    return mock_client


def _tickets():
    return pmd._next_physical_ticket


@pytest.mark.asyncio
async def test_ticker_400_dead_second_call_skips_http_and_pacer():
    from app.coinbase_api.public_market_data import PublicProductNotFoundError

    calls = []
    client = _error_client(400, DEAD_400_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(PublicProductNotFoundError):
            await get_ticker("GRT-BTC")
        first_calls, first_tickets = len(calls), _tickets()
        assert first_calls == 1
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("GRT-BTC")
    assert len(calls) == first_calls, "dead product must not hit HTTP again"
    assert _tickets() == first_tickets, "dead product must not consume a pacer slot"


@pytest.mark.asyncio
async def test_ticker_404_dead_second_call_raises_cached_value_error():
    calls = []
    client = _error_client(404, TICKER_404_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("OMNI-USD")
        with pytest.raises(ValueError, match="negative cached"):
            await get_ticker("OMNI-USD")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_candles_400_dead_second_call_skips_http():
    from app.coinbase_api.public_market_data import PublicProductNotFoundError

    calls = []
    client = _error_client(400, DEAD_400_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(PublicProductNotFoundError):
            await get_candles_strict("FIL-BTC", 0, 1, "ONE_DAY")
        first_tickets = _tickets()
        with pytest.raises(PublicProductNotFoundError):
            await get_candles_strict("FIL-BTC", 0, 1, "ONE_DAY")
    assert len(calls) == 1
    assert _tickets() == first_tickets


@pytest.mark.asyncio
async def test_candles_wrapper_returns_empty_on_dead_repeat():
    calls = []
    client = _error_client(400, DEAD_400_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        from app.coinbase_api.public_market_data import PublicProductNotFoundError

        with pytest.raises(PublicProductNotFoundError):
            await get_candles("BAT-BTC", 0, 1, "ONE_DAY")
        # Same caller-visible behavior as the live path: the 400 form is NOT
        # mapped to [] (only the 404 not_found form is).
        with pytest.raises(PublicProductNotFoundError):
            await get_candles("BAT-BTC", 0, 1, "ONE_DAY")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_candles_404_dead_second_call_skips_http():
    calls = []
    client = _error_client(404, TICKER_404_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(CandleCoverageUnavailable) as first:
            await get_candles_strict("OMNI-USD", 0, 1, "ONE_DAY")
        assert first.value.not_found is True
        with pytest.raises(CandleCoverageUnavailable) as second:
            await get_candles_strict("OMNI-USD", 0, 1, "ONE_DAY")
        assert second.value.not_found is True
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_product_404_dead_second_call_skips_http():
    calls = []
    body = PRODUCT_404_BODY.replace("TGBP-USD", "IOTX-USD")
    client = _error_client(404, body, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_product("IOTX-USD")
        with pytest.raises(httpx.HTTPStatusError):
            await get_product("IOTX-USD")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_other_400_reason_never_marks_dead():
    calls = []
    client = _error_client(400, OTHER_400_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("ETH-USD")
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("ETH-USD")
    assert len(calls) == 2
    assert not pmd._DEAD_PRODUCTS


@pytest.mark.asyncio
async def test_rate_limit_never_marks_dead():
    from app.coinbase_api.public_market_data import PublicRateLimitError

    calls = []
    client = _error_client(429, "too many", calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(PublicRateLimitError):
            await pmd._public_request(
                "/api/v3/brokerage/market/products/ETH-USD/ticker",
                retry_on_failure=False,
            )
    assert not pmd._DEAD_PRODUCTS


@pytest.mark.asyncio
async def test_500_never_marks_dead():
    calls = []
    client = _error_client(500, "boom", calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("ETH-USD")
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("ETH-USD")
    assert len(calls) == 2
    assert not pmd._DEAD_PRODUCTS


@pytest.mark.asyncio
async def test_timeout_never_marks_dead():
    calls = []

    async def _flaky(*args, **kwargs):
        calls.append(args)
        raise httpx.ConnectTimeout("down")

    mock_client = AsyncMock()
    mock_client.get = _flaky
    with patch.object(pmd.httpx, "AsyncClient", return_value=mock_client):
        with pytest.raises(httpx.ConnectTimeout):
            await pmd._public_request(
                "/api/v3/brokerage/market/products/ETH-USD/ticker",
                retry_on_failure=False,
            )
    assert not pmd._DEAD_PRODUCTS


@pytest.mark.asyncio
async def test_other_products_unaffected():
    dead_calls, live_calls = [], []
    dead_client = _error_client(400, DEAD_400_BODY, dead_calls)
    live_client = _ok_client({"best_bid": "1", "best_ask": "2"}, live_calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=dead_client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("GRT-BTC")
    with patch.object(pmd.httpx, "AsyncClient", return_value=live_client):
        assert await get_ticker("ETH-USD") == {"best_bid": "1", "best_ask": "2"}
    assert len(dead_calls) == 1 and len(live_calls) == 1


@pytest.mark.asyncio
async def test_ttl_expiry_retries_then_rerecords(monkeypatch):
    import time as stdlib_time

    now = [1_000_000.0]
    monkeypatch.setattr(stdlib_time, "monotonic", lambda: now[0])
    calls = []
    client = _error_client(400, DEAD_400_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        from app.coinbase_api.public_market_data import PublicProductNotFoundError

        with pytest.raises(PublicProductNotFoundError):
            await get_ticker("STORJ-USD")
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("STORJ-USD")
        assert len(calls) == 1
        now[0] += 3601.0
        with pytest.raises(PublicProductNotFoundError):
            await get_ticker("STORJ-USD")
        assert len(calls) == 2, "expired entry must retry HTTP once"
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("STORJ-USD")
        assert len(calls) == 2, "re-recorded entry must short-circuit again"


@pytest.mark.asyncio
async def test_success_clears_dead_entry(monkeypatch, caplog):
    import logging
    import time as stdlib_time

    now = [1_000_000.0]
    monkeypatch.setattr(stdlib_time, "monotonic", lambda: now[0])
    dead_calls, live_calls = [], []
    dead_client = _error_client(400, DEAD_400_BODY, dead_calls)
    live_client = _ok_client({"best_bid": "1", "best_ask": "2"}, live_calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=dead_client):
        from app.coinbase_api.public_market_data import PublicProductNotFoundError

        with pytest.raises(PublicProductNotFoundError):
            await get_ticker("COMP-BTC")
    assert pmd._DEAD_PRODUCTS
    now[0] += 3601.0
    with patch.object(pmd.httpx, "AsyncClient", return_value=live_client):
        with caplog.at_level(logging.DEBUG):
            assert await get_ticker("COMP-BTC") == {"best_bid": "1", "best_ask": "2"}
    assert not pmd._DEAD_PRODUCTS, "success must clear the dead entry"
    assert len(live_calls) == 1


def _live_dead_entry(product_id, kind="not_found"):
    """Seed a LIVE dead record while forcing the endpoint upstream.

    A live entry always short-circuits, so the raw success path is only
    reachable when the check passes but the record still exists — the
    concurrent-note race the per-endpoint clear exists for. Patching the
    check to None reproduces exactly that interleaving deterministically.
    """
    pmd.note_product_dead(product_id, kind)
    return patch.object(pmd, "is_product_dead", return_value=None)


@pytest.mark.asyncio
async def test_product_success_clears_preseeded_dead_entry():
    calls = []
    client = _ok_client({"product_id": "COMP-BTC", "price": "10"}, calls)
    with _live_dead_entry("COMP-BTC", "not_found"):
        with patch.object(pmd.httpx, "AsyncClient", return_value=client):
            assert await get_product("COMP-BTC") == {"product_id": "COMP-BTC", "price": "10"}
            # Entry cleared: the next call goes upstream again.
            assert await get_product("COMP-BTC") == {"product_id": "COMP-BTC", "price": "10"}
    assert "COMP-BTC" not in pmd._DEAD_PRODUCTS
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_ticker_success_clears_preseeded_dead_entry():
    calls = []
    client = _ok_client({"best_bid": "1", "best_ask": "2"}, calls)
    with _live_dead_entry("FIL-BTC", "invalid_argument"):
        with patch.object(pmd.httpx, "AsyncClient", return_value=client):
            assert await get_ticker("FIL-BTC") == {"best_bid": "1", "best_ask": "2"}
            # Entry cleared: the next call goes upstream again.
            assert await get_ticker("FIL-BTC") == {"best_bid": "1", "best_ask": "2"}
    assert "FIL-BTC" not in pmd._DEAD_PRODUCTS
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_candles_success_clears_preseeded_dead_entry():
    calls = []
    candle = {"start": "0", "low": "1", "high": "2", "open": "1", "close": "2", "volume": "3"}
    client = _ok_client({"candles": [candle]}, calls)
    with _live_dead_entry("BAT-BTC", "invalid_argument"):
        with patch.object(pmd.httpx, "AsyncClient", return_value=client):
            assert await get_candles_strict("BAT-BTC", 0, 1, "ONE_DAY") == [candle]
            # Entry cleared: the next call goes upstream again.
            assert await get_candles_strict("BAT-BTC", 0, 1, "ONE_DAY") == [candle]
    assert "BAT-BTC" not in pmd._DEAD_PRODUCTS
    assert len(calls) == 2


def test_dead_store_is_bounded():
    for i in range(600):
        pmd.note_product_dead(f"P{i}-USD", "not_found")
    assert len(pmd._DEAD_PRODUCTS) <= 512


def test_warning_once_per_ttl_then_debug(caplog):
    import logging

    with caplog.at_level(logging.DEBUG):
        pmd.note_product_dead("GRT-BTC", "invalid_argument")
        assert any(r.levelno == logging.WARNING for r in caplog.records)
        caplog.clear()
        pmd.note_product_dead("GRT-BTC", "invalid_argument")
        assert not any(r.levelno == logging.WARNING for r in caplog.records)
        assert any(r.levelno == logging.DEBUG for r in caplog.records)


# Real retired-pair 404 bodies from prod (journal, last 24h): both carry the
# explicit JSON marker NOT_FOUND. Only such bodies may park a pair.
TICKER_404_BODY = (
    '{"error":"NOT_FOUND",'
    '"error_details":"ProductID \\"OMNI-USD\\" could not be found.",'
    '"message":"ProductID \\"OMNI-USD\\" could not be found."}'
)
PRODUCT_404_BODY = (
    '{"error":"NOT_FOUND",'
    '"error_details":"Product TGBP-USD not supported",'
    '"message":"Product TGBP-USD not supported"}'
)


def test_404_rule_requires_not_found_marker():
    from app.coinbase_api.public_market_data import _is_dead_product_answer

    assert _is_dead_product_answer(404, TICKER_404_BODY, "OMNI-USD") is True
    assert _is_dead_product_answer(404, PRODUCT_404_BODY, "TGBP-USD") is True
    assert _is_dead_product_answer(404, "", "OMNI-USD") is False
    assert _is_dead_product_answer(404, "<html><body>Not Found</body></html>", "OMNI-USD") is False
    assert _is_dead_product_answer(404, '{"error":"SOMETHING_ELSE"}', "OMNI-USD") is False


def test_404_rule_requires_this_product_named():
    from app.coinbase_api.public_market_data import _is_dead_product_answer

    # Real bodies name their own product only: another pair stays unparked.
    assert _is_dead_product_answer(404, TICKER_404_BODY, "IP-USD") is False
    assert _is_dead_product_answer(404, PRODUCT_404_BODY, "OMNI-USD") is False
    # Case-insensitive match still counts.
    lower = TICKER_404_BODY.replace("OMNI-USD", "omni-usd")
    assert _is_dead_product_answer(404, lower, "OMNI-USD") is True
    # NOT_FOUND for a route/resource, not a product, never parks.
    assert _is_dead_product_answer(404, '{"error":"NOT_FOUND","message":"route not found"}', "OMNI-USD") is False
    assert _is_dead_product_answer(404, '{"error":"NOT_FOUND","message":"Candles not found"}', "OMNI-USD") is False
    # NOT_FOUND in non-JSON text is not proof.
    assert _is_dead_product_answer(404, "error NOT_FOUND for OMNI-USD", "OMNI-USD") is False
    # error_details carrying a DIFFERENT product never parks this one.
    other = '{"error":"NOT_FOUND","error_details":"ProductID \\"FOO-BAR\\" could not be found."}'
    assert _is_dead_product_answer(404, other, "OMNI-USD") is False


def test_404_rule_requires_bounded_retired_phrasing():
    from app.coinbase_api.public_market_data import _is_dead_product_answer

    # Both verbatim prod bodies count for their own product only.
    assert _is_dead_product_answer(404, TICKER_404_BODY, "OMNI-USD") is True
    assert _is_dead_product_answer(404, TICKER_404_BODY, "IOTX-USD") is False
    assert _is_dead_product_answer(404, PRODUCT_404_BODY, "TGBP-USD") is True
    # 'Candles for BTC-USD not found' is a coverage gap, not a gone product.
    candles_gap = '{"error":"NOT_FOUND","message":"Candles for BTC-USD not found"}'
    assert _is_dead_product_answer(404, candles_gap, "BTC-USD") is False
    assert _is_dead_product_answer(404, '{"error":"NOT_FOUND","message":"Route not found"}', "BTC-USD") is False
    # Substring overlap across product ids must not park either direction.
    weth_body = '{"error":"NOT_FOUND","error_details":"ProductID \\"WETH-USD\\" could not be found."}'
    assert _is_dead_product_answer(404, weth_body, "ETH-USD") is False
    eth_body = '{"error":"NOT_FOUND","error_details":"ProductID \\"ETH-USD\\" could not be found."}'
    assert _is_dead_product_answer(404, eth_body, "WETH-USD") is False
    # Non-JSON bodies never count, even naming the product.
    assert _is_dead_product_answer(404, "ProductID OMNI-USD could not be found", "OMNI-USD") is False


@pytest.mark.asyncio
async def test_ticker_404_coverage_gap_never_parks():
    from app.cache import api_cache

    calls = []
    body = '{"error":"NOT_FOUND","message":"Candles for BTC-USD not found"}'
    client = _error_client(404, body, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("BTC-USD")
        assert not pmd._DEAD_PRODUCTS
        # Expire the pre-existing 5-min per-endpoint negative cache: the
        # 1h global must still have nothing parked, so HTTP is hit again.
        await api_cache.clear()
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("BTC-USD")
        assert not pmd._DEAD_PRODUCTS
    assert len(calls) == 2, "coverage-gap NOT_FOUND must never park"


@pytest.mark.asyncio
async def test_ticker_404_naming_other_product_never_parks():
    from app.cache import api_cache

    calls = []
    client = _error_client(404, TICKER_404_BODY, calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("IP-USD")
        assert not pmd._DEAD_PRODUCTS
        # Expire the pre-existing 5-min per-endpoint negative cache: the
        # 1h global must still have nothing parked, so HTTP is hit again.
        await api_cache.clear()
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("IP-USD")
        assert not pmd._DEAD_PRODUCTS
    assert len(calls) == 2, "NOT_FOUND for another product must never park"


@pytest.mark.asyncio
async def test_ticker_404_without_marker_never_parks_pair():
    from app.cache import api_cache

    calls = []
    client = _error_client(404, "<html><body>Not Found</body></html>", calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("OMNI-USD")
        assert not pmd._DEAD_PRODUCTS
        # Expire the pre-existing 5-min per-endpoint negative cache: the
        # 1h global must still have nothing parked, so HTTP is hit again.
        await api_cache.clear()
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("OMNI-USD")
        assert not pmd._DEAD_PRODUCTS
    assert len(calls) == 2, "unmarked 404 must retry HTTP, never park"


@pytest.mark.asyncio
async def test_bare_404_body_never_parks_pair():
    from app.cache import api_cache

    calls = []
    client = _error_client(404, "", calls)
    with patch.object(pmd.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("IP-USD")
        assert not pmd._DEAD_PRODUCTS
        # Expire the pre-existing 5-min per-endpoint negative cache: the
        # 1h global must still have nothing parked, so HTTP is hit again.
        await api_cache.clear()
        with pytest.raises(httpx.HTTPStatusError):
            await get_ticker("IP-USD")
        assert not pmd._DEAD_PRODUCTS
    assert len(calls) == 2, "bare 404 must retry HTTP, never park"
