"""Exercise real strategy/evaluator wiring without exchange calls."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.strategies.indicator_based import IndicatorBasedStrategy


@pytest.mark.parametrize('grouped', [False, True])
@pytest.mark.parametrize('direction,expected', [('long', False), ('short', True)])
def test_position_direction_scopes_tp_and_armed_tp(grouped, direction, expected):
    condition = {'type': 'rsi', 'operator': 'crossing_above', 'value': 70,
                 'direction': 'short', 'timeframe': 'FIVE_MINUTE'}
    expression = {'groups': [{'conditions': [condition]}]} if grouped else [condition]
    strategy = IndicatorBasedStrategy({'take_profit_conditions': expression})
    strategy.previous_indicators = {'FIVE_MINUTE_rsi_14': 80}
    position = SimpleNamespace(direction=direction, tp_condition_armed=True)
    assert strategy._evaluate_phase_conditions({'FIVE_MINUTE_rsi_14': 80}, 100, position)[4] is expected
    assert strategy.phase_evaluator.position_direction is None


@pytest.mark.asyncio
@pytest.mark.parametrize('grouped', [False, True])
@pytest.mark.parametrize('rsi,expected', [
    (20, {'long': True, 'short': False}),
    (80, {'long': False, 'short': True}),
    (50, {'long': False, 'short': False}),
])
async def test_bidirectional_entry_uses_independent_mirrored_signals(grouped, rsi, expected):
    condition = {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'timeframe': 'FIVE_MINUTE'}
    expression = {'groups': [{'conditions': [condition]}]} if grouped else [condition]
    strategy = IndicatorBasedStrategy({'enable_bidirectional': True, 'base_order_conditions': expression})
    with patch.object(strategy, '_calculate_traditional_indicators', return_value={'FIVE_MINUTE_rsi_14': rsi}):
        signal = await strategy.analyze_signal([{}] * 30, 100)
    for direction, value in expected.items():
        assert strategy._check_entry_conditions(signal, direction) is value
    assert signal['base_order_signal'] is any(expected.values())
    assert 'direction' not in condition


@pytest.mark.parametrize('grouped', [False, True])
def test_tagged_conditions_exclude_other_direction_before_and_or_not(grouped):
    conditions = [
        {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'direction': 'long'},
        {'type': 'rsi', 'operator': 'greater_than', 'value': 70, 'direction': 'short', 'negate': True},
    ]
    expression = {'groups': [{'conditions': [c]} for c in conditions]} if grouped else conditions
    strategy = IndicatorBasedStrategy({'take_profit_conditions': expression})
    strategy.previous_indicators = {}
    position = SimpleNamespace(direction='long', tp_condition_armed=False)
    assert strategy._evaluate_phase_conditions({'FIVE_MINUTE_rsi_14': 20}, 100, position)[4] is True


def test_bidirectional_missing_directional_signal_fails_closed():
    strategy = IndicatorBasedStrategy({'enable_bidirectional': True,
                                      'base_order_conditions': [
                                          {'type': 'rsi', 'operator': 'less_than', 'value': 30}]})
    assert strategy._check_entry_conditions({'base_order_signal': True}, 'short') is False


@pytest.mark.asyncio
async def test_manual_short_conditions_use_their_own_indicator_and_history():
    from app.utils.candle_utils import get_timeframes_for_phases
    config = {
        'enable_bidirectional': True, 'auto_mirror_conditions': False,
        'base_order_conditions': [{'type': 'rsi', 'operator': 'less_than', 'value': 30,
                                   'timeframe': 'FIVE_MINUTE'}],
        'short_base_order_conditions': [{'type': 'rsi', 'operator': 'crossing_above', 'value': 70,
                                         'period': 7, 'timeframe': 'FIFTEEN_MINUTE'}],
    }
    strategy = IndicatorBasedStrategy(config)
    assert get_timeframes_for_phases(config, ['base_order_conditions']) == {'FIVE_MINUTE', 'FIFTEEN_MINUTE'}
    with patch.object(strategy, '_calculate_traditional_indicators',
                      return_value={'FIVE_MINUTE_rsi_14': 50, 'FIFTEEN_MINUTE_rsi_7': 80}):
        signal = await strategy.analyze_signal(
            [{}] * 30, 100, previous_indicators_cache={'FIFTEEN_MINUTE_rsi_7': 60},
        )
    assert signal['entry_signals'] == {'long': False, 'short': True}
    assert strategy.previous_indicators['FIFTEEN_MINUTE_rsi_7'] == 80


def test_empty_bidirectional_config_preserves_unconditional_entry():
    strategy = IndicatorBasedStrategy({'enable_bidirectional': True})
    assert strategy._check_entry_conditions({}, 'long') is True
    assert strategy._check_entry_conditions({}, 'short') is True


@pytest.mark.parametrize('shape', ['flat', 'same_group', 'separate_groups'])
@pytest.mark.parametrize('logic', ['and', 'or'])
@pytest.mark.parametrize('capture_details', [False, True])
@pytest.mark.parametrize('applicable_result', [False, True])
def test_directional_logic_preserves_applicable_conditions(shape, logic, capture_details, applicable_result):
    from app.indicators.phase_conditions import PhaseConditionEvaluator
    strategy = IndicatorBasedStrategy({})
    evaluator = PhaseConditionEvaluator(strategy.indicator_calculator, position_direction='long')
    conditions = [
        {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'direction': 'long'},
        {'type': 'rsi', 'operator': 'greater_than', 'value': 70, 'direction': 'short', 'negate': True},
    ]
    expression = conditions
    if shape != 'flat':
        groups = ([{'conditions': conditions, 'logic': logic}] if shape == 'same_group'
                  else [{'conditions': [c]} for c in conditions])
        expression = {'groups': groups, 'groupLogic': logic}
    result = evaluator.evaluate_expression(
        expression, {'FIVE_MINUTE_rsi_14': 20 if applicable_result else 50},
        legacy_logic=logic, capture_details=capture_details,
    )
    if capture_details:
        assert result[0] is applicable_result
        assert len(result[1]) == 1
    else:
        assert result is applicable_result


@pytest.mark.asyncio
async def test_explicit_tags_override_auto_mirroring():
    strategy = IndicatorBasedStrategy({
        'enable_bidirectional': True,
        'base_order_conditions': [
            {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'direction': 'long'},
            {'type': 'rsi', 'operator': 'greater_than', 'value': 60, 'direction': 'short'},
        ],
    })
    with patch.object(strategy, '_calculate_traditional_indicators', return_value={'FIVE_MINUTE_rsi_14': 65}):
        signal = await strategy.analyze_signal([{}] * 30, 100)
    assert signal['entry_signals'] == {'long': False, 'short': True}


def test_direction_context_does_not_leak_between_positions():
    strategy = IndicatorBasedStrategy({'take_profit_conditions': [
        {'type': 'rsi', 'operator': 'greater_than', 'value': 70, 'direction': 'short'},
    ]})
    for direction, expected in [('short', True), ('long', False), ('short', True)]:
        position = SimpleNamespace(direction=direction, tp_condition_armed=False)
        assert strategy._evaluate_phase_conditions({'FIVE_MINUTE_rsi_14': 80}, 100, position)[4] is expected


def test_manual_short_requirements_are_calculated():
    from app.utils.candle_utils import get_timeframes_for_phases
    config = {
        'enable_bidirectional': True, 'auto_mirror_conditions': False,
        'short_base_order_conditions': [
            {'type': 'rsi', 'operator': 'greater_than', 'value': 70, 'period': 7, 'timeframe': 'FIFTEEN_MINUTE'},
        ],
        'short_take_profit_conditions': {'groups': [{'conditions': [
            {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'period': 9, 'timeframe': 'ONE_HOUR'},
        ]}]},
    }
    strategy = IndicatorBasedStrategy(config)
    assert get_timeframes_for_phases(config, ['base_order_conditions', 'take_profit_conditions']) == {
        'FIFTEEN_MINUTE', 'ONE_HOUR',
    }
    candles = [{}] * 30
    with patch.object(strategy.indicator_calculator, 'calculate_all_indicators', return_value={}) as calculator:
        strategy._calculate_traditional_indicators({'FIFTEEN_MINUTE': candles, 'ONE_HOUR': candles}, candles, 20)
    assert {frozenset(call.args[1]) for call in calculator.call_args_list} == {
        frozenset({'rsi_7'}), frozenset({'rsi_9'}),
    }


def test_armed_take_profit_preserves_flat_or_logic():
    strategy = IndicatorBasedStrategy({
        'take_profit_logic': 'or',
        'take_profit_conditions': [
            {'type': 'rsi', 'operator': 'crossing_above', 'value': 70, 'direction': 'long'},
            {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'direction': 'long'},
        ],
    })
    strategy.previous_indicators = {'FIVE_MINUTE_rsi_14': 80}
    position = SimpleNamespace(direction='long', tp_condition_armed=True)
    assert strategy._evaluate_phase_conditions({'FIVE_MINUTE_rsi_14': 80}, 100, position)[4] is True


@pytest.mark.parametrize('spread,expected', [(0.1, True), (0.2, True), (0.3, False)])
def test_short_mirroring_preserves_spread_protection(spread, expected):
    strategy = IndicatorBasedStrategy({
        'enable_bidirectional': True,
        'base_order_conditions': [
            {'type': 'rsi', 'operator': 'less_than', 'value': 30},
            {'type': 'spread_pct', 'operator': 'less_equal', 'value': 0.2},
        ],
    })
    values = {'FIVE_MINUTE_rsi_14': 80, 'spread_pct': spread}
    assert strategy._evaluate_phase_conditions(values, 100, None, direction='short')[0] is expected


@pytest.mark.parametrize('empty_group', [{}, {'conditions': []}])
@pytest.mark.parametrize('capture_details', [False, True])
def test_empty_group_does_not_become_true_after_direction_filtering(empty_group, capture_details):
    from app.indicators.phase_conditions import PhaseConditionEvaluator
    strategy = IndicatorBasedStrategy({})
    evaluator = PhaseConditionEvaluator(strategy.indicator_calculator, position_direction='long')
    expression = {'groupLogic': 'and', 'groups': [empty_group, {'conditions': [
        {'type': 'rsi', 'operator': 'less_than', 'value': 30, 'direction': 'long'},
    ]}]}
    result = evaluator.evaluate_expression(expression, {'FIVE_MINUTE_rsi_14': 20}, capture_details=capture_details)
    assert (result[0] if capture_details else result) is False
