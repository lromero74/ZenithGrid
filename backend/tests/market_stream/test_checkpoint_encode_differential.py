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


def _candle(start: int, product_id: str = "BTC-USD", base: str | None = None) -> ClosedCandle:
    """A candle. ``base`` sets the price independently of ``start``, so a
    same-start CORRECTION (new values, same start) can be expressed."""
    open_ = Decimal(base) if base is not None else Decimal("100")
    close = open_ + Decimal("10.5")
    return ClosedCandle(
        product_id=product_id,
        timeframe="ONE_MINUTE",
        start=start,
        open=open_,
        high=close + Decimal("1"),
        low=open_ - Decimal("1") if open_ > 1 else Decimal("0.5"),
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
                # Same START, different VALUES. This is the shape a same-start
                # correction takes in prod, and it is what makes the memo's
                # identity key load-bearing: keying on candle.start instead of
                # id() would reuse the stale encoding for the amended candle
                # and pass every other assertion in this file.
                window = list(window)
                corrected = Decimal(f"{200 + rng.randint(0, 9)}.5")
                window[-1] = ClosedCandle(
                    product_id=product,
                    timeframe="ONE_MINUTE",
                    start=window[-1].start,
                    open=corrected,
                    high=corrected + Decimal("2"),
                    low=corrected - Decimal("1"),
                    close=corrected,
                    volume=Decimal("99"),
                    trade_count=rng.randint(1, 9),
                )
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


def test_same_start_correction_is_not_served_from_the_memo(real_market_stream_redis):
    """A corrected candle (same start, different values) must re-encode.

    Keyed on identity, the memo must not return the PRE-correction encoding for
    a candle that was replaced. Keying on candle.start instead of id() would
    return it and pass everything else in this file.
    """
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    store.set_history_capacities({SERIES: 8})
    original = _candle(BASE_START, base="100.0")
    corrected = _candle(BASE_START, base="200.0")
    assert original != corrected, "the fixture must build genuinely different values"
    assert original.start == corrected.start, "the correction must share the start"
    first = store._encoded_candles.encode(SERIES, (original,))
    second = store._encoded_candles.encode(SERIES, (corrected,))
    assert second == _naive((corrected,))
    assert second != first, (
        "the memo returned the pre-correction encoding for a corrected candle"
    )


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
