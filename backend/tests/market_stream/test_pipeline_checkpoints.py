"""Unit tests for StreamCheckpointWriterMixin (money path: checkpoint writes).

Fake store and fake alternate backend only; no Redis, no network.
"""

import asyncio
from types import SimpleNamespace

from app.market_stream import pipeline_checkpoints as pc
from app.market_stream.checkpoint import CheckpointBatchError
from app.market_stream.pipeline_checkpoints import StreamCheckpointWriterMixin

A = ("BTC-USD", "ONE_MINUTE")
B = ("ETH-USD", "ONE_MINUTE")


def candle(product, start, timeframe="ONE_MINUTE"):
    return SimpleNamespace(
        product_id=product, timeframe=timeframe, start=start,
    )


class _Store:
    def __init__(self, histories=None):
        self.histories = histories or {}

    def get_history(self, product_id, timeframe):
        return list(self.histories.get((product_id, timeframe), []))


class _Backend:
    """Alternate backend: records calls, runs scripted outcomes in order."""

    def __init__(self, outcomes=()):
        self.outcomes = list(outcomes)
        self.calls = []

    async def save_checkpoints(self, candles, *, timeout_seconds, histories):
        self.calls.append(tuple(candles))
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
        return None


class _Writer(StreamCheckpointWriterMixin):
    def __init__(self, backend=None, store=None):
        self.checkpoints = backend or _Backend()
        self.store = store or _Store()
        self._pending_live_checkpoints = {}
        self._inflight_live_checkpoints = {}
        self._checkpoint_flush_task = None
        self._checkpoint_write_semaphore = asyncio.Semaphore(1)
        self.checkpoint_timeout_seconds = 5.0
        self.checkpoint_shutdown_timeout_seconds = 1.0
        self.checkpoint_retry_delay_seconds = 0
        self.checkpoint_retries = 0
        self.checkpoint_failures = 0


def run(coro):
    return asyncio.run(coro)


# --- queueing -------------------------------------------------------------

def test_queue_keeps_the_newest_candle_per_series():
    async def go():
        w = _Writer()
        w._queue_checkpoints([candle("BTC-USD", 60), candle("BTC-USD", 120)])
        w._queue_checkpoints([candle("BTC-USD", 60)])
        await w.flush_checkpoints()
        return w
    w = run(go())
    assert [c.start for c in w.checkpoints.calls[0]] == [120]


def test_older_candle_never_replaces_newer_pending():
    async def go():
        w = _Writer()
        w._queue_checkpoints([candle("BTC-USD", 120)])
        w._queue_checkpoints([candle("BTC-USD", 60)])
        return dict(w._pending_live_checkpoints)
    pending = run(go())
    assert pending[A].start == 120


def test_equal_start_replaces_unless_preserving_pending():
    async def go():
        first, second = candle("BTC-USD", 60), candle("BTC-USD", 60)
        w = _Writer()
        w._queue_checkpoints([first])
        w._queue_checkpoints([second], preserve_pending_equal=True)
        kept = w._pending_live_checkpoints[A]
        w._queue_checkpoints([second], preserve_pending_equal=False)
        return first, second, kept, w._pending_live_checkpoints[A]
    first, second, kept, replaced = run(go())
    assert kept is first
    assert replaced is second


# --- delivery and chunking -------------------------------------------------

def test_flush_delivers_pending_once_and_clears_queue():
    async def go():
        backend = _Backend()
        w = _Writer(backend=backend)
        w._queue_checkpoints([candle("BTC-USD", 60), candle("ETH-USD", 60)])
        await w.flush_checkpoints()
        return w, backend
    w, backend = run(go())
    assert len(backend.calls) == 1
    assert {c.product_id for c in backend.calls[0]} == {"BTC-USD", "ETH-USD"}
    assert w._pending_live_checkpoints == {}
    assert w._checkpoint_flush_task is None


def test_batches_are_chunked_at_the_live_write_size():
    batch = pc.LIVE_CHECKPOINT_WRITE_BATCH_SIZE

    async def go():
        backend = _Backend()
        w = _Writer(backend=backend)
        items = tuple(candle(f"P{i}-USD", 60) for i in range(batch * 2 + 5))
        failed = await w._save_checkpoints(items)
        return backend, failed
    backend, failed = run(go())
    assert [len(c) for c in backend.calls] == [batch, batch, 5]
    assert failed == ()


