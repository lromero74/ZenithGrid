"""Coordinator-bounded public REST backfill for streaming candle repair."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.coinbase_api.public_market_data import get_candles
from app.market_stream.models import ClosedCandle
from app.market_stream.candle_store import CandleStore


MAX_COINBASE_CANDLES_PER_REQUEST = 300


class BackfillError(ValueError):
    """A REST candle response cannot be safely loaded into stream history."""


@dataclass(frozen=True)
class BackfillBatchResult:
    completed: dict[str, tuple[ClosedCandle, ...]]
    deferred: tuple[str, ...]
    errors: dict[str, str]
    request_count: int


class BoundedCandleBackfill:
    def __init__(
        self,
        *,
        fetch_candles: Callable[[str, int, int, str], Awaitable[list[dict[str, Any]]]] = get_candles,
        max_concurrency: int = 2,
        max_requests_per_run: int = 20,
    ) -> None:
        if max_concurrency <= 0 or max_requests_per_run <= 0:
            raise ValueError("backfill concurrency and request budget must be positive")
        self.fetch_candles = fetch_candles
        self.max_requests_per_run = max_requests_per_run
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._selection_cursor = 0

    async def backfill(self, product_id: str, *, lookback: int, end: int) -> tuple[ClosedCandle, ...]:
        if not product_id or lookback <= 0:
            raise ValueError("product_id and positive lookback are required")
        if lookback > MAX_COINBASE_CANDLES_PER_REQUEST:
            raise ValueError("single backfill lookback cannot exceed Coinbase's 300-candle limit")
        if end <= 0 or end % 60 != 0:
            raise ValueError("backfill end must be a positive one-minute boundary")
        start = end - (lookback * 60)
        async with self._semaphore:
            raw_candles = await self.fetch_candles(product_id, start, end, "ONE_MINUTE")
        try:
            candles = tuple(sorted(
                (self._convert_rest_candle(product_id, candle) for candle in raw_candles),
                key=lambda candle: candle.start,
            ))
        except (InvalidOperation, KeyError, TypeError, ValueError) as exc:
            raise BackfillError(f"invalid REST candle response for {product_id}: {exc}") from exc
        if any(candle.start < start or candle.start >= end for candle in candles):
            raise BackfillError(f"REST candle response for {product_id} is outside the requested window")
        starts = [candle.start for candle in candles]
        if len(starts) != len(set(starts)):
            raise BackfillError(f"REST candle response for {product_id} contains duplicate starts")
        if any(start_value < 0 or start_value % 60 != 0 for start_value in starts):
            raise BackfillError(f"REST candle response for {product_id} contains misaligned starts")
        return candles

    async def backfill_many(
        self,
        product_ids: Iterable[str],
        *,
        lookback: int,
        end: int,
    ) -> BackfillBatchResult:
        products = tuple(sorted({product_id for product_id in product_ids if product_id}))
        if products:
            start = self._selection_cursor % len(products)
            ordered = products[start:] + products[:start]
            selected = ordered[:self.max_requests_per_run]
            deferred = ordered[self.max_requests_per_run:]
            self._selection_cursor = (start + len(selected)) % len(products)
        else:
            selected = ()
            deferred = ()

        async def fetch_one(product_id: str):
            try:
                candles = await self.backfill(product_id, lookback=lookback, end=end)
                if not candles:
                    raise BackfillError(f"REST backfill returned no candles for {product_id}")
                return product_id, candles, None
            except Exception as exc:
                return product_id, (), str(exc)

        results = await asyncio.gather(*(fetch_one(product_id) for product_id in selected))
        completed = {product_id: candles for product_id, candles, error in results if error is None}
        errors = {product_id: error for product_id, _candles, error in results if error is not None}
        return BackfillBatchResult(completed, deferred, errors, len(selected))

    async def repair_gap(
        self,
        store: CandleStore,
        product_id: str,
        *,
        lookback: int,
        end: int,
    ) -> tuple[ClosedCandle, ...]:
        candles = await self.backfill(product_id, lookback=lookback, end=end)
        if not candles:
            raise BackfillError(f"REST gap repair returned no candles for {product_id}")
        store.replace_history(candles, recorded_at=datetime.fromtimestamp(end, tz=timezone.utc))
        return candles

    @staticmethod
    def _convert_rest_candle(product_id: str, candle: dict[str, Any]) -> ClosedCandle:
        return ClosedCandle(
            product_id=product_id,
            timeframe="ONE_MINUTE",
            start=int(candle["start"]),
            open=Decimal(candle["open"]),
            high=Decimal(candle["high"]),
            low=Decimal(candle["low"]),
            close=Decimal(candle["close"]),
            volume=Decimal(candle["volume"]),
            trade_count=0,
        )
