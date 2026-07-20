"""UTC-aligned closed-candle rollups using the shared aggregation formula."""

from decimal import Decimal

from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import SYNTHETIC_TIMEFRAMES, TIMEFRAME_MAP, aggregate_candles, fill_candle_gaps


SUPPORTED_STREAM_TIMEFRAMES = tuple(TIMEFRAME_MAP)


def rollup_closed_candles(
    one_minute_candles: list[ClosedCandle] | tuple[ClosedCandle, ...],
    timeframe: str,
    *,
    source_start: int | None = None,
    source_end: int | None = None,
    prior_close: Decimal | None = None,
    product_id: str | None = None,
    source_timeframe: str | None = None,
) -> tuple[ClosedCandle, ...]:
    if timeframe not in TIMEFRAME_MAP:
        raise ValueError(f"unsupported candle timeframe: {timeframe}")
    if one_minute_candles:
        product_ids = {candle.product_id for candle in one_minute_candles}
        if len(product_ids) != 1:
            raise ValueError("rollup candles must belong to one product")
        source_timeframes = {candle.timeframe for candle in one_minute_candles}
        if len(source_timeframes) != 1:
            raise ValueError("rollup candles must use one source timeframe")
        resolved_product_id = next(iter(product_ids))
        resolved_source_timeframe = next(iter(source_timeframes))
        if product_id is not None and product_id != resolved_product_id:
            raise ValueError("rollup product identity does not match source candles")
        if source_timeframe is not None and source_timeframe != resolved_source_timeframe:
            raise ValueError("rollup source timeframe does not match source candles")
    else:
        if source_start is None or source_end is None or prior_close is None:
            return ()
        if product_id is None and source_timeframe is None:
            return ()
        if not product_id or source_timeframe is None:
            raise ValueError("quiet rollup requires product and source timeframe identity")
        resolved_product_id = product_id
        resolved_source_timeframe = source_timeframe
    source_timeframe = resolved_source_timeframe
    if source_timeframe not in TIMEFRAME_MAP:
        raise ValueError(f"unsupported source candle timeframe: {source_timeframe}")
    if timeframe == source_timeframe and source_start is None:
        return tuple(one_minute_candles)
    source_interval = TIMEFRAME_MAP[source_timeframe]
    if (
        timeframe != source_timeframe
        and (TIMEFRAME_MAP[timeframe] <= source_interval or TIMEFRAME_MAP[timeframe] % source_interval)
    ):
        raise ValueError("rollup target must be a larger multiple of the source timeframe")

    factor = TIMEFRAME_MAP[timeframe] // source_interval
    if (source_start is None) != (source_end is None):
        raise ValueError("rollup source bounds must be provided together")
    if source_start is not None and (
        source_start < 0
        or source_end <= source_start
        or source_start % TIMEFRAME_MAP[timeframe]
        or source_end % TIMEFRAME_MAP[timeframe]
    ):
        raise ValueError("rollup source bounds must contain complete UTC-aligned target windows")
    source = [
        {
            "start": candle.start,
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "volume": candle.volume,
            "trade_count": candle.trade_count,
            "_synthetic": candle._synthetic,
            "_synthetic_count": candle._synthetic_count,
            "_synthetic_total": candle._synthetic_total,
        }
        for candle in sorted(one_minute_candles, key=lambda item: item.start)
    ]
    if source_start is not None:
        if source and (source[0]["start"] < source_start or source[-1]["start"] >= source_end):
            raise ValueError("rollup candles must stay within the authoritative source bounds")
    span = (
        (source_end - source_start) // source_interval
        if source_start is not None
        else ((source[-1]["start"] - source[0]["start"]) // source_interval) + 1
    )
    source = fill_candle_gaps(
        source,
        source_interval,
        max_candles=max(len(source), span),
        window_start=source_start,
        window_end=source_end,
        prior_close=prior_close,
    )
    if not source:
        return ()
    aggregated = (
        source
        if factor == 1
        else aggregate_candles(
            source,
            factor,
            base_interval_seconds=source_interval,
            include_partial=False,
            use_decimal=True,
        )
    )
    if factor > 1 and timeframe not in SYNTHETIC_TIMEFRAMES:
        for candle in aggregated:
            candle.pop("_synthetic_count", None)
            candle.pop("_synthetic_total", None)
    return tuple(
        ClosedCandle(
            product_id=resolved_product_id,
            timeframe=timeframe,
            start=int(candle["start"]),
            open=Decimal(candle["open"]),
            high=Decimal(candle["high"]),
            low=Decimal(candle["low"]),
            close=Decimal(candle["close"]),
            volume=Decimal(candle["volume"]),
            trade_count=int(candle.get("trade_count", 0)),
            _synthetic=bool(candle.get("_synthetic", False)),
            _synthetic_count=int(candle.get("_synthetic_count", 0)),
            _synthetic_total=int(candle.get("_synthetic_total", 0)),
        )
        for candle in aggregated
    )
