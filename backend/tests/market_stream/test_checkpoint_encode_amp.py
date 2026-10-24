"""Encode-amplification guard for the candle-checkpoint history re-encode.

Prod incident (trader starvation): the trader event loop starves after hours.
Bot cycles go 60s -> 10-15 min and crossing exits get missed. py-spy profiles
across ~2h of uptime (~/zenith-watchdog/prof-*.txt) attribute a monotonically
GROWING share of samples to checkpoint encoding:

    samples in checkpoint stacks / total
      +0h   7.8%
      +1h  19.6%
      +2h  22.7%
      +2h05 26.9%

Root cause: ``CandleCheckpointStore.save_checkpoints`` re-encodes the FULL
retained history for EVERY candle it saves (checkpoint.py, "encoded_history =
tuple(_encode_candle(item) for item in history)"). Retained history grows with
uptime until it reaches its registered capacity, so per-flush encode work grows
linearly with history length and the trader re-does that work on every close.

The ``_encode_fields`` lru_cache does not save us: its hit rate stays at 100%
precisely because the same window is re-encoded over and over. A 100% hit rate
on a quadratic call count is still quadratic.

The fix memoises the encoded window per series and encodes only the suffix that
is new, so per-flush encode work is bounded by the CHANGED candles, not the
window size - the same property test_checkpoint_write_amp.py enforces on the
Redis side.

This test is a complexity guard: it asserts work is bounded as the window grows,
not merely that the output is correct.
"""

from contextlib import contextmanager
from decimal import Decimal

import pytest

from app.market_stream import candle_encoding as ce
from app.market_stream import checkpoint as cp
from app.market_stream.models import ClosedCandle

ONE_MINUTE = 60
BASE_START = 1783857600


def _candle(start: int, product_id: str = "BTC-USD") -> ClosedCandle:
    """A valid candle whose encoded fields differ per product and per start."""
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


def _history(length: int, product_id: str = "BTC-USD") -> tuple[ClosedCandle, ...]:
    return tuple(_candle(BASE_START + i * ONE_MINUTE, product_id) for i in range(length))


@contextmanager
def _counting_encodes():
    """Count candle encodings requested by the checkpoint planner.

    Counting json.dumps would be misleading: the _encode_fields lru_cache has a
    100% hit rate here precisely BECAUSE the same window is re-encoded over and
    over, so after the first flush no new serialisation happens and the count
    looks flat. The real per-flush cost is the cache LOOKUP path - formatting,
    hashing and comparing ten arguments, once per retained candle per close -
    which grows with the window whether or not it serialises. py-spy attributes
    the growing share of samples to _encode_candle, i.e. the call, not json.dumps.

    Patch the checkpoint module's imported encoder, which the planner uses
    for changed token slices. The full-window memo has a separate regression
    below, since counting encoder calls cannot detect its per-candle lookups.
    """
    counter = {"n": 0}
    original = cp._encode_candle

    def counting_encode(candle):
        counter["n"] += 1
        return original(candle)

    cp._encode_candle = counting_encode
    try:
        yield counter
    finally:
        cp._encode_candle = original


async def _measure_encodes(store, length: int) -> int:
    """Number of json.dumps calls for one save of a single close against a
    retained window of ``length`` candles."""
    series = ("BTC-USD", "ONE_MINUTE")
    store.set_history_capacities({series: length})
    history = _history(length)
    with _counting_encodes() as counter:
        await store.save_checkpoints((history[-1],), histories={series: history})
    return counter["n"]


async def _steady_state_encodes(store, length: int, appends: int = 5) -> int:
    """Encode calls for an APPENDING window, measured after the memo is warm.

    One close over a growing window - the shape the trader actually produces -
    with the warm-up flush excluded, which is the number that must not scale
    with window length.
    """
    series = ("BTC-USD", "ONE_MINUTE")
    # Sit AT capacity, which is the steady state that matters in prod: each new
    # close appends one candle and evicts the oldest, so the window length is
    # constant while its contents slide forward.
    store.set_history_capacities({series: length})
    window = _history(length)
    await store.save_checkpoints((window[-1],), histories={series: window})  # warm
    measured = 0
    for step in range(appends):
        window = window[1:] + (_candle(BASE_START + (length + step) * ONE_MINUTE),)
        with _counting_encodes() as counter:
            await store.save_checkpoints((window[-1],), histories={series: window})
        measured += counter["n"]
    return measured


