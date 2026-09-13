"""Tests for indicator snapshot metadata when history is incomplete."""

import json
from unittest.mock import MagicMock

import pytest

from app.market_stream.shadow_state import MAX_INDICATOR_STATE_BYTES
from app.strategies.indicator_based_indicators import IndicatorCalculationMixin


class IndicatorHarness(IndicatorCalculationMixin):
    def __init__(self):
        self.config = {}
        self.base_order_conditions = []
        self.safety_order_conditions = []
        self.take_profit_conditions = []
        self.previous_indicators = {}
        self.phase_evaluator = MagicMock()
        self.indicator_calculator = MagicMock()


def test_traditional_indicators_report_missing_timeframe_history():
    harness = IndicatorHarness()
    harness.phase_evaluator.get_required_indicators_from_expression.side_effect = [
        {"ONE_DAY_rsi_14"},
        set(),
        set(),
    ]

    indicators = harness._calculate_traditional_indicators(
        candles_by_timeframe={"ONE_DAY": [{}] * 11},
        candles=[{}] * 30,
        min_candles_needed=30,
    )

    assert indicators == {"ONE_DAY_missing_reason": "not enough ONE_DAY candles: 11/30"}
    harness.indicator_calculator.calculate_all_indicators.assert_not_called()


def test_traditional_indicators_projects_prior_state_per_timeframe():
    harness = IndicatorHarness()
    timeframes = ("ONE_MINUTE", "THREE_MINUTE", "FIVE_MINUTE", "ONE_DAY")
    harness.phase_evaluator.get_required_indicators_from_expression.side_effect = [
        {f"{timeframe}_rsi_14" for timeframe in timeframes},
        {"THREE_MINUTE_bb_upper_20_2"},
        set(),
    ]
    harness.previous_indicators = {
        f"{timeframe}_{indicator}": value
        for timeframe_index, timeframe in enumerate(timeframes)
        for indicator, value in (
            ("price", 100.0 + timeframe_index),
            ("volume", 1_000.0 + timeframe_index),
            ("rsi_14", 40.0 + timeframe_index),
        )
    }
    harness.previous_indicators["prev_ONE_MINUTE_rsi_14"] = 39.0

    def calculate(candles, required, *, calculate_previous, previous_indicators_cache):
        assert calculate_previous is True
        values = {"price": 101.0, "volume": 1_001.0}
        for indicator in required:
            values[indicator] = 41.0
        if previous_indicators_cache:
            values.update({f"prev_{key}": value for key, value in previous_indicators_cache.items()})
        return values

    harness.indicator_calculator.calculate_all_indicators.side_effect = calculate

    candles_by_timeframe = {timeframe: [{}] * 30 for timeframe in timeframes}
    indicators = harness._calculate_traditional_indicators(
        candles_by_timeframe=candles_by_timeframe,
        candles=[{}] * 30,
        min_candles_needed=30,
    )

    calls = harness.indicator_calculator.calculate_all_indicators.call_args_list
    assert len(calls) == len(timeframes)
    timeframe_by_candles = {id(candles): timeframe for timeframe, candles in candles_by_timeframe.items()}
    for call in calls:
        timeframe = timeframe_by_candles[id(call.args[0])]
        prior = call.kwargs["previous_indicators_cache"]
        assert prior == {
            "price": 100.0 + timeframes.index(timeframe),
            "volume": 1_000.0 + timeframes.index(timeframe),
            "rsi_14": 40.0 + timeframes.index(timeframe),
        }

    assert "prev_ONE_MINUTE_ONE_MINUTE_rsi_14" not in indicators
    assert "prev_ONE_MINUTE_rsi_14" in indicators
    assert "prev_THREE_MINUTE_rsi_14" in indicators
    assert len(json.dumps(indicators, separators=(",", ":")).encode()) <= MAX_INDICATOR_STATE_BYTES


def test_attach_daily_atr_writes_prefixed_indicator():
    harness = IndicatorHarness()
    daily = []
    for i in range(20):
        close = 100.0 + i
        daily.append({"open": close, "high": close + 2, "low": close - 2, "close": close, "volume": 1})
    harness.indicator_calculator.calculate_all_indicators.return_value = {"atr_14": 4.0}

    indicators = {"price": 200.0}
    harness._attach_daily_atr({"ONE_DAY": daily}, indicators, current_price=200.0)

    assert indicators["ONE_DAY_atr_14"] == 4.0
    assert indicators["ONE_DAY_atr_pct"] == pytest.approx(2.0)


def test_attach_daily_atr_skips_when_no_daily_candles():
    harness = IndicatorHarness()
    indicators = {"price": 100.0}
    harness._attach_daily_atr({"FIFTEEN_MINUTE": [{}] * 30}, indicators, current_price=100.0)
    assert "ONE_DAY_atr_14" not in indicators
    harness.indicator_calculator.calculate_all_indicators.assert_not_called()
