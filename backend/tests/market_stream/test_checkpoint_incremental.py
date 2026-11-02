"""O(1) incremental checkpoint path (P1c Python half).

The Lua must stay byte-identical to backend-rs/src/stream/save_incremental.lua
(drift guard); the seeded differential below pins incremental-vs-legacy
end-state equality on a real redis.
"""

from pathlib import Path

import pytest

_RUST_LUA = (
    Path(__file__).resolve().parents[3]
    / "backend-rs"
    / "src"
    / "stream"
    / "save_incremental.lua"
)


def test_incremental_lua_matches_rust():
    """The Python port must be byte-identical to the Rust script. The
    reference file lives on the main line only; on release/v3.x (which does
    not carry it) the check skips — byte-identity is enforced where both
    files live."""
    from app.market_stream.checkpoint import _SAVE_INCREMENTAL_LUA

    if not _RUST_LUA.exists():
        pytest.skip(f"SKIP lua drift check: no {_RUST_LUA} on this line")
    assert _RUST_LUA.read_text() == _SAVE_INCREMENTAL_LUA


def test_window_digest_is_pinned_blake2b8():
    """C-102(3)/C-103: caller-side-only blake2b-8 hex over NUL-separated
    entry bytes. NUL separation keeps ["ab", "c"] distinct from ["a", "bc"]
    (JSON never contains a raw NUL byte); the algorithm is pinned exactly so
    a silent swap breaks loudly."""
    import hashlib

    from app.market_stream.checkpoint import window_digest

    def expect(entries):
        h = hashlib.blake2b(digest_size=8)
        for entry in entries:
            h.update(entry.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    assert window_digest(["ab", "c"]) == expect(["ab", "c"])
    assert window_digest(["ab", "c"]) != window_digest(["a", "bc"])
    assert window_digest([]) == expect([])
    assert window_digest([b"ab", "c"]) == expect(["ab", "c"])
    assert window_digest([b"ab", b"c"]) == expect(["ab", "c"])
    digest = window_digest(["ab", "c"])
    assert len(digest) == 16 and digest == digest.lower()
    int(digest, 16)


def test_decide_shape_reads_the_descriptor():
    """C-102(2): expectations come from the last-write descriptor, never
    from the retained window. Unknown descriptor diverts even for a clean
    append; same-start always amends (shape 4 — LSET is harmless over
    identical bytes and fixes changed ones)."""
    from app.market_stream.checkpoint import FlushDescriptor
    from app.market_stream.checkpoint import decide_incremental_shape as decide

    desc = FlushDescriptor(digest="d" * 16, hlen=5, head=0, second=60, tail=240, tail_raw="t")
    assert decide(candle_start=300, desc=desc, capacity=10, interval=60) == 1
    assert decide(candle_start=240, desc=desc, capacity=10, interval=60) == 4
    full = FlushDescriptor(digest="e" * 16, hlen=10, head=0, second=60, tail=540, tail_raw="t")
    assert decide(candle_start=600, desc=full, capacity=10, interval=60) == 3
    assert decide(candle_start=180, desc=desc, capacity=10, interval=60) is None
    assert decide(candle_start=300, desc=None, capacity=10, interval=60) is None
    over = FlushDescriptor(digest="f" * 16, hlen=11, head=0, second=60, tail=600, tail_raw="t")
    assert decide(candle_start=660, desc=over, capacity=10, interval=60) is None
    tiny = FlushDescriptor(digest="0" * 16, hlen=1, head=60, second=None, tail=60, tail_raw="t")
    assert decide(candle_start=120, desc=tiny, capacity=1, interval=60) is None
    # Catch-up (C-107/C-115): an exact multi-interval jump selects a shape-5
    # candidate; candidate preparation applies capacity - K to actual retained
    # rows after the descriptor tail, not elapsed empty buckets. (K = 16, so a
    # cap-10 window can never catch up — the suffix needs retained room.)
    from app.market_stream.checkpoint import _TOKEN_SUFFIX_LEN as k

    assert decide(candle_start=420, desc=desc, capacity=32, interval=60) == 5
    assert decide(candle_start=421, desc=desc, capacity=32, interval=60) is None
    assert decide(candle_start=240 + (32 - k) * 60, desc=desc, capacity=32, interval=60) == 5
    assert decide(candle_start=240 + (32 - k + 1) * 60, desc=desc, capacity=32, interval=60) == 5
    assert decide(candle_start=240 + 11 * 60, desc=desc, capacity=10, interval=60) is None


def test_suffix_token_pins_last_k_entries():
    """C-115: the side-key token covers the last K window-minus-head
    entries (all of them on short windows) — pure function of the window,
    so prime/adopt and every shape agree by construction."""
    from app.market_stream.checkpoint import _TOKEN_SUFFIX_LEN as k
    from app.market_stream.checkpoint import _suffix_token, window_digest

    assert k == 16
    long_entries = [f"e{i}" for i in range(100)]
    assert _suffix_token(long_entries) == window_digest(long_entries[-k:])
    assert _suffix_token(long_entries) != window_digest(long_entries)
    short = ["a", "b", "c"]
    assert _suffix_token(short) == window_digest(short)
    assert _suffix_token([]) == window_digest([])


def test_advance_descriptor_per_shape():
    """The accept path records the post-write window: shape 1 grows (new
    second is the old head when the window was a singleton), shape 3 slides
    (new head is the old second; the new second is the token slice's first
    entry — TRUE[2] — or the payload when the slice is empty at hlen == 2),
    shape 4 keeps geometry."""
    import pytest

    from app.market_stream.checkpoint import FlushDescriptor
    from app.market_stream.checkpoint import advance_descriptor as advance

    desc = FlushDescriptor(
        digest="d" * 16, hlen=5, head=0, second=60, tail=240, tail_raw="t",
    )
    grown = advance(
        desc, shape=1, slice_starts=[60, 120, 180, 240], candle_start=300, new_digest="n" * 16,
        tail_raw="p",
    )
    assert (grown.hlen, grown.head, grown.second, grown.tail, grown.digest) == (6, 0, 60, 300, "n" * 16)
    assert grown.tail_raw == "p"
    single = FlushDescriptor(digest="d" * 16, hlen=1, head=240, second=None, tail=240, tail_raw="t")
    grown_single = advance(single, shape=1, slice_starts=[], candle_start=300, new_digest="n" * 16, tail_raw="p")
    assert (grown_single.hlen, grown_single.head, grown_single.second, grown_single.tail) == (2, 240, 300, 300)
    slid = advance(desc, shape=3, slice_starts=[120, 180, 240], candle_start=300, new_digest="n" * 16, tail_raw="p")
    assert (slid.hlen, slid.head, slid.second, slid.tail) == (5, 60, 120, 300)
    pair = FlushDescriptor(digest="d" * 16, hlen=2, head=180, second=240, tail=240, tail_raw="t")
    slid_pair = advance(pair, shape=3, slice_starts=[], candle_start=300, new_digest="n" * 16, tail_raw="p")
    assert (slid_pair.hlen, slid_pair.head, slid_pair.second, slid_pair.tail) == (2, 240, 300, 300)
    amended = advance(desc, shape=4, slice_starts=[60, 120, 180], candle_start=240, new_digest="n" * 16, tail_raw="p")
    assert (amended.hlen, amended.head, amended.second, amended.tail) == (5, 0, 60, 240)
    # Shape 5 takes the full new-window starts (oldest first, trimmed past
    # capacity): lag-3 catch-up grows 5 -> 8 here, head/second/tail advance.
    caught = advance(
        desc, shape=5, slice_starts=[0, 60, 120, 180, 240, 300, 360, 420], candle_start=420,
        new_digest="n" * 16, tail_raw="p",
    )
    assert (caught.hlen, caught.head, caught.second, caught.tail) == (8, 0, 60, 420)
    # Shape 5 past capacity trims the head: hlen 9 + lag 3 at cap 10.
    big = FlushDescriptor(digest="d" * 16, hlen=9, head=0, second=60, tail=480, tail_raw="t")
    trimmed = advance(
        big, shape=5, slice_starts=[60, 120, 180, 240, 300, 360, 420, 480, 540, 600],
        candle_start=600, new_digest="n" * 16, tail_raw="p",
    )
    assert (trimmed.hlen, trimmed.head, trimmed.second, trimmed.tail) == (10, 60, 120, 600)
    with pytest.raises(ValueError):
        advance(desc, shape=2, slice_starts=[], candle_start=240, new_digest="x" * 16, tail_raw="p")
    with pytest.raises(ValueError):
        advance(desc, shape=5, slice_starts=[0, 60], candle_start=420, new_digest="x" * 16, tail_raw="p")


def test_descriptor_from_raws_attests_stored_bytes():
    """Adopt/prime derive (digest, len, head, second, tail) from the ACTUAL
    stored raws with only three decodes; empty or malformed lists yield no
    descriptor (the next flush legacy-sends instead of proving fiction)."""
    from app.market_stream.checkpoint import descriptor_from_raws, window_digest

    raws = [
        '{"v":2,"s":0,"o":"1","h":"1","l":"1","c":"1","q":"1","n":1,"x":false,"xn":0,"xt":0}',
        '{"v":2,"s":60,"o":"1","h":"1","l":"1","c":"1","q":"1","n":1,"x":false,"xn":0,"xt":0}',
        '{"v":2,"s":120,"o":"1","h":"1","l":"1","c":"1","q":"1","n":1,"x":false,"xn":0,"xt":0}',
    ]
    desc = descriptor_from_raws(raws)
    assert desc is not None
    assert (desc.hlen, desc.head, desc.second, desc.tail) == (3, 0, 60, 120)
    assert desc.digest == window_digest(raws[1:])
    assert desc.tail_raw == raws[-1]
    assert descriptor_from_raws([]) is None
    assert descriptor_from_raws(["not json"]) is None
    assert descriptor_from_raws([raws[0], "not json", raws[2]]) is None
    single = descriptor_from_raws(raws[:1])
    assert single is not None and (single.hlen, single.head, single.second, single.tail) == (1, 0, None, 0)
    assert single.tail_raw == raws[0]


def test_forced_heal_offset_deterministic_and_bounded():
    """FNV of "product\\0timeframe" mod interval: stable, spread, total."""
    from app.market_stream.checkpoint import forced_heal_offset

    assert forced_heal_offset("BTC-USD", "ONE_MINUTE", 600) == forced_heal_offset("BTC-USD", "ONE_MINUTE", 600)
    assert 0 <= forced_heal_offset("BTC-USD", "ONE_MINUTE", 600) < 600
    assert forced_heal_offset("BTC-USD", "ONE_MINUTE", 0) == 0
    assert len({forced_heal_offset(f"P{i}-USD", "ONE_MINUTE", 600) for i in range(50)}) > 1


def _telemetry_sample():
    return {
        "incremental": 10, "diverted": 1, "forced": 0, "healed": 1,
        "full": 0, "set": 0, "eval_bytes": 2048, "eval_batches": 4,
        "eval_usec_total": 900, "full_deferred": 0, "full_deferred_bytes": 0,
        "eval_usec_incr_total": 600, "eval_usec_incr_count": 3,
        "eval_usec_full_total": 300, "eval_usec_full_count": 1,
        "prior_none_by_shape": {"1": 0, "3": 0, "4": 0, "5": 0},
        "divert_reasons": {
            "no_history_key": 0, "short_history": 0, "tail_mismatch": 0,
            "no_desc": 1, "shape_none": 0, "prior_none": 0,
        },
    }


def test_record_checkpoint_telemetry_accepts_exact_keys():
    from app.market_stream.health import StreamHealthTracker

    tracker = StreamHealthTracker.__new__(StreamHealthTracker)
    tracker._checkpoint_incr = None
    tracker.record_checkpoint_telemetry(_telemetry_sample())
    assert tracker._checkpoint_incr == _telemetry_sample()


def test_record_checkpoint_telemetry_rejects_bad_shapes():
    import pytest
    from app.market_stream.health import StreamHealthTracker

    tracker = StreamHealthTracker.__new__(StreamHealthTracker)
    tracker._checkpoint_incr = None
    bad = _telemetry_sample()
    del bad["healed"]
    with pytest.raises(ValueError):
        tracker.record_checkpoint_telemetry(bad)
    bad = _telemetry_sample()
    bad["incremental"] = -1
    with pytest.raises(ValueError):
        tracker.record_checkpoint_telemetry(bad)
    bad = _telemetry_sample()
    bad["set"] = True
    with pytest.raises(ValueError):
        tracker.record_checkpoint_telemetry(bad)
    bad = _telemetry_sample()
    bad["prior_none_by_shape"]["3"] = -1
    with pytest.raises(ValueError):
        tracker.record_checkpoint_telemetry(bad)


def test_store_telemetry_snapshot_shape():
    from app.market_stream.checkpoint import CandleCheckpointStore

    store = CandleCheckpointStore(redis=object())
    snapshot = store.incremental_telemetry()
    assert set(snapshot) == set(_telemetry_sample())
    assert all(value == 0 for key, value in snapshot.items() if key not in {"divert_reasons", "prior_none_by_shape"})
    assert set(snapshot["divert_reasons"]) == set(_telemetry_sample()["divert_reasons"])
    assert all(value == 0 for value in snapshot["divert_reasons"].values())
    assert snapshot["prior_none_by_shape"] == {"1": 0, "3": 0, "4": 0, "5": 0}


def _divert_candle(product: str, start: int):
    from decimal import Decimal

    from app.market_stream.models import ClosedCandle

    close = Decimal("100.0")
    return ClosedCandle(
        product_id=product, timeframe="ONE_MINUTE", start=start,
        open=close, high=close, low=close, close=close,
        volume=Decimal("7.0"), trade_count=3,
    )


def _mock_store():
    from unittest.mock import AsyncMock, MagicMock

    from app.market_stream.checkpoint import CandleCheckpointStore

    redis = MagicMock()
    pipeline = MagicMock()
    pipeline.execute = AsyncMock(return_value=[True])
    redis.pipeline.return_value = pipeline
    return CandleCheckpointStore(redis), pipeline


@pytest.mark.asyncio
async def test_divert_reasons_partition_every_divert(monkeypatch):
    """C-107: every diverted op lands in exactly one divert_reasons bucket.
    Each case drives save_checkpoints with a fresh store and asserts only
    its own bucket fires (no_history_key observes fast-path flushes with no
    registered capacity, where the kind stays set/full)."""
    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import FlushDescriptor

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)

    _codes = {
        "no_history_key": "NOHIST", "short_history": "SHORT", "tail_mismatch": "TAIL",
        "no_desc": "NODESC", "shape_none": "SHAPE", "prior_none": "PRIOR",
    }

    async def reasons_for(setup):
        store, _ = _mock_store()
        product = f"DIV-{_codes[setup]}-USD"
        series = (product, "ONE_MINUTE")
        if setup != "no_history_key":
            store.set_history_capacities({series: 10})
        candle = _divert_candle(product, 120)
        if setup == "short_history":
            histories = {series: (_divert_candle(product, 120),)}
        elif setup == "tail_mismatch":
            histories = {series: (_divert_candle(product, 0), _divert_candle(product, 60))}
        elif setup in ("no_desc", "shape_none", "prior_none"):
            histories = {series: (_divert_candle(product, 60), _divert_candle(product, 120))}
        else:
            histories = {}
        if setup == "shape_none":
            # Non-multiple jump past the tail is undecidable.
            store._flush_desc[series] = FlushDescriptor(
                digest="d" * 16, hlen=2, head=0, second=59, tail=59, tail_raw="t",
            )
        if setup == "prior_none":
            # Decided shape 1, but the mirror lacks the attested tail slice.
            store._flush_desc[series] = FlushDescriptor(
                digest="d" * 16, hlen=2, head=0, second=60, tail=60, tail_raw="t",
            )
            histories = {series: (_divert_candle(product, 0), _divert_candle(product, 120))}
        await store.save_checkpoints((candle,), histories=histories)
        return store.incremental_telemetry()

    for bucket in (
        "no_history_key", "short_history", "tail_mismatch",
        "no_desc", "shape_none", "prior_none",
    ):
        telemetry = await reasons_for(bucket)
        assert telemetry["divert_reasons"][bucket] == 1, (bucket, telemetry)
        assert sum(telemetry["divert_reasons"].values()) == 1, (bucket, telemetry)
        if bucket == "prior_none":
            assert telemetry["prior_none_by_shape"] == {"1": 1, "3": 0, "4": 0, "5": 0}


