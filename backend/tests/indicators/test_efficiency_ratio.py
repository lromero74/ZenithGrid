"""
Tests for the Kaufman Efficiency Ratio (ER) condition type.

Covers:
- IndicatorCalculator.calculate_efficiency_ratio (closes only, closed candles only)
- calculate_all_indicators routing for `efficiency_ratio_{period}` keys
- PhaseConditionEvaluator exposure: _get_indicator_value,
  _get_previous_indicator_value, get_required_indicators
- End-to-end condition evaluation (choppy vs trending markets)
"""

import pytest

from app.indicators.indicator_calculator import IndicatorCalculator
from app.indicators.phase_conditions import PhaseConditionEvaluator


@pytest.fixture
def calc():
    return IndicatorCalculator()


@pytest.fixture
def evaluator(calc):
    return PhaseConditionEvaluator(calc)


def _candles_from_closes(closes):
    candles = []
    for i, close in enumerate(closes):
        candles.append({
            "open": close,
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
            "volume": 100.0,
            "start": 1000000 + i * 300,
        })
    return candles


# ---------------------------------------------------------------------------
# calculate_efficiency_ratio
# ---------------------------------------------------------------------------


class TestCalculateEfficiencyRatio:
    def test_flat_series_returns_zero_not_nan(self, calc):
        """Denominator zero (all closes equal) defines ER as 0.0, never NaN/exception."""
        result = calc.calculate_efficiency_ratio([100.0] * 30, period=14)
        assert result == 0.0

    def test_straight_line_series_is_one(self, calc):
        assert calc.calculate_efficiency_ratio([100.0 + i for i in range(30)], period=14) == pytest.approx(1.0)

    def test_round_trip_chop_is_low(self, calc):
        """Up 7, down 5, up 2 over the window: net 4, path 14 -> ER ~0.286."""
        closes = [100.0]
        for step in ([1.0] * 7) + ([-1.0] * 5) + ([1.0] * 2):
            closes.append(closes[-1] + step)
        result = calc.calculate_efficiency_ratio(closes, period=14)
        assert 0.0 < result < 0.3

    def test_insufficient_data_returns_none(self, calc):
        assert calc.calculate_efficiency_ratio([100.0, 101.0], period=14) is None

    def test_default_period_is_14(self, calc):
        closes = [100.0 + i for i in range(30)]
        assert calc.calculate_efficiency_ratio(closes) == pytest.approx(1.0)

    def test_routes_from_calculate_all_indicators(self, calc):
        candles = _candles_from_closes([100.0 + i for i in range(40)])
        result = calc.calculate_all_indicators(candles, {"efficiency_ratio_14"})
        assert result["efficiency_ratio_14"] == pytest.approx(1.0)

    def test_flat_candles_route_to_zero(self, calc):
        candles = _candles_from_closes([100.0] * 40)
        result = calc.calculate_all_indicators(candles, {"efficiency_ratio_14"})
        assert result["efficiency_ratio_14"] == 0.0

    def test_uses_closed_candles_only(self, calc):
        """The live (last) candle must not affect the value."""
        closes = [100.0 + i for i in range(39)] + [9999.0]
        result = calc.calculate_all_indicators(_candles_from_closes(closes), {"efficiency_ratio_14"})
        assert result["efficiency_ratio_14"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# PhaseConditionEvaluator exposure
# ---------------------------------------------------------------------------


class TestEfficiencyRatioConditionWiring:
    def test_get_indicator_value(self, evaluator):
        condition = {"timeframe": "FIVE_MINUTE", "period": 14}
        indicators = {"FIVE_MINUTE_efficiency_ratio_14": 0.2}
        assert evaluator._get_indicator_value("efficiency_ratio", condition, indicators) == 0.2

    def test_get_previous_indicator_value(self, evaluator):
        condition = {"timeframe": "FIVE_MINUTE", "period": 14}
        indicators = {"prev_FIVE_MINUTE_efficiency_ratio_14": 0.25}
        assert evaluator._get_previous_indicator_value("efficiency_ratio", condition, indicators) == 0.25

    def test_get_required_indicators(self, evaluator):
        conditions = [{"type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14}]
        assert evaluator.get_required_indicators(conditions) == {"FIVE_MINUTE_efficiency_ratio_14"}

    def test_get_required_indicators_default_period(self, evaluator):
        conditions = [{"type": "efficiency_ratio", "timeframe": "ONE_HOUR"}]
        assert evaluator.get_required_indicators(conditions) == {"ONE_HOUR_efficiency_ratio_14"}

    def test_chop_detected_end_to_end(self, evaluator, calc):
        """Choppy market satisfies efficiency_ratio less_than 0.3."""
        closes = [100.0]
        for step in ([1.0] * 7) + ([-1.0] * 5) + ([1.0] * 2):
            closes.append(closes[-1] + step)
        closes = (closes * 3)[:40]
        candles = _candles_from_closes(closes)
        raw = calc.calculate_all_indicators(candles, {"efficiency_ratio_14"})
        indicators = {"FIVE_MINUTE_efficiency_ratio_14": raw["efficiency_ratio_14"]}
        condition = {
            "type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14,
            "operator": "less_than", "value": 0.3,
        }
        assert evaluator._evaluate_single_condition(condition, indicators, None) is True

    def test_trend_rejects_chop_condition(self, evaluator, calc):
        """Straight trend must not satisfy the chop condition."""
        candles = _candles_from_closes([100.0 + i for i in range(40)])
        raw = calc.calculate_all_indicators(candles, {"efficiency_ratio_14"})
        indicators = {"FIVE_MINUTE_efficiency_ratio_14": raw["efficiency_ratio_14"]}
        chop = {
            "type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14,
            "operator": "less_than", "value": 0.3,
        }
        trend = {
            "type": "efficiency_ratio", "timeframe": "FIVE_MINUTE", "period": 14,
            "operator": "greater_than", "value": 0.7,
        }
        assert evaluator._evaluate_single_condition(chop, indicators, None) is False
        assert evaluator._evaluate_single_condition(trend, indicators, None) is True
