"""Guard: crossing operators compare against the PRIOR CLOSED CANDLE, never the previous evaluation.

Regression for the 2026 prod incident: trader loop starvation made evaluations hours apart, and the
E10 shortcut fed the previous *evaluation's* snapshot in as the "prev candle" value, so a cross on
the latest closed candle was never seen and deals in profit never exited.
"""
import pytest

from app.strategies.indicator_based import IndicatorBasedStrategy

TF = "THREE_MINUTE"


def _candles(closes):
    return [
        {"start": str(1_000_000 + i * 180), "open": c, "high": c + 0.1, "low": c - 0.1,
         "close": c, "volume": 10.0}
        for i, c in enumerate(closes)
    ]


def _rising(n=58):
    return [100.0 + i for i in range(n)]


def _strategy(operator="crossing_below", conditions_key="take_profit_conditions", value=70):
    cond = [{"type": "rsi", "operator": operator, "value": value, "period": 14, "timeframe": TF}]
    return IndicatorBasedStrategy({conditions_key: cond, "take_profit_percentage": 1.0})


# 2h-old evaluation snapshots
STALE_BELOW = {f"{TF}_rsi_14": 50.0, f"{TF}_price": 150.0}
STALE_ABOVE = {f"{TF}_rsi_14": 95.0, f"{TF}_price": 150.0}


@pytest.mark.asyncio
async def test_cross_on_latest_closed_candle_seen_despite_stale_cache():
    # closed[-3] RSI high (>=70); closed[-2] big drop -> RSI < 70; last candle is the open one
    closes = _rising() + [140.0, 140.0]
    sig = await _strategy().analyze_signal(
        _candles(closes), 140.0, {TF: _candles(closes)}, previous_indicators_cache=STALE_BELOW)
    assert sig["take_profit_signal"] is True


@pytest.mark.asyncio
async def test_prev_value_is_prior_candle_not_stale_snapshot():
    closes = _rising() + [140.0, 138.0, 138.0]  # already below for two closed candles
    sig = await _strategy().analyze_signal(
        _candles(closes), 138.0, {TF: _candles(closes)}, previous_indicators_cache=STALE_ABOVE)
    assert sig["indicators"][f"prev_{TF}_rsi_14"] < 70


@pytest.mark.asyncio
async def test_no_cross_while_rising():
    closes = _rising() + [160.0, 161.0]
    sig = await _strategy().analyze_signal(_candles(closes), 161.0, {TF: _candles(closes)})
    assert sig["take_profit_signal"] is False


@pytest.mark.asyncio
async def test_first_evaluation_after_restart_detects_cross_with_empty_caches():
    closes = _rising() + [140.0, 140.0]
    sig = await _strategy().analyze_signal(_candles(closes), 140.0, {TF: _candles(closes)})
    assert sig["take_profit_signal"] is True


@pytest.mark.asyncio
async def test_prev_indicator_independent_of_previous_evaluation_snapshot():
    closes = _rising() + [140.0, 140.0]
    a = await _strategy().analyze_signal(_candles(closes), 140.0, {TF: _candles(closes)})
    b = await _strategy().analyze_signal(
        _candles(closes), 140.0, {TF: _candles(closes)}, previous_indicators_cache=STALE_BELOW)
    assert a["indicators"][f"prev_{TF}_rsi_14"] == b["indicators"][f"prev_{TF}_rsi_14"]


@pytest.mark.asyncio
@pytest.mark.parametrize("conditions_key", ["base_order_conditions", "safety_order_conditions",
                                            "take_profit_conditions"])
async def test_crossing_above_all_phases_use_candle_prev(conditions_key):
    # falling then sharp rebound on closed[-2]: RSI crosses above 30
    closes = [200.0 - i for i in range(58)] + [180.0, 180.0]
    s = _strategy(operator="crossing_above", conditions_key=conditions_key, value=30)
    sig = await s.analyze_signal(
        _candles(closes), 180.0, {TF: _candles(closes)}, previous_indicators_cache={f"{TF}_rsi_14": 60.0})
    key = conditions_key.replace("_conditions", "_signal")
    assert sig[key] is True
