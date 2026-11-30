"""Unit tests for SafetyOrderConditionsMixin grace-cap and DCA reference logic.

Money path, mocks only. Covers: grace-cap percentage precedence (market > bot),
cap inclusive boundary, uncapped grace, DCA reference price by config and
direction, and next-safety-order numbering.
"""

from types import SimpleNamespace
from unittest import mock

import pytest

from app.strategies import safety_order_conditions as soc
from app.strategies.safety_order_conditions import SafetyOrderConditionsMixin

PATCH_ENTRY = "entry_trades_for_position"
PATCH_COUNT = "count_deployed_safety_orders"


class _Strategy(SafetyOrderConditionsMixin):
    def __init__(self, config):
        self.config = config


def _pos(product="BTC-USD", **kw):
    return SimpleNamespace(
        id=kw.pop("id", 7),
        product_id=product,
        direction=kw.pop("direction", "long"),
        average_buy_price=kw.pop("average_buy_price", 100.0),
        short_average_sell_price=kw.pop("short_average_sell_price", None),
        max_quote_allowed=kw.pop("max_quote_allowed", 1000.0),
        **kw,
    )


def _trade(ts, price, quote=10.0):
    return SimpleNamespace(timestamp=ts, price=price, quote_amount=quote)


# --- grace-cap percentage precedence ------------------------------------

def test_market_override_beats_bot_default():
    s = _Strategy({
        "grace_budget_pct": 20.0,
        "grace_budget_pct_by_market": {"BTC-USD": 5.0},
    })
    assert s._resolve_grace_cap_pct(_pos("BTC-USD")) == 5.0


def test_market_lookup_falls_back_to_quote_currency_key():
    s = _Strategy({
        "grace_budget_pct": 20.0,
        "grace_budget_pct_by_market": {"USD": 8.0},
    })
    assert s._resolve_grace_cap_pct(_pos("ETH-USD")) == 8.0


def test_bot_default_used_when_no_market_match():
    s = _Strategy({
        "grace_budget_pct": 20.0,
        "grace_budget_pct_by_market": {"ETH-USD": 1.0},
    })
    assert s._resolve_grace_cap_pct(_pos("BTC-USD")) == 20.0


@pytest.mark.parametrize("bad", [0, -5, True, "abc", None])
def test_non_positive_or_invalid_cap_means_uncapped(bad):
    s = _Strategy({"grace_budget_pct": bad})
    assert s._resolve_grace_cap_pct(_pos()) is None


def test_no_cap_configured_is_uncapped():
    assert _Strategy({})._resolve_grace_cap_pct(_pos()) is None


# --- cap boundary and uncapped state ------------------------------------

def test_uncapped_grace_always_passes_the_cap_check():
    s = _Strategy({})
    assert s._check_grace_cap(_pos(), 1e9) is True


def test_cap_is_inclusive_at_exact_limit():
    s = _Strategy({"grace_budget_pct": 10.0})
    state = (10.0, 1000.0, 0.0, 100.0)  # spent 0, cap 100
    with mock.patch.object(s, "_grace_spend_state", return_value=state):
        assert s._check_grace_cap(_pos(), 100.0) is True
        assert s._check_grace_cap(_pos(), 100.01) is False


def test_spend_already_counted_reduces_headroom():
    s = _Strategy({"grace_budget_pct": 10.0})
    # 90 already spent of a 100 cap
    state = (10.0, 1000.0, 90.0, 100.0)
    with mock.patch.object(s, "_grace_spend_state", return_value=state):
        assert s._check_grace_cap(_pos(), 10.0) is True
        assert s._check_grace_cap(_pos(), 10.5) is False


def test_spend_state_is_none_when_uncapped():
    s = _Strategy({})
    assert s._grace_spend_state(_pos()) is None


def test_spend_is_measured_against_original_budget_not_current():
    s = _Strategy({"grace_budget_pct": 10.0})
    pos = _pos(max_quote_allowed=1150.0)
    with mock.patch.object(s, "_grace_original_budget", return_value=1000.0):
        cap_pct, baseline, spent, cap = s._grace_spend_state(pos)
    assert (cap_pct, baseline) == (10.0, 1000.0)
    assert spent == pytest.approx(150.0)
    assert cap == pytest.approx(100.0)


