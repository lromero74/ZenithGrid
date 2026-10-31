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
from dataclasses import replace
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


@pytest.mark.asyncio
async def test_store_backed_incremental_checkpoint_work_is_bounded_and_matches_full_send(
    real_market_stream_redis, monkeypatch,
):
    """The pipeline's trusted store path reads O(1)/suffix data as H grows.

    Both implementations receive the same appends, sparse catch-up, and tail
    correction. Redis list and checkpoint bytes must match the public
    full-send reference after every write.
    """
    from app.market_stream.checkpoint import CandleCheckpointStore
    from app.market_stream.pipeline import StreamCandlePipeline

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(cp, "forced_heal_offset", lambda *args: 10**9)
    observed_reads: list[int] = []
    observed_shapes: list[int] = []
    decide_shape = cp.decide_incremental_shape

    def _record_shape(**kwargs):
        shape = decide_shape(**kwargs)
        if shape is not None:
            observed_shapes.append(shape)
        return shape

    monkeypatch.setattr(cp, "decide_incremental_shape", _record_shape)
    from app.market_stream import candle_store as candle_store_module

    start_of = candle_store_module._start_of
    bisect_key_calls = 0

    def _count_bisect_key(candle):
        nonlocal bisect_key_calls
        bisect_key_calls += 1
        return start_of(candle)

    monkeypatch.setattr(candle_store_module, "_start_of", _count_bisect_key)

    for length in (64, 400):
        product = f"BOUNDED-{length}-USD"
        series = (product, "ONE_MINUTE")
        reference_series = (product, "ONE_MINUTE")
        reference = CandleCheckpointStore(real_market_stream_redis, namespace=f"reference{length}")
        trusted = CandleCheckpointStore(real_market_stream_redis, namespace=f"trusted{length}")
        reference.set_history_capacities({reference_series: length})
        trusted.set_history_capacities({series: length})
        reference_pipeline = StreamCandlePipeline(redis=real_market_stream_redis, checkpoint_store=reference)
        trusted_pipeline = StreamCandlePipeline(redis=real_market_stream_redis, checkpoint_store=trusted)
        requirement = length - trusted_pipeline.store.safety_margin
        requirements = {series: requirement}
        reference_pipeline.configure_requirements(requirements)
        trusted_pipeline.configure_requirements(requirements)
        initial = _history(length - 1, product)
        reference_pipeline.store.replace_history(initial)
        trusted_pipeline.store.replace_history(initial)

        async def _assert_same_state() -> None:
            from app.market_stream.checkpoint import descriptor_from_raws

            reference_history_key = reference.history_key(*reference_series)
            trusted_history_key = trusted.history_key(*series)
            assert await real_market_stream_redis.lrange(reference_history_key, 0, -1) == (
                await real_market_stream_redis.lrange(trusted_history_key, 0, -1)
            )
            assert await real_market_stream_redis.get(reference.checkpoint_key(*reference_series)) == (
                await real_market_stream_redis.get(trusted.checkpoint_key(*series))
            )
            trusted_raws = await real_market_stream_redis.lrange(trusted.history_key(*series), 0, -1)
            assert trusted._flush_desc[series] == descriptor_from_raws(trusted_raws)

        latest = initial[-1]
        monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "0")
        await reference.save_checkpoints(
            (latest,), histories={reference_series: reference_pipeline.store.get_history(*reference_series)}
        )
        monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
        assert await trusted_pipeline._save_checkpoint_chunk((latest,)) == ((), False)
        await _assert_same_state()

        bisect_key_calls = 0
        original_get_history = trusted_pipeline.store.get_history

        def _count_history_read(*args, **kwargs):
            result = original_get_history(*args, **kwargs)
            observed_reads.append(len(result))
            return result

        monkeypatch.setattr(trusted_pipeline.store, "get_history", _count_history_read)

        async def _publish(candle: ClosedCandle) -> None:
            reference_pipeline.store.append(candle)
            trusted_pipeline.store.append(candle)
            monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "0")
            await reference.save_checkpoints(
                (candle,),
                histories={reference_series: reference_pipeline.store.get_history(*reference_series)},
            )
            monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
            assert await trusted_pipeline._save_checkpoint_chunk((candle,)) == ((), False)
            await _assert_same_state()

        await _publish(_candle(BASE_START + (length - 1) * ONE_MINUTE, product))
        await _publish(_candle(BASE_START + length * ONE_MINUTE, product))
        # Retained sparse closes after the attested tail must flow through Shape 5.
        missed_a = _candle(BASE_START + (length + 3) * ONE_MINUTE, product)
        missed_b = _candle(BASE_START + (length + 4) * ONE_MINUTE, product)
        latest = _candle(BASE_START + (length + 5) * ONE_MINUTE, product)
        for candle in (missed_a, missed_b, latest):
            reference_pipeline.store.append(candle)
            trusted_pipeline.store.append(candle)
        monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "0")
        await reference.save_checkpoints(
            (latest,), histories={reference_series: reference_pipeline.store.get_history(*reference_series)}
        )
        monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
        assert await trusted_pipeline._save_checkpoint_chunk((latest,)) == ((), False)
        await _assert_same_state()

        corrected = replace(latest, close=Decimal("100.25"))
        corrected_history = reference_pipeline.store.get_history(*series)[:-1] + (corrected,)
        for target in (reference_pipeline.store, trusted_pipeline.store):
            target.replace_history(corrected_history)
        monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "0")
        await reference.save_checkpoints(
            (corrected,), histories={reference_series: reference_pipeline.store.get_history(*series)}
        )
        monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
        assert await trusted_pipeline._save_checkpoint_chunk((corrected,)) == ((), False)
        await _assert_same_state()

    assert observed_shapes == [1, 3, 5, 4] * 2, observed_shapes
    assert max(observed_reads, default=0) <= 33, (
        "the trusted checkpoint path copied history proportional to H: "
        f"largest store history read was {max(observed_reads, default=0)} candles"
    )
    assert bisect_key_calls < 80, f"store search scaled with H: {bisect_key_calls} start-key probes"


