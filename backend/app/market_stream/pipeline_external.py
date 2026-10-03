"""Store mutations for the external market-stream source (feed-applied candles)."""

from datetime import datetime

from app.market_stream.models import ClosedCandle


class StreamExternalApplyMixin:
    """Apply candles an external producer already built; no ingest, repair or REST."""

    async def apply_external_candle(self, candle: ClosedCandle, *, recorded_at: datetime) -> str:
        """Append a newer close, or replace the stored start (canonical amend).

        Returns ``applied`` (appended), ``replaced`` (existing start changed or
        an older start inserted), ``duplicate`` (identical, nothing changed) or
        ``ignored`` (series not required here). A replacement is authoritative
        for its start, exactly like canonical backfill (``replace_history``).
        """
        key = (candle.product_id, candle.timeframe)
        if key not in self._requirements:
            return "ignored"
        async with self._mutation_lock:
            history = self.store.get_history(*key)
            existing = next((stored for stored in reversed(history) if stored.start == candle.start), None)
            if existing is None and (not history or candle.start > history[-1].start):
                self.store.append(candle, recorded_at=recorded_at)
                return "applied"
            if existing == candle:
                return "duplicate"
            merged = (
                tuple(candle if stored.start == candle.start else stored for stored in history)
                if existing is not None
                else tuple(sorted((*history, candle), key=lambda item: item.start))
            )
            self.store.replace_history(merged, recorded_at=recorded_at, repaired_starts={candle.start})
            return "replaced"

    async def restore_series(self, product_id: str, timeframe: str, *, recorded_at: datetime) -> bool:
        """Replace one series from its stored history; clears any gap marker.

        False (and the store untouched) when no trustworthy history exists, so
        the caller can keep the series blocked.
        """
        if (product_id, timeframe) not in self._requirements:
            return False
        candle = await self._load_checkpoint(product_id, timeframe)
        history = await self._load_history(product_id, timeframe)
        if candle is not None:
            history = (*(stored for stored in history if stored.start < candle.start), candle)
        if not history:
            return False
        async with self._mutation_lock:
            self.store.replace_history(history, recorded_at=recorded_at, repaired_starts=set())
        return True