# --- DCA reference price -------------------------------------------------

def test_average_price_reference_is_default_for_longs():
    s = _Strategy({})
    pos = _pos(average_buy_price=95.0)
    assert s._get_dca_reference_price(pos, []) == 95.0


def test_base_order_reference_uses_earliest_entry():
    s = _Strategy({"dca_target_reference": "base_order"})
    trades = [_trade(9, 120.0), _trade(2, 80.0)]
    assert s._get_dca_reference_price(_pos(), trades) == 80.0


def test_last_buy_reference_uses_latest_entry():
    s = _Strategy({"dca_target_reference": "last_buy"})
    trades = [_trade(2, 80.0), _trade(9, 120.0)]
    assert s._get_dca_reference_price(_pos(), trades) == 120.0


def test_reference_falls_back_to_average_when_entry_price_missing():
    s = _Strategy({"dca_target_reference": "base_order"})
    trades = [_trade(1, 0.0)]  # zero price: not usable
    pos = _pos(average_buy_price=95.0)
    assert s._get_dca_reference_price(pos, trades) == 95.0


def test_short_reference_uses_short_average_sell_price():
    s = _Strategy({})
    pos = _pos(direction="short", short_average_sell_price=105.0,
               average_buy_price=0.0)
    assert s._get_dca_reference_price(pos, []) == 105.0


def test_short_without_average_uses_first_sell_not_zero_buy_average():
    s = _Strategy({})
    pos = _pos(direction="short", short_average_sell_price=None,
               average_buy_price=0.0)
    trades = [_trade(4, 110.0), _trade(1, 108.0)]
    assert s._get_dca_reference_price(pos, trades) == 108.0


# --- next safety-order number -------------------------------------------

def test_no_position_means_first_safety_order():
    assert _Strategy({})._so_next_order_number(None) == 1


def test_next_order_is_deployed_levels_plus_one():
    s = _Strategy({})
    with mock.patch.object(soc, PATCH_ENTRY, return_value=["t1", "t2"]), \
            mock.patch.object(soc, PATCH_COUNT, return_value=2):
        assert s._so_next_order_number(_pos()) == 3


# --- mutation-driven additions (T-test-gaps-1b) --------------------------
# Each block pins a survivor of the AST operator-flip check (see #16830).

from app.strategies.indicator_order_sizing import (  # noqa: E402
    IndicatorOrderSizingMixin,
)

PM = "app.trading_engine.position_manager"
PATCH_EXPECTED = f"{PM}.calculate_expected_position_budget"
PATCH_MAXDEAL = f"{PM}.calculate_max_deal_cost"


class _Base:
    def _calculate_traditional_indicators(self, *args):
        return {}


class _Full(SafetyOrderConditionsMixin, IndicatorOrderSizingMixin, _Base):
    def __init__(self, config):
        self.config = config
        self._so_override_index = {}
        self._so_extra_tf_indicators = {}
        self.phase_evaluator = mock.Mock()
        self.indicator_calculator = mock.Mock()
        self.safety_order_conditions = None
        self.safety_order_logic = "and"

    def _prev_cache_key(self, timeframe):
        return f"prev-{timeframe}"

    def _conditions_for_direction(self, kind, direction, expression):
        return expression


def _dca(strat, price, signal=True, direction="long", count=0, avg=100.0):
    pos = _pos(direction=direction, average_buy_price=avg,
               short_average_sell_price=(
                   avg if direction == "short" else None))
    details = []
    with mock.patch.object(soc, PATCH_ENTRY, return_value=[]), \
            mock.patch.object(soc, PATCH_COUNT, return_value=count):
        met = strat._evaluate_dca_price_condition(pos, price, signal, details)
    return met, details


DCA_CFG = {"price_deviation": 2.0}


def test_long_trigger_met_exactly_at_price():
    assert _dca(_Full(DCA_CFG), 98.0)[0] is True


def test_long_one_cent_above_trigger_not_met():
    assert _dca(_Full(DCA_CFG), 98.01)[0] is False


def test_long_one_cent_below_trigger_met():
    assert _dca(_Full(DCA_CFG), 97.99)[0] is True


