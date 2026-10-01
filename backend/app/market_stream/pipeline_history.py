"""Durable Postgres history window for the streaming candle pipeline."""

import asyncio
import logging
import os
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.candle_history_store import (
    load_history_windows,
    persist_one_series,
)
from app.market_stream.models import ClosedCandle

logger = logging.getLogger(__name__)

#: Per-series chunk bound for the background flusher, lock wait INCLUDED.
#: 10s: the flusher runs off the hot path, so a slow-but-healthy database
#: should finish a big series chunk plus its trim instead of timing out and
#: retrying forever. The 15s whole-flush deadline still caps each cycle, and
#: failed chunks stay buffered for the next flush. Used by the flusher only:
#: the close path never waits on the database anymore.
HISTORY_FLUSH_CHUNK_TIMEOUT_SECONDS = 10.0

#: Upper bound for one flush cycle across all its chunks. A huge buffered
#: batch (hundreds of series) must still finish or stop within this bound
#: instead of holding the flusher indefinitely; on expiry the cycle stops
#: (one failure counted) and the rest stays buffered for the next cycle.
HISTORY_CALL_DEADLINE_SECONDS = 15.0

#: Cadence of the single background writer task.
HISTORY_FLUSH_INTERVAL_SECONDS = 30.0

#: Cap for the graceful-shutdown drain: a hung database must not hang the
#: process past this bound. Anything still buffered is left for the next
#: process (repair re-fills the rest on startup).
HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS = 60.0

#: Maximum buffered candles. Over the bound the oldest-inserted entries are
#: evicted first (counted in history_buffer_evicted).
HISTORY_BUFFER_CAPACITY = 20000

#: Minimum gap between repeated loop/busy warning lines; the counters carry
#: the per-cycle truth so the log stays a short line.
HISTORY_FLUSH_LOG_INTERVAL_SECONDS = 60.0


def history_writes_enabled() -> bool:
    """Env kill switch (C-048 item 5): CANDLE_HISTORY_WRITES=OFF disables the
    writer (no enqueue, no drain task, flush is a no-op); default ON. Read at
    call time so tests and ops flips take effect without a reload. Boot-time
    restore reads are unchanged by this flag."""
    return (
        os.environ.get("CANDLE_HISTORY_WRITES", "ON").strip().upper()
        not in ("0", "OFF", "FALSE", "NO")
    )


