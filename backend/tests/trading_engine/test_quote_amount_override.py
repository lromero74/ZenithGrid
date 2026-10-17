"""Unit tests for webhook quote amount override helper."""
import pytest
from app.trading_engine.signal_processor.buy_gate_helpers import _apply_quote_amount_override


def test_no_override_passthrough():
    assert _apply_quote_amount_override({}, 10.0, 100.0) == 10.0
    assert _apply_quote_amount_override({"_quote_amount_override": None}, 10.0, 100.0) == 10.0


def test_override_reduces_engine_size():
    # override 5 < engine 10 → 5
    assert _apply_quote_amount_override(
        {"_quote_amount_override": 5.0}, 10.0, 100.0
    ) == pytest.approx(5.0)


def test_override_capped_by_engine():
    # override 50 > engine 10 → 10
    assert _apply_quote_amount_override(
        {"_quote_amount_override": 50.0}, 10.0, 100.0
    ) == pytest.approx(10.0)


def test_override_capped_by_balance():
    assert _apply_quote_amount_override(
        {"_quote_amount_override": 50.0}, 100.0, 8.0
    ) == pytest.approx(8.0)


def test_invalid_override_ignored():
    assert _apply_quote_amount_override(
        {"_quote_amount_override": -1}, 10.0, 100.0
    ) == 10.0
