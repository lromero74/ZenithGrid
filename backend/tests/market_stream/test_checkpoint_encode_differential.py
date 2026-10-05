"""Differential guard: the memoised encoder must equal the per-candle encoder.

The first version of the checkpoint encode memo reused "the largest identity
aligned overlap" between the previous window and the new one, and its mirror
branch silently DROPPED prepended candles from the checkpoint payload: it
returned head + tail without encoding the candles before the overlap. The Lua
tail check only compares the final element, so nothing downstream caught it, and
the persisted checkpoint was SHORT.

The original equivalence check missed it because it constructed a fresh
ClosedCandle for every step, so identity never matched and the memo always took
the full re-encode path. Production reuses FROZEN candle objects across flushes,
so the differential below does too - that is what makes it able to see the bug.

This is the property that matters: whatever the window does, the encoding the
store persists must be byte-identical to encoding every candle from scratch.
"""

import random
from decimal import Decimal

import pytest

from app.market_stream import checkpoint as cp
from app.market_stream.models import ClosedCandle

ONE_MINUTE = 60
BASE_START = 1783857600
SERIES = ("BTC-USD", "ONE_MINUTE")


def _candle(start: int, product_id: str = "BTC-USD") -> ClosedCandle:
    close = Decimal(f"{100 + (start // 60) % 50}.5")
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=Decimal("100"),
        high=close + Decimal("1"),
        low=Decimal("99"),
        close=close,
        volume=Decimal("10"),
        trade_count=5,
    )


def _naive(history):
    """The reference: encode every candle, every time."""
    return tuple(cp._encode_candle(candle) for candle in history)


def _exhaustively_aligned_windows():
    """Every (prior, new) pair of overlapping windows, from a SHARED pool.

    Shared objects matter: identity reuse is the whole mechanism, and building
    fresh candles here is exactly what hid the original corruption.
    """
    pool = {i: _candle(BASE_START + i * ONE_MINUTE) for i in range(10)}
    for a in range(8):
        for b in range(a, 9):
            prior = tuple(pool[i] for i in range(a, b + 1))
            for c in range(8):
                for d in range(c, 9):
                    new = tuple(pool[i] for i in range(c, d + 1))
                    yield prior, new


def test_every_aligned_window_pair_encodes_identically(real_market_stream_redis):
    """No window transition may drop, duplicate or reorder candles."""
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    for prior, new in _exhaustively_aligned_windows():
        store.set_history_capacities({SERIES: len(new) or 1})
        store._encoded_candles.encode(SERIES, prior)
        assert store._encoded_candles.encode(SERIES, new) == _naive(new), (
            f"window {tuple(c.start for c in prior)} -> {tuple(c.start for c in new)} "
            "encoded differently from the per-candle encoder"
        )


@pytest.mark.parametrize("seed", [11, 23, 47, 101, 202])
def test_randomised_window_operations_encode_identically(real_market_stream_redis, seed):
    """append / slide / trim / jump / rewind / prepend / mid-delete / copy / amend."""
    rng = random.Random(seed)
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    pool = {i: _candle(BASE_START + i * ONE_MINUTE) for i in range(60)}
    for trial in range(40):
        product = f"P{rng.randint(0, 2)}-USD"
        series = (product, "ONE_MINUTE")
        store.set_history_capacities({series: rng.choice([4, 6, 12])})
        window = [pool[rng.randint(0, 20)] for _ in range(rng.randint(1, 8))]
        for _ in range(12):
            operation = rng.choice(
                ["append", "slide", "trim", "jump", "rewind", "prepend",
                 "mid_delete", "copy", "amend"]
            )
            if operation == "append":
                window = window + [_candle(BASE_START + rng.randint(20, 59) * ONE_MINUTE, product)]
            elif operation == "slide":
                window = window[1:] + [window[-1]]
            elif operation == "trim":
                window = window[: max(1, len(window) - rng.randint(1, 2))]
            elif operation == "jump":
                window = window + [_candle(BASE_START + rng.randint(60, 90) * ONE_MINUTE, product)]
            elif operation == "rewind":
                window = [_candle(BASE_START + rng.randint(0, 20) * ONE_MINUTE, product)
                          for _ in range(rng.randint(1, 5))]
            elif operation == "prepend":
                window = [pool[rng.randint(0, 7)]] + window
            elif operation == "mid_delete" and len(window) > 2:
                window = window[:1] + window[2:]
            elif operation == "copy":
                window = list(window)
            elif operation == "amend" and len(window) > 1:
                window = list(window)
                window[-1] = _candle(window[-1].start, product)  # same start, new object
            if not window:
                continue
            assert store._encoded_candles.encode(series, tuple(window)) == _naive(window), (
                f"trial={trial} operation={operation} diverged from the "
                "per-candle encoder"
            )


def test_prepend_keeps_the_older_candles(real_market_stream_redis):
    """The exact shape that corrupted payloads: a window gaining OLDER candles."""
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    store.set_history_capacities({SERIES: 10})
    older = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(3, 10))
    newer = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(5, 10))
    store._encoded_candles.encode(SERIES, newer)
    encoded = store._encoded_candles.encode(SERIES, older)
    assert len(encoded) == len(older), (
        f"expected {len(older)} encodings after prepending 2 older candles, "
        f"got {len(encoded)} - candles were dropped from the checkpoint payload"
    )
    assert encoded == _naive(older)


def test_memo_stays_bounded_by_the_window(real_market_stream_redis):
    """The memo is sized by the window, not by uptime."""
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    capacity = 12
    store.set_history_capacities({SERIES: capacity})
    window = tuple(_candle(BASE_START + i * ONE_MINUTE) for i in range(capacity))
    store._encoded_candles.encode(SERIES, window)
    for step in range(200):
        window = window[1:] + (_candle(BASE_START + (capacity + step) * ONE_MINUTE),)
        store._encoded_candles.encode(SERIES, window)
    assert store._encoded_candles.size(SERIES) <= capacity, (
        f"memo grew to {store._encoded_candles.size(SERIES)} entries for a "
        f"{capacity}-candle window across 200 flushes"
    )
