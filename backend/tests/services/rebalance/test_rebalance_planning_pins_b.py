"""Boundary pins for rebalance_planning, chunk B (mutation audit module 4, T-money-audit-m4).

Allocation values, trade sizing with the churn floor, sell and buy filters at the
exact minimum, sell caps from free value, and residual buy tracking across sells.
Scenarios use exact binary-friendly numbers so every boundary is hit exactly.
"""
import pytest

import app.services.rebalance.rebalance_planning as rp


def _targets(usd=0.0, btc=0.0, eth=0.0, usdc=0.0):
    return {"usd_pct": usd, "btc_pct": btc, "eth_pct": eth, "usdc_pct": usdc}


def _trades(free, targets, prices, **kw):
    return rp.plan_trades(free, targets, prices, **kw)


def _pairs(trades):
    return [(t["from_currency"], t["to_currency"]) for t in trades]


# Shared scenario: 7500 USD + 2500 USD-worth BTC = 10000 total. Target 50/50 means
# USD sells 2500 and BTC buys 2500. churn floor = 10000 * 20 / 100 = 2000.
SCEN_FREE = {"USD": 7500.0, "BTC": 2500.0}
SCEN_PRICES = {"BTC-USD": 1.0}
SCEN_T = _targets(usd=50.0, btc=50.0)


class TestAllocationValues:
    def test_usdc_value_and_total_are_exact(self):
        # USD 100 + BTC 100 + ETH 100 + USDC 100 units*0.5 = 50  -> total 350
        out = rp.calculate_current_allocations(
            {"USD": 100.0, "BTC": 1.0, "ETH": 2.0, "USDC": 100.0},
            {"BTC-USD": 100.0, "ETH-USD": 50.0, "USDC-USD": 0.5},
        )
        assert out["total_value_usd"] == pytest.approx(350.0)
        assert out["usdc_pct"] == pytest.approx(50.0 / 350.0 * 100.0)


class TestChurnFloorAndDeltas:
    def test_trade_of_2500_passes_churn_floor_of_2000(self):
        out = _trades(SCEN_FREE, SCEN_T, SCEN_PRICES, min_trade_pct=20.0)
        assert _pairs(out) == [("USD", "BTC")]
        assert out[0]["usd_amount"] == pytest.approx(2500.0)


class TestBuyFilterAtExactMinimum:
    def test_buy_exactly_at_its_minimum_is_not_bought(self):
        # BTC buy is 2500; its minimum is 2500: d > min is false, so no trade.
        out = _trades(SCEN_FREE, SCEN_T, SCEN_PRICES, min_trade_pct=20.0,
                      min_usd_by_currency={"BTC": 2500.0})
        assert out == []

    def test_buy_one_unit_above_its_minimum_is_bought(self):
        out = _trades(SCEN_FREE, SCEN_T, SCEN_PRICES, min_trade_pct=20.0,
                      min_usd_by_currency={"BTC": 2499.0})
        assert _pairs(out) == [("USD", "BTC")]
        assert out[0]["usd_amount"] == pytest.approx(2500.0)


class TestSellFilterAtExactMinimum:
    def test_sell_exactly_at_its_minimum_is_not_sold(self):
        # USD overweight by 2500 equals its 2500 minimum: d < -min is false.
        out = _trades(SCEN_FREE, SCEN_T, SCEN_PRICES, min_trade_pct=20.0,
                      min_usd_by_currency={"USD": 2500.0})
        assert out == []

    def test_sell_one_unit_below_its_minimum_is_sold(self):
        out = _trades(SCEN_FREE, SCEN_T, SCEN_PRICES, min_trade_pct=20.0,
                      min_usd_by_currency={"USD": 2499.0})
        assert _pairs(out) == [("USD", "BTC")]


class TestSellCapAndTradeFloorAtMinimum:
    # aggregate: 104000 USD (free only 2500). Target 97.5/2.5 -> sell 2600 wanted,
    # but only 2500 is free, so the sell equals its 2500 minimum exactly.
    AGG = {"USD": 104000.0}
    FREE = {"USD": 2500.0}
    T = _targets(usd=97.5, btc=2.5)

    def test_sell_capped_to_exactly_its_minimum_still_trades(self):
        out = rp.plan_trades(self.FREE, self.T, {}, min_trade_pct=20.0,
                             aggregate=self.AGG, min_usd_by_currency={"USD": 2500.0})
        assert _pairs(out) == [("USD", "BTC")]
        assert out[0]["usd_amount"] == pytest.approx(2500.0)

    def test_sell_one_unit_under_its_minimum_does_not_trade(self):
        out = rp.plan_trades({"USD": 2499.0}, self.T, {}, min_trade_pct=20.0,
                             aggregate=self.AGG, min_usd_by_currency={"USD": 2500.0})
        assert out == []


class TestResidualBuyTracking:
    """Two sells share two buys. The second sell must see the buy's REMAINING amount."""

    FREE = {"USD": 10000.0, "USDC": 10000.0}
    T = _targets(usd=35.0, btc=10.0, eth=10.0, usdc=45.0)

    def test_second_sell_sees_remaining_buy_amount(self):
        out = rp.plan_trades(self.FREE, self.T, {}, min_trade_pct=1.0)
        assert _pairs(out) == [("USD", "BTC"), ("USD", "ETH"), ("USDC", "ETH")]
        assert out[0]["usd_amount"] == pytest.approx(2000.0)
        assert out[1]["usd_amount"] == pytest.approx(1000.0)
        assert out[2]["usd_amount"] == pytest.approx(1000.0)


class TestSellCapFromFreeValue:
    def test_btc_sell_capped_by_free_value_not_aggregate(self):
        # aggregate 1 BTC (1000 USD), free 0.5 BTC (500 USD): sell only 500.
        out = rp.plan_trades({"BTC": 0.5}, _targets(usd=100.0), {"BTC-USD": 1000.0},
                             min_trade_pct=0.1, aggregate={"BTC": 1.0})
        assert _pairs(out) == [("BTC", "USD")]
        assert out[0]["usd_amount"] == pytest.approx(500.0)

    def test_eth_sell_capped_by_free_value_not_aggregate(self):
        out = rp.plan_trades({"ETH": 0.5}, _targets(usd=100.0), {"ETH-USD": 1000.0},
                             min_trade_pct=0.1, aggregate={"ETH": 1.0})
        assert _pairs(out) == [("ETH", "USD")]
        assert out[0]["usd_amount"] == pytest.approx(500.0)

    def test_usdc_sell_capped_by_free_value_at_its_price(self):
        # free 1000 USDC at 0.5 = 500 USD; aggregate 2000 USDC = 1000 USD.
        out = rp.plan_trades({"USDC": 1000.0}, _targets(usd=100.0), {"USDC-USD": 0.5},
                             min_trade_pct=0.1, aggregate={"USDC": 2000.0})
        assert _pairs(out) == [("USDC", "USD")]
        assert out[0]["usd_amount"] == pytest.approx(500.0)
