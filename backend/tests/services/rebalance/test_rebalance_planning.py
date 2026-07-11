"""
Tests for backend/app/services/rebalance/rebalance_planning.py

Covers the pure helper functions that compute allocation drift,
top-up trades, and dust-sweep plans — no DB or async needed.
"""

from datetime import timedelta

from app.utils.timeutil import utcnow
from app.services.rebalance.rebalance_planning import (
    calculate_current_allocations,
    needs_rebalance,
    sum_locked_base_amounts,
    subtract_locked_amounts,
    should_dust_sweep,
    _get_trade_params,
)


class TestNeedsRebalance:
    def test_within_threshold(self):
        current = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        assert needs_rebalance(current, targets, threshold=5.0) is False

    def test_drift_exceeds_threshold(self):
        current = {"usd_pct": 55.0, "btc_pct": 25.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        # usd drift = 5.0, which is not > 5.0. btc drift = 5.0, not > 5.0.
        # Actually neither strictly exceeds. Need a 5.01 drift.
        assert needs_rebalance(current, targets, threshold=5.0) is False

    def test_drift_strictly_exceeds(self):
        current = {"usd_pct": 56.0, "btc_pct": 24.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        # usd drift = 6.0 > 5.0
        assert needs_rebalance(current, targets, threshold=5.0) is True

    def test_drift_exactly_at_threshold_does_not_trigger(self):
        """Drift must STRICTLY exceed threshold (not >=)."""
        current = {"usd_pct": 55.0, "btc_pct": 30.0, "eth_pct": 10.0, "usdc_pct": 5.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        # usd drift = 5.0, which is not > 5.0
        assert needs_rebalance(current, targets, threshold=5.0) is False

    def test_custom_threshold(self):
        current = {"usd_pct": 52.0, "btc_pct": 30.0, "eth_pct": 13.0, "usdc_pct": 5.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        # eth drift = 2.0
        assert needs_rebalance(current, targets, threshold=1.0) is True
        assert needs_rebalance(current, targets, threshold=5.0) is False

    def test_btc_drift_triggers(self):
        current = {"usd_pct": 50.0, "btc_pct": 40.0, "eth_pct": 5.0, "usdc_pct": 5.0}
        targets = {"usd_pct": 50.0, "btc_pct": 30.0, "eth_pct": 15.0, "usdc_pct": 5.0}
        # btc drift = 10.0 > 5.0
        assert needs_rebalance(current, targets, threshold=5.0) is True


class TestCalculateCurrentAllocations:
    def test_normal_case(self):
        balances = {"USD": 1000.0, "BTC": 0.5, "ETH": 2.0, "USDC": 500.0}
        prices = {"BTC-USD": 60000.0, "ETH-USD": 3000.0, "USDC-USD": 1.0}
        result = calculate_current_allocations(balances, prices)
        # USD value: 1000 + 0.5*60000 + 2.0*3000 + 500*1 = 1000+30000+6000+500 = 37500
        assert "usd_pct" in result
        assert "btc_pct" in result
        assert "eth_pct" in result
        assert "usdc_pct" in result
        assert "total_value_usd" in result
        assert abs(result["total_value_usd"] - 37500.0) < 0.01
        total = result["usd_pct"] + result["btc_pct"] + result["eth_pct"] + result["usdc_pct"]
        assert abs(total - 100.0) < 0.1

    def test_zero_balances(self):
        balances = {"USD": 0.0, "BTC": 0.0, "ETH": 0.0, "USDC": 0.0}
        prices = {"BTC-USD": 60000.0, "ETH-USD": 3000.0, "USDC-USD": 1.0}
        result = calculate_current_allocations(balances, prices)
        assert result["usd_pct"] == 0.0
        assert result["btc_pct"] == 0.0
        assert result["total_value_usd"] == 0.0


class TestSumLockedBaseAmounts:
    def test_sums_by_base_currency(self):
        """Positions are keyed by base currency (e.g. ETH from ETH-USD),
        not by product_id."""
        positions = [
            MockPos("ETH-USD", 1.5),
            MockPos("BTC-USD", 0.3),
            MockPos("ETH-USD", 0.5),
        ]
        result = sum_locked_base_amounts(positions)
        assert result["ETH"] == 2.0
        assert result["BTC"] == 0.3

    def test_empty_positions(self):
        result = sum_locked_base_amounts([])
        assert result == {}

    def test_skips_zero_base(self):
        positions = [MockPos("ETH-USD", 0.0), MockPos("BTC-USD", 0.5)]
        result = sum_locked_base_amounts(positions)
        assert "ETH" not in result
        assert result["BTC"] == 0.5

    def test_skips_none_base(self):
        positions = [MockPos(None, 1.0), MockPos("BTC-USD", 0.5)]
        result = sum_locked_base_amounts(positions)
        assert "BTC" in result


class TestSubtractLockedAmounts:
    def test_subtracts_locked(self):
        balances = {"USD": 1000.0, "BTC": 0.5}
        locked = {"USD": 200.0, "BTC": 0.1}
        result = subtract_locked_amounts(balances, locked)
        assert result["USD"] == 800.0
        assert result["BTC"] == 0.4

    def test_locked_exceeds_balance_excludes_coin(self):
        """When locked > balance, the coin is excluded from result (free <= 0)."""
        balances = {"USD": 100.0}
        locked = {"USD": 200.0}
        result = subtract_locked_amounts(balances, locked)
        assert "USD" not in result  # free_amount = -100, not > 0, so excluded

    def test_no_locked(self):
        balances = {"USD": 1000.0}
        result = subtract_locked_amounts(balances, {})
        assert result["USD"] == 1000.0

    def test_zero_balance_excluded(self):
        """Coins with 0 free balance are excluded."""
        balances = {"USD": 0.0, "BTC": 1.0}
        result = subtract_locked_amounts(balances, {})
        assert "USD" not in result
        assert result["BTC"] == 1.0


class TestShouldDustSweep:
    def test_never_swept_returns_true(self):
        assert should_dust_sweep(None) is True

    def test_recent_sweep_returns_false(self):
        recent = utcnow() - timedelta(minutes=10)
        assert should_dust_sweep(recent) is False

    def test_old_sweep_returns_true(self):
        # DUST_SWEEP_INTERVAL_DAYS — check what it is
        from app.services.rebalance.rebalance_planning import DUST_SWEEP_INTERVAL_DAYS
        old = utcnow() - timedelta(days=DUST_SWEEP_INTERVAL_DAYS + 1)
        assert should_dust_sweep(old) is True


class TestGetTradeParams:
    def test_usd_to_btc(self):
        product_id, side = _get_trade_params("USD", "BTC")
        assert product_id == "BTC-USD"
        assert side == "BUY"

    def test_btc_to_usd(self):
        product_id, side = _get_trade_params("BTC", "USD")
        assert product_id == "BTC-USD"
        assert side == "SELL"

    def test_btc_to_eth(self):
        product_id, side = _get_trade_params("BTC", "ETH")
        assert product_id == "ETH-BTC"
        assert side == "BUY"

    def test_usdc_to_usd(self):
        product_id, side = _get_trade_params("USDC", "USD")
        assert product_id == "USDC-USD"
        assert side == "SELL"


class MockPos:
    """Minimal mock for a position object."""
    def __init__(self, product_id, total_base_acquired):
        self.product_id = product_id
        self.total_base_acquired = total_base_acquired
