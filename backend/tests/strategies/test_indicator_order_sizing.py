"""Unit tests for IndicatorOrderSizingMixin (money path; mocks only)."""

from types import SimpleNamespace
from unittest import mock

import pytest

from app.strategies import indicator_order_sizing as sizing
from app.strategies.indicator_order_sizing import IndicatorOrderSizingMixin

PATCH_ENTRY = "entry_trades_for_position"
PATCH_PLAN = "target_price_from_plan"


class _Strategy(IndicatorOrderSizingMixin):
    def __init__(self, config):
        self.config = config


def _position(**kw):
    return SimpleNamespace(
        id=kw.pop("id", 1),
        safety_order_plan=kw.pop("safety_order_plan", None),
        max_quote_allowed=kw.pop("max_quote_allowed", 1000.0),
        total_quote_spent=kw.pop("total_quote_spent", 300.0),
        **kw,
    )


def _price(strategy, entry, order_number, direction="long", **kw):
    return strategy.calculate_safety_order_price(
        entry, order_number, direction, **kw
    )


# --- calculate_safety_order_price: static deviation ---------------------

@pytest.mark.parametrize(
    "order_number,expected", [(1, 98.0), (2, 96.0), (3, 94.0)]
)
def test_long_safety_prices_step_down_linearly(order_number, expected):
    s = _Strategy({"price_deviation": 2.0})
    assert _price(s, 100.0, order_number) == pytest.approx(expected)


def test_short_safety_prices_step_up_linearly():
    s = _Strategy({"price_deviation": 2.0})
    assert _price(s, 100.0, 2, "short") == pytest.approx(104.0)


def test_order_zero_returns_entry_price_unchanged():
    s = _Strategy({"price_deviation": 2.0})
    assert _price(s, 100.0, 0) == pytest.approx(100.0)
    assert _price(s, 100.0, -1, "short") == pytest.approx(100.0)


def test_geometric_step_scale_accumulates_series():
    # deviation 1, scale 2: order 2 -> 1 + 2 = 3 %
    s = _Strategy({"price_deviation": 1.0, "safety_order_step_scale": 2.0})
    assert _price(s, 100.0, 2) == pytest.approx(97.0)


def test_missing_config_uses_documented_defaults():
    # defaults: deviation 2.0, step_scale 1.0
    s = _Strategy({})
    assert _price(s, 100.0, 1) == pytest.approx(98.0)


# --- locked ATR plan wins over static deviation -------------------------

def test_locked_plan_price_wins_when_present():
    s = _Strategy({"price_deviation": 2.0})
    pos = _position(safety_order_plan={"x": 1})
    plan = mock.patch.object(sizing, PATCH_PLAN, return_value=50.0)
    with plan as fake:
        assert _price(s, 100.0, 1, position=pos) == 50.0
    fake.assert_called_once_with({"x": 1}, 1, 100.0, "long")


def test_no_locked_plan_falls_back_to_static_deviation():
    s = _Strategy({"price_deviation": 2.0})
    pos = _position(safety_order_plan=None)
    plan = mock.patch.object(sizing, PATCH_PLAN, return_value=None)
    with plan:
        assert _price(s, 100.0, 1, position=pos) == pytest.approx(98.0)


# --- _calculate_safety_order_amount: recorded base order ----------------

def test_safety_amount_scales_off_recorded_entry_base():
    # recorded base 40; 50 % safety; volume scale 2; order 3 -> 20 * 2**2
    s = _Strategy({
        "safety_order_type": "percentage_of_base",
        "safety_order_percentage": 50.0,
        "safety_order_volume_scale": 2.0,
    })
    entry = SimpleNamespace(timestamp=1, quote_amount=40.0)
    patch = mock.patch.object(sizing, PATCH_ENTRY, return_value=[entry])
    with patch:
        amount = s._calculate_safety_order_amount(_position(), 2, 3)
    assert amount == pytest.approx(80.0)


def test_earliest_entry_trade_is_the_base_not_the_latest():
    s = _Strategy({"safety_order_percentage": 100.0})
    trades = [
        SimpleNamespace(timestamp=5, quote_amount=99.0),
        SimpleNamespace(timestamp=1, quote_amount=40.0),  # real base
    ]
    patch = mock.patch.object(sizing, PATCH_ENTRY, return_value=trades)
    with patch:
        assert s._recorded_base_order_size(_position()) == pytest.approx(40.0)


# --- failure / fallback paths -------------------------------------------

def test_malformed_quote_amount_falls_back_to_zero_recorded_base():
    s = _Strategy({})
    bad = SimpleNamespace(timestamp=1, quote_amount="not-a-number")
    patch = mock.patch.object(sizing, PATCH_ENTRY, return_value=[bad])
    with patch:
        assert s._recorded_base_order_size(_position()) == 0.0


def test_zero_quote_amount_is_not_a_usable_base():
    s = _Strategy({})
    zero = SimpleNamespace(timestamp=1, quote_amount=0.0)
    patch = mock.patch.object(sizing, PATCH_ENTRY, return_value=[zero])
    with patch:
        assert s._recorded_base_order_size(_position()) == 0.0


def test_manual_mode_without_trades_uses_total_spent_average():
    # no usable base: total 300 / (1 + 2 safety orders) = 100 base
    s = _Strategy({"safety_order_percentage": 100.0})
    patch = mock.patch.object(sizing, PATCH_ENTRY, return_value=[])
    with patch:
        base = s._manual_base_order_size(_position(total_quote_spent=300.0), 2)
    assert base == pytest.approx(100.0)
