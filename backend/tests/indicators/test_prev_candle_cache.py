"""Guards for the prior-closed-candle indicator cache (keyed by candle timestamp, never evaluation time)."""
from unittest.mock import patch

import pytest

from app.constants import PREV_CANDLE_CACHE_MAX_ENTRIES
from app.indicators import indicator_calculator as ic
from app.indicators.indicator_calculator import IndicatorCalculator

KEY = ("BTC-USD", "THREE_MINUTE")
REQ = {"rsi_14", "bb_upper_20_2", "bb_lower_20_2"}


def _candles(n=60, last_close=None, t0=1_000_000):
    closes = [100.0 + (i % 7) + i * 0.3 for i in range(n)]
    if last_close is not None:
        closes[-1] = last_close
    return [{"start": str(t0 + i * 180), "open": c, "high": c + 0.2, "low": c - 0.2, "close": c,
             "volume": 5.0} for i, c in enumerate(closes)]


@pytest.fixture(autouse=True)
def _clear():
    ic.clear_prev_candle_cache()
    yield
    ic.clear_prev_candle_cache()


def test_cache_hit_equals_fresh_recompute():
    calc = IndicatorCalculator()
    candles = _candles()
    fresh = calc.calculate_all_indicators(candles, REQ, calculate_previous=True)
    first = calc.calculate_all_indicators(candles, REQ, calculate_previous=True, prev_cache_key=KEY)
    hit = calc.calculate_all_indicators(candles, REQ, calculate_previous=True, prev_cache_key=KEY)
    assert first == fresh and hit == fresh


def test_hit_skips_prev_recompute_and_same_candle_new_price_reuses():
    calc = IndicatorCalculator()
    key = ("BTC-USD", "THREE_MINUTE")
    calls = []
    real = IndicatorCalculator.calculate_all_indicators

    def spy(self, candles, req, calculate_previous=False, **kw):
        calls.append(calculate_previous)
        return real(self, candles, req, calculate_previous=calculate_previous, **kw)

    with patch.object(IndicatorCalculator, "calculate_all_indicators", spy):
        calc.calculate_all_indicators(_candles(), REQ, calculate_previous=True, prev_cache_key=key)
        miss_calls = len(calls)
        calls.clear()
        # later evaluation, same closed candles, live price moved
        calc.calculate_all_indicators(_candles(last_close=150.0), REQ, calculate_previous=True, prev_cache_key=key)
        hit_calls = len(calls)
    # outer call + one recursive prev compute on a miss; outer call only on a hit
    assert miss_calls == 2 and hit_calls == 1


def test_new_candle_close_invalidates():
    calc = IndicatorCalculator()
    key = ("BTC-USD", "THREE_MINUTE")
    calc.calculate_all_indicators(_candles(60), REQ, calculate_previous=True, prev_cache_key=key)
    longer = _candles(61)
    got = calc.calculate_all_indicators(longer, REQ, calculate_previous=True, prev_cache_key=key)
    fresh = calc.calculate_all_indicators(longer, REQ, calculate_previous=True)
    assert got == fresh
    assert ic.prev_candle_cache_size() == 2


def test_different_product_or_timeframe_do_not_share():
    calc = IndicatorCalculator()
    candles = _candles()
    calc.calculate_all_indicators(candles, REQ, calculate_previous=True, prev_cache_key=("A", "THREE_MINUTE"))
    calc.calculate_all_indicators(candles, REQ, calculate_previous=True, prev_cache_key=("B", "THREE_MINUTE"))
    calc.calculate_all_indicators(candles, REQ, calculate_previous=True, prev_cache_key=("A", "FIVE_MINUTE"))
    assert ic.prev_candle_cache_size() == 3


def test_cache_is_bounded():
    calc = IndicatorCalculator()
    candles = _candles()
    for i in range(PREV_CANDLE_CACHE_MAX_ENTRIES + 25):
        calc.calculate_all_indicators(candles, REQ, calculate_previous=True, prev_cache_key=(f"P{i}", "T"))
    assert ic.prev_candle_cache_size() == PREV_CANDLE_CACHE_MAX_ENTRIES


def test_no_key_means_no_caching():
    calc = IndicatorCalculator()
    calc.calculate_all_indicators(_candles(), REQ, calculate_previous=True)
    assert ic.prev_candle_cache_size() == 0
