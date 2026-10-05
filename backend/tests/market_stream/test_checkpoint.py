import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.market_stream.checkpoint import CandleCheckpointStore, CheckpointBatchError, CheckpointError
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


def _synthetic_candle() -> ClosedCandle:
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe="ONE_MINUTE",
        start=1783857600,
        open=Decimal("120000.10"),
        high=Decimal("120000.10"),
        low=Decimal("120000.10"),
        close=Decimal("120000.10"),
        volume=Decimal("0"),
        trade_count=0,
        _synthetic=True,
    )


@pytest.mark.asyncio
async def test_checkpoint_round_trips_compact_decimal_candle():
    redis = MagicMock()
    redis.get = AsyncMock()
    redis_pipeline = MagicMock()
    redis_pipeline.execute = AsyncMock(return_value=[True])
    redis.pipeline.return_value = redis_pipeline
    store = CandleCheckpointStore(redis, ttl_seconds=3600)
    redis.get.return_value = None

    await store.save_checkpoint(_candle())

    key, raw = redis_pipeline.set.call_args.args
    payload = json.loads(raw)
    assert key == "zenith:market-stream:candle:BTC-USD:ONE_MINUTE"
    assert payload == {
        "v": 2,
        "s": 1783857600,
        "o": "120000.10",
        "h": "120001.20",
        "l": "119999.90",
        "c": "120000.50",
        "q": "1.25",
        "n": 12,
        "x": False,
        "xn": 0,
        "xt": 0,
    }
    assert "trades" not in payload
    assert redis_pipeline.set.call_args.kwargs == {"ex": 3600}
    redis_pipeline.execute.assert_awaited_once_with()

    redis.get.return_value = raw
    loaded = await store.load_checkpoint("BTC-USD", "ONE_MINUTE")
    assert loaded == _candle()


@pytest.mark.asyncio
async def test_checkpoint_round_trips_synthetic_provenance():
    redis = MagicMock()
    redis.get = AsyncMock()
    redis_pipeline = MagicMock()
    redis_pipeline.execute = AsyncMock(return_value=[True])
    redis.pipeline.return_value = redis_pipeline
    store = CandleCheckpointStore(redis)

    await store.save_checkpoint(_synthetic_candle())
    redis.get.return_value = redis_pipeline.set.call_args.args[1]

    assert await store.load_checkpoint("BTC-USD", "ONE_MINUTE") == _synthetic_candle()


@pytest.mark.asyncio
async def test_v1_checkpoint_loads_with_default_synthetic_provenance():
    redis = AsyncMock()
    redis.get.return_value = json.dumps({
        "v": 1,
        "s": 1783857600,
        "o": "120000.10",
        "h": "120001.20",
        "l": "119999.90",
        "c": "120000.50",
        "q": "1.25",
        "n": 12,
    })

    assert await CandleCheckpointStore(redis).load_checkpoint("BTC-USD", "ONE_MINUTE") == _candle()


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
        {
            "v": 2, "s": 60, "o": "1", "h": "1", "l": "1", "c": "1", "q": "0", "n": 0,
            "x": "true", "xn": 0, "xt": 0,
        },
        {
            "v": 2, "s": 60, "o": "1", "h": "1", "l": "1", "c": "1", "q": "0", "n": 0,
            "x": True, "xn": 2, "xt": 1,
        },
    ],
)
async def test_malformed_numeric_or_unaligned_checkpoint_fails_closed(payload):
    redis = AsyncMock()
    redis.get.return_value = json.dumps(payload)

    with pytest.raises(CheckpointError):
        await CandleCheckpointStore(redis).load_checkpoint("BTC-USD", "ONE_MINUTE")


@pytest.mark.asyncio
async def test_checkpoint_ttl_exceeds_long_timeframe_interval():
    redis = MagicMock()
    redis_pipeline = MagicMock()
    redis_pipeline.execute = AsyncMock(return_value=[True])
    redis.pipeline.return_value = redis_pipeline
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

    assert redis_pipeline.set.call_args.kwargs["ex"] > 86_400
    assert redis_pipeline.set.call_args.args[0].endswith("BTC-PERP-INTX:ONE_DAY")


