"""Bounded canonical REST finalization for stream-triggered candle closes."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import TIMEFRAME_MAP


@dataclass(frozen=True)
class CanonicalCloseFinalization:
    """Canonical references completed during one finalization pass."""

    finalized: tuple[ClosedCandle, ...]
    deferred: tuple[tuple[str, str, int], ...]


@dataclass(frozen=True)
class _PendingCanonicalClose:
    candle: ClosedCandle
    ready_at: datetime


class CanonicalCloseFinalizer:
    """Replace stream estimates with exact canonical REST candles before dispatch."""

    def __init__(
        self,
        backfill: BoundedCandleBackfill,
        *,
        settle_delay_seconds: float = 5,
        retry_delay_seconds: float = 5,
    ) -> None:
        if settle_delay_seconds < 0 or retry_delay_seconds <= 0:
            raise ValueError("canonical close delays must be positive")
        self.backfill = backfill
        self.settle_delay_seconds = settle_delay_seconds
        self.retry_delay_seconds = retry_delay_seconds
        self._pending: dict[tuple[str, str, int], _PendingCanonicalClose] = {}

    @property
    def pending_series(self) -> set[tuple[str, str]]:
        return {(product_id, timeframe) for product_id, timeframe, _start in self._pending}

    @property
    def ready_at(self) -> datetime | None:
        if not self._pending:
            return None
        return min(pending.ready_at for pending in self._pending.values())

    def queue_canonical_closes(
        self,
        candles: tuple[ClosedCandle, ...],
        *,
        queued_at: datetime,
    ) -> None:
        if queued_at.tzinfo is None or queued_at.utcoffset() is None:
            raise ValueError("canonical close queue time must be timezone-aware")
        ready_at = queued_at + timedelta(seconds=self.settle_delay_seconds)
        for candle in candles:
            if candle.timeframe not in TIMEFRAME_MAP:
                raise ValueError("canonical close timeframe is invalid")
            key = (candle.product_id, candle.timeframe, candle.start)
            self._pending.setdefault(key, _PendingCanonicalClose(candle, ready_at))

    async def finalize_ready_candles(self, *, now: datetime) -> CanonicalCloseFinalization:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("canonical close finalization time must be timezone-aware")
        ready = tuple(
            pending
            for pending in self._pending.values()
            if pending.ready_at <= now
        )
        finalized: list[ClosedCandle] = []
        deferred: list[tuple[str, str, int]] = []
        by_end: dict[int, list[_PendingCanonicalClose]] = {}
        for pending in ready:
            candle = pending.candle
            by_end.setdefault(candle.start + TIMEFRAME_MAP[candle.timeframe], []).append(pending)

        for end, candidates in sorted(by_end.items())[:1]:
            requirements = {
                (candidate.candle.product_id, candidate.candle.timeframe): 2
                for candidate in candidates
            }
            result = await self.backfill.backfill_requirements(requirements, end=end)
            for candidate in candidates:
                candle = candidate.candle
                key = (candle.product_id, candle.timeframe)
                pending_key = (candle.product_id, candle.timeframe, candle.start)
                reference = next(
                    (
                        completed
                        for completed in result.completed.get(key, ())
                        if completed.start == candle.start
                    ),
                    None,
                )
                if reference is not None:
                    finalized.append(reference)
                    self._pending.pop(pending_key, None)
                else:
                    deferred.append(pending_key)
                    self._pending[pending_key] = _PendingCanonicalClose(
                        candle,
                        now + timedelta(seconds=self.retry_delay_seconds),
                    )

        return CanonicalCloseFinalization(
            finalized=tuple(sorted(finalized, key=lambda candle: (
                candle.start, candle.product_id, TIMEFRAME_MAP[candle.timeframe],
            ))),
            deferred=tuple(sorted(deferred)),
        )
