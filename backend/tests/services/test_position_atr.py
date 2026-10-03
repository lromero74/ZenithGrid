"""ATR(14) feed for the price bar: shared Wilder formula, per-pair cache, fail-soft."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.services import position_atr
from app.strategies.safety_order_spacing import calculate_atr


def _raw(n, step=1.0):
    """n raw (reverse-chronological, string) candles with a steady high-low range."""
    out = []
    for i in range(n):
        base = 100.0 + i * step
        out.append({"start": str(1000 + i * 60), "low": str(base - 1), "high": str(base + 1),
                    "open": str(base), "close": str(base), "volume": "1"})
    return list(reversed(out))


@pytest.fixture(autouse=True)
def _clear_cache():
    position_atr._atr_cache._cache.clear()


def test_atr_matches_shared_wilder_formula_regardless_of_order():
    raw = _raw(30)
    chrono = sorted(raw, key=lambda c: int(c["start"]))
    expected = calculate_atr(
        [float(c["high"]) for c in chrono], [float(c["low"]) for c in chrono],
        [float(c["close"]) for c in chrono],
    )
    assert expected is not None
    assert position_atr.atr_14_from_raw_candles(raw) == pytest.approx(expected)


def test_too_few_candles_or_garbage_is_none():
    assert position_atr.atr_14_from_raw_candles(_raw(10)) is None
    assert position_atr.atr_14_from_raw_candles([{"start": "x"}]) is None


def test_timeframe_defaults_to_five_minute():
    assert position_atr.atr_timeframe({}) == "FIVE_MINUTE"
    assert position_atr.atr_timeframe({"timeframe": "ONE_HOUR"}) == "ONE_HOUR"


def test_load_map_fetches_once_per_pair_and_caches():
    fetch = AsyncMock(return_value=_raw(30))
    pairs = [("ETH-USD", "FIVE_MINUTE"), ("ETH-USD", "FIVE_MINUTE")]
    with patch.object(position_atr.public_market_data, "get_candles", fetch):
        first = asyncio.run(position_atr.load_atr_14_map(pairs))
        asyncio.run(position_atr.load_atr_14_map(pairs))
    assert first[("ETH-USD", "FIVE_MINUTE")] is not None
    assert fetch.await_count == 1


def test_synthetic_timeframe_and_fetch_failure_give_none():
    fetch = AsyncMock(side_effect=RuntimeError("boom"))
    with patch.object(position_atr.public_market_data, "get_candles", fetch):
        got = asyncio.run(position_atr.load_atr_14_map(
            [("ETH-USD", "THREE_MINUTE"), ("BTC-USD", "ONE_HOUR")]))
    assert got == {("ETH-USD", "THREE_MINUTE"): None, ("BTC-USD", "ONE_HOUR"): None}
    assert fetch.await_count == 1  # synthetic never fetched
