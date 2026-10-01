"""Durable Postgres history window for the streaming candle pipeline."""

import asyncio
import logging
import time
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.candle_history_store import (
    group_closed_candles,
    load_history_windows,
    persist_one_series,
)
from app.market_stream.models import ClosedCandle

logger = logging.getLogger(__name__)

#: Upper bound for one series chunk, lock wait INCLUDED. Chunks are small
#: (one series' closes, milliseconds on a healthy database); a stuck chunk
#: aborts the batch after this bound instead of stalling the close path.
HISTORY_WRITE_TIMEOUT_SECONDS = 2.0

#: Upper bound for one persist call across all its chunks. A huge repair
#: batch (hundreds of series) must still finish or stop within this bound
#: instead of holding a repair task indefinitely; on expiry the call stops
#: (one failure counted) and repair re-fills the rest next cycle.
HISTORY_CALL_DEADLINE_SECONDS = 15.0


class StreamHistoryPersistenceMixin:
    """Persist closed candles and reload the stored window on restart.

    The window per series is the pipeline's effective lookback plus the
    forming/live-edge candle. Reloaded history reproduces pre-restart state;
    the live edge and in-window holes stay for the existing repair path.
    Unconfigured (no session factory) the mixin is a no-op.
    """

    _history_session_factory: Any
    _history_write_lock: asyncio.Lock
    _requirements: dict[tuple[str, str], int]
    history_write_timeout_seconds: float = HISTORY_WRITE_TIMEOUT_SECONDS
    history_call_deadline_seconds: float = HISTORY_CALL_DEADLINE_SECONDS
    history_write_failures: int = 0
    history_write_dropped: int = 0
    history_chunks_written: int = 0
    history_last_chunk_seconds: float = 0.0
    history_max_chunk_seconds: float = 0.0
    history_last_call_seconds: float = 0.0

    @property
    def history_lookbacks(self) -> dict[tuple[str, str], int]:
        """Effective per-series lookbacks backing the durable history window."""
        return dict(self._requirements)

    def configure_history_persistence(self, session_factory: Any) -> None:
        """Persist closed candles to Postgres (None disables the durable window)."""
        if session_factory is not None and not callable(session_factory):
            raise ValueError("history session factory must be callable or None")
        self._history_session_factory = session_factory

    async def _persist_one_chunk(
        self,
        factory: Any,
        product_id: str,
        timeframe: str,
        series_candles: tuple[ClosedCandle, ...],
        lookback: int,
    ) -> int | None:
        """Write one series chunk; None when shed on a busy lock.

        The lock is taken per chunk, not per batch, so a small live-publish
        batch arriving mid-boundary finds the gaps between chunks instead of
        dropping for the whole boundary. Lock wait and write share one
        per-chunk timeout; durations feed the health telemetry.
        """
        if self._history_write_lock.locked():
            self.history_write_dropped += 1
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
                _run(), timeout=self.history_write_timeout_seconds
            )
        finally:
            elapsed = time.monotonic() - chunk_started
            self.history_last_chunk_seconds = elapsed
            self.history_max_chunk_seconds = max(
                self.history_max_chunk_seconds, elapsed
            )

    async def persist_closed_history(self, candles: Iterable[ClosedCandle]) -> int:
        """Write closed candles to the durable window (no-op when unconfigured).

        Chunks (one series each, own transaction) commit independently: a
        stuck chunk aborts the batch after history_write_timeout_seconds
        instead of stalling the close path, and the whole call stops after
        history_call_deadline_seconds. Never fatal: failures and shed chunks
        are logged and counted (history_write_failures /
        history_write_dropped) and the call returns the rows written so far
        — the repair path re-fills the rest next cycle. Waiting writers hold
        no database connection (sessions open only inside the lock), so a
        write storm can never exhaust the pool the monitors need. External
        cancellation still propagates (CancelledError is not caught).
        """
        factory = self._history_session_factory
        if factory is None:
            return 0
        grouped = group_closed_candles(tuple(candles))
        keys = sorted(
            key for key in grouped if key in self._requirements
        )
        if not keys:
            return 0
        call_started = time.monotonic()
        deadline = call_started + self.history_call_deadline_seconds
        written = 0
        try:
            for product_id, timeframe in keys:
                if time.monotonic() > deadline:
                    self.history_write_failures += 1
                    logger.warning(
                        "candle history persist call deadline exceeded (non-fatal)"
                    )
                    break
                chunk = await self._persist_one_chunk(
                    factory, product_id, timeframe,
                    tuple(grouped[(product_id, timeframe)]),
                    self._requirements[(product_id, timeframe)],
                )
                if chunk is None:
                    continue
                written += chunk
                self.history_chunks_written += 1
        except Exception:
            self.history_write_failures += 1
            logger.warning("candle history persist failed (non-fatal)", exc_info=True)
        finally:
            self.history_last_call_seconds = time.monotonic() - call_started
        return written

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
