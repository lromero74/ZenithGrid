"""Boundary pins for rebalance_planning, chunk A (mutation audit module 4, T-money-audit-m4).

Deficit and donor logic in plan_topup_trades, plus the live quote-minimum read.
Each boundary is pinned at the exact edge and one step either side.
"""
from unittest.mock import AsyncMock, patch

import pytest

import app.services.rebalance.rebalance_planning as rp


def _topup(free, min_bal, prices, min_usd=None):
    return rp.plan_topup_trades(free, min_bal, prices, min_usd)


class TestMinimumFloorAndValuation:
    def test_live_minimum_floor_is_used_for_deficit(self):
        # BTC deficit is 20 USD but its live exchange minimum is 25 USD: buy 25.
        out = _topup({"BTC": 0.0, "USD": 1000.0}, {"BTC": 0.0002},
                     {"BTC-USD": 100000.0}, {"BTC": 25.0})
        assert len(out) == 1
        assert out[0]["usd_amount"] == 25.0
        assert out[0]["from_currency"] == "USD"
        assert out[0]["to_currency"] == "BTC"

    def test_deficit_is_valued_at_price(self):
        # 0.002 BTC at 100000 = 200 USD; USD donor covers it fully.
        out = _topup({"BTC": 0.0, "USD": 1000.0}, {"BTC": 0.002}, {"BTC-USD": 100000.0})
        assert len(out) == 1
        assert out[0]["usd_amount"] == 200.0

    def test_unpriced_deficit_currency_is_not_topped_up(self):
        # No BTC price: the shortfall values to 0, so there is no deficit at all.
        out = _topup({"BTC": 0.0, "USD": 1000.0}, {"BTC": 0.0002}, {})
        assert out == []


class TestDeficitAmount:
    def test_deficit_is_minimum_minus_free(self):
        # min 0.0002 BTC, free 0.0001 BTC -> shortfall 0.0001 BTC = 10 USD.
        out = _topup({"BTC": 0.0001, "USD": 1000.0}, {"BTC": 0.0002}, {"BTC-USD": 100000.0})
        assert len(out) == 1
        assert out[0]["usd_amount"] == 10.0


class TestDonorAvailability:
    def test_donor_available_is_free_minus_its_own_minimum(self):
        # USDC free 150, minimum 100 -> only 50 available to donate toward a 200 USD BTC deficit.
        out = _topup({"BTC": 0.0, "USDC": 150.0}, {"BTC": 0.002, "USDC": 100.0},
                     {"BTC-USD": 100000.0})
        assert len(out) == 1
        assert out[0]["from_currency"] == "USDC"
        assert out[0]["usd_amount"] == 50.0


class TestExactFloorEdges:
    """ETH at 1.0 USD per coin: the shortfall is exactly 1.0 USD, the exchange floor."""

    def test_remainder_exactly_at_floor_trades(self):
        out = _topup({"ETH": 0.0, "USD": 5.0}, {"ETH": 1.0}, {"ETH-USD": 1.0})
        assert len(out) == 1
        assert out[0]["usd_amount"] == 1.0

    def test_remainder_one_cent_below_floor_does_not_trade(self):
        out = _topup({"ETH": 0.0, "USD": 0.99}, {"ETH": 1.0}, {"ETH-USD": 1.0})
        assert out == []

    def test_chunk_exactly_at_floor_trades(self):
        # Donor USD holds exactly the 1.0 USD floor, so the single chunk equals the floor.
        out = _topup({"ETH": 0.0, "USD": 1.0}, {"ETH": 1.0}, {"ETH-USD": 1.0})
        assert len(out) == 1
        assert out[0]["usd_amount"] == 1.0

    def test_chunk_one_cent_below_floor_does_not_trade(self):
        out = _topup({"ETH": 0.0, "USD": 0.99}, {"ETH": 1.0}, {"ETH-USD": 1.0})
        assert out == []


class TestLiveQuoteMinimum:
    @pytest.mark.asyncio
    async def test_live_quote_min_size_is_read_not_zeroed(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value={"quote_min_size": "25"}):
            mins = await rp.get_min_usd_by_currency(AsyncMock(), ("BTC",))
        assert mins["BTC"] == 25.0

    @pytest.mark.asyncio
    async def test_missing_quote_min_size_falls_back_to_floor(self):
        with patch("app.services.order_validation.get_product_minimums",
                   new_callable=AsyncMock, return_value={}):
            mins = await rp.get_min_usd_by_currency(AsyncMock(), ("BTC",))
        assert mins["BTC"] == rp.EXCHANGE_MIN_USD
