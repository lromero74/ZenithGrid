from decimal import Decimal

import pytest

from app.market_stream.models import ClosedCandle
from app.market_stream.rollups import SUPPORTED_STREAM_TIMEFRAMES, rollup_closed_candles
from app.utils.candle_utils import TIMEFRAME_MAP, aggregate_candles


def _candle(
    start: int,
    price: str,
    *,
    volume: str = "1",
    trade_count: int = 1,
    timeframe: str = "ONE_MINUTE",
) -> ClosedCandle:
    value = Decimal(price)
    return ClosedCandle(
        product_id="BTC-USD",
        timeframe=timeframe,
        start=start,
        open=value,
        high=value + Decimal("1"),
        low=value - Decimal("1"),
        close=value,
        volume=Decimal(volume),
        trade_count=trade_count,
    )


def test_supported_stream_timeframes_use_authoritative_inventory():
    assert SUPPORTED_STREAM_TIMEFRAMES == tuple(TIMEFRAME_MAP)


def test_rollup_aligns_to_utc_boundary_and_excludes_partial_groups():
    candles = [_candle(start, str(100 + index)) for index, start in enumerate([60, 120, 180, 240, 300])]

    rolled = rollup_closed_candles(candles, "THREE_MINUTE")

    assert len(rolled) == 1
    assert rolled[0].start == 180
    assert rolled[0].open == Decimal("102")
    assert rolled[0].close == Decimal("104")
    assert rolled[0].volume == Decimal("3")
    assert rolled[0].trade_count == 3


