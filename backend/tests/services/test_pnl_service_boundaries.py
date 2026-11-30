"""Boundary pins for pnl_service (mutation audit module 2, T-money-audit-m2).

Each boundary is pinned at the exact edge and one step either side, with the
exact expected number, so comparison-operator mutants are killed.
"""
from types import SimpleNamespace

import pytest

from app.services.pnl_service import (
    DEFAULT_TAKER_FEE_RATE,
    calculate_profit,
    fee_adjusted_tp_floor,
    position_exit_fee_rate,
    tp_min_profit_price,
)


def _long(spent, base, entry_fees=None):
    return SimpleNamespace(
        direction="long",
        total_quote_spent=spent,
        total_base_acquired=base,
        entry_fees_quote=entry_fees,
    )


def _short(sold_quote, sold_base, entry_fees=None, spent=0.0):
    return SimpleNamespace(
        direction="short",
        total_quote_spent=spent,
        short_total_sold_quote=sold_quote,
        short_total_sold_base=sold_base,
        entry_fees_quote=entry_fees,
    )


# L74: spent <= 0 -> short notional fallback. Exactly zero spent must switch to
# the short-sell notional; a mutant using `<` would leave spent at 0.
def test_fee_rate_zero_spent_uses_short_notional_exactly():
    pos = _short(sold_quote=500.0, sold_base=1.0, entry_fees=5.0, spent=0.0)
    assert position_exit_fee_rate(pos) == pytest.approx(0.01)


def test_fee_rate_zero_spent_and_zero_short_notional_falls_back():
    pos = _short(sold_quote=0.0, sold_base=0.0, entry_fees=5.0, spent=0.0)
    assert position_exit_fee_rate(pos) == DEFAULT_TAKER_FEE_RATE


def test_fee_rate_one_unit_spent_uses_spent_not_short_notional():
    pos = _long(spent=1.0, base=1.0, entry_fees=0.5)
    pos.short_total_sold_quote = 500.0
    assert position_exit_fee_rate(pos) == pytest.approx(0.5)


# L80: spent > 0 and entry_fee > 0. Zero entry fee is the legacy boundary and
# must return the default rate exactly (not 0.0).
def test_fee_rate_zero_entry_fee_returns_default_exactly():
    pos = _long(spent=100.0, base=1.0, entry_fees=0.0)
    assert position_exit_fee_rate(pos) == DEFAULT_TAKER_FEE_RATE


def test_fee_rate_tiny_positive_entry_fee_is_used():
    pos = _long(spent=100.0, base=1.0, entry_fees=1e-6)
    assert position_exit_fee_rate(pos) == pytest.approx(1e-8)


# L98: fee_adjusted_tp_floor guard 0.0 <= f < 1.0. A fee rate of exactly 1.0 is
# degenerate and must return target_pct unchanged (no divide-by-zero).
def test_tp_floor_fee_rate_exactly_one_returns_target_unchanged():
    pos = _long(spent=100.0, base=1.0, entry_fees=100.0)  # f == 1.0
    assert fee_adjusted_tp_floor(pos, 5.0) == 5.0


def test_tp_floor_fee_rate_just_below_one_applies_formula():
    pos = _long(spent=100.0, base=1.0, entry_fees=99.9)  # f == 0.999
    t, f = 0.05, 0.999
    expected = ((1.0 + f) * (1.0 + t) / (1.0 - f) - 1.0) * 100.0
    assert fee_adjusted_tp_floor(pos, 5.0) == pytest.approx(expected, rel=1e-9)


# L138: tp_min_profit_price guard 0.0 <= rate < 1.0. Rate exactly 1.0 -> None.
def test_tp_min_profit_price_fee_rate_exactly_one_returns_none():
    pos = _long(spent=100.0, base=1.0, entry_fees=100.0)  # rate == 1.0
    assert tp_min_profit_price(pos, 5.0) is None


def test_tp_min_profit_price_fee_rate_just_below_one_returns_price():
    pos = _long(spent=100.0, base=1.0, entry_fees=99.9)  # rate == 0.999
    t, f = 0.05, 0.999
    floor_pct = ((1.0 + f) * (1.0 + t) / (1.0 - f) - 1.0) * 100.0
    expected = 100.0 * (1.0 + floor_pct / 100.0) / 1.0
    assert tp_min_profit_price(pos, 5.0) == pytest.approx(expected, rel=1e-9)


# L136: spent <= 0 or base <= 0 -> None. Exact zero on either side is None; one
# unit above is a number.
def test_tp_min_profit_price_zero_base_returns_none():
    pos = _long(spent=100.0, base=0.0, entry_fees=1.0)
    assert tp_min_profit_price(pos, 1.0) is None


def test_tp_min_profit_price_zero_spent_returns_none():
    pos = _long(spent=0.0, base=1.0, entry_fees=0.0)
    assert tp_min_profit_price(pos, 1.0) is None


def test_tp_min_profit_price_tiny_base_returns_a_price():
    pos = _long(spent=100.0, base=1e-9, entry_fees=1.0)  # rate 0.01
    f, t = 0.01, 0.01
    floor_pct = ((1.0 + f) * (1.0 + t) / (1.0 - f) - 1.0) * 100.0
    expected = 100.0 * (1.0 + floor_pct / 100.0) / 1e-9
    assert tp_min_profit_price(pos, 1.0) == pytest.approx(expected, rel=1e-9)


# L171: short entry fees via `getattr(...) or 0.0`. None and 0.0 are both zero
# entry fees; a set value of 1.0 is subtracted exactly.
def test_short_profit_none_and_zero_entry_fees_are_identical():
    fee = DEFAULT_TAKER_FEE_RATE
    expected_profit = 100.0 - 0.0 - 90.0 - 90.0 * fee
    for entry in (None, 0.0):
        pos = _short(sold_quote=100.0, sold_base=1.0, entry_fees=entry)
        out = calculate_profit(pos, 90.0)
        assert out["profit_quote"] == pytest.approx(expected_profit, rel=1e-12)


def test_short_profit_subtracts_a_real_entry_fee_exactly():
    pos = _short(sold_quote=100.0, sold_base=1.0, entry_fees=1.0)
    out = calculate_profit(pos, 90.0)
    # exit rate is calibrated from the entry leg: 1.0 / 100.0 = 0.01
    assert out["profit_quote"] == pytest.approx(100.0 - 1.0 - 90.0 - 90.0 * 0.01, rel=1e-12)