class StreamHistoryPersistenceMixin:
    """Buffer closed candles on the close path; one flusher task writes them.

    The window per series is the pipeline's effective lookback plus the
    forming/live-edge candle. Reloaded history reproduces pre-restart state;
    the live edge and in-window holes stay for the existing repair path.
    Unconfigured (no session factory) the mixin is a no-op.

    Contract: ``persist_closed_history`` only enqueues and returns ENQUEUED
    rows — it never awaits the database and never raises. The single writer
    task owns every write: it flushes every ``history_flush_interval_seconds``
    and drains on ``stop_history_flusher`` inside
    ``HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS``. The per-chunk lock guards
    only direct/external callers of ``_persist_one_chunk`` now.
    """

    _history_session_factory: Any
    _history_write_lock: asyncio.Lock
    _history_buffer: dict[tuple[str, str, int], tuple[int, ClosedCandle]]
    _history_buffer_seq: int
    _history_flusher_task: asyncio.Task[None] | None
    _history_last_flush_at: float | None
    _history_last_loop_error_log_at: float
    _history_last_busy_log_at: float
    _requirements: dict[tuple[str, str], int]
    history_flush_chunk_timeout_seconds: float = HISTORY_FLUSH_CHUNK_TIMEOUT_SECONDS
    history_call_deadline_seconds: float = HISTORY_CALL_DEADLINE_SECONDS
    history_flush_interval_seconds: float = HISTORY_FLUSH_INTERVAL_SECONDS
    history_write_failures: int = 0
    history_write_dropped: int = 0
    history_chunks_written: int = 0
    history_last_chunk_seconds: float = 0.0
    history_max_chunk_seconds: float = 0.0
    history_last_call_seconds: float = 0.0
    history_buffer_evicted: int = 0
    history_flush_cycles: int = 0
    history_last_flush_rows: int = 0

    @property
    def history_lookbacks(self) -> dict[tuple[str, str], int]:
        """Effective per-series lookbacks backing the durable history window."""
        return dict(self._requirements)

    def _init_history_state(self) -> None:
        """Instance state for the buffer + flusher task. Called once from the
        owning pipeline's __init__ (kept here, next to the mixin that uses
        it, so the pipeline file stays under the size cap)."""
        self._history_buffer = {}
        self._history_buffer_seq = 0
        self._history_flusher_task: asyncio.Task | None = None
        self._history_last_flush_at: float | None = None
        self._history_last_loop_error_log_at = 0.0
        self._history_last_busy_log_at = 0.0

    def history_buffer_depth(self) -> int:
        """Candles currently buffered for the flusher (health gauge)."""
        return len(self._history_buffer)

    def history_last_flush_age_seconds(self) -> float:
        """Seconds since the last fully-drained flush cycle (health gauge)."""
        if self._history_last_flush_at is None:
            return 0.0
        return max(0.0, time.monotonic() - self._history_last_flush_at)

    def configure_history_persistence(self, session_factory: Any) -> None:
        """Persist closed candles to Postgres (None disables the durable window)."""
        if session_factory is not None and not callable(session_factory):
            raise ValueError("history session factory must be callable or None")
        self._history_session_factory = session_factory

    def start_history_flusher(self) -> bool:
        """Start the single background writer task (trader role only).

        Returns False (and starts nothing) on the web role, where no session
        factory is configured — the same trader-only gating as the factory
        wiring. Safe to call repeatedly: at most one task ever runs.
        """
        if self._history_session_factory is None:
            return False
        if not history_writes_enabled():
            return False
        self._ensure_history_flusher()
        task = self._history_flusher_task
        return task is not None and not task.done()

    def _ensure_history_flusher(self) -> None:
        """Lazily arm the writer task from the close path when configured."""
        if self._history_session_factory is None:
            return
        if not history_writes_enabled():
            return
        task = self._history_flusher_task
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._history_flusher_task = loop.create_task(
            self._history_flush_loop(), name="candle-history-flusher"
        )

    async def _history_flush_loop(self) -> None:
        """Single writer loop: flush every interval; only CancelledError exits."""
        while True:
            try:
                await asyncio.sleep(self.history_flush_interval_seconds)
                await self.flush_history_buffer()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.history_write_failures += 1
                now = time.monotonic()
                if now - self._history_last_loop_error_log_at >= HISTORY_FLUSH_LOG_INTERVAL_SECONDS:
                    self._history_last_loop_error_log_at = now
                    logger.warning("candle history flush iteration failed (non-fatal): %s", exc)

    def persist_closed_history(self, candles: Iterable[ClosedCandle]) -> int:
        """Enqueue closed candles for the background flusher; returns ENQUEUED rows.

        Never awaits the database and never raises. Entries are keyed
        ``(product_id, timeframe, start)`` with latest-wins per key, so
        redundant rewrites coalesce to one write and distinct data is never
        dropped — except oldest-inserted-first over ``HISTORY_BUFFER_CAPACITY``
        (counted in ``history_buffer_evicted``). NOTE: failed chunks are never
        evicted because of the failure; they stay buffered for the next
        flush. But the bound is the one evictor regardless of cause, so a
        days-long outage can still push the oldest entries out under the
        bound — that loss stays visible via the eviction counter and the
        health section. Series outside the requirements are not accepted.
        """
        accepted = 0
        try:
            if self._history_session_factory is None:
                return 0
            if not history_writes_enabled():
                return 0
            requirements = self._requirements
            for candle in candles:
                if (candle.product_id, candle.timeframe) not in requirements:
                    continue
                key = (candle.product_id, candle.timeframe, candle.start)
                existing = self._history_buffer.get(key)
                if existing is None:
                    self._history_buffer_seq += 1
                    self._history_buffer[key] = (self._history_buffer_seq, candle)
                else:
                    # Latest wins; the original insertion sequence is kept so
                    # bound eviction stays oldest-inserted-first.
                    self._history_buffer[key] = (existing[0], candle)
                accepted += 1
            while len(self._history_buffer) > HISTORY_BUFFER_CAPACITY:
                oldest = min(self._history_buffer, key=lambda k: self._history_buffer[k][0])
                del self._history_buffer[oldest]
                self.history_buffer_evicted += 1
            self._ensure_history_flusher()
        except Exception:
            self.history_write_failures += 1
            logger.warning("candle history enqueue failed (non-fatal): accepted=%d", accepted)
        return accepted

    async def flush_history_buffer(self) -> int:
        """Write one buffered snapshot, one series chunk at a time.

        Chunks commit independently; a failed chunk stays buffered for the
        next flush (never evicted because of the failure). The cycle stops
        after ``history_call_deadline_seconds`` with the rest left buffered.
        Never fatal: failures are logged and counted. Returns the rows
        written this cycle. External cancellation still propagates
        (CancelledError is not caught).
        """
        factory = self._history_session_factory
        if factory is None:
            return 0
        if not history_writes_enabled():
            return 0
        grouped: dict[tuple[str, str], list[tuple[tuple[str, str, int], ClosedCandle]]] = {}
        for buffer_key, (_seq, candle) in self._history_buffer.items():
            series_key = (candle.product_id, candle.timeframe)
            if series_key not in self._requirements:
                continue
            grouped.setdefault(series_key, []).append((buffer_key, candle))
        if not grouped:
            self.history_flush_cycles += 1
            self.history_last_flush_rows = 0
            self.history_last_call_seconds = 0.0
            self._history_last_flush_at = time.monotonic()
            return 0
        call_started = time.monotonic()
        deadline = call_started + self.history_call_deadline_seconds
        written = 0
        drained = True
        try:
            for product_id, timeframe in sorted(grouped):
                if time.monotonic() > deadline:
                    self.history_write_failures += 1
                    drained = False
                    logger.warning("candle history flush call deadline exceeded (non-fatal)")
                    break
                entries = sorted(grouped[(product_id, timeframe)], key=lambda e: e[1].start)
                rows = await self._persist_one_chunk(
                    factory, product_id, timeframe,
                    tuple(candle for _, candle in entries),
                    self._requirements[(product_id, timeframe)],
                )
                if rows is None:
                    # Shed on a busy lock: stays buffered for the next flush.
                    drained = False
                    continue
                if rows == 0:
                    # Chunk failed (counted and logged inside): stays buffered.
                    drained = False
                    continue
                written += rows
                self.history_chunks_written += 1
                for buffer_key, candle in entries:
                    current = self._history_buffer.get(buffer_key)
                    # Identity-gated: a concurrent re-enqueue swaps in a newer
                    # object, so this only removes data this cycle wrote.
                    if current is not None and current[1] is candle:
                        del self._history_buffer[buffer_key]
        finally:
            self.history_last_call_seconds = time.monotonic() - call_started
            self.history_flush_cycles += 1
            self.history_last_flush_rows = written
            if drained:
                self._history_last_flush_at = time.monotonic()
        return written

    async def _persist_one_chunk(
        self,
        factory: Any,
        product_id: str,
        timeframe: str,
        series_candles: tuple[ClosedCandle, ...],
        lookback: int,
    ) -> int | None:
        """Write one series chunk; None when shed on a busy lock, 0 when failed.

        The lock now guards only direct/external callers — the flusher is the
        single writer — but the chunk keeps taking it so an external hold
        still sheds (stays buffered for the next flush) instead of queueing.
        Lock wait and write share the flusher's per-chunk timeout; durations
        feed the health telemetry.
        """
        if self._history_write_lock.locked():
            self.history_write_dropped += 1
            logger.debug("candle history chunk skipped: writer busy (non-fatal)")
            now = time.monotonic()
            if now - self._history_last_busy_log_at >= HISTORY_FLUSH_LOG_INTERVAL_SECONDS:
                self._history_last_busy_log_at = now
                logger.warning("candle history chunk skipped: writer busy (non-fatal)")
            return None

        async def _run() -> int:
            async with self._history_write_lock:
                return await persist_one_series(
                    factory, product_id, timeframe, series_candles, lookback
                )

        chunk_started = time.monotonic()
        try:
            return await asyncio.wait_for(
                _run(), timeout=self.history_flush_chunk_timeout_seconds
            )
        except (asyncio.TimeoutError, TimeoutError):
            self.history_write_failures += 1
            logger.warning(
                "candle history chunk timed out (non-fatal): product=%s timeframe=%s elapsed=%.2fs candles=%d",
                product_id, timeframe, time.monotonic() - chunk_started, len(series_candles),
            )
            return 0
        except Exception as exc:
            self.history_write_failures += 1
            logger.warning(
                "candle history chunk failed (non-fatal): product=%s timeframe=%s elapsed=%.2fs candles=%d: %s",
                product_id, timeframe, time.monotonic() - chunk_started, len(series_candles), exc,
            )
            return 0
        finally:
            elapsed = time.monotonic() - chunk_started
            self.history_last_chunk_seconds = elapsed
            self.history_max_chunk_seconds = max(
                self.history_max_chunk_seconds, elapsed
            )

    async def stop_history_flusher(self) -> None:
        """Cancel the writer task, then drain the buffer inside the named cap.

        Logs the depth at start and end. A hung database must not hang the
        process past ``HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS``: the drain is
        one flush cycle (itself bounded by the call deadline), and anything
        still buffered is left for the next process.
        """
        task = self._history_flusher_task
        if task is not None:
            self._history_flusher_task = None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        logger.info(
            "candle history flusher shutdown drain starting: depth=%d", len(self._history_buffer)
        )
        try:
            await asyncio.wait_for(
                asyncio.shield(self.flush_history_buffer()),
                timeout=HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS,
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "candle history flusher shutdown drain timed out (non-fatal): depth=%d",
                len(self._history_buffer),
            )
        logger.info(
            "candle history flusher shutdown drain finished: depth=%d", len(self._history_buffer)
        )

    async def restore_history_windows(self, session_factory: Any = None) -> dict[tuple[str, str], int]:
        """Reload stored windows into the live store; holes stay for the repair path.

        Returns the restored candle count per series. Must run before warmup
        derives progress from store holdings and before the checkpoint restore,
        which stays authoritative at its own start.
        """
        factory = session_factory if session_factory is not None else self._history_session_factory
        if factory is None:
            return {}
        windows = await load_history_windows(factory, self._requirements)
        restored: dict[tuple[str, str], int] = {}
        recorded_at = datetime.now(timezone.utc)
        for key, candles in windows.items():
            if not candles:
                continue
            self.store.replace_history(candles, recorded_at=recorded_at)
            restored[key] = len(candles)
        return restored
