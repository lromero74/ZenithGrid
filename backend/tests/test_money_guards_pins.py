"""Boundary pins for order guards (mutation audit module 3, T-money-audit-m3).

- order_validation.validate_order_size: exact minimum is valid; one step below is not.
- product_precision.ensure_product_precision: a product with no base_increment is refused.
"""
from unittest.mock import AsyncMock, mock_open, patch

import pytest

import app.product_precision as pp
from app.services.order_validation import validate_order_size

MINIMUMS = {
    "quote_min_size": "0.0001",
    "base_min_size": "0.00000001",
    "quote_currency": "BTC",
    "base_currency": "ETH",
}


@pytest.fixture(autouse=True)
def _reset_precision_cache():
    pp._PRECISION_CACHE = None
    yield
    pp._PRECISION_CACHE = None


class TestQuoteMinimumEdge:
    @pytest.mark.asyncio
    async def test_quote_exactly_at_minimum_is_valid(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value=MINIMUMS):
            is_valid, error = await validate_order_size(AsyncMock(), "ETH-BTC", quote_amount=0.0001)
        assert is_valid is True
        assert error is None

    @pytest.mark.asyncio
    async def test_quote_one_step_below_minimum_is_rejected(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value=MINIMUMS):
            is_valid, error = await validate_order_size(AsyncMock(), "ETH-BTC", quote_amount=0.00009999)
        assert is_valid is False
        assert "below minimum 0.0001 BTC" in error

    @pytest.mark.asyncio
    async def test_quote_one_step_above_minimum_is_valid(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value=MINIMUMS):
            is_valid, error = await validate_order_size(AsyncMock(), "ETH-BTC", quote_amount=0.00010001)
        assert is_valid is True
        assert error is None


class TestBaseMinimumEdge:
    @pytest.mark.asyncio
    async def test_base_exactly_at_minimum_is_valid(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value=MINIMUMS):
            is_valid, error = await validate_order_size(AsyncMock(), "ETH-BTC", base_amount=0.00000001)
        assert is_valid is True
        assert error is None

    @pytest.mark.asyncio
    async def test_base_one_step_below_minimum_is_rejected(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value=MINIMUMS):
            is_valid, error = await validate_order_size(AsyncMock(), "ETH-BTC", base_amount=0.000000009)
        assert is_valid is False
        assert "below minimum 1E-8 ETH" in error  # Decimal("0.00000001") renders as 1E-8

    @pytest.mark.asyncio
    async def test_base_one_step_above_minimum_is_valid(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value=MINIMUMS):
            is_valid, error = await validate_order_size(AsyncMock(), "ETH-BTC", base_amount=0.000000011)
        assert is_valid is True
        assert error is None


class TestMissingBaseIncrement:
    @pytest.mark.asyncio
    async def test_missing_base_increment_is_refused(self):
        pp._PRECISION_CACHE = {}
        api_response = {"quote_increment": "0.01"}  # no base_increment
        with patch("app.coinbase_api.public_market_data.get_product", AsyncMock(return_value=api_response)):
            ok = await pp.ensure_product_precision("NOBASE-USD")
        assert ok is False
        assert "NOBASE-USD" not in pp._PRECISION_CACHE

    @pytest.mark.asyncio
    async def test_present_base_increment_is_accepted(self):
        pp._PRECISION_CACHE = {}
        api_response = {"base_increment": "0.01", "quote_increment": "0.01"}
        with patch("app.coinbase_api.public_market_data.get_product", AsyncMock(return_value=api_response)):
            with patch("builtins.open", mock_open()):
                ok = await pp.ensure_product_precision("HASBASE-USD")
        assert ok is True