def test_success_returns_no_failed_candles():
    async def go():
        w = _Writer()
        return await w._save_checkpoints((candle("BTC-USD", 60),))
    assert run(go()) == ()


# --- failure classification ----------------------------------------------

def test_generic_failure_returns_whole_chunk_and_stops():
    batch = pc.LIVE_CHECKPOINT_WRITE_BATCH_SIZE

    async def go():
        backend = _Backend([RuntimeError("redis down")])
        w = _Writer(backend=backend)
        items = tuple(candle(f"P{i}-USD", 60) for i in range(batch + 3))
        failed = await w._save_checkpoints(items)
        return backend, failed, items
    backend, failed, items = run(go())
    assert len(backend.calls) == 1          # later chunk never attempted
    assert failed == items[:batch] + items[batch:]


def test_failed_series_selects_only_those_candles():
    async def go():
        err = CheckpointBatchError(
            "partial", failed_count=1, failed_series=[A],
        )
        backend = _Backend([err])
        w = _Writer(backend=backend)
        items = (candle("BTC-USD", 60), candle("ETH-USD", 60))
        return await w._save_checkpoints(items)
    failed = run(go())
    assert [c.product_id for c in failed] == ["BTC-USD"]


def test_series_outside_the_batch_is_treated_as_whole_chunk_failure():
    async def go():
        err = CheckpointBatchError(
            "bogus", failed_count=1,
            failed_series=[("SOL-USD", "ONE_MINUTE")],
        )
        w = _Writer(backend=_Backend([err]))
        items = (candle("BTC-USD", 60),)
        return await w._save_checkpoints(items), items
    failed, items = run(go())
    assert failed == items


def test_failed_count_keeps_the_newest_tail():
    async def go():
        err = CheckpointBatchError("two of three", failed_count=2)
        w = _Writer(backend=_Backend([err]))
        items = tuple(candle("BTC-USD", s) for s in (60, 120, 180))
        return await w._save_checkpoints(items), items
    failed, items = run(go())
    assert failed == items[-2:]


def test_out_of_range_failed_count_is_whole_chunk():
    async def go():
        err = CheckpointBatchError("bad", failed_count=0)
        w = _Writer(backend=_Backend([err]))
        items = (candle("BTC-USD", 60), candle("ETH-USD", 60))
        return await w._save_checkpoints(items), items
    failed, items = run(go())
    assert failed == items


def test_budget_deferred_chunk_does_not_stop_later_chunks():
    # Budget deferral is honoured on the failed_series path: the failing
    # chunk does not halt delivery, so the next chunk is still attempted.
    batch = pc.LIVE_CHECKPOINT_WRITE_BATCH_SIZE

    async def go():
        err = CheckpointBatchError(
            "budget", failed_count=1,
            failed_series=[("P0-USD", "ONE_MINUTE")],
            budget_deferred=True,
        )
        backend = _Backend([err])
        w = _Writer(backend=backend)
        items = tuple(candle(f"P{i}-USD", 60) for i in range(batch + 2))
        failed = await w._save_checkpoints(items)
        return backend, failed
    backend, failed = run(go())
    assert len(backend.calls) == 2  # second chunk still attempted
    assert [c.product_id for c in failed] == ["P0-USD"]


def test_failed_count_path_is_never_budget_deferred():
    # Without failed_series the deferral flag is ignored: the rest of the
    # batch is treated as failed and the loop stops.
    batch = pc.LIVE_CHECKPOINT_WRITE_BATCH_SIZE

    async def go():
        err = CheckpointBatchError(
            "budget", failed_count=1, budget_deferred=True,
        )
        backend = _Backend([err])
        w = _Writer(backend=backend)
        items = tuple(candle(f"P{i}-USD", 60) for i in range(batch + 2))
        failed = await w._save_checkpoints(items)
        return backend, failed
    backend, failed = run(go())
    assert len(backend.calls) == 1
    # failed_count=1 keeps the chunk tail (P9) and, since deferral is off,
    # the rest of the batch (P10, P11) is failed too.
    assert [c.product_id for c in failed] == ["P9-USD", "P10-USD", "P11-USD"]


# --- retry queueing, telemetry, shutdown --------------------------------

def test_failed_candles_are_requeued_with_retry_count():
    async def go():
        w = _Writer(backend=_Backend([RuntimeError("boom"), None]))
        w._queue_checkpoints([candle("BTC-USD", 60)])
        await w.flush_checkpoints()
        return w
    w = run(go())
    assert w.checkpoint_retries == 1
    assert len(w.checkpoints.calls) == 2


