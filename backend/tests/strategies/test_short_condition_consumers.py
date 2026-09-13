"""Downstream exits and aggregate inputs must honor manual short conditions."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.strategies.indicator_based import IndicatorBasedStrategy


@pytest.mark.parametrize('direction,profit,signal,expected,armed', [
    ('short', 5, True, True, False),
    ('short', 1, True, False, True),
    ('short', 5, False, False, False),
    ('long', 5, True, False, False),
])
def test_manual_short_take_profit_respects_direction_and_floor(direction, profit, signal, expected, armed):
    strategy = IndicatorBasedStrategy({
        'enable_bidirectional': True, 'auto_mirror_conditions': False,
        'take_profit_mode': 'minimum', 'take_profit_percentage': 2,
        'take_profit_conditions': [],
        'short_take_profit_conditions': [{'type': 'rsi', 'operator': 'less_than', 'value': 30}],
    })
    position = SimpleNamespace(direction=direction, tp_condition_armed=False)
    actual, _ = strategy._check_percentage_exit(position, 95, 100, profit, direction, signal)
    assert actual is expected
    assert position.tp_condition_armed is armed


@pytest.mark.parametrize('phase', ['short_base_order_conditions', 'short_take_profit_conditions'])
def test_manual_short_qfl_uses_configured_history_and_parameters(phase):
    strategy = IndicatorBasedStrategy({
        'enable_bidirectional': True, 'auto_mirror_conditions': False,
        phase: [{'type': 'qfl_crack', 'timeframe': 'THREE_MINUTE', 'base_timeframe': 'ONE_DAY',
                 'crack_pct': 4, 'bounce_pct': 5, 'lookback_candles': 150}],
    })
    strategy.qfl_evaluator.evaluate = Mock(return_value=SimpleNamespace(signal=1))
    crack, base, fallback = [{'close': 1}], [{'close': 2}], [{'close': 3}]
    indicators = {}
    strategy._calculate_qfl_indicators({'THREE_MINUTE': crack, 'ONE_DAY': base}, fallback, indicators)
    args, kwargs = strategy.qfl_evaluator.evaluate.call_args
    assert args[0] is crack
    assert kwargs['base_candles'] is base
    assert args[1].crack_pct == 4
    assert args[1].bounce_pct == 5
    assert args[1].lookback_candles == 150
    assert indicators['qfl_crack'] == 1


@pytest.mark.parametrize('phase', ['short_base_order_conditions', 'short_take_profit_conditions'])
def test_manual_short_vwap_uses_configured_history(phase):
    strategy = IndicatorBasedStrategy({
        'enable_bidirectional': True, 'auto_mirror_conditions': False,
        phase: [{'type': 'vwap_bounce_down', 'timeframe': 'THREE_MINUTE'}],
    })
    strategy.vwap_bounce_evaluator.evaluate_bounce_down = Mock(return_value=SimpleNamespace(signal=1))
    configured, fallback = [{'close': 1}], [{'close': 2}]
    indicators = {}
    strategy._calculate_vwap_bounce_indicators(
        {'THREE_MINUTE': configured}, fallback, strategy._needs_cache, indicators,
    )
    args = strategy.vwap_bounce_evaluator.evaluate_bounce_down.call_args.args
    assert args[0] is configured
    assert args[1].timeframe == 'THREE_MINUTE'
    assert indicators['vwap_bounce_down'] == 1


@pytest.mark.parametrize('indicator', ['qfl_crack', 'vwap_bounce_down'])
@pytest.mark.parametrize('bidirectional', [False, True])
def test_original_aggregate_parameters_keep_precedence(indicator, bidirectional):
    strategy = IndicatorBasedStrategy({
        'enable_bidirectional': bidirectional, 'auto_mirror_conditions': False,
        'base_order_conditions': [{'type': indicator, 'timeframe': 'FIVE_MINUTE'}],
        'short_base_order_conditions': [{'type': indicator, 'timeframe': 'THREE_MINUTE'}],
    })
    original, short = [{'close': 1}], [{'close': 2}]
    history = {'FIVE_MINUTE': original, 'THREE_MINUTE': short}
    if indicator == 'qfl_crack':
        evaluator = strategy.qfl_evaluator.evaluate = Mock(return_value=SimpleNamespace(signal=0))
        strategy._calculate_qfl_indicators(history, [], {})
    else:
        evaluator = strategy.vwap_bounce_evaluator.evaluate_bounce_down = Mock(return_value=SimpleNamespace(signal=0))
        strategy._calculate_vwap_bounce_indicators(history, [], strategy._needs_cache, {})
    assert evaluator.call_args.args[0] is original
