"""
Tests for backend/app/routers/market_data_router.py

Covers market data endpoints: ticker, batch prices, candles,
products, coins, product precision, orderbook, and BTC/ETH prices.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# =============================================================================
# GET /api/ticker/{product_id}
# =============================================================================


class TestGetTicker:
    """Tests for GET /api/ticker/{product_id}"""

    @pytest.mark.asyncio
    async def test_returns_price(self):
        """Happy path: returns product price."""
        from app.routers.market_data_router import get_ticker

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=50000.0)

        result = await get_ticker(product_id="BTC-USD", coinbase=mock_coinbase)
        assert result["product_id"] == "BTC-USD"
        assert result["price"] == 50000.0
        assert "time" in result

    @pytest.mark.asyncio
    async def test_exchange_error_returns_500(self):
        """Failure: exchange error returns 500."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_ticker

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(side_effect=RuntimeError("timeout"))

        with pytest.raises(HTTPException) as exc_info:
            await get_ticker(product_id="BTC-USD", coinbase=mock_coinbase)
        assert exc_info.value.status_code == 500

    @pytest.mark.asyncio
    async def test_invalid_product_id_returns_400_without_exchange_call(self):
        """Failure: malformed product id is rejected before any exchange call.

        Anonymous callers must never be able to force an uncached exchange
        request with garbage input (e.g. path traversal, oversized strings).
        """
        from fastapi import HTTPException
        from app.routers.market_data_router import get_ticker

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=50000.0)

        with pytest.raises(HTTPException) as exc_info:
            await get_ticker(product_id="../../etc/passwd", coinbase=mock_coinbase)
        assert exc_info.value.status_code == 400
        mock_coinbase.get_current_price.assert_not_awaited()


# =============================================================================
# GET /api/prices/batch
# =============================================================================


class TestGetPricesBatch:
    """Tests for GET /api/prices/batch"""

    @pytest.mark.asyncio
    async def test_returns_multiple_prices(self):
        """Happy path: returns prices for multiple products."""
        from app.routers.market_data_router import get_prices_batch

        mock_coinbase = MagicMock()

        async def mock_price(product_id):
            prices = {"BTC-USD": 50000.0, "ETH-USD": 3000.0}
            return prices.get(product_id, 0)

        mock_coinbase.get_current_price = mock_price

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
            return_value={},
        ):
            result = await get_prices_batch(products="BTC-USD,ETH-USD", coinbase=mock_coinbase)
        assert "BTC-USD" in result["prices"]
        assert "ETH-USD" in result["prices"]
        assert result["prices"]["BTC-USD"] == 50000.0

    @pytest.mark.asyncio
    async def test_uses_bulk_public_prices_before_per_product_fallback(self):
        """Batch endpoint uses one bulk public lookup and only falls back for misses."""
        from app.routers.market_data_router import get_prices_batch

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=42.0)

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
            return_value={"BTC-USD": 50000.0, "ETH-USD": 3000.0},
        ) as bulk_prices:
            result = await get_prices_batch(
                products="BTC-USD,ETH-USD,MISSING-USD",
                coinbase=mock_coinbase,
            )

        bulk_prices.assert_awaited_once_with(["BTC-USD", "ETH-USD", "MISSING-USD"])
        mock_coinbase.get_current_price.assert_awaited_once_with("MISSING-USD")
        assert result["prices"] == {
            "BTC-USD": 50000.0,
            "ETH-USD": 3000.0,
            "MISSING-USD": 42.0,
        }

    @pytest.mark.asyncio
    async def test_duplicate_products_fetched_once(self):
        """Edge case: a product repeated in the list costs one lookup, not one per copy."""
        from app.routers.market_data_router import get_prices_batch

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=1.0)

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
            return_value={},
        ) as bulk_prices:
            result = await get_prices_batch(products="X-USD,X-USD,X-USD", coinbase=mock_coinbase)

        bulk_prices.assert_awaited_once_with(["X-USD"])
        mock_coinbase.get_current_price.assert_awaited_once_with("X-USD")
        assert result["prices"] == {"X-USD": 1.0}

    @pytest.mark.asyncio
    async def test_unauthenticated_fanout_is_capped(self):
        """Failure case: a public request naming hundreds of unknown products must not
        fan out one exchange ticker call per product (shared rate budget with the trader)."""
        from app.routers.market_data_router import MAX_BATCH_TICKER_FALLBACK, get_prices_batch

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=1.0)
        # Stay under MAX_BATCH_PRODUCTS (the request-size cap) while still
        # exceeding MAX_BATCH_TICKER_FALLBACK (the per-product fallback cap).
        products = ",".join(f"FAKE{i}-USD" for i in range(150))

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
            return_value={},
        ):
            result = await get_prices_batch(products=products, coinbase=mock_coinbase)

        assert mock_coinbase.get_current_price.await_count == MAX_BATCH_TICKER_FALLBACK
        assert len(result["prices"]) == MAX_BATCH_TICKER_FALLBACK

    @pytest.mark.asyncio
    async def test_empty_products_returns_400(self):
        """Failure: empty products string returns 400."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_prices_batch

        mock_coinbase = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await get_prices_batch(products="", coinbase=mock_coinbase)
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_invalid_product_id_returns_400_without_exchange_call(self):
        """Failure: a malformed product id in the batch is rejected before any
        bulk lookup or per-product fallback call is made."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_prices_batch

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=1.0)

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
        ) as bulk_prices:
            with pytest.raises(HTTPException) as exc_info:
                await get_prices_batch(products="BTC-USD,../etc/passwd", coinbase=mock_coinbase)
        assert exc_info.value.status_code == 400
        bulk_prices.assert_not_awaited()
        mock_coinbase.get_current_price.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_batch_size_over_cap_returns_400_without_exchange_call(self):
        """Failure: an oversized product list is rejected up front (memory/DoS
        guard), not silently truncated after doing the work of parsing it."""
        from fastapi import HTTPException
        from app.routers.market_data_router import MAX_BATCH_PRODUCTS, get_prices_batch

        mock_coinbase = MagicMock()
        mock_coinbase.get_current_price = AsyncMock(return_value=1.0)
        products = ",".join(f"FAKE{i}-USD" for i in range(MAX_BATCH_PRODUCTS + 1))

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
        ) as bulk_prices:
            with pytest.raises(HTTPException) as exc_info:
                await get_prices_batch(products=products, coinbase=mock_coinbase)
        assert exc_info.value.status_code == 400
        bulk_prices.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_failed_price_excluded(self):
        """Edge case: products that fail are excluded from results."""
        from app.routers.market_data_router import get_prices_batch

        mock_coinbase = MagicMock()

        async def mock_price(product_id):
            if product_id == "BAD-USD":
                raise Exception("Not found")
            return 50000.0

        mock_coinbase.get_current_price = mock_price

        with patch(
            "app.routers.market_data_router.bulk_prices_for_products",
            new_callable=AsyncMock,
            return_value={},
        ):
            result = await get_prices_batch(products="BTC-USD,BAD-USD", coinbase=mock_coinbase)
        assert "BTC-USD" in result["prices"]
        assert "BAD-USD" not in result["prices"]


