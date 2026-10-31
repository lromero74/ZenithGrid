"""Durable Postgres history window for the streaming candle pipeline."""

import asyncio
import logging
import os
import time
from bisect import bisect_right
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import DataError, IntegrityError

from app.market_stream.candle_history_store import (
    RESUME_HOLE_SPAN_SLACK,
    find_resume_holes,
    is_resume_window_stale,
    load_history_windows,
    persist_one_series,
    persist_series_batch,
    sweep_dropped_series,
    trim_lookback_for,
)
from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP

logger = logging.getLogger(__name__)

#: One bounded cross-series transaction's write/trim timeout, INCLUDED.
#: The flusher runs off the hot path; failed batches remain buffered for retry.
HISTORY_FLUSH_CHUNK_TIMEOUT_SECONDS = 10.0

#: Upper bound for one flush cycle across all its chunks. A huge buffered
#: batch (hundreds of series) must still finish or stop within this bound
#: instead of holding the flusher indefinitely; on expiry the cycle stops
#: and the rest stays buffered for the next cycle.
HISTORY_CALL_DEADLINE_SECONDS = 15.0

#: Cadence of the background writer cycle.
HISTORY_FLUSH_INTERVAL_SECONDS = 30.0

#: Cap for the graceful-shutdown drain: a hung database must not hang the
#: drain indefinitely. This is a soft drain budget; cancellation cleanup is
#: joined before shutdown returns. The trader unit's 75s TimeoutStopSec is the
#: hard process-stop cap if a database task ignores cancellation.
HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS = 60.0

#: Maximum buffered candles. Over the bound the oldest-inserted entries are
#: evicted first (counted in history_buffer_evicted).
HISTORY_BUFFER_CAPACITY = 20000

# Keep concurrency and transaction size bounded because the DB pool is shared
# with trading. A single oversized series is allowed through so it cannot starve.
HISTORY_FLUSH_MAX_CONCURRENCY = 2
HISTORY_FLUSH_MAX_SERIES_PER_CHUNK = 32
HISTORY_FLUSH_MAX_CANDLES_PER_CHUNK = 1000

#: Minimum gap between repeated loop/busy warning lines; the counters carry
#: the per-cycle truth so the log stays a short line.
HISTORY_FLUSH_LOG_INTERVAL_SECONDS = 60.0

#: Cadence of the low-frequency sweep that removes stored rows for series that
#: left requirements after their grace expires (D2). Hourly, not per chunk: the
#: per-chunk path never decides a dropped pair's fate.
HISTORY_SWEEP_INTERVAL_SECONDS = 3600.0


async def _cancel_and_join_task(task: asyncio.Task[Any]) -> None:
    """Cancel and retain ownership until the task and its cleanup finish.

    The caller's cancellation is deferred until the child settles. The service
    manager's hard stop cap handles a database driver that never unwinds.
    """
    if not task.cancelling():
        task.cancel()
    parent_cancelled = False
    current = asyncio.current_task()
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if current is not None and current.cancelling():
                parent_cancelled = True
            if task.done():
                break
    if parent_cancelled:
        raise asyncio.CancelledError
    if not task.cancelled():
        task.exception()


def history_writes_enabled() -> bool:
    """Env kill switch (C-048 item 5): CANDLE_HISTORY_WRITES=OFF disables the
    writer (no enqueue, no drain task, flush is a no-op); default ON. Read at
    call time so tests and ops flips take effect without a reload. Boot-time
    restore reads are unchanged by this flag."""
    return (
        os.environ.get("CANDLE_HISTORY_WRITES", "ON").strip().upper()
        not in ("0", "OFF", "FALSE", "NO")
    )


def history_resume_enabled() -> bool:
    """Env kill switch for the resume READ path: CANDLE_HISTORY_RESUME=OFF
    skips every stored-window read (cold start exactly as before); default ON
    gives validated reads. Writes stay on CANDLE_HISTORY_WRITES. Read at call
    time so tests and ops flips take effect without a reload."""
    return (
        os.environ.get("CANDLE_HISTORY_RESUME", "ON").strip().upper()
        not in ("0", "OFF", "FALSE", "NO")
    )


