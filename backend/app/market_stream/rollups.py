"""UTC-aligned closed-candle rollups using the shared aggregation formula."""

from decimal import Decimal

from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP, aggregate_candles


SUPPORTED_STREAM_TIMEFRAMES = tuple(TIMEFRAME_MAP)


def rollup_closed_candles(
    one_minute_candles: list[ClosedCandle] | tuple[ClosedCandle, ...],
    timeframe: str,
) -> tuple[ClosedCandle, ...]:
    if timeframe not in TIMEFRAME_MAP:
        raise ValueError(f"unsupported candle timeframe: {timeframe}")
    if not one_minute_candles:
        return ()
    product_ids = {candle.product_id for candle in one_minute_candles}
    if len(product_ids) != 1:
        raise ValueError("rollup candles must belong to one product")
    source_timeframes = {candle.timeframe for candle in one_minute_candles}
    if len(source_timeframes) != 1:
        raise ValueError("rollup candles must use one source timeframe")
    source_timeframe = next(iter(source_timeframes))
    if source_timeframe not in TIMEFRAME_MAP:
        raise ValueError(f"unsupported source candle timeframe: {source_timeframe}")
    if timeframe == source_timeframe:
        return tuple(one_minute_candles)
    source_interval = TIMEFRAME_MAP[source_timeframe]
    if TIMEFRAME_MAP[timeframe] <= source_interval or TIMEFRAME_MAP[timeframe] % source_interval:
        raise ValueError("rollup target must be a larger multiple of the source timeframe")

    factor = TIMEFRAME_MAP[timeframe] // source_interval
    source = [
        {
            "start": candle.start,
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
            "trade_count": candle.trade_count,
        }
        for candle in one_minute_candles
    ]
    aggregated = aggregate_candles(
        source,
        factor,
        base_interval_seconds=source_interval,
        include_partial=False,
        use_decimal=True,
    )
    product_id = next(iter(product_ids))
    return tuple(
        ClosedCandle(
            product_id=product_id,
            timeframe=timeframe,
            start=int(candle["start"]),
            open=Decimal(candle["open"]),
            high=Decimal(candle["high"]),
            low=Decimal(candle["low"]),
            close=Decimal(candle["close"]),
            volume=Decimal(candle["volume"]),
            trade_count=int(candle["trade_count"]),
        )
        for candle in aggregated
    )
