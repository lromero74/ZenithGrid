"""Durable Postgres history window for the streaming candle pipeline."""

from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.candle_history_store import (
    load_history_windows,
    persist_closed_candles,
)
from app.market_stream.models import ClosedCandle


class StreamHistoryPersistenceMixin:
    """Persist closed candles and reload the stored window on restart.

    The window per series is the pipeline's effective lookback plus the
    forming/live-edge candle. Reloaded history reproduces pre-restart state;
    the live edge and in-window holes stay for the existing repair path.
    Unconfigured (no session factory) the mixin is a no-op.
    """

    _history_session_factory: Any
    _requirements: dict[tuple[str, str], int]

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
        """Write closed candles to the durable window (no-op when unconfigured)."""
        factory = self._history_session_factory
        if factory is None:
            return 0
        return await persist_closed_candles(factory, tuple(candles), self._requirements)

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