def test_shared_aggregate_helper_marks_unaligned_and_gapped_groups_partial():
    candles = [
        {"start": 60, "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1},
        {"start": 120, "open": 100, "high": 102, "low": 99, "close": 101, "volume": 1},
        {"start": 180, "open": 101, "high": 103, "low": 100, "close": 102, "volume": 1},
        {"start": 300, "open": 102, "high": 104, "low": 101, "close": 103, "volume": 1},
    ]

    result = aggregate_candles(candles, 3, base_interval_seconds=60)

    assert [candle["start"] for candle in result] == [0, 180]
    assert all(candle["_partial"] is True for candle in result)


def test_one_minute_rollup_is_identity():
    candles = [_candle(0, "100"), _candle(60, "101")]

    assert rollup_closed_candles(candles, "ONE_MINUTE") == tuple(candles)


def test_rollup_rejects_unknown_timeframe():
    try:
        rollup_closed_candles([_candle(0, "100")], "NINETY_MINUTE")
    except ValueError as exc:
        assert "timeframe" in str(exc)
    else:
        raise AssertionError("unknown timeframe must be rejected")


@pytest.mark.parametrize("timeframe", [value for value in TIMEFRAME_MAP if value != "ONE_MINUTE"])
def test_all_supported_rollup_timeframes_emit_complete_utc_aligned_candle(timeframe):
    factor = TIMEFRAME_MAP[timeframe] // 60
    candles = [_candle(index * 60, str(100 + index)) for index in range(factor)]

    rolled = rollup_closed_candles(candles, timeframe)

    assert len(rolled) == 1
    assert rolled[0].start == 0
    assert rolled[0].trade_count == factor
    assert rolled[0].volume == Decimal(factor)


def test_rollup_fills_coinbase_no_trade_interval_before_aggregation():
    candles = [_candle(0, "100"), _candle(60, "101"), _candle(120, "102")]
    candles.pop(1)

    rolled = rollup_closed_candles(candles, "THREE_MINUTE")

    assert len(rolled) == 1
    assert rolled[0].open == Decimal("100")
    assert rolled[0].close == Decimal("102")
    assert rolled[0].volume == Decimal("2")


@pytest.mark.parametrize("starts", [(60, 120), (0, 60)])
def test_rollup_fills_quiet_target_window_edges_when_bounds_are_authoritative(starts):
    candles = [_candle(start, str(100 + index)) for index, start in enumerate(starts)]

    rolled = rollup_closed_candles(
        candles,
        "THREE_MINUTE",
        source_start=0,
        source_end=180,
        prior_close=Decimal("99") if starts[0] > 0 else None,
    )

    assert len(rolled) == 1
    assert rolled[0].start == 0
    assert rolled[0].volume == Decimal("2")
    assert rolled[0].trade_count == 2


def test_rollup_rejects_quiet_leading_edge_without_causal_seed():
    candles = [_candle(60, "100"), _candle(120, "101")]

    with pytest.raises(ValueError, match="prior close"):
        rollup_closed_candles(candles, "THREE_MINUTE", source_start=0, source_end=180)


def test_rollup_fills_fully_quiet_authoritative_window_from_prior_close():
    rolled = rollup_closed_candles(
        (),
        "ONE_MINUTE",
        source_start=60,
        source_end=180,
        prior_close=Decimal("99"),
        product_id="QUIET-USD",
        source_timeframe="ONE_MINUTE",
    )

    assert [candle.start for candle in rolled] == [60, 120]
    assert all(candle.product_id == "QUIET-USD" for candle in rolled)
    assert all(candle.close == Decimal("99") for candle in rolled)
    assert all(candle.volume == 0 and candle.trade_count == 0 for candle in rolled)
    assert all(candle._synthetic is True for candle in rolled)


def test_empty_rollup_without_explicit_identity_preserves_legacy_empty_result():
    assert rollup_closed_candles(
        (),
        "ONE_MINUTE",
        source_start=60,
        source_end=180,
        prior_close=Decimal("99"),
    ) == ()


def test_rollup_aggregates_fully_quiet_authoritative_source_window():
    rolled = rollup_closed_candles(
        (),
        "THREE_MINUTE",
        source_start=0,
        source_end=180,
        prior_close=Decimal("99"),
        product_id="QUIET-USD",
        source_timeframe="ONE_MINUTE",
    )

    assert len(rolled) == 1
    assert rolled[0].start == 0
    assert rolled[0].close == Decimal("99")
    assert rolled[0].volume == 0
    assert rolled[0].trade_count == 0
    assert rolled[0]._synthetic is True
    assert rolled[0]._synthetic_count == 3
    assert rolled[0]._synthetic_total == 3


@pytest.mark.parametrize("timeframe", ["FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_HOUR"])
def test_native_target_rollup_preserves_fully_synthetic_safety_flag(timeframe):
    rolled = rollup_closed_candles(
        (),
        timeframe,
        source_start=0,
        source_end=TIMEFRAME_MAP[timeframe],
        prior_close=Decimal("99"),
        product_id="QUIET-USD",
        source_timeframe="ONE_MINUTE",
    )

    assert len(rolled) == 1
    assert rolled[0]._synthetic is True
    assert rolled[0]._synthetic_count == 0
    assert rolled[0]._synthetic_total == 0


def test_bounded_same_timeframe_normalization_preserves_synthetic_provenance():
    candle = ClosedCandle(
        product_id="THIN-USD",
        timeframe="ONE_MINUTE",
        start=0,
        open=Decimal("99"),
        high=Decimal("99"),
        low=Decimal("99"),
        close=Decimal("99"),
        volume=Decimal("0"),
        trade_count=0,
        _synthetic=True,
    )

    normalized = rollup_closed_candles((candle,), "ONE_MINUTE", source_start=0, source_end=60)

    assert normalized[0]._synthetic is True


def test_rollup_does_not_publish_duplicate_boundary_group():
    candles = [_candle(0, "100"), _candle(60, "101"), _candle(120, "102"), _candle(120, "102")]

    assert rollup_closed_candles(candles, "THREE_MINUTE") == ()


def test_rollup_can_use_authoritative_synthetic_base_timeframe():
    candles = [
        _candle(0, "100", timeframe="FIVE_MINUTE"),
        _candle(300, "101", timeframe="FIVE_MINUTE"),
    ]

    rolled = rollup_closed_candles(candles, "TEN_MINUTE")

    assert len(rolled) == 1
    assert rolled[0].timeframe == "TEN_MINUTE"
    assert rolled[0].start == 0
    assert rolled[0].trade_count == 2