def test_short_trigger_met_exactly_at_price():
    assert _dca(_Full(DCA_CFG), 102.0, direction="short")[0] is True


def test_short_one_cent_below_trigger_not_met():
    assert _dca(_Full(DCA_CFG), 101.99, direction="short")[0] is False


def test_short_one_cent_above_trigger_met():
    assert _dca(_Full(DCA_CFG), 102.01, direction="short")[0] is True


def test_next_order_number_is_deployed_count_plus_one():
    # count 1 -> next order 2 -> trigger 96; 99 is above it (not met)
    assert _dca(_Full(DCA_CFG), 99.0, count=1)[0] is False
    assert _dca(_Full(DCA_CFG), 96.0, count=1)[0] is True


def test_indicator_signal_false_blocks_a_met_price():
    assert _dca(_Full(DCA_CFG), 97.0, signal=False)[0] is False


def test_unmet_price_blocks_a_true_indicator_signal():
    assert _dca(_Full(DCA_CFG), 99.0, signal=True)[0] is False


def test_price_drop_detail_records_trigger_and_result():
    met, details = _dca(_Full(DCA_CFG), 97.0)
    assert met is True
    assert details == [{
        "type": "price_drop", "timeframe": "required",
        "operator": "less_equal",
        "threshold": pytest.approx(98.0), "actual_value": 97.0, "result": True,
    }]


# grace original budget ------------------------------------------------

def _budget(strat, *, snapshot="unset", expected=0.0, max_deal=0.0,
            max_quote=1000.0, entries=()):
    pos = _pos(max_quote_allowed=max_quote)
    if snapshot != "unset":
        pos.strategy_config_snapshot = snapshot
    with mock.patch(PATCH_EXPECTED, return_value=expected) as exp, \
            mock.patch(PATCH_MAXDEAL, return_value=max_deal) as mdc, \
            mock.patch.object(soc, PATCH_ENTRY, return_value=list(entries)):
        result = strat._grace_original_budget(pos)
    return result, exp, mdc


def test_dict_snapshot_is_used_as_budget_config():
    s = _Full({"a": 1})
    _, exp, _ = _budget(s, snapshot={"snap": 2}, expected=500.0)
    assert exp.call_args.args[0] == {"snap": 2}


def test_non_dict_truthy_snapshot_falls_back_to_live_config():
    s = _Full({"live": 1})
    _, exp, _ = _budget(s, snapshot="not-a-dict", expected=500.0)
    assert exp.call_args.args[0] == {"live": 1}


def test_empty_snapshot_falls_back_to_live_config():
    s = _Full({"live": 1})
    _, exp, _ = _budget(s, snapshot={}, expected=500.0)
    assert exp.call_args.args[0] == {"live": 1}


def test_positive_expected_budget_wins():
    result, _, mdc = _budget(_Full({}), expected=500.0, max_deal=300.0)
    assert result == 500.0
    mdc.assert_not_called()


def test_zero_expected_falls_to_max_deal_cost():
    result, _, _ = _budget(_Full({}), expected=0.0, max_deal=300.0)
    assert result == 300.0


def test_negative_expected_falls_to_max_deal_cost():
    result, _, _ = _budget(_Full({}), expected=-5.0, max_deal=300.0)
    assert result == 300.0


def test_zero_both_falls_back_to_max_quote_allowed():
    result, _, _ = _budget(_Full({}), expected=0.0, max_deal=0.0,
                           max_quote=1000.0)
    assert result == 1000.0


def test_missing_max_quote_allowed_is_zero():
    result, _, _ = _budget(_Full({}), expected=0.0, max_deal=0.0,
                           max_quote=None)
    assert result == 0.0


def test_recorded_base_is_passed_to_max_deal_cost():
    s = _Full({"c": 1})
    _, _, mdc = _budget(s, expected=0.0, max_deal=300.0,
                        entries=[_trade(1, 100.0, quote=40.0)])
    assert mdc.call_args.args == ({"c": 1}, 40.0)


def test_no_entries_passes_zero_base_to_max_deal_cost():
    _, _, mdc = _budget(_Full({}), expected=0.0, max_deal=300.0)
    assert mdc.call_args.args[1] == 0.0


# grace-cap reason arithmetic -----------------------------------------