# =============================================================================
# GET /api/candles
# =============================================================================


class TestGetCandles:
    """Tests for GET /api/candles"""

    @pytest.mark.asyncio
    async def test_native_interval_candles(self):
        """Happy path: fetches and formats native interval candles."""
        from app.routers.market_data_router import get_candles, _candle_cache

        # Clear cache to avoid stale data
        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(return_value=[
            {"start": "1700000600", "open": "0.035", "high": "0.036",
             "low": "0.034", "close": "0.0355", "volume": "100"},
            {"start": "1700000300", "open": "0.034", "high": "0.035",
             "low": "0.033", "close": "0.035", "volume": "150"},
        ])

        result = await get_candles(
            product_id="ETH-BTC",
            granularity="FIVE_MINUTE",
            limit=10,
            coinbase=mock_coinbase,
        )
        assert result["product_id"] == "ETH-BTC"
        assert result["interval"] == "FIVE_MINUTE"
        assert len(result["candles"]) == 2
        # Candles should be in chronological order (reversed)
        assert result["candles"][0]["time"] < result["candles"][1]["time"]

    @pytest.mark.asyncio
    async def test_candles_exchange_error_returns_500(self):
        """Failure: exchange error returns 500."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(side_effect=RuntimeError("API error"))

        with pytest.raises(HTTPException) as exc_info:
            await get_candles(
                product_id="ETH-BTC",
                granularity="ONE_HOUR",
                limit=10,
                coinbase=mock_coinbase,
            )
        assert exc_info.value.status_code == 500

    @pytest.mark.asyncio
    async def test_invalid_product_id_returns_400_without_exchange_call(self):
        """Failure: malformed product id is rejected before any exchange call."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(return_value=[])

        with pytest.raises(HTTPException) as exc_info:
            await get_candles(
                product_id="../../etc/passwd",
                granularity="FIVE_MINUTE",
                limit=10,
                coinbase=mock_coinbase,
            )
        assert exc_info.value.status_code == 400
        mock_coinbase.get_candles.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_invalid_granularity_returns_400_without_exchange_call(self):
        """Failure: an unrecognized granularity is rejected before any exchange
        call — previously it silently defaulted to 5-minute bars, letting an
        anonymous caller spam unbounded uncached upstream requests via novel
        granularity strings that never hit the response cache."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(return_value=[])

        with pytest.raises(HTTPException) as exc_info:
            await get_candles(
                product_id="ETH-BTC",
                granularity="NOT_A_REAL_GRANULARITY",
                limit=10,
                coinbase=mock_coinbase,
            )
        assert exc_info.value.status_code == 400
        mock_coinbase.get_candles.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cache_hit_makes_no_exchange_call(self):
        """Cache hit: a second request for the same product/interval/limit is
        served from cache with zero exchange calls."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(return_value=[
            {"start": "1700000300", "open": "0.034", "high": "0.035",
             "low": "0.033", "close": "0.035", "volume": "150"},
        ])

        first = await get_candles(
            product_id="ETH-BTC", granularity="FIVE_MINUTE", limit=10, coinbase=mock_coinbase,
        )
        second = await get_candles(
            product_id="ETH-BTC", granularity="FIVE_MINUTE", limit=10, coinbase=mock_coinbase,
        )
        assert first == second
        mock_coinbase.get_candles.assert_awaited_once()


