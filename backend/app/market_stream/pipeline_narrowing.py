"""Per-subscription narrowing of a shared as-of candle snapshot."""

from app.market_stream.models import (
    AsOfCandleSnapshot,
    build_as_of_series,
)
from app.utils.candle_utils import TIMEFRAME_MAP


class StreamNarrowingMixin:
    """Slice subscription views out of a union snapshot (see ``capture_closes``)."""

    def narrow_snapshot(
        self,
        snapshot: AsOfCandleSnapshot,
        requirements: dict[str, int],
    ) -> AsOfCandleSnapshot:
        """Slice a subscription's own view out of a shared as-of snapshot.

        Many subscriptions on the same product usually want different
        lookbacks (and possibly different timeframe subsets), so
        ``capture_closes`` computes one shared ``snapshot`` per (product,
        as-of end) using the union of every subscription's lookback, then
        calls this for each subscription instead of re-fetching the store and
        re-validating every candle per subscription. No lock or store access
        needed: it only rearranges data ``snapshot`` already captured
        atomically under one ``_mutation_lock`` acquisition.
        """
        if not requirements:
            raise ValueError("narrowed snapshot requires candle requirements")
        series_by_timeframe = {item.timeframe: item for item in snapshot.series}
        series = []
        blocked_reasons = []
        for timeframe, lookback in sorted(requirements.items(), key=lambda item: TIMEFRAME_MAP[item[0]]):
            source = series_by_timeframe.get(timeframe)
            if (
                source is None
                or not isinstance(lookback, int)
                or isinstance(lookback, bool)
                or lookback <= 0
                or lookback > source.required_lookback
            ):
                raise ValueError("narrowed snapshot requirements must fit the shared window")
            candles = source.candles[-lookback:] if lookback <= len(source.candles) else source.candles
            item, reasons = build_as_of_series(
                timeframe, lookback, snapshot.as_of_end, candles, source.health, trusted=True,
            )
            series.append(item)
            blocked_reasons.extend(reasons)
        return AsOfCandleSnapshot.from_trusted(
            product_id=snapshot.product_id,
            as_of_end=snapshot.as_of_end,
            series=tuple(series),
            blocked_reasons=tuple(dict.fromkeys(blocked_reasons)),
            best_bid=snapshot.best_bid,
            best_ask=snapshot.best_ask,
        )
