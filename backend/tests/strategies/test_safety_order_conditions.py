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
