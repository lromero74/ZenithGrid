import json
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.checkpoint import CandleCheckpointStore, CheckpointError
from app.market_stream.models import ClosedCandle


def _candle() -> ClosedCandle:
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=1783857600,
        open=Decimal("120000.10"),
        high=Decimal("120001.20"),
        low=Decimal("119999.90"),
        close=Decimal("120000.50"),
        volume=Decimal("1.25"),
        trade_count=12,
    )


@pytest.mark.asyncio
async def test_checkpoint_round_trips_compact_decimal_candle():
    redis = AsyncMock()
    store = CandleCheckpointStore(redis, ttl_seconds=3600)
    redis.get.return_value = None

    await store.save_checkpoint(_candle())

    key, raw = redis.set.await_args.args
    payload = json.loads(raw)
    assert key == "zenith:market-stream:candle:BTC-USD:ONE_MINUTE"
    assert payload == {
        "v": 1,
        "s": 1783857600,
        "o": "120000.10",
        "h": "120001.20",
        "l": "119999.90",
        "c": "120000.50",
        "q": "1.25",
        "n": 12,
    }
    assert "trades" not in payload
    assert redis.set.await_args.kwargs == {"ex": 3600}

    redis.get.return_value = raw
    loaded = await store.load_checkpoint("BTC-USD", "ONE_MINUTE")
    assert loaded == _candle()


@pytest.mark.asyncio
async def test_missing_checkpoint_returns_none():
    redis = AsyncMock()
    redis.get.return_value = None

    assert await CandleCheckpointStore(redis).load_checkpoint("BTC-USD", "ONE_MINUTE") is None


@pytest.mark.asyncio
async def test_corrupt_checkpoint_fails_closed():
    redis = AsyncMock()
    redis.get.return_value = '{"v":1,"s":"bad"}'

    with pytest.raises(CheckpointError):
        await CandleCheckpointStore(redis).load_checkpoint("BTC-USD", "ONE_MINUTE")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"v": 1, "s": 60, "o": "bad", "h": "2", "l": "1", "c": "1", "q": "1", "n": 1},
        {"v": 1, "s": 1, "o": "1", "h": "1", "l": "1", "c": "1", "q": "1", "n": 1},
        {"v": 1, "s": True, "o": "1", "h": "1", "l": "1", "c": "1", "q": "1", "n": 1},
    ],
)
async def test_malformed_numeric_or_unaligned_checkpoint_fails_closed(payload):
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)

    with pytest.raises(CheckpointError):
        await CandleCheckpointStore(redis).load_checkpoint("BTC-USD", "ONE_MINUTE")


@pytest.mark.asyncio
async def test_checkpoint_ttl_exceeds_long_timeframe_interval():
    redis = AsyncMock()
    candle = ClosedCandle(
        product_id="BTC-PERP-INTX",
        timeframe="ONE_DAY",
        start=1783814400,
        open=Decimal("1"),
        high=Decimal("1"),
        low=Decimal("1"),
        close=Decimal("1"),
        volume=Decimal("1"),
        trade_count=0,
    )

    await CandleCheckpointStore(redis).save_checkpoint(candle)

    assert redis.set.await_args.kwargs["ex"] > 86_400
    assert redis.set.await_args.args[0].endswith("BTC-PERP-INTX:ONE_DAY")


def test_checkpoint_rejects_unknown_timeframe_and_unsafe_product_id():
    store = CandleCheckpointStore(AsyncMock())

    with pytest.raises(ValueError):
        store.checkpoint_key("../../secret", "ONE_MINUTE")
    with pytest.raises(ValueError):
        store.checkpoint_key("BTC-USD", "NINETY_MINUTE")


@pytest.mark.asyncio
async def test_checkpoint_rejects_misaligned_candle_before_redis_write():
    redis = AsyncMock()
    candle = _candle()
    object.__setattr__(candle, "start", candle.start + 1)

    with pytest.raises(ValueError, match="aligned"):
        await CandleCheckpointStore(redis).save_checkpoint(candle)

    redis.set.assert_not_awaited()