def test_telemetry_counts_pending_series_once():
    w = _Writer()
    w._inflight_live_checkpoints = {A: candle("BTC-USD", 60)}
    w._pending_live_checkpoints = {
        A: candle("BTC-USD", 120), B: candle("ETH-USD", 60),
    }
    t = w.checkpoint_telemetry()
    assert t == {"checkpoint_pending": 2, "checkpoint_retries": 0,
                 "checkpoint_failures": 0}


def test_stop_with_no_task_is_a_noop():
    async def go():
        w = _Writer()
        await w.stop_checkpoint_writer()
        return w
    w = run(go())
    assert w.checkpoint_failures == 0


def test_stop_drains_pending_before_timeout():
    async def go():
        backend = _Backend()
        w = _Writer(backend=backend)
        w._queue_checkpoints([candle("BTC-USD", 60)])
        await w.stop_checkpoint_writer()
        return w, backend
    w, backend = run(go())
    assert len(backend.calls) == 1
    assert w.checkpoint_failures == 0


# --- survivor-driven additions (mutation check) ---------------------------

def test_queue_does_not_spawn_second_task_while_one_runs():
    async def go():
        w = _Writer()
        running = asyncio.create_task(asyncio.sleep(30))
        w._checkpoint_flush_task = running
        w._queue_checkpoints([candle("BTC-USD", 60)])
        same = w._checkpoint_flush_task is running
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        return same
    assert run(go()) is True


def test_queue_spawns_task_when_previous_one_finished():
    async def go():
        w = _Writer()
        done = asyncio.create_task(asyncio.sleep(0))
        await done
        w._checkpoint_flush_task = done
        w._queue_checkpoints([candle("BTC-USD", 60)])
        fresh = w._checkpoint_flush_task is not done
        await w.flush_checkpoints()
        return fresh
    assert run(go()) is True


def test_shutdown_timeout_counts_every_retained_series():
    async def go():
        w = _Writer()
        w.checkpoint_shutdown_timeout_seconds = 0.05
        w._pending_live_checkpoints = {
            A: candle("BTC-USD", 120), B: candle("ETH-USD", 60),
        }
        w._inflight_live_checkpoints = {A: candle("BTC-USD", 60)}
        w._checkpoint_flush_task = asyncio.create_task(asyncio.sleep(30))
        await w.stop_checkpoint_writer()
        return w
    w = run(go())
    assert w.checkpoint_failures == 2      # A (newest) and B both retained
    assert w._checkpoint_flush_task is None


def test_budget_below_minimum_skips_the_write():
    async def go():
        backend = _Backend()
        w = _Writer(backend=backend)
        # elapsed time is always >= 0, so remaining <= 0.001 always holds
        w.checkpoint_timeout_seconds = 0.001
        items = (candle("BTC-USD", 60),)
        failed = await w._save_checkpoints(items)
        return backend, failed, items
    backend, failed, items = run(go())
    assert backend.calls == []
    assert failed == items


def test_failed_series_equal_to_whole_chunk_defers_and_continues():
    batch = pc.LIVE_CHECKPOINT_WRITE_BATCH_SIZE

    async def go():
        chunk_series = [(f"P{i}-USD", "ONE_MINUTE") for i in range(batch)]
        err = CheckpointBatchError(
            "all deferred", failed_count=batch, failed_series=chunk_series,
            budget_deferred=True,
        )
        backend = _Backend([err])
        w = _Writer(backend=backend)
        items = tuple(candle(f"P{i}-USD", 60) for i in range(batch + 2))
        await w._save_checkpoints(items)
        return backend
    backend = run(go())
    assert len(backend.calls) == 2


def test_non_int_or_bool_failed_count_is_whole_chunk():
    for bad in (True, "2", 1.0):
        async def go():
            w = _Writer(backend=_Backend([CheckpointBatchError(
                "odd", failed_count=bad)]))
            items = (candle("BTC-USD", 60), candle("ETH-USD", 60))
            return await w._save_checkpoints(items), items
        failed, items = run(go())
        assert failed == items, bad


def test_failed_count_beyond_batch_is_whole_chunk():
    async def go():
        w = _Writer(backend=_Backend([CheckpointBatchError(
            "too many", failed_count=3)]))
        items = (candle("BTC-USD", 60), candle("ETH-USD", 60))
        return await w._save_checkpoints(items), items
    failed, items = run(go())
    assert failed == items