def test_cap_reason_reports_spent_plus_overallocation():
    s = _Full({})
    state = (10.0, 1000.0, 50.0, 100.0)  # 50 spent, cap 100
    with mock.patch.object(s, "_grace_spend_state", return_value=state):
        reason = s._grace_cap_reason(_pos(), 3, 60.0)
    assert "safety order #3" in reason
    assert "extra 110.00000000 > 100.00000000" in reason


# candle gate in traditional indicators -------------------------------

def _candles(n):
    return [{"close": 1.0}] * n


def test_no_extra_timeframes_returns_base_snapshot_untouched():
    s = _Full({})
    assert s._calculate_traditional_indicators({}, [], 10) == {}
    s.indicator_calculator.calculate_all_indicators.assert_not_called()


def test_short_timeframe_candles_are_marked_missing_not_computed():
    s = _Full({})
    s._so_extra_tf_indicators = {"1h": {"rsi"}}
    out = s._calculate_traditional_indicators(
        {"1h": _candles(9)}, [], 10)
    assert "not enough 1h candles: 9/10" in out["1h_missing_reason"]
    s.indicator_calculator.calculate_all_indicators.assert_not_called()


def test_exactly_enough_candles_are_computed():
    s = _Full({})
    s._so_extra_tf_indicators = {"1h": {"rsi"}}
    calc = s.indicator_calculator.calculate_all_indicators
    calc.return_value = {"rsi": 50.0}
    out = s._calculate_traditional_indicators({"1h": _candles(10)}, [], 10)
    assert out["1h_rsi"] == 50.0


def test_already_missing_timeframe_is_skipped():
    class _Base2:
        def _calculate_traditional_indicators(self, *a):
            return {"1h_missing_reason": "earlier"}
    s = _Full({})
    s.__class__ = type("F2", (SafetyOrderConditionsMixin, _Base2), {
        "_prev_cache_key": _Full._prev_cache_key,
        "__init__": _Full.__init__,
    })
    s._so_extra_tf_indicators = {"1h": {"rsi"}}
    out = s._calculate_traditional_indicators({"1h": _candles(50)}, [], 10)
    assert out == {"1h_missing_reason": "earlier"}
    s.indicator_calculator.calculate_all_indicators.assert_not_called()


# timeframe key parsing -----------------------------------------------

def test_no_override_index_means_no_extra_timeframes():
    assert _Full({})._build_so_extra_tf_indicators() == {}


def test_override_keys_group_by_their_timeframe_prefix():
    s = _Full({})
    s._so_override_index = {2: {"conditions": "x"}}
    s.phase_evaluator.get_required_indicators_from_expression.return_value = [
        "ONE_HOUR_rsi", "FOUR_HOUR_macd", "rsi", "ONE_HOUR_bbands",
    ]
    assert s._build_so_extra_tf_indicators() == {
        "ONE_HOUR": {"rsi", "bbands"}, "FOUR_HOUR": {"macd"},
    }


# SO-override selection in _so_level_eval ----------------------------

def test_global_conditions_used_for_orders_without_override():
    s = _Full({})
    s.safety_order_conditions = "EXPR_GLOBAL"
    s._so_override_index = {2: {"conditions": "EXPR2", "logic": "or",
                                "source": "override"}}
    ev = mock.Mock()
    ev.evaluate_expression.return_value = (True, [])
    with mock.patch.object(soc, "PhaseConditionEvaluator", return_value=ev):
        out = s._so_level_eval(1, {}, None, "long")
    assert ev.evaluate_expression.call_args.args[0] == "EXPR_GLOBAL"
    assert out["source"] == "global"


def test_override_conditions_used_for_their_order_only():
    s = _Full({})
    s.safety_order_conditions = "EXPR_GLOBAL"
    s._so_override_index = {2: {"conditions": "EXPR2", "logic": "or",
                                "source": "override"}}
    ev = mock.Mock()
    ev.evaluate_expression.return_value = (False, [])
    with mock.patch.object(soc, "PhaseConditionEvaluator", return_value=ev):
        out = s._so_level_eval(2, {}, None, "long")
    call = ev.evaluate_expression.call_args.args
    assert call[0] == "EXPR2" and call[3] == "or"
    assert out["source"] == "override" and out["signal"] is False