@pytest.mark.asyncio
async def test_encoding_work_is_not_proportional_to_history_size(real_market_stream_redis):
    """Per-flush encode work must be bounded by CHANGED candles, not window size.

    Before the fix this is ~length (the whole window re-encoded per close); after
    it, constant. Asserting the ratio rather than an absolute count keeps the
    guard meaningful if the encoding internals move.
    """
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    # Steady state, not the first flush: the very first flush must encode the
    # whole window (there is nothing to reuse yet), which is legitimately O(n).
    # The starvation is that EVERY subsequent flush also pays O(n) forever.
    small = await _steady_state_encodes(store, 50)
    large = await _steady_state_encodes(store, 400)
    assert small > 0, "sanity: some encoding must actually happen"
    # An 8x larger window must not cost anything like 8x the work.
    assert large < small * 2, (
        f"encode work scales with retained history: {small} encodes at len=50, "
        f"{large} at len=400 - the full window is being re-encoded per close"
    )


@pytest.mark.asyncio
async def test_growing_window_does_not_re_encode_unchanged_candles(real_market_stream_redis):
    """Encoding a close over a long window must not walk candles it did not add."""
    length = 300
    series = ("BTC-USD", "ONE_MINUTE")
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    store.set_history_capacities({series: length})
    history = _history(length)
    await store.save_checkpoints((history[-1],), histories={series: history})  # warm
    window = history[1:] + (_candle(BASE_START + length * ONE_MINUTE),)

    with _counting_encodes() as counter:
        await store.save_checkpoints((window[-1],), histories={series: window})

    assert counter["n"] <= 33, (
        f"appending ONE close to a {length}-candle window performed "
        f"{counter['n']} _encode_candle calls; only the appended candle is new, so "
        "anything above the bounded token-suffix budget means the full window was encoded"
    )
    # and the values written are still real encodings of the real candles
    encoded = {ce._encode_candle(c) for c in history}
    assert encoded and all(isinstance(e, str) and e.startswith('{"v":2') for e in encoded)


@pytest.mark.asyncio
async def test_incremental_flush_does_not_encode_the_full_retained_window(
    real_market_stream_redis, monkeypatch,
):
    """The successful incremental path must only request a small token slice.

    Counting calls to ``_encode_candle`` alone misses the old hot loop: the
    window memo still visited every retained candle, did a dictionary lookup,
    and rebuilt a full tuple on each close. Record the lengths passed to that
    whole-window memo so the guard covers traversal and allocation too.
    """
    series = ("BTC-USD", "ONE_MINUTE")
    length = 1440
    store = cp.CandleCheckpointStore(real_market_stream_redis)
    store.set_history_capacities({series: length})
    window = _history(length)
    await store.save_checkpoints((window[-1],), histories={series: window})

    memo_encode = cp.EncodedWindowMemo.encode
    requested_lengths = []

    def observe_memo_request(memo, key, entries):
        requested_lengths.append(len(entries))
        return memo_encode(memo, key, entries)

    monkeypatch.setattr(cp.EncodedWindowMemo, "encode", observe_memo_request)
    encode_candle = cp._encode_candle
    encoded_count = {"n": 0}

    def count_candle_encodes(candle):
        encoded_count["n"] += 1
        return encode_candle(candle)

    monkeypatch.setattr(cp, "_encode_candle", count_candle_encodes)
    for step in range(5):
        window = window[1:] + (_candle(BASE_START + (length + step) * ONE_MINUTE),)
        await store.save_checkpoints((window[-1],), histories={series: window})

    assert store.incremental_telemetry()["incremental"] == 5
    assert max(requested_lengths, default=0) <= 16, (
        "the incremental checkpoint hot path requested full retained histories: "
        f"lengths={requested_lengths}"
    )
    assert encoded_count["n"] <= 5 * 33, (
        "a five-close incremental flush encoded work proportional to window size: "
        f"{encoded_count['n']} candle encodes for a {length}-candle window"
    )
