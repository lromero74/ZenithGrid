"""Tests for ATR-based safety-order spacing.

High-volatility assets must produce proportionally wider DCA spacing than
low-volatility assets at the same multiplier. Locked plans must not change
when ATR later moves.
"""

from types import SimpleNamespace

import pytest

from app.strategies.safety_order_spacing import (
    atr_pct,
    atr_spacing_enabled,
    base_deviation_pct,
    build_safety_order_plan,
    calculate_atr,
    cumulative_so_deviation_pct,
    extract_daily_atr,
    lock_safety_order_plan,
    resolve_volatility_multiplier,
    seed_safety_order_plan,
    target_price_from_plan,
)


def _ohlc_from_ranges(closes, daily_range):
    """Build high/low series whose true range is dominated by ``daily_range``."""
    highs = [c + daily_range / 2.0 for c in closes]
    lows = [c - daily_range / 2.0 for c in closes]
    return highs, lows, closes


class TestCalculateAtr:
    def test_insufficient_candles_returns_none(self):
        assert calculate_atr([1, 2], [0.5, 1], [1, 2], period=14) is None

    def test_high_range_bars_produce_larger_atr_than_quiet_bars(self):
        closes = [100.0 + i * 0.1 for i in range(30)]
        high_h, high_l, high_c = _ohlc_from_ranges(closes, daily_range=10.0)
        low_h, low_l, low_c = _ohlc_from_ranges(closes, daily_range=1.0)
        high_atr = calculate_atr(high_h, high_l, high_c)
        low_atr = calculate_atr(low_h, low_l, low_c)
        assert high_atr is not None and low_atr is not None
        assert high_atr > low_atr * 5

    def test_zero_range_flat_market_atr_is_zero(self):
        closes = [50.0] * 20
        atr = calculate_atr(closes, closes, closes)
        assert atr == pytest.approx(0.0)


class TestAtrPercentAndBaseDeviation:
    def test_atr_pct_is_atr_over_price_times_100(self):
        assert atr_pct(atr=5.0, current_price=100.0) == pytest.approx(5.0)

    def test_atr_pct_rejects_zero_price(self):
        assert atr_pct(atr=5.0, current_price=0.0) is None

    def test_base_deviation_applies_multiplier(self):
        assert base_deviation_pct(10.0, 0.5) == pytest.approx(5.0)

    def test_base_deviation_rejects_non_positive_multiplier(self):
        assert base_deviation_pct(10.0, 0.0) is None
        assert base_deviation_pct(10.0, -1.0) is None


class TestResolveVolatilityMultiplier:
    def test_missing_key_is_off(self):
        assert resolve_volatility_multiplier({}) is None
        assert resolve_volatility_multiplier(None) is None
        assert atr_spacing_enabled({"price_deviation": 2.0}) is False

    def test_zero_is_off(self):
        assert resolve_volatility_multiplier({"volatility_multiplier": 0}) is None
        assert atr_spacing_enabled({"volatility_multiplier": 0}) is False

    def test_positive_is_on(self):
        assert resolve_volatility_multiplier({"volatility_multiplier": 0.5}) == pytest.approx(0.5)
        assert atr_spacing_enabled({"volatility_multiplier": 0.5}) is True

    def test_non_numeric_is_off(self):
        assert resolve_volatility_multiplier({"volatility_multiplier": "abc"}) is None


