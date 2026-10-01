"""``tp_condition_armed`` is the "exit criteria currently met, waiting only on
the profit floor" flag the UI glow reads. It must clear when the indicator
leaves the crossed side, without changing when the bot sells."""
from types import SimpleNamespace

from app.schemas.position import PositionResponse
from app.strategies.indicator_based import IndicatorBasedStrategy

KEY = 'FIVE_MINUTE_rsi_14'
CONDITION = {'type': 'rsi', 'operator': 'crossing_above', 'value': 70,
             'direction': 'long', 'timeframe': 'FIVE_MINUTE'}


def _strategy(previous_rsi):
    strategy = IndicatorBasedStrategy({'take_profit_conditions': [CONDITION]})
    strategy.previous_indicators = {KEY: previous_rsi}
    return strategy


def _tp_signal(strategy, rsi, position):
    return strategy._evaluate_phase_conditions({KEY: rsi}, 100, position)[4]


def test_armed_stays_armed_while_indicator_holds_crossed_side():
    position = SimpleNamespace(direction='long', tp_condition_armed=True)
    assert _tp_signal(_strategy(80), 80, position) is True
    assert position.tp_condition_armed is True


def test_armed_clears_when_indicator_reverts():
    position = SimpleNamespace(direction='long', tp_condition_armed=True)
    assert _tp_signal(_strategy(80), 60, position) is False
    assert position.tp_condition_armed is False


def test_recross_after_revert_still_signals_without_the_arm():
    """Clearing is behaviour-neutral: a fresh crossing fires on its own."""
    position = SimpleNamespace(direction='long', tp_condition_armed=True)
    _tp_signal(_strategy(80), 60, position)
    assert position.tp_condition_armed is False
    assert _tp_signal(_strategy(60), 75, position) is True


def test_unarmed_position_is_untouched():
    position = SimpleNamespace(direction='long', tp_condition_armed=False)
    assert _tp_signal(_strategy(50), 55, position) is False
    assert position.tp_condition_armed is False


def test_no_position_is_safe():
    assert _tp_signal(_strategy(50), 55, None) is False


def test_position_response_exposes_armed_flag():
    field = PositionResponse.model_fields['tp_condition_armed']
    assert field.default is None