class StreamHistoryPersistenceMixin:
    """Buffer closed candles on the close path; one flusher cycle writes them.

    The window per series is the pipeline's effective lookback plus the
    forming/live-edge candle. Reloaded history reproduces pre-restart state;
    the live edge and in-window holes stay for the existing repair path.
    Unconfigured (no session factory) the mixin is a no-op.

    Contract: ``persist_closed_history`` only enqueues and returns ENQUEUED
    rows — it never awaits the database and never raises. One flusher task
    owns every write cycle: it flushes every ``history_flush_interval_seconds``
    and drains on ``stop_history_flusher`` inside
    ``HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS``. A cycle holds the writer lock
    and allows bounded parallelism across independent series; direct/external
    chunk writes still use the same lock.
    """

    _history_session_factory: Any
    _history_write_lock: asyncio.Lock
    # C-051 B1: plain dict keyed (product_id, timeframe, start). Insertion
    # order IS the age order (assigning an existing key keeps its original
    # position), so oldest-first eviction is O(1) via next(iter(...)) with no
    # sequence-number state to maintain.
    _history_buffer: dict[tuple[str, str, int], ClosedCandle]
    _history_flusher_task: asyncio.Task[None] | None
    _history_last_flush_at: float | None
    _history_last_commit_at: float | None
    _history_last_sweep_at: float | None
    _history_last_loop_error_log_at: float
    _history_last_busy_log_at: float
    _requirements: dict[tuple[str, str], int]
    history_flush_chunk_timeout_seconds: float = HISTORY_FLUSH_CHUNK_TIMEOUT_SECONDS
    history_call_deadline_seconds: float = HISTORY_CALL_DEADLINE_SECONDS
    history_flush_interval_seconds: float = HISTORY_FLUSH_INTERVAL_SECONDS
    history_sweep_interval_seconds: float = HISTORY_SWEEP_INTERVAL_SECONDS
    history_write_failures: int = 0
    history_write_dropped: int = 0
    history_chunks_written: int = 0
    history_last_chunk_seconds: float = 0.0
    history_max_chunk_seconds: float = 0.0
    history_last_call_seconds: float = 0.0
    history_buffer_evicted: int = 0
    history_buffer_pruned: int = 0
    history_flush_cycles: int = 0
    history_last_flush_rows: int = 0
    history_flush_deadline_hits: int = 0

    @property
    def history_lookbacks(self) -> dict[tuple[str, str], int]:
        """Effective per-series lookbacks backing the durable history window."""
        return dict(self._requirements)

    def _init_history_state(self) -> None:
        """Instance state for the buffer + flusher task. Called once from the
        owning pipeline's __init__ (kept here, next to the mixin that uses
        it, so the pipeline file stays under the size cap)."""
        self._history_buffer = {}
        self._history_flush_cursor: tuple[str, str] | None = None
        self._history_flusher_task: asyncio.Task | None = None
        self._history_last_flush_at: float | None = None
        self._history_last_commit_at: float | None = None
        self._history_last_deadline_log_at = 0.0
        self._history_last_sweep_at: float | None = None
        self._history_last_loop_error_log_at = 0.0
        self._history_last_busy_log_at = 0.0

    def history_buffer_depth(self) -> int:
        """Candles currently buffered for the flusher (health gauge)."""
        return len(self._history_buffer)

    def history_last_flush_age_seconds(self) -> float:
        """Seconds since the last chunk COMMITTED (progress gauge, C-061).

        A burst that keeps hitting the call deadline still commits chunks,
        so this keeps advancing while the flusher makes progress. Never
        mistake it for a drained-cycle signal: that is
        ``history_last_cycle_complete_age_seconds``.
        """
        if self._history_last_commit_at is None:
            return 0.0
        return max(0.0, time.monotonic() - self._history_last_commit_at)

    def history_last_cycle_complete_age_seconds(self) -> float:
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
        (counted in ``history_buffer_evicted``; eviction is O(1) on dict
        insertion order, so a full buffer never blocks the event loop).
        NOTE: failed chunks are never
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
                # Latest wins; re-assigning keeps the original insertion
                # position, so age order is untouched by rewrites.
                self._history_buffer[key] = candle
                accepted += 1
            while len(self._history_buffer) > HISTORY_BUFFER_CAPACITY:
                del self._history_buffer[next(iter(self._history_buffer))]
                self.history_buffer_evicted += 1
            self._ensure_history_flusher()
        except Exception:
            self.history_write_failures += 1
            logger.warning("candle history enqueue failed (non-fatal): accepted=%d", accepted)
        return accepted

    async def flush_history_buffer(self) -> int:
        """Flush buffered series fairly in bounded cross-series transactions.

        Series in one transaction commit or roll back together; failed batches
        and unattempted series stay buffered. A rotating cursor prevents
        early-sorted series from monopolizing successive deadline-limited
        cycles. The bounded fan-out keeps the shared database pool available
        for trading.
        """
        factory = self._history_session_factory
        if factory is None:
            return 0
        if not history_writes_enabled():
            return 0
        if self._requirements:
            pruned = 0
            for buffer_key in list(self._history_buffer):
                if (buffer_key[0], buffer_key[1]) not in self._requirements:
                    del self._history_buffer[buffer_key]
                    pruned += 1
            if pruned:
                self.history_buffer_pruned += pruned
                logger.info("candle history flush pruned %d buffered rows for dropped series", pruned)
        grouped: dict[tuple[str, str], list[tuple[tuple[str, str, int], ClosedCandle]]] = {}
        for buffer_key, candle in self._history_buffer.items():
            series_key = (candle.product_id, candle.timeframe)
            if series_key not in self._requirements:
                continue
            grouped.setdefault(series_key, []).append((buffer_key, candle))
        if not grouped:
            self.history_flush_cycles += 1
            self.history_last_flush_rows = 0
            self.history_last_call_seconds = 0.0
            self._history_last_flush_at = time.monotonic()
            await self._maybe_sweep_dropped_history(factory)
            return 0
        call_started = time.monotonic()
        deadline = call_started + self.history_call_deadline_seconds
        written = 0
        drained = True
        deadline_hit = False
        pending: dict[
            asyncio.Task[dict[tuple[str, str], int] | None],
            tuple[tuple[tuple[str, str], list[tuple[tuple[str, str, int], ClosedCandle]]], ...],
        ] = {}
        all_series = sorted(grouped)
        split = (
            bisect_right(all_series, self._history_flush_cursor)
            if self._history_flush_cursor is not None else 0
        )
        continuing_rotation = self._history_flush_cursor is not None and split < len(all_series)
        series_order = all_series[split:] if continuing_rotation else all_series
        try:
            if self._history_write_lock.locked():
                # Direct/external writes keep the same busy-shed contract. A
                # second flush cycle also lands here while the first owns the
                # cycle lock, so it cannot duplicate in-flight series work.
                self.history_write_dropped += len(grouped)
                drained = False
                now = time.monotonic()
                if now - self._history_last_busy_log_at >= HISTORY_FLUSH_LOG_INTERVAL_SECONDS:
                    self._history_last_busy_log_at = now
                    logger.warning("candle history chunk skipped: writer busy (non-fatal)")
            else:
                async with self._history_write_lock:
                    next_series = 0
                    while next_series < len(series_order) or pending:
                        while (
                            next_series < len(series_order)
                            and len(pending) < HISTORY_FLUSH_MAX_CONCURRENCY
                            and time.monotonic() < deadline
                        ):
                            batch_entries = []
                            batch_rows = 0
                            while (
                                next_series < len(series_order)
                                and len(batch_entries) < HISTORY_FLUSH_MAX_SERIES_PER_CHUNK
                                and batch_rows < HISTORY_FLUSH_MAX_CANDLES_PER_CHUNK
                                and time.monotonic() < deadline
                            ):
                                series = series_order[next_series]
                                entries = grouped[series]
                                if (
                                    batch_entries
                                    and batch_rows + len(entries) > HISTORY_FLUSH_MAX_CANDLES_PER_CHUNK
                                ):
                                    break
                                next_series += 1
                                batch_entries.append((series, entries))
                                batch_rows += len(entries)
                            if not batch_entries:
                                deadline_hit = next_series < len(series_order)
                                break
                            # Cursor advances by series, not transaction, so a
                            # deadline-limited cycle resumes fairly after the
                            # last series assigned to this bounded batch.
                            self._history_flush_cursor = batch_entries[-1][0]
                            task = asyncio.create_task(
                                self._persist_series_batch_chunk(
                                    factory,
                                    tuple(batch_entries),
                                    writer_lock_held=True,
                                )
                            )
                            pending[task] = tuple(batch_entries)
                        if not pending:
                            deadline_hit = next_series < len(series_order)
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            deadline_hit = True
                            break
                        done, _ = await asyncio.wait(
                            pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                        )
                        if not done:
                            deadline_hit = True
                            break
                        for task in done:
                            batch_entries = pending.pop(task)
                            rows_by_series = task.result()
                            if rows_by_series is None:
                                drained = False
                                continue
                            for series, entries in batch_entries:
                                rows = rows_by_series.get(series)
                                if rows is None or rows == 0:
                                    drained = False
                                    continue
                                written += rows
                                self.history_chunks_written += 1
                                self._history_last_commit_at = time.monotonic()
                                for buffer_key, candle in entries:
                                    current = self._history_buffer.get(buffer_key)
                                    # Identity-gated: a concurrent re-enqueue swaps in
                                    # a newer object, so only remove what this wrote.
                                    if current is not None and current is candle:
                                        del self._history_buffer[buffer_key]
                    if (
                        continuing_rotation and not deadline_hit
                        and next_series >= len(series_order) and not pending
                    ):
                        # Finish this scan before restarting from the first key;
                        # failed early series then cannot monopolize deadlines.
                        self._history_flush_cursor = None
                    if deadline_hit:
                        drained = False
                        for task in pending:
                            task.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                        pending.clear()
                        self.history_flush_deadline_hits += 1
                        # A deadline is a normal burst signal, not an error:
                        # warn at most once a minute, debug the rest.
                        now = time.monotonic()
                        if now - self._history_last_deadline_log_at >= HISTORY_FLUSH_LOG_INTERVAL_SECONDS:
                            self._history_last_deadline_log_at = now
                            logger.warning("candle history flush call deadline exceeded (non-fatal)")
                        else:
                            logger.debug("candle history flush call deadline exceeded (non-fatal)")
        except BaseException:
            # A child can fail unexpectedly (or this task can be cancelled).
            # Never release the cycle lock while sibling writes are still live.
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            raise
        finally:
            self.history_last_call_seconds = time.monotonic() - call_started
            self.history_flush_cycles += 1
            self.history_last_flush_rows = written
            if drained:
                self._history_last_flush_at = time.monotonic()
        await self._maybe_sweep_dropped_history(factory)
        return written

    async def _maybe_sweep_dropped_history(self, factory: Any) -> None:
        """Run the dropped-series sweep when due (D2): low frequency, never the per-chunk path.

        Skipped with empty requirements (nothing is knowable) and never fatal:
        failures are counted and logged one-line like every other flush fault.
        """
        if not self._requirements:
            return
        now = time.monotonic()
        last = self._history_last_sweep_at
        if last is not None and now - last < self.history_sweep_interval_seconds:
            return
        self._history_last_sweep_at = now
        try:
            await asyncio.wait_for(
                sweep_dropped_series(factory, self._requirements),
                timeout=self.history_flush_chunk_timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning("candle history sweep timed out (non-fatal)")
        except Exception as exc:
            logger.warning("candle history sweep failed (non-fatal): %s", exc)

    async def _persist_one_chunk(
        self,
        factory: Any,
        product_id: str,
        timeframe: str,
        series_candles: tuple[ClosedCandle, ...],
        lookback: int,
        *,
        writer_lock_held: bool = False,
    ) -> int | None:
        """Write one series chunk; None when shed on a busy lock, 0 when failed.

        The flush cycle holds the shared lock while its bounded child writes
        run; direct/external callers still acquire it themselves, and shed
        immediately if a cycle already owns it instead of queueing.
        Lock wait and write share the flusher's per-chunk timeout; durations
        feed the health telemetry.
        D2: pairs without a known, validated requirement write AND trim
        nothing here — dropped pairs are decided only by the sweep.
        """
        if trim_lookback_for(self._requirements, product_id, timeframe) is None:
            logger.warning(
                "candle history chunk skipped: no validated requirement (non-fatal): product=%s timeframe=%s",
                product_id,
                timeframe,
            )
            return 0
        if not writer_lock_held and self._history_write_lock.locked():
            self.history_write_dropped += 1
            logger.debug("candle history chunk skipped: writer busy (non-fatal)")
            now = time.monotonic()
            if now - self._history_last_busy_log_at >= HISTORY_FLUSH_LOG_INTERVAL_SECONDS:
                self._history_last_busy_log_at = now
                logger.warning("candle history chunk skipped: writer busy (non-fatal)")
            return None

        async def _run() -> int:
            if writer_lock_held:
                return await persist_one_series(
                    factory, product_id, timeframe, series_candles, lookback
                )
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

    async def _persist_series_batch_chunk(
        self,
        factory: Any,
        batch_entries: tuple[
            tuple[tuple[str, str], list[tuple[tuple[str, str, int], ClosedCandle]]], ...
        ],
        *,
        writer_lock_held: bool = False,
    ) -> dict[tuple[str, str], int] | None:
        """Write bounded series together; None means lock-shed or failed.

        The batch is one SQL transaction, so any failure leaves every included
        series buffered for idempotent retry. All entries are identity-checked
        by the caller only after this method reports a committed result.
        """
        if not batch_entries:
            return {}
        if len(batch_entries) == 1:
            series, entries = batch_entries[0]
            rows = await self._persist_one_chunk(
                factory,
                series[0],
                series[1],
                tuple(candle for _, candle in entries),
                self._requirements[series],
                writer_lock_held=writer_lock_held,
            )
            if rows is None:
                return None
            return {series: rows} if rows else {}
        lookbacks: dict[tuple[str, str], int] = {}
        candles_by_series: dict[tuple[str, str], tuple[ClosedCandle, ...]] = {}
        for series, entries in batch_entries:
            lookback = trim_lookback_for(self._requirements, *series)
            if lookback is None:
                logger.warning(
                    "candle history batch skipped: no validated requirement (non-fatal): series=%s",
                    series,
                )
                continue
            lookbacks[series] = lookback
            candles_by_series[series] = tuple(candle for _, candle in entries)
        if not candles_by_series:
            return {}

        if not writer_lock_held and self._history_write_lock.locked():
            self.history_write_dropped += len(candles_by_series)
            logger.debug("candle history batch skipped: writer busy (non-fatal)")
            return None

        async def _run() -> dict[tuple[str, str], int]:
            if writer_lock_held:
                return await persist_series_batch(factory, candles_by_series, lookbacks)
            async with self._history_write_lock:
                return await persist_series_batch(factory, candles_by_series, lookbacks)

        chunk_started = time.monotonic()
        try:
            return await asyncio.wait_for(
                _run(), timeout=self.history_flush_chunk_timeout_seconds
            )
        except (asyncio.TimeoutError, TimeoutError):
            self.history_write_failures += len(candles_by_series)
            logger.warning(
                "candle history batch timed out (non-fatal): series=%d candles=%d elapsed=%.2fs",
                len(candles_by_series), sum(map(len, candles_by_series.values())),
                time.monotonic() - chunk_started,
            )
            return None
        except (DataError, IntegrityError) as exc:
            # A malformed row can poison the single-transaction batch forever.
            # Isolate those database-level data errors so healthy series can
            # commit independently; only the failing series remains buffered.
            self.history_write_failures += 1
            logger.warning(
                "candle history batch rejected data (non-fatal); retrying series independently: "
                "series=%d elapsed=%.2fs: %s",
                len(candles_by_series), time.monotonic() - chunk_started, exc,
            )
            isolated: dict[tuple[str, str], int] = {}
            for product_id, timeframe in sorted(candles_by_series):
                series = (product_id, timeframe)
                rows = await self._persist_one_chunk(
                    factory,
                    product_id,
                    timeframe,
                    candles_by_series[series],
                    lookbacks[series],
                    writer_lock_held=writer_lock_held,
                )
                if rows:
                    isolated[series] = rows
            return isolated
        except Exception as exc:
            self.history_write_failures += len(candles_by_series)
            logger.warning(
                "candle history batch failed (non-fatal): series=%d candles=%d elapsed=%.2fs: %s",
                len(candles_by_series), sum(map(len, candles_by_series.values())),
                time.monotonic() - chunk_started, exc,
            )
            return None
        finally:
            elapsed = time.monotonic() - chunk_started
            self.history_last_chunk_seconds = elapsed
            self.history_max_chunk_seconds = max(self.history_max_chunk_seconds, elapsed)

    async def stop_history_flusher(self) -> None:
        """Cancel the writer task, then drain until empty or the shutdown cap.

        Logs the depth at start and end. A hung database must not hang the
        drain past ``HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS``. Each flush
        cycle is independently bounded; repeat cycles while they make progress
        so a deadline-limited cycle cannot strand the remaining buffer. Any
        remainder is reported explicitly for recovery on the next process.
        Cancelled writes are joined before this method returns. If driver
        cancellation cleanup stalls beyond the 60s drain budget, systemd's
        75s trader stop cap is the final process boundary.
        """
        started = time.monotonic()
        deadline = started + HISTORY_FLUSH_SHUTDOWN_TIMEOUT_SECONDS
        task = self._history_flusher_task
        if task is not None:
            task.cancel()
            remaining = max(0.0, deadline - time.monotonic())
            try:
                done, _ = await asyncio.wait({task}, timeout=remaining)
            except asyncio.CancelledError:
                await _cancel_and_join_task(task)
                self._history_flusher_task = None
                raise
            if not done:
                elapsed = time.monotonic() - started
                logger.warning(
                    "candle history shutdown drain budget expired; joining flusher cancellation "
                    "depth=%d written=0 elapsed=%.2fs",
                    len(self._history_buffer), elapsed,
                )
            await _cancel_and_join_task(task)
            self._history_flusher_task = None
        logger.info(
            "candle history flusher shutdown drain starting: depth=%d", len(self._history_buffer)
        )
        total_written = 0
        while self._history_buffer:
            depth_before = len(self._history_buffer)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "candle history shutdown drain reached its time cap: depth=%d written=%d",
                    len(self._history_buffer), total_written,
                )
                break
            flush_task = asyncio.create_task(
                self.flush_history_buffer(), name="candle-history-shutdown-drain"
            )

            try:
                done, _ = await asyncio.wait({flush_task}, timeout=remaining)
            except asyncio.CancelledError:
                await _cancel_and_join_task(flush_task)
                raise
            if not done:
                logger.warning(
                    "candle history shutdown drain budget expired; joining write cancellation: "
                    "depth=%d written=%d",
                    len(self._history_buffer), total_written,
                )
                await _cancel_and_join_task(flush_task)
                break
            try:
                written = flush_task.result()
            except asyncio.CancelledError:
                logger.warning(
                    "candle history shutdown drain cycle was cancelled: depth=%d written=%d",
                    len(self._history_buffer), total_written,
                )
                break
            except Exception as exc:
                logger.exception(
                    "candle history shutdown drain failed: depth=%d written=%d: %s",
                    len(self._history_buffer), total_written, exc,
                )
                break
            total_written += written
            depth_after = len(self._history_buffer)
            if depth_after == 0:
                break
            if written <= 0 and depth_after >= depth_before:
                logger.warning(
                    "candle history shutdown drain made no progress: depth=%d written=%d",
                    depth_after, total_written,
                )
                break

        elapsed = time.monotonic() - started
        if self._history_buffer:
            logger.warning(
                "candle history shutdown drain incomplete: depth=%d written=%d elapsed=%.2fs",
                len(self._history_buffer), total_written, elapsed,
            )
        else:
            logger.info(
                "candle history shutdown drain finished: depth=0 written=%d elapsed=%.2fs",
                total_written, elapsed,
            )

    async def restore_history_windows(
        self, session_factory: Any = None, *, now: datetime | None = None
    ) -> dict[tuple[str, str], int]:
        """Reload VERIFIED stored windows into the live store; holes stay for the repair path.

        Off with CANDLE_HISTORY_RESUME=OFF: cold start exactly as before, no
        reads at all. On: every stored row passes the source-guard (corrupt
        rows are rejected, never resumed); holes in a window stay warming so
        the repair path backfills exactly them; a stale store (downtime longer
        than the window) is treated as empty. Only verified series are counted,
        so warmup progress derives from verified holdings alone. Must run
        before warmup derives progress and before the checkpoint restore, which
        stays authoritative at its own start.
        """
        factory = session_factory if session_factory is not None else self._history_session_factory
        if factory is None:
            return {}
        if not history_resume_enabled():
            return {}
        requirements = self._requirements
        if not requirements:
            return {}
        checked_now = now or datetime.now(timezone.utc)
        windows = await load_history_windows(factory, requirements, now=checked_now)
        restored: dict[tuple[str, str], int] = {}
        for key, candles in windows.items():
            if not candles:
                continue
            product_id, timeframe = key
            lookback = trim_lookback_for(requirements, product_id, timeframe)
            if lookback is None:
                continue
            if is_resume_window_stale(candles, lookback, now=checked_now):
                logger.warning(
                    "candle history resume skipped stale store (non-fatal): product=%s timeframe=%s newest=%d",
                    product_id,
                    timeframe,
                    candles[-1].start,
                )
                continue
            # B1: resume only the newest lookback window. Anything older is
            # outside what warmup can use; dropping it here (counted) keeps a
            # single corrupt ancient row from ever reaching the hole scan.
            interval = TIMEFRAME_MAP[timeframe]
            newest = max(candle.start for candle in candles)
            cutoff = newest - lookback * interval
            kept = [candle for candle in candles if candle.start >= cutoff]
            dropped = len(candles) - len(kept)
            if dropped:
                logger.info(
                    "candle history resume dropped %d out-of-window rows (non-fatal): product=%s timeframe=%s",
                    dropped,
                    product_id,
                    timeframe,
                )
            if not kept:
                continue
            holes = find_resume_holes(
                kept, timeframe, max_span=lookback + RESUME_HOLE_SPAN_SLACK
            )
            if holes is None:
                logger.warning(
                    "candle history resume skipped over-wide window (non-fatal): product=%s timeframe=%s",
                    product_id,
                    timeframe,
                )
                continue
            if holes:
                logger.info(
                    "candle history resume leaves %d holes for repair: product=%s timeframe=%s",
                    len(holes),
                    product_id,
                    timeframe,
                )
            self.store.replace_history(tuple(kept), recorded_at=checked_now)
            restored[key] = len(kept)
        return restored
