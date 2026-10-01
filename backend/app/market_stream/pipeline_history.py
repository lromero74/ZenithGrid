"""Durable Postgres history window for the streaming candle pipeline."""

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.candle_history_store import (
    load_history_windows,
    persist_closed_candles,
)
from app.market_stream.models import ClosedCandle

logger = logging.getLogger(__name__)

#: Upper bound for one history write. A stuck database must delay, never
#: stall, the close path: on expiry the batch is dropped, counted, and
#: retried on the next close (failures log + increment a counter).
HISTORY_WRITE_TIMEOUT_SECONDS = 30.0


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
    history_write_failures: int = 0

    @property
    def history_lookbacks(self) -> dict[tuple[str, str], int]:
        """Effective per-series lookbacks backing the durable history window."""
        return dict(self._requirements)

    def configure_history_persistence(self, session_factory: Any) -> None:
        """Persist closed candles to Postgres (None disables the durable window)."""
        if session_factory is not None and not callable(session_factory):
            raise ValueError("history session factory must be callable or None")
        self._history_session_factory = session_factory

    async def persist_closed_history(self, candles: Iterable[ClosedCandle]) -> int:
        """Write closed candles to the durable window (no-op when unconfigured).

        Serialized per pipeline, bounded by a timeout, and never fatal: a
        dead or slow database logs, counts, and returns 0 instead of raising
        into the close path. Waiting writers hold no database connection (the
        lock is acquired before the session opens), so a write storm can never
        exhaust the pool the monitors need.
        """
        factory = self._history_session_factory
        if factory is None:
            return 0
        try:
            async with self._history_write_lock:
                return await asyncio.wait_for(
                    persist_closed_candles(factory, tuple(candles), self._requirements),
                    timeout=self.history_write_timeout_seconds,
                )
        except Exception:
            self.history_write_failures += 1
            logger.warning("candle history persist failed (non-fatal)", exc_info=True)
            return 0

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
