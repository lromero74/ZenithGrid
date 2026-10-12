"""Native-candle canonical views for the streaming candle pipeline.

T-cutover2: exchange-native slow candles are canonical behind the
STREAM_NATIVE_CANONICAL flag (default off). Split out of pipeline.py to keep
that module under its file-size cap, following the pipeline_repair.py pattern.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime

from app.market_stream.models import ClosedCandle
from app.utils.candle_utils import NATIVE_TIMEFRAMES, TIMEFRAME_MAP


class StreamNativeCanonicalMixin:
    """Exchange-native slow-candle reads and applies over pipeline state."""

    async def apply_native_backfill(
        self,
        completed: dict[tuple[str, str], tuple[ClosedCandle, ...]],
        *,
        recorded_at: datetime,
    ) -> tuple[ClosedCandle, ...]:
        """Apply native slow-candle REST results and roll their synthetic children.

        Like apply_canonical_backfill, but the input is exchange-native slow
        candles (never ONE_MINUTE). Slow targets are NOT re-rolled from 1m;
        instead synthetic children of the fresh natives (10m from 5m, 4h from
        1h, ...) roll from canonical sources.
        """
        if any(timeframe == "ONE_MINUTE" or timeframe not in NATIVE_TIMEFRAMES for _, timeframe in completed):
            raise ValueError("native backfill must contain only exchange-native slow candles")
        stamped = {
            key: tuple(
                candle if candle._exchange_native else replace(candle, _exchange_native=True)
                for candle in candles
            )
            for key, candles in completed.items()
        }
        await self.apply_backfill(
            stamped,
            recorded_at=recorded_at,
            repair_fences={
                key: max(candle.start for candle in candles) for key, candles in stamped.items() if candles
            },
            authoritative_empty_starts={
                key: frozenset(candle.start for candle in candles if candle._synthetic)
                for key, candles in stamped.items()
            },
        )
        natives = tuple(candle for _key, candles in sorted(stamped.items()) for candle in candles)
        if not natives:
            return ()
        async with self._mutation_lock:
            children = self._rollup_ready_candles(
                natives,
                recorded_at=recorded_at,
                close_observed_at=recorded_at,
                canonical_source=True,
            )
        self._queue_checkpoints(tuple(
            self.store.get_history(product_id, timeframe)[-1]
            for product_id, timeframe in sorted({(candle.product_id, candle.timeframe) for candle in children})
        ))
        if children:
            self.persist_closed_history(children)
            await asyncio.sleep(0)
        return natives + children

    def latest_native_closes(self, product_ids: Iterable[str]) -> tuple[ClosedCandle, ...]:
        """Return restored/latest native slow closes for seeding restart-safe priors."""
        closes: list[ClosedCandle] = []
        for product_id in sorted(set(product_ids)):
            for timeframe in sorted(self._required_timeframes.get(product_id, ())):
                if timeframe == "ONE_MINUTE" or timeframe not in NATIVE_TIMEFRAMES:
                    continue
                history = self.store.get_history(product_id, timeframe)
                if history:
                    closes.append(history[-1])
        return tuple(closes)

    def native_close_snapshot(
        self,
        product_ids: Iterable[str],
        *,
        now: datetime,
    ) -> dict[tuple[str, str], ClosedCandle | None]:
        """Stored candle at each required native slow series' last closed window.

        Pure store read feeding the finalizer's queue_native_closes tick; None
        when the window was never built. Unflagged callers get the same read.
        """
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("native close snapshot time must be timezone-aware")
        products = set(product_ids)
        snapshot: dict[tuple[str, str], ClosedCandle | None] = {}
        for product_id, timeframe in self._requirements:
            if product_id not in products or timeframe == "ONE_MINUTE" or timeframe not in NATIVE_TIMEFRAMES:
                continue
            interval = TIMEFRAME_MAP[timeframe]
            window_start = int(now.timestamp() // interval) * interval - interval
            if window_start < 0:
                continue
            snapshot[(product_id, timeframe)] = self.store.candle_at(product_id, timeframe, window_start)
        return snapshot