class TestHighVsLowVolatilitySpacing:
    """Spec requirement: high ATR → proportionally wider SO spacing."""

    def test_high_atr_so1_is_further_from_entry_than_low_atr(self):
        entry = 100.0
        multiplier = 0.5
        high = build_safety_order_plan(
            entry_price=entry, atr=10.0, multiplier=multiplier,
            step_scale=1.0, max_orders=3, direction="long",
        )
        low = build_safety_order_plan(
            entry_price=entry, atr=2.0, multiplier=multiplier,
            step_scale=1.0, max_orders=3, direction="long",
        )
        assert high is not None and low is not None
        # ATR 10 / 100 * 100 * 0.5 = 5% → SO1 = 95
        # ATR 2  / 100 * 100 * 0.5 = 1% → SO1 = 99
        assert high["targets"][0]["price"] == pytest.approx(95.0)
        assert low["targets"][0]["price"] == pytest.approx(99.0)
        assert high["targets"][0]["price"] < low["targets"][0]["price"]
        # Proportional: 10/2 = 5x ATR → 5x deviation
        assert high["base_deviation_pct"] == pytest.approx(low["base_deviation_pct"] * 5)

    def test_step_scale_widens_later_orders_exponentially(self):
        plan = build_safety_order_plan(
            entry_price=100.0, atr=4.0, multiplier=0.5,
            step_scale=1.5, max_orders=3, direction="long",
        )
        # ATR% = 4, base = 2%. SO1=2%, SO2=2+3=5%, SO3=5+4.5=9.5%
        assert plan is not None
        assert plan["targets"][0]["price"] == pytest.approx(98.0)
        assert plan["targets"][1]["price"] == pytest.approx(95.0)
        assert plan["targets"][2]["price"] == pytest.approx(90.5)
        assert cumulative_so_deviation_pct(2.0, 1.5, 3) == pytest.approx(9.5)

    def test_short_targets_go_up(self):
        plan = build_safety_order_plan(
            entry_price=100.0, atr=4.0, multiplier=0.5,
            step_scale=1.0, max_orders=2, direction="short",
        )
        assert plan is not None
        assert plan["targets"][0]["price"] == pytest.approx(102.0)
        assert plan["targets"][1]["price"] == pytest.approx(104.0)


class TestPlanLockIn:
    def test_lock_writes_targets_and_does_not_update_later(self):
        position = SimpleNamespace(
            id=1,
            direction="long",
            strategy_config_snapshot={
                "volatility_multiplier": 0.5,
                "safety_order_step_scale": 1.0,
                "max_safety_orders": 3,
            },
            safety_order_plan=None,
        )
        signal = {"indicators": {"ONE_DAY_atr_14": 8.0}, "price": 100.0}
        first = lock_safety_order_plan(position, fill_price=100.0, signal_data=signal)
        assert first is not None
        assert first["locked"] is True
        locked_so1 = first["targets"][0]["price"]
        # A later (much higher) ATR must not move the locked targets.
        second = lock_safety_order_plan(
            position,
            fill_price=80.0,
            signal_data={"indicators": {"ONE_DAY_atr_14": 40.0}, "price": 80.0},
        )
        assert second["targets"][0]["price"] == pytest.approx(locked_so1)
        assert position.safety_order_plan["atr"] == pytest.approx(8.0)

    def test_seed_then_lock_uses_evaluation_atr_and_fill_price(self):
        position = SimpleNamespace(
            id=2,
            direction="long",
            strategy_config_snapshot={
                "volatility_multiplier": 0.5,
                "safety_order_step_scale": 1.0,
                "max_safety_orders": 2,
            },
            safety_order_plan=None,
        )
        seed_safety_order_plan(
            position,
            {"indicators": {"ONE_DAY_atr_14": 10.0}, "price": 200.0},
        )
        assert position.safety_order_plan["locked"] is False
        assert position.safety_order_plan["atr_pct"] == pytest.approx(5.0)
        plan = lock_safety_order_plan(position, fill_price=200.0)
        # ATR% from evaluation close (10/200*100=5) * 0.5 = 2.5% of fill
        assert plan["locked"] is True
        assert plan["targets"][0]["price"] == pytest.approx(195.0)

    def test_missing_multiplier_does_not_lock(self):
        position = SimpleNamespace(
            id=3,
            direction="long",
            strategy_config_snapshot={"price_deviation": 2.0, "max_safety_orders": 3},
            safety_order_plan=None,
        )
        plan = lock_safety_order_plan(
            position, fill_price=100.0,
            signal_data={"indicators": {"ONE_DAY_atr_14": 10.0}},
        )
        assert plan is None
        assert position.safety_order_plan is None

    def test_target_price_from_plan_derives_extra_levels_from_locked_base(self):
        plan = build_safety_order_plan(
            entry_price=100.0, atr=4.0, multiplier=0.5,
            step_scale=1.0, max_orders=1, direction="long",
        )
        # Only SO1 was stored; SO3 should still be 3 * 2% = 6% off entry.
        so3 = target_price_from_plan(plan, 3)
        assert so3 == pytest.approx(94.0)


class TestExtractDailyAtr:
    def test_reads_prefixed_indicator(self):
        assert extract_daily_atr({"indicators": {"ONE_DAY_atr_14": 3.2}}) == pytest.approx(3.2)

    def test_ignores_non_positive(self):
        assert extract_daily_atr({"indicators": {"ONE_DAY_atr_14": 0}}) is None
        assert extract_daily_atr({}) is None