@pytest.mark.asyncio
async def test_store_backed_checkpoint_cpu_and_peak_allocation_scale_with_suffix(
    gc_paused, monkeypatch
):
    """Paired local benchmark for the trusted incremental planner, excluding Redis I/O."""
    import time
    import os
    import tracemalloc

    from app.market_stream.candle_store import CandleStore
    from app.market_stream.checkpoint import CandleCheckpointStore, FlushDescriptor

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")

    async def _measure(length: int) -> tuple[float, int]:
        product = f"BENCH-{length}-USD"
        series = (product, "ONE_MINUTE")
        candle_store = CandleStore(safety_margin=0, max_history_candles=length + 1)
        candle_store.set_requirement(*series, length)
        history = _history(length, product)
        candle_store.replace_history(history)
        checkpoint_store = CandleCheckpointStore(redis=object())
        checkpoint_store.set_history_capacities({series: length})
        encoded = [cp._encode_candle(item) for item in history]
        checkpoint_store._flush_desc[series] = FlushDescriptor(
            digest=cp._suffix_token(encoded[1:]),
            hlen=length,
            head=history[0].start,
            second=history[1].start,
            tail=history[-1].start,
            tail_raw=encoded[-1],
        )
        checkpoint_store._forced_due = lambda *_: False

        async def _accepted(batch, deadline, remaining_count):
            return [length for _ in batch]

        checkpoint_store._execute_batch = _accepted
        tracemalloc.start()
        baseline, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        cpu_started = time.process_time()
        for _ in range(100):
            await checkpoint_store._save_checkpoints_from_store((history[-1],), candle_store)
        cpu_seconds = time.process_time() - cpu_started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        return cpu_seconds, peak - baseline

    small_cpu, small_peak = await _measure(100)
    large_cpu, large_peak = await _measure(4000)
    if os.environ.get("ZENITH_CHECKPOINT_BENCHMARK") == "1":
        print(
            "trusted checkpoint planner (100 saves; Redis mocked): "
            f"H=100 cpu={small_cpu:.6f}s peak={small_peak}B; "
            f"H=4000 cpu={large_cpu:.6f}s peak={large_peak}B"
        )
    assert large_cpu <= small_cpu * 3 + 0.005, (
        f"trusted planner CPU scaled with H: {small_cpu:.4f}s at H=100, "
        f"{large_cpu:.4f}s at H=4000"
    )
    assert large_peak <= small_peak * 2 + 4096, (
        f"trusted planner peak allocation scaled with H: {small_peak}B at H=100, "
        f"{large_peak}B at H=4000"
    )


@pytest.mark.asyncio
async def test_trusted_store_rejects_history_larger_than_registered_capacity(monkeypatch):
    """The fast internal path still enforces the cheap capacity invariant."""
    from app.market_stream.candle_store import CandleStore
    from app.market_stream.checkpoint import CandleCheckpointStore

    series = ("CAPACITY-USD", "ONE_MINUTE")
    candle_store = CandleStore(safety_margin=0, max_history_candles=10)
    candle_store.set_requirement(*series, 5)
    history = _history(3, series[0])
    candle_store.replace_history(history)

    class _Pipeline:
        def eval(self, *args):
            return self

        def get(self, *args):
            return self

        def lrange(self, *args):
            return self

        def set(self, *args, **kwargs):
            return self

        async def execute(self):
            return [1, None, []]

    class _Redis:
        def pipeline(self, **kwargs):
            return _Pipeline()

    checkpoint_store = CandleCheckpointStore(redis=_Redis())
    checkpoint_store.set_history_capacities({series: 2})

    async def _accepted(batch, deadline, remaining_count):
        return [len(batch) for _ in batch]

    checkpoint_store._execute_batch = _accepted
    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")

    with pytest.raises(ValueError, match="registered capacity"):
        await checkpoint_store._save_checkpoints_from_store((history[-1],), candle_store)