def _page_newest_first(newest_ts, count, step=300, base=1.0):
    """Exchange-order page: newest candle first, string fields like prod."""
    return [
        {
            "start": str(newest_ts - i * step),
            "open": str(base + 0.001 * i),
            "high": str(base + 0.002 * i),
            "low": str(base - 0.001 * i),
            "close": str(base + 0.0015 * i),
            "volume": "100",
        }
        for i in range(count)
    ]


class TestGetCandlesPaging:
    """Deep history pages backwards in <=300-candle windows.

    Regression: requesting limit=1000 in one window made Coinbase answer
    400, which the endpoint turned into a 500 that blanked every chart.
    Windows must never span more than 300 candles.
    """

    @pytest.mark.asyncio
    async def test_limit_above_300_pages_in_300_candle_windows(self):
        """limit=1000 fetches four contiguous non-overlapping windows."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()
        step = 300
        newest = 1_700_089_700
        pages = [
            _page_newest_first(newest - k * 300 * step, 300)
            for k in range(3)
        ] + [_page_newest_first(newest - 3 * 300 * step, 100)]

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(side_effect=pages)

        result = await get_candles(
            product_id="ETH-BTC", granularity="FIVE_MINUTE", limit=1000,
            coinbase=mock_coinbase,
        )

        assert mock_coinbase.get_candles.await_count == 4
        windows = [c.kwargs for c in mock_coinbase.get_candles.call_args_list]
        for w in windows:
            # Windows never span more than 300 candles; the last one is
            # sized to the 100 candles still needed, not a full 300.
            assert w["end"] - w["start"] <= 300 * step
        assert windows[-1]["end"] - windows[-1]["start"] == 100 * step
        for prev, cur in zip(windows, windows[1:]):
            assert cur["end"] <= prev["start"]
        candles = result["candles"]
        assert len(candles) == 1000
        times = [c["time"] for c in candles]
        assert times == sorted(times)
        assert len(set(times)) == 1000
        assert times[0] == int(pages[3][-1]["start"])
        assert times[-1] == int(pages[0][0]["start"])

    @pytest.mark.asyncio
    async def test_paging_continues_past_short_page(self):
        """A short page is a hole, not run-out: the walk continues.

        Contract change (audit): previously a 50-candle page stopped the
        walk and dropped all older history. Now only empty windows (or the
        limit/page budget) end the walk; genuinely exhausted history
        returns empty pages until the budget runs out.
        """
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()
        newest = 1_700_089_700
        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(side_effect=[
            _page_newest_first(newest, 300),
            _page_newest_first(newest - 300 * 300, 50),
            [],
            [],
        ])

        result = await get_candles(
            product_id="ETH-BTC", granularity="FIVE_MINUTE", limit=1000,
            coinbase=mock_coinbase,
        )

        assert mock_coinbase.get_candles.await_count == 4
        assert len(result["candles"]) == 350

    @pytest.mark.asyncio
    async def test_overlapping_boundary_candle_deduped(self):
        """A boundary candle returned in two windows appears once."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()
        newest = 1_700_089_700
        page1 = _page_newest_first(newest, 300)
        page2 = _page_newest_first(newest - 299 * 300, 300)
        assert page2[0]["start"] == page1[-1]["start"]

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(side_effect=[page1, page2])

        result = await get_candles(
            product_id="ETH-BTC", granularity="FIVE_MINUTE", limit=600,
            coinbase=mock_coinbase,
        )

        times = [c["time"] for c in result["candles"]]
        assert len(times) == len(set(times)) == 599
        assert times == sorted(times)

    @pytest.mark.asyncio
    async def test_limit_within_300_makes_single_request(self):
        """Small limits keep the previous single-request behavior."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()
        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(
            return_value=_page_newest_first(1_700_089_700, 10)
        )

        result = await get_candles(
            product_id="ETH-BTC", granularity="FIVE_MINUTE", limit=10,
            coinbase=mock_coinbase,
        )

        mock_coinbase.get_candles.assert_awaited_once()
        assert len(result["candles"]) == 10


# =============================================================================
# GET /api/product-precision/{product_id}
# =============================================================================


class TestGetProductPrecision:
    """Tests for GET /api/product-precision/{product_id}"""

    @pytest.mark.asyncio
    @patch("app.routers.market_data_router.get_precision_data", create=True)
    async def test_known_product(self, mock_get_precision):
        """Happy path: returns precision data for known product."""
        from app.routers.market_data_router import get_product_precision

        # Mock the import inside the function
        with patch("app.product_precision.get_precision_data", return_value={
            "BTC-USD": {
                "quote_increment": "0.01",
                "quote_decimals": 2,
                "base_increment": "0.00000001",
            }
        }):
            result = await get_product_precision(product_id="BTC-USD")
            assert result["product_id"] == "BTC-USD"
            assert result["quote_increment"] == "0.01"
            assert result["quote_decimals"] == 2

    @pytest.mark.asyncio
    async def test_unknown_product_usd_defaults(self):
        """Edge case: unknown USD product gets USD defaults."""
        from app.routers.market_data_router import get_product_precision

        with patch("app.product_precision.get_precision_data", return_value={}):
            result = await get_product_precision(product_id="NEW-USD")
            assert result["quote_increment"] == "0.01"
            assert result["quote_decimals"] == 2

    @pytest.mark.asyncio
    async def test_unknown_product_btc_defaults(self):
        """Edge case: unknown BTC product gets BTC defaults."""
        from app.routers.market_data_router import get_product_precision

        with patch("app.product_precision.get_precision_data", return_value={}):
            result = await get_product_precision(product_id="ETH-BTC")
            assert result["quote_increment"] == "0.00000001"
            assert result["quote_decimals"] == 8


# =============================================================================
# GET /api/orderbook/{product_id}
# =============================================================================


class TestGetOrderbook:
    """Tests for GET /api/orderbook/{product_id}"""

    def _mock_db_and_user(self, mock_coinbase):
        """Helper: create mock db session and user that return an authenticated exchange client."""
        mock_account = MagicMock()
        mock_account.id = 1

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_account

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        mock_user = MagicMock()
        mock_user.id = 1

        return mock_db, mock_user

    @pytest.mark.asyncio
    @patch("app.routers.market_data_router.get_exchange_client_for_account")
    async def test_returns_formatted_orderbook(self, mock_get_client):
        """Happy path: returns formatted bids and asks."""
        from app.routers.market_data_router import get_orderbook

        mock_coinbase = MagicMock()
        mock_coinbase.get_product_book = AsyncMock(return_value={
            "pricebook": {
                "bids": [
                    {"price": "50000", "size": "1.5"},
                    {"price": "49999", "size": "2.0"},
                ],
                "asks": [
                    {"price": "50001", "size": "0.5"},
                    {"price": "50002", "size": "1.0"},
                ],
            }
        })
        mock_get_client.return_value = mock_coinbase
        mock_db, mock_user = self._mock_db_and_user(mock_coinbase)

        result = await get_orderbook(
            product_id="BTC-USD", limit=25, db=mock_db, current_user=mock_user
        )
        assert result["product_id"] == "BTC-USD"
        assert len(result["bids"]) == 2
        assert len(result["asks"]) == 2
        assert result["bids"][0] == [50000.0, 1.5]
        assert result["asks"][0] == [50001.0, 0.5]

    @pytest.mark.asyncio
    @patch("app.routers.market_data_router.get_exchange_client_for_account")
    async def test_filters_zero_price_entries(self, mock_get_client):
        """Edge case: entries with zero price or size are filtered."""
        from app.routers.market_data_router import get_orderbook

        mock_coinbase = MagicMock()
        mock_coinbase.get_product_book = AsyncMock(return_value={
            "pricebook": {
                "bids": [
                    {"price": "0", "size": "1.5"},
                    {"price": "50000", "size": "0"},
                    {"price": "49999", "size": "2.0"},
                ],
                "asks": [],
            }
        })
        mock_get_client.return_value = mock_coinbase
        mock_db, mock_user = self._mock_db_and_user(mock_coinbase)

        result = await get_orderbook(
            product_id="BTC-USD", limit=25, db=mock_db, current_user=mock_user
        )
        assert len(result["bids"]) == 1
        assert result["bids"][0] == [49999.0, 2.0]

    @pytest.mark.asyncio
    @patch("app.routers.market_data_router.get_exchange_client_for_account")
    async def test_exchange_error_returns_500(self, mock_get_client):
        """Failure: exchange error returns 500."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_orderbook

        mock_coinbase = MagicMock()
        mock_coinbase.get_product_book = AsyncMock(side_effect=RuntimeError("timeout"))
        mock_get_client.return_value = mock_coinbase
        mock_db, mock_user = self._mock_db_and_user(mock_coinbase)

        with pytest.raises(HTTPException) as exc_info:
            await get_orderbook(product_id="BTC-USD", limit=25, db=mock_db, current_user=mock_user)
        assert exc_info.value.status_code == 500

    @pytest.mark.asyncio
    async def test_no_account_returns_503(self):
        """Failure: no exchange account configured returns 503."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_orderbook

        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)
        mock_user = MagicMock()
        mock_user.id = 1

        with pytest.raises(HTTPException) as exc_info:
            await get_orderbook(product_id="BTC-USD", limit=25, db=mock_db, current_user=mock_user)
        assert exc_info.value.status_code == 503

    @pytest.mark.asyncio
    async def test_does_not_fall_back_to_other_users_cex_account(self):
        """v2.166.6 regression: the old fallback grabbed ANY active CEX
        account in the system when the caller had no account of their own.
        That consumed another user's Coinbase API rate budget for strangers'
        orderbook requests. The removed fallback must stay removed — if
        lookup returns None, the endpoint returns 503 without a second
        query that could hit another user's row.

        Pins by scripting the mock DB to return a position-lookup-shaped
        sequence: the caller's real CEX is None, the caller's paper CEX
        is None, and ANY third query (the removed "any active CEX
        system-wide" probe) is treated as a violation by returning a
        sentinel account that the endpoint would otherwise use.
        """
        from fastapi import HTTPException
        from app.routers.market_data_router import get_orderbook

        # Build a sequence: None, None, then a VIOLATION-sentinel.
        # Pre-fix code made 3 execute() calls; post-fix makes 2.
        no_real = MagicMock()
        no_real.scalar_one_or_none.return_value = None
        no_paper = MagicMock()
        no_paper.scalar_one_or_none.return_value = None
        forbidden_other_user_account = MagicMock()
        forbidden_other_user_account.id = 99999  # someone else's account
        violation = MagicMock()
        violation.scalar_one_or_none.return_value = forbidden_other_user_account

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(side_effect=[no_real, no_paper, violation])
        mock_user = MagicMock()
        mock_user.id = 1

        with pytest.raises(HTTPException) as exc_info:
            await get_orderbook(
                product_id="BTC-USD", limit=25, db=mock_db, current_user=mock_user,
            )
        assert exc_info.value.status_code == 503
        # Pin: at most 2 DB queries (real CEX lookup + paper CEX lookup).
        # If a 3rd query fires, the vulnerable system-wide fallback is back.
        assert mock_db.execute.await_count <= 2


# =============================================================================
# GET /api/market/btc-usd-price
# =============================================================================


class TestGetBtcUsdPrice:
    """Tests for GET /api/market/btc-usd-price"""

    @pytest.mark.asyncio
    async def test_returns_btc_price(self):
        """Happy path: returns BTC/USD price."""
        from app.routers.market_data_router import get_btc_usd_price

        mock_coinbase = MagicMock()
        mock_coinbase.get_btc_usd_price = AsyncMock(return_value=65000.0)

        result = await get_btc_usd_price(coinbase=mock_coinbase)
        assert result["price"] == 65000.0
        assert "time" in result

    @pytest.mark.asyncio
    async def test_error_returns_500(self):
        """Failure: exchange error returns 500."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_btc_usd_price

        mock_coinbase = MagicMock()
        mock_coinbase.get_btc_usd_price = AsyncMock(side_effect=RuntimeError("api error"))

        with pytest.raises(HTTPException) as exc_info:
            await get_btc_usd_price(coinbase=mock_coinbase)
        assert exc_info.value.status_code == 500


# =============================================================================
# GET /api/market/eth-usd-price
# =============================================================================


class TestGetEthUsdPrice:
    """Tests for GET /api/market/eth-usd-price"""

    @pytest.mark.asyncio
    async def test_returns_eth_price(self):
        """Happy path: returns ETH/USD price."""
        from app.routers.market_data_router import get_eth_usd_price

        mock_coinbase = MagicMock()
        mock_coinbase.get_eth_usd_price = AsyncMock(return_value=3500.0)

        result = await get_eth_usd_price(coinbase=mock_coinbase)
        assert result["price"] == 3500.0
        assert "time" in result


# =============================================================================
# GET /api/coins
# =============================================================================


class TestGetUniqueCoins:
    """Tests for GET /api/coins"""

    @pytest.mark.asyncio
    async def test_returns_unique_coins(self):
        """Happy path: returns unique coin list (now includes USDT/ETH market pairs)."""
        from app.routers.market_data_router import get_unique_coins, _market_data_cache

        # Clear cache
        _market_data_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.list_products = AsyncMock(return_value=[
            {"product_id": "ETH-USD", "base_currency_id": "ETH", "status": "online"},
            {"product_id": "ETH-BTC", "base_currency_id": "ETH", "status": "online"},
            {"product_id": "AAVE-USD", "base_currency_id": "AAVE", "status": "online"},
            {"product_id": "DOGE-EUR", "base_currency_id": "DOGE", "status": "online"},  # Excluded: not tradeable quote
            {"product_id": "SOL-USD", "base_currency_id": "SOL", "status": "offline"},  # Excluded: offline
        ])

        result = await get_unique_coins(coinbase=mock_coinbase)
        assert result["count"] == 2  # ETH (appears in both USD and BTC) + AAVE
        symbols = [c["symbol"] for c in result["coins"]]
        assert "ETH" in symbols
        assert "AAVE" in symbols
        assert "DOGE" not in symbols
        assert "SOL" not in symbols

    @pytest.mark.asyncio
    async def test_exchange_error_returns_500(self):
        """Failure: exchange error returns 500."""
        from fastapi import HTTPException
        from app.routers.market_data_router import get_unique_coins, _market_data_cache

        _market_data_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.list_products = AsyncMock(side_effect=RuntimeError("down"))

        with pytest.raises(HTTPException) as exc_info:
            await get_unique_coins(coinbase=mock_coinbase)
        assert exc_info.value.status_code == 500


# =============================================================================
# GET /api/products — product listing + filtering
# =============================================================================


def _make_raw_products():
    """Realistic Coinbase product list for filter tests."""
    # DOGE-EUR is intentionally not tradeable; LTC-USD is intentionally offline.
    return [
        {"product_id": "BTC-USD", "base_currency_id": "BTC", "quote_currency_id": "USD",
         "display_name": "BTC/USD", "status": "online"},
        {"product_id": "ETH-USD", "base_currency_id": "ETH", "quote_currency_id": "USD",
         "display_name": "ETH/USD", "status": "online"},
        {"product_id": "SOL-USDC", "base_currency_id": "SOL", "quote_currency_id": "USDC",
         "display_name": "SOL/USDC", "status": "online"},
        {"product_id": "DOT-USDT", "base_currency_id": "DOT", "quote_currency_id": "USDT",
         "display_name": "DOT/USDT", "status": "online"},
        {"product_id": "SOL-ETH", "base_currency_id": "SOL", "quote_currency_id": "ETH",
         "display_name": "SOL/ETH", "status": "online"},
        {"product_id": "ETH-BTC", "base_currency_id": "ETH", "quote_currency_id": "BTC",
         "display_name": "ETH/BTC", "status": "online"},
        {"product_id": "DOGE-EUR", "base_currency_id": "DOGE", "quote_currency_id": "EUR",
         "display_name": "DOGE/EUR", "status": "online"},
        {"product_id": "LTC-USD", "base_currency_id": "LTC", "quote_currency_id": "USD",
         "display_name": "LTC/USD", "status": "offline"},
    ]


class TestGetProducts:
    """Tests for GET /api/products — product filtering and force_refresh."""

    @pytest.mark.asyncio
    async def test_happy_path_filters_tradeable_pairs(self):
        """Happy path: only online USD/USDC/USDT/ETH/BTC pairs are returned."""
        from app.routers.market_data_router import get_products
        from unittest.mock import MagicMock

        mock_coinbase = MagicMock()
        mock_coinbase.list_products = AsyncMock(return_value=_make_raw_products())

        mock_db = AsyncMock()
        mock_user = MagicMock()

        result = await get_products(
            account_id=None,
            force_refresh=False,
            coinbase=mock_coinbase,
            db=mock_db,
            current_user=mock_user,
        )

        ids = [p["product_id"] for p in result["products"]]
        # Online tradeable pairs included
        assert "BTC-USD" in ids
        assert "ETH-USD" in ids
        assert "SOL-USDC" in ids
        assert "DOT-USDT" in ids
        assert "SOL-ETH" in ids
        assert "ETH-BTC" in ids
        # Non-tradeable quote and offline excluded
        assert "DOGE-EUR" not in ids
        assert "LTC-USD" not in ids
        assert result["count"] == 6

    @pytest.mark.asyncio
    async def test_force_refresh_forwards_bypass_cache(self):
        """Edge case: force_refresh=True passes bypass_cache=True to list_products.

        Regression test: CoinbaseAdapter.list_products() did not accept bypass_cache,
        causing TypeError → 500 → frontend fell back to DEFAULT_TRADING_PAIRS (~3 pairs).
        """
        from app.routers.market_data_router import get_products

        mock_coinbase = MagicMock()
        mock_coinbase.list_products = AsyncMock(return_value=[
            {"product_id": "BTC-USD", "base_currency_id": "BTC", "quote_currency_id": "USD",
             "display_name": "BTC/USD", "status": "online"},
        ])

        mock_db = AsyncMock()
        mock_user = MagicMock()

        await get_products(
            account_id=None,
            force_refresh=True,
            coinbase=mock_coinbase,
            db=mock_db,
            current_user=mock_user,
        )

        mock_coinbase.list_products.assert_called_once_with(bypass_cache=True)

    @pytest.mark.asyncio
    async def test_results_sorted_btc_usd_first(self):
        """Happy path: BTC-USD sorts before other pairs."""
        from app.routers.market_data_router import get_products

        mock_coinbase = MagicMock()
        mock_coinbase.list_products = AsyncMock(return_value=_make_raw_products())

        mock_db = AsyncMock()
        mock_user = MagicMock()

        result = await get_products(
            account_id=None,
            force_refresh=False,
            coinbase=mock_coinbase,
            db=mock_db,
            current_user=mock_user,
        )

        assert result["products"][0]["product_id"] == "BTC-USD"

    @pytest.mark.asyncio
    async def test_usdt_eth_pairs_included_after_unlock(self):
        """Happy path: USDT and ETH quote pairs are included (regression: previously filtered out)."""
        from app.routers.market_data_router import get_products

        mock_coinbase = MagicMock()
        mock_coinbase.list_products = AsyncMock(return_value=[
            {"product_id": "SOL-USDT", "base_currency_id": "SOL", "quote_currency_id": "USDT",
             "display_name": "SOL/USDT", "status": "online"},
            {"product_id": "BNB-ETH",  "base_currency_id": "BNB", "quote_currency_id": "ETH",
             "display_name": "BNB/ETH",  "status": "online"},
        ])

        mock_db = AsyncMock()
        mock_user = MagicMock()

        result = await get_products(
            account_id=None,
            force_refresh=False,
            coinbase=mock_coinbase,
            db=mock_db,
            current_user=mock_user,
        )

        ids = [p["product_id"] for p in result["products"]]
        assert "SOL-USDT" in ids
        assert "BNB-ETH" in ids
        assert result["count"] == 2


# =============================================================================
# GET /api/candles gap fill (quiet minutes have no trades; Coinbase omits
# those buckets, leaving thin pairs like KAVA-USDC with sparse charts)
# =============================================================================


def _native_candle(start, close, volume="10"):
    return {
        "start": str(start), "open": str(close), "high": str(close),
        "low": str(close), "close": str(close), "volume": volume,
    }


class TestGetCandlesGapFill:
    """Quiet-minute buckets are carried forward so charts render continuous."""

    @pytest.mark.asyncio
    async def test_native_interval_fills_interior_gap(self):
        """1m candles 60s apart with one missing minute get a flat filler."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        # Reverse chronological (as Coinbase returns): t=180, t=60; t=120
        # had no trades and is missing.
        mock_coinbase.get_candles = AsyncMock(return_value=[
            _native_candle(1700000180, 0.0700),
            _native_candle(1700000060, 0.0698),
        ])

        result = await get_candles(
            product_id="KAVA-USDC",
            granularity="ONE_MINUTE",
            limit=10,
            coinbase=mock_coinbase,
        )
        candles = result["candles"]
        assert [c["time"] for c in candles] == [1700000060, 1700000120, 1700000180]
        filler = candles[1]
        assert filler["open"] == filler["high"] == filler["low"] == filler["close"] == 0.0698
        assert filler["volume"] == 0

    @pytest.mark.asyncio
    async def test_leading_gap_is_not_backfilled(self):
        """No carry-forward source exists before the first candle: no invent."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(return_value=[
            _native_candle(1700000180, 0.0700),
            _native_candle(1700000060, 0.0698),
        ])

        result = await get_candles(
            product_id="KAVA-USDC",
            granularity="ONE_MINUTE",
            limit=10,
            coinbase=mock_coinbase,
        )
        assert result["candles"][0]["time"] == 1700000060

    @pytest.mark.asyncio
    async def test_synthetic_keeps_bar_when_base_minute_missing(self):
        """3m aggregation fills the missing 1m base minute first, so the 3m
        bar is kept (previously the short chunk was dropped entirely)."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        # 5 of 6 base minutes (t=540 had no trades; reverse chronological).
        mock_coinbase.get_candles = AsyncMock(return_value=[
            _native_candle(1700000000 + t, 0.0700) for t in [660, 600, 480, 420, 360]
        ])

        result = await get_candles(
            product_id="KAVA-USDC",
            granularity="THREE_MINUTE",
            limit=10,
            coinbase=mock_coinbase,
        )
        times = [c["time"] for c in result["candles"]]
        # Two full 3m buckets survive; no bucket is silently dropped.
        assert len(times) == 2
        assert times[1] - times[0] == 180

    @pytest.mark.asyncio
    async def test_continuous_series_unchanged(self):
        """No gaps: output identical to before (no filler rows added)."""
        from app.routers.market_data_router import get_candles, _candle_cache

        _candle_cache._cache.clear()

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(return_value=[
            _native_candle(1700000180, 0.0700),
            _native_candle(1700000120, 0.0699),
            _native_candle(1700000060, 0.0698),
        ])

        result = await get_candles(
            product_id="KAVA-USDC",
            granularity="ONE_MINUTE",
            limit=10,
            coinbase=mock_coinbase,
        )
        assert [c["time"] for c in result["candles"]] == [1700000060, 1700000120, 1700000180]
        assert all(c["volume"] != 0 for c in result["candles"])


class TestFetchNativeCandlesPaged:
    """Deep-history paging walks past holes and sizes windows to need."""

    @pytest.mark.asyncio
    async def test_short_page_does_not_stop_walk(self):
        """A short page is a hole, not the end of history.

        Regression: a mid-walk page with 47 candles (exchange hole)
        stopped the backwards walk, dropping all older history. The walk
        must continue past short pages; only an empty page run-out or the
        limit stops it.
        """
        from app.routers.market_data_router import _fetch_native_candles_paged

        seconds, end = 300, 1_700_000_000
        newest = [_native_candle(end - seconds * (k + 1), 1.0) for k in range(300)]
        hole_oldest = end - seconds * 301 - seconds * 47
        hole = [_native_candle(hole_oldest + seconds * k, 1.0) for k in range(47)][::-1]
        older_end = hole_oldest - seconds
        older = [_native_candle(older_end - seconds * (k + 1), 1.0) for k in range(300)]

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(side_effect=[newest, hole, older])

        result = await _fetch_native_candles_paged(
            mock_coinbase, "BTC-USD", "FIVE_MINUTE", seconds, end, 700,
        )
        starts = [int(c["start"]) for c in result]
        assert starts == sorted(starts)
        assert len(result) == 300 + 47 + 300
        assert starts[0] == older_end - seconds * 300
        assert mock_coinbase.get_candles.await_count == 3

    @pytest.mark.asyncio
    async def test_empty_page_skips_window_and_continues(self):
        """An empty window is the extreme hole: skip it, keep walking."""
        from app.routers.market_data_router import _fetch_native_candles_paged

        seconds, end = 300, 1_700_000_000
        newest = [_native_candle(end - seconds * (k + 1), 1.0) for k in range(300)]
        older_end = end - seconds * 301 - seconds * 300
        older = [_native_candle(older_end - seconds * (k + 1), 1.0) for k in range(100)]

        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(side_effect=[newest, [], older])

        result = await _fetch_native_candles_paged(
            mock_coinbase, "BTC-USD", "FIVE_MINUTE", seconds, end, 700,
        )
        assert len(result) == 400
        assert mock_coinbase.get_candles.await_count == 3

    @pytest.mark.asyncio
    async def test_small_limit_requests_small_first_window(self):
        """A 50-candle ask must not pull a 300-candle first window."""
        from app.routers.market_data_router import _fetch_native_candles_paged

        seconds, end = 300, 1_700_000_000
        mock_coinbase = MagicMock()
        mock_coinbase.get_candles = AsyncMock(
            return_value=[_native_candle(end - seconds * (k + 1), 1.0) for k in range(50)]
        )

        result = await _fetch_native_candles_paged(
            mock_coinbase, "BTC-USD", "FIVE_MINUTE", seconds, end, 50,
        )
        assert len(result) == 50
        _, kwargs = mock_coinbase.get_candles.await_args
        assert kwargs["start"] == end - seconds * 50
        assert kwargs["end"] == end
