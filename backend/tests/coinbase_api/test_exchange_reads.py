"""
Recorded-response tests for the batch-1 signed-client reads.

Pins request shaping (endpoint paths, pagination) for the Coinbase Advanced
read-only calls the Rust port mirrors in ``backend-rs/src/exchange.rs``:
``get_accounts`` (GET /api/v3/brokerage/accounts), ``list_products`` /
``get_product`` / ``get_ticker`` (GET /api/v3/brokerage/market/products...),
``get_portfolios`` / ``get_portfolio_breakdown``, and the balance helpers
built on them. No sockets, no live network: every response is recorded.
"""

import pytest
from unittest.mock import AsyncMock

from app.coinbase_api import public_market_data
from app.coinbase_api.account_balance_api import (
    calculate_aggregate_btc_value,
    calculate_aggregate_usd_value,
    calculate_market_budget,
    get_account,
    get_accounts,
    get_btc_balance,
    get_currency_balance,
    get_eth_balance,
    get_portfolio_breakdown,
    get_portfolios,
    get_usd_balance,
)
from app.coinbase_api.public_market_data import (
    get_product,
    get_ticker,
    list_products,
)


@pytest.fixture(autouse=True)
async def clear_cache():
    """Clear the API cache before each test to prevent cross-test contamination."""
    from app.cache import api_cache
    await api_cache.clear()
    yield
    await api_cache.clear()


def accounts_page(accounts, cursor=""):
    return {"accounts": accounts, "cursor": cursor}


BTC_ACCT = {"currency": "BTC", "available_balance": {"value": "1.5"}}
USD_ACCT = {"currency": "USD", "available_balance": {"value": "1000"}}


# ---------------------------------------------------------------------------
# get_accounts: endpoint + pagination shaping
# ---------------------------------------------------------------------------


class TestGetAccountsReads:
    async def test_single_page_hits_limit_endpoint(self):
        mock_request = AsyncMock(return_value=accounts_page([BTC_ACCT, USD_ACCT]))
        result = await get_accounts(mock_request, force_fresh=True)
        assert len(result) == 2
        mock_request.assert_called_once_with("GET", "/api/v3/brokerage/accounts?limit=250")

    async def test_paginates_on_cursor(self):
        mock_request = AsyncMock(side_effect=[
            accounts_page([BTC_ACCT], cursor="page2"),
            accounts_page([USD_ACCT]),
        ])
        result = await get_accounts(mock_request, force_fresh=True)
        assert [a["currency"] for a in result] == ["BTC", "USD"]
        assert mock_request.call_count == 2
        second_url = mock_request.call_args_list[1][0][1]
        assert second_url == "/api/v3/brokerage/accounts?limit=250&cursor=page2"

    async def test_get_account_endpoint(self):
        mock_request = AsyncMock(return_value={"account": {"currency": "BTC"}})
        await get_account(mock_request, "abc-123")
        mock_request.assert_called_once_with("GET", "/api/v3/brokerage/accounts/abc-123")


# ---------------------------------------------------------------------------
# currency scan (shared by the Rust `balance_for_currency` helper)
# ---------------------------------------------------------------------------


class TestCurrencyScan:
    async def test_exact_currency_first_hit(self):
        mock_request = AsyncMock(return_value=accounts_page([BTC_ACCT, USD_ACCT]))
        assert await get_currency_balance(mock_request, "BTC", account_id=7) == 1.5
        assert await get_currency_balance(mock_request, "USD", account_id=7) == 1000.0

    async def test_miss_is_zero(self):
        mock_request = AsyncMock(return_value=accounts_page([BTC_ACCT]))
        assert await get_currency_balance(mock_request, "ETH", account_id=7) == 0.0

    async def test_usd_balance_scans_accounts(self):
        mock_request = AsyncMock(return_value=accounts_page([BTC_ACCT, USD_ACCT]))
        assert await get_usd_balance(mock_request, account_id=7) == 1000.0


# ---------------------------------------------------------------------------
# CDP breakdown path (BTC/ETH) with accounts fallback
# ---------------------------------------------------------------------------


