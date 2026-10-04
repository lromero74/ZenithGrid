"""Guards: cached prior-candle indicators keep crossing detection correct and cheap."""
from unittest.mock import patch

import pytest

from app.indicators import indicator_calculator as ic
from app.indicators.indicator_calculator import IndicatorCalculator
from app.strategies.indicator_based import IndicatorBasedStrategy

TF = "THREE_MINUTE"
STALE_BELOW = {f"{TF}_rsi_14": 50.0, f"{TF}_price": 150.0}


def _candles(closes):
    return [
        {"start": str(1_000_000 + i * 180), "open": c, "high": c + 0.1, "low": c - 0.1,
         "close": c, "volume": 10.0}
        for i, c in enumerate(closes)
    ]


def _strategy():
    cond = [{"type": "rsi", "operator": "crossing_below", "value": 70, "period": 14, "timeframe": TF}]
    return IndicatorBasedStrategy({"take_profit_conditions": cond, "take_profit_percentage": 1.0})


RISING = [100.0 + i for i in range(58)]


@pytest.fixture(autouse=True)
def _clear():
    ic.clear_prev_candle_cache()
    yield
    ic.clear_prev_candle_cache()


@pytest.mark.asyncio
async def test_cached_prev_still_detects_cross_and_new_candle_invalidates():
    closes = RISING + [140.0, 140.0]
    kw = dict(product_id="BTC-USD", previous_indicators_cache=STALE_BELOW)
    a = await _strategy().analyze_signal(_candles(closes), 140.0, {TF: _candles(closes)}, **kw)
    b = await _strategy().analyze_signal(_candles(closes), 139.0, {TF: _candles(closes)}, **kw)  # hit
    assert a["take_profit_signal"] is True and b["take_profit_signal"] is True
    assert a["indicators"][f"prev_{TF}_rsi_14"] == b["indicators"][f"prev_{TF}_rsi_14"]
    closes2 = RISING + [140.0, 138.0, 138.0]  # next candle closed: prior candle now already below
    c = await _strategy().analyze_signal(_candles(closes2), 138.0, {TF: _candles(closes2)}, **kw)
    assert c["indicators"][f"prev_{TF}_rsi_14"] != a["indicators"][f"prev_{TF}_rsi_14"]


@pytest.mark.asyncio
async def test_compute_calls_per_evaluation_return_to_old_count_on_hit():
    closes = RISING + [140.0, 140.0]
    counts = []
    real = IndicatorCalculator.calculate_all_indicators

    def spy(self, *a, **k):
        counts.append(1)
        return real(self, *a, **k)

    per_eval = []
    with patch.object(IndicatorCalculator, "calculate_all_indicators", spy):
        for _ in range(3):
            counts.clear()
            await _strategy().analyze_signal(_candles(closes), 140.0, {TF: _candles(closes)}, product_id="BTC-USD")
            per_eval.append(len(counts))
    print(f"indicator compute calls per evaluation (eval 1,2,3): {per_eval}")
    assert per_eval == [2, 1, 1]  # miss = current + prior; hit = 1 (the old E10 count)
