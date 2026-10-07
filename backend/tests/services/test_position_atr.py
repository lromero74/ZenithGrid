"""ATR(14) feed for the price bar: shared Wilder formula over Redis stream history, no network."""
import asyncio
from unittest.mock import patch

import pytest

from app.market_stream.checkpoint import CandleCheckpointStore
from app.services import position_atr
from app.strategies.safety_order_spacing import calculate_atr

TF = "FIVE_MINUTE"
STEP = 300


def _entry(i, product="ETH-USD", step=1.0):
    from app.market_stream.candle_encoding import _encode_fields
    base = 100.0 + i * step
    return _encode_fields(
        1_699_999_800 + i * STEP, str(base), str(base + 1), str(base - 1), str(base), "1", 1, False, 0, 0
    )


class FakeRedis:
    def __init__(self, lists):
        self.lists = lists
        self.keys_read = []

    async def lrange(self, key, start, end):
        self.keys_read.append(key)
        return self.lists.get(key, [])


def _store_key(product="ETH-USD", tf=TF):
    return CandleCheckpointStore(FakeRedis({}), read_only=True).history_key(product, tf)


def _redis_with(n, product="ETH-USD"):
    return FakeRedis({_store_key(product): [_entry(i, product) for i in range(n)]})


def _run(redis, pairs):
    return asyncio.run(position_atr.load_atr_14_map(redis, pairs))


def test_atr_is_the_shared_wilder_formula_over_history():
    redis = _redis_with(30)
    got = _run(redis, [("ETH-USD", TF)])[("ETH-USD", TF)]
    highs = [101.0 + i for i in range(30)]
    lows = [99.0 + i for i in range(30)]
    closes = [100.0 + i for i in range(30)]
    assert got == pytest.approx(calculate_atr(highs, lows, closes))
    assert redis.keys_read == [_store_key()]


def test_short_or_missing_history_is_none():
    assert _run(_redis_with(10), [("ETH-USD", TF)])[("ETH-USD", TF)] is None
    assert _run(FakeRedis({}), [("ETH-USD", TF)])[("ETH-USD", TF)] is None


def test_garbage_history_fails_soft_and_bad_product_does_not_raise():
    bad = FakeRedis({_store_key(): ["not json"]})
    out = _run(bad, [("ETH-USD", TF), ("../evil", TF)])
    assert out == {("ETH-USD", TF): None, ("../evil", TF): None}


def test_uses_external_namespace_when_configured():
    class Cfg:
        namespace = "zenith:market-stream-rs"

    with patch.object(position_atr.ExternalSourceConfig, "from_settings", return_value=Cfg()):
        store = position_atr._history_store(FakeRedis({}))
    assert store.history_key("ETH-USD", TF).startswith("zenith:market-stream-rs:candle-history:")


def test_no_http_client_is_constructed():
    with patch("httpx.AsyncClient") as httpx_client, patch("aiohttp.ClientSession") as aio, \
            patch("app.coinbase_api.public_market_data.get_candles") as pub:
        _run(_redis_with(30), [("ETH-USD", TF)])
    httpx_client.assert_not_called()
    aio.assert_not_called()
    pub.assert_not_called()


def test_timeframe_defaults_to_five_minute():
    assert position_atr.atr_timeframe({}) == "FIVE_MINUTE"
    assert position_atr.atr_timeframe({"timeframe": "ONE_HOUR"}) == "ONE_HOUR"


class SlowRedis(FakeRedis):
    async def lrange(self, key, start, end):
        await asyncio.sleep(30)
        return []


def test_blackholed_redis_is_bounded_and_returns_none(monkeypatch):
    import time
    monkeypatch.setattr(position_atr, "ATR_LOAD_TIMEOUT_SECONDS", 0.05)
    pairs = [("ETH-USD", TF), ("BTC-USD", TF), ("SOL-USD", TF)]
    t0 = time.monotonic()
    got = _run(SlowRedis({}), pairs)
    assert time.monotonic() - t0 < 1.0
    assert got == {p: None for p in pairs}


def test_pair_loads_run_concurrently(monkeypatch):
    import time

    class Delay(FakeRedis):
        async def lrange(self, key, start, end):
            await asyncio.sleep(0.2)
            return []

    pairs = [(f"P{i}-USD", TF) for i in range(5)]
    t0 = time.monotonic()
    _run(Delay({}), pairs)
    assert time.monotonic() - t0 < 0.6