class TestBreakdownReads:
    async def test_portfolios_endpoint(self):
        mock_request = AsyncMock(return_value={"portfolios": [{"uuid": "u1"}]})
        assert await get_portfolios(mock_request) == [{"uuid": "u1"}]
        mock_request.assert_called_once_with("GET", "/api/v3/brokerage/portfolios")

    async def test_breakdown_defaults_to_first_portfolio(self):
        mock_request = AsyncMock(side_effect=[
            {"portfolios": [{"uuid": "u1", "name": "dflt"}]},
            {"breakdown": {"spot_positions": [{"asset": "BTC", "available_to_trade_crypto": "0.5"}]}},
        ])
        out = await get_portfolio_breakdown(mock_request)
        assert out["spot_positions"][0]["asset"] == "BTC"
        assert mock_request.call_args_list[1][0] == ("GET", "/api/v3/brokerage/portfolios/u1")

    async def test_breakdown_no_portfolios_raises(self):
        mock_request = AsyncMock(return_value={"portfolios": []})
        with pytest.raises(Exception, match="No portfolios"):
            await get_portfolio_breakdown(mock_request)

    async def test_btc_cdp_prefers_breakdown(self):
        mock_request = AsyncMock(side_effect=[
            {"portfolios": [{"uuid": "u1"}]},
            {"breakdown": {"spot_positions": [{"asset": "BTC", "available_to_trade_crypto": "0.5"}]}},
        ])
        assert await get_btc_balance(mock_request, "cdp", account_id=7) == 0.5

    async def test_btc_cdp_falls_back_to_accounts(self):
        mock_request = AsyncMock(side_effect=[
            Exception("portfolios down"),
            accounts_page([BTC_ACCT]),
        ])
        assert await get_btc_balance(mock_request, "cdp", account_id=7) == 1.5

    async def test_btc_hmac_reads_accounts(self):
        mock_request = AsyncMock(return_value=accounts_page([BTC_ACCT]))
        assert await get_btc_balance(mock_request, "hmac", account_id=7) == 1.5
        mock_request.assert_called_once_with("GET", "/api/v3/brokerage/accounts?limit=250")

    async def test_eth_cdp_miss_is_zero(self):
        mock_request = AsyncMock(side_effect=[
            {"portfolios": [{"uuid": "u1"}]},
            {"breakdown": {"spot_positions": []}},
        ])
        assert await get_eth_balance(mock_request, "cdp", account_id=7) == 0.0


# ---------------------------------------------------------------------------
# market data reads
# ---------------------------------------------------------------------------


class TestMarketReads:
    async def test_list_products_shape(self, monkeypatch):
        async def fake_public_request(path, params=None):
            assert path == "/api/v3/brokerage/market/products"
            return {"products": [{"product_id": "BTC-USD", "price": "50000"}]}
        monkeypatch.setattr(public_market_data, "_public_request", fake_public_request)
        assert await list_products(bypass_cache=True) == [{"product_id": "BTC-USD", "price": "50000"}]

    async def test_get_product_endpoint(self, monkeypatch):
        async def fake_public_request(path, params=None):
            assert path == "/api/v3/brokerage/market/products/ETH-BTC"
            return {"product_id": "ETH-BTC"}
        monkeypatch.setattr(public_market_data, "_public_request", fake_public_request)
        assert (await get_product("ETH-BTC"))["product_id"] == "ETH-BTC"

    async def test_get_ticker_endpoint(self, monkeypatch):
        async def fake_public_request(path, params=None):
            assert path == "/api/v3/brokerage/market/products/ETH-BTC/ticker"
            return {"best_bid": "100", "best_ask": "102"}
        monkeypatch.setattr(public_market_data, "_public_request", fake_public_request)
        ticker = await get_ticker("ETH-BTC")
        assert ticker["best_bid"] == "100"


# ---------------------------------------------------------------------------
# fail-closed scoping guards (no account_id, no unscoped sums)
# ---------------------------------------------------------------------------


class TestScopedGuards:
    async def test_market_budget_requires_account(self):
        with pytest.raises(ValueError, match="requires account_id"):
            await calculate_market_budget(AsyncMock(), "USD", None, account_id=None)

    async def test_aggregate_btc_requires_account(self):
        with pytest.raises(ValueError, match="requires account_id"):
            await calculate_aggregate_btc_value(AsyncMock(), "hmac", None, account_id=None)

    async def test_aggregate_usd_requires_account(self):
        with pytest.raises(ValueError, match="requires account_id"):
            await calculate_aggregate_usd_value(AsyncMock(), AsyncMock(), AsyncMock(), account_id=None)