def test_checkpoint_rejects_unknown_timeframe_and_unsafe_product_id():
    store = CandleCheckpointStore(AsyncMock())

    with pytest.raises(ValueError):
        store.checkpoint_key("../../secret", "ONE_MINUTE")
    with pytest.raises(ValueError):
        store.checkpoint_key("BTC-USD", "NINETY_MINUTE")


@pytest.mark.asyncio
async def test_checkpoint_rejects_misaligned_candle_before_redis_write():
    redis = MagicMock()
    candle = _candle()
    object.__setattr__(candle, "start", candle.start + 1)

    with pytest.raises(ValueError, match="aligned"):
        await CandleCheckpointStore(redis).save_checkpoint(candle)

    redis.pipeline.assert_not_called()


@pytest.mark.asyncio
async def test_checkpoint_batch_uses_bounded_nontransactional_redis_pipelines():
    redis = MagicMock()
    first_pipeline = MagicMock()
    first_pipeline.execute = AsyncMock(return_value=[True] * 250)
    second_pipeline = MagicMock()
    second_pipeline.execute = AsyncMock(return_value=[True])
    redis.pipeline.side_effect = (first_pipeline, second_pipeline)
    candles = tuple(_candle() for _ in range(251))

    await CandleCheckpointStore(redis).save_checkpoints(candles)

    assert redis.pipeline.call_count == 2
    redis.pipeline.assert_called_with(transaction=False)
    assert first_pipeline.set.call_count == 250
    assert second_pipeline.set.call_count == 1
    first_pipeline.execute.assert_awaited_once_with()
    second_pipeline.execute.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_checkpoint_batch_validates_every_candle_before_redis_write():
    redis = MagicMock()
    invalid = _candle()
    object.__setattr__(invalid, "start", invalid.start + 1)

    with pytest.raises(ValueError, match="aligned"):
        await CandleCheckpointStore(redis).save_checkpoints((_candle(), invalid))

    redis.pipeline.assert_not_called()


@pytest.mark.asyncio
async def test_checkpoint_batch_failure_reports_only_current_and_unattempted_candles():
    redis = MagicMock()
    first_pipeline = MagicMock()
    first_pipeline.execute = AsyncMock(return_value=[True] * 250)
    second_pipeline = MagicMock()
    second_pipeline.execute = AsyncMock(side_effect=ConnectionError("redis unavailable"))
    redis.pipeline.side_effect = (first_pipeline, second_pipeline)
    candles = tuple(_candle() for _ in range(251))

    with pytest.raises(CheckpointBatchError) as error:
        await CandleCheckpointStore(redis).save_checkpoints(candles, timeout_seconds=5)

    assert error.value.failed_count == 1
    first_pipeline.execute.assert_awaited_once_with()
    second_pipeline.execute.assert_awaited_once_with()


def test_encode_candle_reuses_cache_for_identical_candles():
    from app.market_stream.candle_encoding import _encode_candle, _encode_fields

    _encode_fields.cache_clear()
    first = _encode_candle(_candle())
    assert _encode_fields.cache_info().misses == 1
    second = _encode_candle(_candle())
    assert first == second
    assert _encode_fields.cache_info().hits >= 1


def test_encode_candle_keeps_each_candles_own_decimal_formatting():
    """Value-equal candles ("100.50" vs "100.5") compare equal, so an
    lru_cache keyed on the candle returned whichever formatting was encoded
    first: stored text depended on process history (found by the Rust
    stream port's golden fixture). Encoding must be a pure function."""
    from decimal import Decimal

    from app.market_stream.checkpoint import _encode_candle
    from app.market_stream.models import ClosedCandle

    def candle(price):
        p = Decimal(price)
        return ClosedCandle(product_id="ETH-USD", timeframe="ONE_MINUTE", start=60, open=p, high=p, low=p,
                            close=p, volume=Decimal("1"), trade_count=1)

    first = _encode_candle(candle("100.50"))
    second = _encode_candle(candle("100.5"))
    assert '"o":"100.50"' in first
    assert '"o":"100.5"' in second and '"o":"100.50"' not in second
