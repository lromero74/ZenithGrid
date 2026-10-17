"""Regression (Claude review): gate telemetry can never kill a valid buy.

_log_entry_gate_telemetry runs inside _decide_buy's try, whose except
releases the ceiling slot and re-raises; an exception there would both
kill the buy and disturb the slot. _stash_trend_direction runs after
signal detection; an exception there would break the pair task. Both
must degrade to silence.
"""

from unittest.mock import MagicMock

import pytest

from app.trading_engine.signal_processor import buy_gate_helpers
from app.monitor import pair_signal_helpers


def _ctx():
    ctx = MagicMock()
    ctx.product_id = "KAVA-USDC"
    return ctx


def _strategy(threshold=50):
    strategy = MagicMock()
    strategy.config = {"min_confluence_score": threshold}
    return strategy


def _signal():
    return {
        "base_order_signal": True,
        "condition_details": {"base_order": [{"result": True}]},
    }


@pytest.mark.asyncio
async def test_telemetry_survives_raising_helpers(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("telemetry blew up")

    monkeypatch.setattr(
        "app.utils.entry_gates.compute_confluence_score", _boom
    )
    # Must return normally (None), not raise into _decide_buy's try.
    assert await buy_gate_helpers._log_entry_gate_telemetry(_ctx(), _strategy(), _signal()) is None


@pytest.mark.asyncio
async def test_telemetry_survives_broken_ctx():
    # strategy=None, signal_data=None: still no raise.
    assert await buy_gate_helpers._log_entry_gate_telemetry(_ctx(), None, None) is None


def test_stash_survives_raising_trend(monkeypatch):
    def _boom(candles):
        raise RuntimeError("trend blew up")

    monkeypatch.setattr("app.utils.entry_gates.trend_direction", _boom)
    signal = {"base_order_signal": True}
    pair_signal_helpers._stash_trend_direction(
        signal,
        {"trend_timeframe": "ONE_HOUR"},
        {"ONE_HOUR": [{"close": 1.0}, {"close": 2.0}]},
    )
    assert "trend_direction" not in signal


def test_stash_survives_garbage_inputs():
    signal = {"base_order_signal": True}
    pair_signal_helpers._stash_trend_direction(signal, None, None)
    pair_signal_helpers._stash_trend_direction(None, {}, {})
    assert "trend_direction" not in signal