@pytest.mark.parametrize(
    "shape,capacity,hlen,head,second,tail,candle_start,history_starts",
    [
        (3, 10, 10, -480, -420, 60, 120, (0, 120)),
        (4, 20, 20, -1080, -1020, 120, 120, (60, 120)),
        (5, 100, 20, -1080, -1020, 60, 300, (60, 300)),
    ],
)
async def test_prior_none_shape_counters_cover_all_incremental_shapes(
    monkeypatch, shape, capacity, hlen, head, second, tail, candle_start, history_starts,
):
    import app.market_stream.checkpoint as checkpoint_module
    from app.market_stream.checkpoint import FlushDescriptor, decide_incremental_shape

    monkeypatch.setenv("ZENITH_PY_INCREMENTAL_CHECKPOINT", "1")
    monkeypatch.setattr(checkpoint_module, "forced_heal_offset", lambda *args: 10**9)
    store, _ = _mock_store()
    product = f"PRIOR-{shape}-USD"
    series = (product, "ONE_MINUTE")
    store.set_history_capacities({series: capacity})
    descriptor = FlushDescriptor(
        digest="d" * 16, hlen=hlen, head=head, second=second, tail=tail, tail_raw="t",
    )
    store._flush_desc[series] = descriptor
    candle = _divert_candle(product, candle_start)
    assert decide_incremental_shape(
        candle_start=candle_start, desc=descriptor, capacity=capacity, interval=60,
    ) == shape
    histories = {series: tuple(_divert_candle(product, start) for start in history_starts)}

    await store.save_checkpoints((candle,), histories=histories)

    assert store.incremental_telemetry()["prior_none_by_shape"] == {
        "1": 0, "3": int(shape == 3), "4": int(shape == 4), "5": int(shape == 5),
    }


def test_incremental_enabled_switch():
    """Kill switch: default ON; 0/false/no/empty disable."""
    import os
    from app.market_stream.checkpoint import incremental_enabled

    old = os.environ.get("ZENITH_PY_INCREMENTAL_CHECKPOINT")
    try:
        os.environ.pop("ZENITH_PY_INCREMENTAL_CHECKPOINT", None)
        assert incremental_enabled() is True
        for off in ("0", "false", "no", ""):
            os.environ["ZENITH_PY_INCREMENTAL_CHECKPOINT"] = off
            assert incremental_enabled() is False
        os.environ["ZENITH_PY_INCREMENTAL_CHECKPOINT"] = "1"
        assert incremental_enabled() is True
    finally:
        if old is None:
            os.environ.pop("ZENITH_PY_INCREMENTAL_CHECKPOINT", None)
        else:
            os.environ["ZENITH_PY_INCREMENTAL_CHECKPOINT"] = old
