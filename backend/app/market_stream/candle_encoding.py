"""Deterministic candle encoding and the retained-window encode memo.

Split out of checkpoint.py to keep that module under its file-size cap, and to
put the encode memo next to the encoder it memoises.

The memo exists because the trader re-saves on every close and the retained
window grows with uptime, so re-encoding the whole window each flush costs
O(window) per flush forever. py-spy profiles across ~2h of prod uptime attribute
a monotonically growing share of trader samples to the encoder (7.8% at +0h to
26.9% at +2h05), which is the term that starves the event loop.

CORRECTNESS NOTE, learned the hard way: an earlier memo searched for "the
largest identity-aligned overlap" between the previous window and the new one,
and its mirror branch silently DROPPED prepended candles from the checkpoint
payload - the Lua tail check only compares the final element, so nothing
downstream caught it. Memoising on candle IDENTITY instead makes that class of
bug unrepresentable: a candle is either already encoded, and its real encoding
is reused, or it is not, and it is encoded.

Entries hold a strong reference to their candle, so a live entry's id() cannot be
recycled by a different object - that is what makes id() a sound cache key here.
Without the reference, an amended candle's id could be reused by another object
and return a stale encoding.

See backend/tests/market_stream/test_checkpoint_encode_differential.py, which
differential-tests this against encoding every candle from scratch.
"""

import functools
import json

from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP


def _encode_candle(candle: ClosedCandle) -> str:
    """Deterministic candle encoding: a pure function of the candle's fields
    AS FORMATTED. The cache below is keyed on the formatted strings, never on
    the candle: value-equal Decimals ("100.50" == "100.5") hash alike, and a
    candle-keyed cache returned whichever formatting was encoded first.
    """
    interval = TIMEFRAME_MAP.get(candle.timeframe)
    if interval is None:
        raise ValueError("checkpoint timeframe is unsupported")
    if candle.start < 0 or candle.start % interval != 0:
        raise ValueError("checkpoint candle start is not timeframe-aligned")
    return _encode_fields(
        candle.start, str(candle.open), str(candle.high), str(candle.low), str(candle.close),
        str(candle.volume), candle.trade_count, candle._synthetic, candle._synthetic_count,
        candle._synthetic_total, candle._exchange_native,
    )


@functools.lru_cache(maxsize=16384)
def _encode_fields(
    start: int, open_: str, high: str, low: str, close: str, volume: str,
    trade_count: int, synthetic: bool, synthetic_count: int, synthetic_total: int,
    exchange_native: bool = False,
) -> str:
    """JSON for already-formatted fields; retry-heavy paths re-encode the same
    retained candles on every flush, so repeats are cached."""
    payload = {
        "v": 2,
        "s": start,
        "o": open_,
        "h": high,
        "l": low,
        "c": close,
        "q": volume,
        "n": trade_count,
        "x": synthetic,
        "xn": synthetic_count,
        "xt": synthetic_total,
    }
    if exchange_native:
        payload["e"] = True
    return json.dumps(payload, separators=(",", ":"))


class EncodedWindowMemo:
    """Per-series memo of encoded retained candles, keyed on candle identity.

    Bounded by the retained window: entries for candles that have left the
    window are evicted on the next flush, so the memo cannot grow with uptime.
    Pruned wholesale when series are reconfigured.
    """

    __slots__ = ("_by_series",)

    def __init__(self) -> None:
        self._by_series: dict[tuple[str, str], dict[int, tuple[ClosedCandle, str]]] = {}

    def prune(self, valid: set[tuple[str, str]]) -> None:
        self._by_series = {
            series: entry for series, entry in self._by_series.items()
            if series in valid
        }

    def encode(
        self,
        series: tuple[str, str],
        history: tuple[ClosedCandle, ...],
    ) -> tuple[str, ...]:
        cache = self._by_series.get(series)
        if cache is None:
            cache = {}
            self._by_series[series] = cache
        keep: set[int] = set()
        encoded_list: list[str] = []
        for candle in history:
            key = id(candle)
            entry = cache.get(key)
            if entry is None:
                encoded = _encode_candle(candle)
            else:
                encoded = entry[1]
            encoded_list.append(encoded)
            keep.add(key)
            cache[key] = (candle, encoded)
        if len(cache) > len(keep):
            for stale in [key for key in cache if key not in keep]:
                del cache[stale]
        return tuple(encoded_list)

    def size(self, series: tuple[str, str]) -> int:
        cache = self._by_series.get(series)
        return 0 if cache is None else len(cache)
