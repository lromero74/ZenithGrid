"""ATR wiring tests for PhaseConditionEvaluator.

Red-test-first for wiring `atr` (Wilder, from closed candles) into
phase_conditions.py as a first-class numeric condition type, following
the rsi/volume_rsi pattern. Uses the real IndicatorCalculator end to
end — no mocks.
"""

import pytest

from app.indicators.indicator_calculator import IndicatorCalculator
from app.indicators.phase_conditions import PhaseConditionEvaluator


@pytest.fixture
def calculator():
    return IndicatorCalculator()


@pytest.fixture
def evaluator(calculator):
    return PhaseConditionEvaluator(calculator)


@pytest.fixture
def candles():
    """40 closed-ish candles with expanding range for ATR.

    Range must vary candle to candle: with constant range Wilder ATR fully
    converges (atr == prev), which makes the crossing test pass with or
    without the wiring (vacuous). Expanding range keeps atr != prev.
    """
    out = []
    for i in range(40):
        price = 100.0 + i * 0.5
        rng = 0.5 + i * 0.1
        out.append({
            "open": price - 0.1,
            "high": price + rng,
            "low": price - rng,
            "close": price,
            "volume": 100.0 + i,
            "start": 1000000 + i * 300,
        })
    return out


def _tf_indicators(calculator, candles, required):
    """Run the real calculator and apply the FIVE_MINUTE prefix mapping."""
    raw = calculator.calculate_all_indicators(
        candles, required, calculate_previous=True
    )
    prefixed = {}
    for key, value in raw.items():
        if key.startswith("prev_"):
            prefixed[f"prev_FIVE_MINUTE_{key[5:]}"] = value
        else:
            prefixed[f"FIVE_MINUTE_{key}"] = value
    return prefixed


class TestAtrConditionType:
    def test_get_required_indicators(self, evaluator):
        required = evaluator.get_required_indicators(
            [{"type": "atr", "period": 14}]
        )
        assert required == {"FIVE_MINUTE_atr_14"}

    def test_get_required_indicators_default_period(self, evaluator):
        required = evaluator.get_required_indicators([{"type": "atr"}])
        assert required == {"FIVE_MINUTE_atr_14"}

    def test_evaluates_from_candles(self, evaluator, calculator, candles):
        indicators = _tf_indicators(calculator, candles, {"atr_14"})
        assert indicators["FIVE_MINUTE_atr_14"] > 0

        cond = [{
            "type": "atr",
            "operator": "greater_than",
            "value": 0,
            "period": 14,
        }]
        assert evaluator.evaluate_phase_conditions(cond, "and", indicators) is True

        cond[0]["operator"] = "less_than"
        assert evaluator.evaluate_phase_conditions(cond, "and", indicators) is False

    def test_crossing_uses_previous_candle(self, evaluator, calculator, candles):
        indicators = _tf_indicators(calculator, candles, {"atr_14"})
        atr = indicators["FIVE_MINUTE_atr_14"]
        prev_atr = indicators["prev_FIVE_MINUTE_atr_14"]
        assert atr is not None and prev_atr is not None
        # Guard against a vacuous fixture: if atr == prev the crossing
        # asserts below pass with or without the wiring.
        assert atr != prev_atr
        midpoint = (atr + prev_atr) / 2
        low = min(atr, prev_atr) - 1.0
        high = max(atr, prev_atr) + 1.0

        crossing = [{
            "type": "atr",
            "operator": "crossing_above",
            "value": midpoint,
            "period": 14,
        }]
        # Crossing fires only if prev was below and current is above the line.
        expected = prev_atr < midpoint < atr or prev_atr > midpoint > atr
        result = evaluator.evaluate_phase_conditions(crossing, "and", indicators)
        assert result is expected

        # A line outside the [prev, current] range can never be a fresh cross.
        crossing[0]["operator"] = "crossing_below"
        crossing[0]["value"] = low
        assert evaluator.evaluate_phase_conditions(crossing, "and", indicators) is False
        crossing[0]["operator"] = "crossing_above"
        crossing[0]["value"] = high
        assert evaluator.evaluate_phase_conditions(crossing, "and", indicators) is False
