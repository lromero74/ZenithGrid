"""Shadow-only runtime assembly for public streaming one-minute candles."""

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.candle_builder import ONE_MINUTE_SECONDS, OneMinuteCandleBuilder
from app.market_stream.candle_store import CandleStore
from app.market_stream.checkpoint import CandleCheckpointStore
from app.market_stream.models import ClosedCandle, TradeEvent


logger = logging.getLogger(__name__)


class StreamCandlePipeline:
    def __init__(
        self,
        *,
        redis: Any,
        allowed_lateness_seconds: float = 2,
        checkpoint_store: CandleCheckpointStore | None = None,
        checkpoint_timeout_seconds: float = 1,
        restore_concurrency: int = 20,
        checkpoint_write_concurrency: int = 20,
    ) -> None:
        if checkpoint_timeout_seconds <= 0 or restore_concurrency <= 0 or checkpoint_write_concurrency <= 0:
            raise ValueError("checkpoint timeout and restore/write concurrency must be positive")
        self.builder = OneMinuteCandleBuilder(allowed_lateness_seconds=allowed_lateness_seconds)
        self.store = CandleStore()
        self.checkpoints = checkpoint_store or CandleCheckpointStore(redis)
        self.checkpoint_timeout_seconds = checkpoint_timeout_seconds
        self.restore_failures = 0
        self.checkpoint_failures = 0
        self.quarantined_trade_count = 0
        self._mutation_lock = asyncio.Lock()
        self._restore_semaphore = asyncio.Semaphore(restore_concurrency)
        self._checkpoint_semaphore = asyncio.Semaphore(checkpoint_write_concurrency)
        self._quarantined_buckets: set[tuple[str, int]] = set()

    async def restore(self, product_ids: Iterable[str], *, started_at: datetime) -> int:
        if started_at.tzinfo is None or started_at.utcoffset() is None:
            raise ValueError("checkpoint restore started_at must be timezone-aware")
        products = tuple(product_ids)
        await self.begin_observation(products, observed_at=started_at)
        checkpoints = await asyncio.gather(*(self._load_checkpoint(product_id) for product_id in products))
        restored = 0
        for candle in checkpoints:
            if candle is None:
                continue
            recorded_at = datetime.fromtimestamp(candle.start + 60, tz=timezone.utc)
            self.store.append(candle, recorded_at=recorded_at)
            self.builder.restore_closed(candle)
            restored += 1
        return restored

    async def _load_checkpoint(self, product_id: str) -> ClosedCandle | None:
        try:
            async with self._restore_semaphore:
                return await asyncio.wait_for(
                    self.checkpoints.load_checkpoint(product_id, "ONE_MINUTE"),
                    timeout=self.checkpoint_timeout_seconds,
                )
        except Exception as exc:
            self.restore_failures += 1
            logger.warning("Streaming candle checkpoint restore failed for %s: %s", product_id, exc)
            return None

    async def process_trades(
        self,
        trades: Iterable[TradeEvent],
        *,
        received_at: datetime,
        product_ids: Iterable[str],
    ) -> tuple[ClosedCandle, ...]:
        products = tuple(product_ids)
        permitted = set(products)
        async with self._mutation_lock:
            for trade in trades:
                if trade.product_id not in permitted:
                    raise ValueError("stream trade does not belong to the calling shard")
                bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
                if (trade.product_id, bucket_start) in self._quarantined_buckets:
                    self.quarantined_trade_count += 1
                    continue
                self.builder.ingest_trade(trade, received_at=received_at)
            closed = self.builder.close_ready(now=received_at, product_ids=products)
            for candle in closed:
                self.store.append(candle, recorded_at=received_at)
            self._expire_quarantined_buckets(products, received_at)
        await asyncio.gather(*(self._save_checkpoint(candle) for candle in closed))
        return closed

    async def begin_observation(self, product_ids: Iterable[str], *, observed_at: datetime) -> None:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("stream observation timestamp must be timezone-aware")
        products = tuple(product_ids)
        bucket_start = int(observed_at.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
        async with self._mutation_lock:
            self._quarantined_buckets.update((product_id, bucket_start) for product_id in products)
            for product_id in products:
                self.store.mark_gap(product_id, "ONE_MINUTE")

    async def quarantine_products(self, product_ids: Iterable[str], *, observed_at: datetime) -> int:
        products = tuple(product_ids)
        await self.begin_observation(products, observed_at=observed_at)
        async with self._mutation_lock:
            dropped = self.builder.quarantine_open(products)
            self._quarantined_buckets.update(dropped)
            return len(dropped)

    def _expire_quarantined_buckets(self, product_ids: Iterable[str], now: datetime) -> None:
        permitted = set(product_ids)
        deadline_offset = ONE_MINUTE_SECONDS + self.builder.allowed_lateness_seconds
        self._quarantined_buckets = {
            key for key in self._quarantined_buckets
            if key[0] not in permitted or key[1] + deadline_offset > now.timestamp()
        }

    async def _save_checkpoint(self, candle: ClosedCandle) -> None:
        try:
            async with self._checkpoint_semaphore:
                await asyncio.wait_for(
                    self.checkpoints.save_checkpoint(candle),
                    timeout=self.checkpoint_timeout_seconds,
                )
        except Exception as exc:
            self.checkpoint_failures += 1
            logger.warning("Streaming candle checkpoint write failed for %s: %s", candle.product_id, exc)
