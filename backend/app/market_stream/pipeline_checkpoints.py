"""Checkpoint delivery lifecycle for the streaming candle pipeline."""

import asyncio
import logging
from collections.abc import Iterable

from app.market_stream.checkpoint import CandleCheckpointStore, CheckpointBatchError
from app.market_stream.models import ClosedCandle


logger = logging.getLogger(__name__)
# Small enough that one chunk's full-history encode plus its Redis
# round-trip fits inside the 1s write timeout on a throttled host.
# Larger chunks encode thousands of candles, blow the deadline, fail
# the whole remainder, and retry the same giant batch forever.
LIVE_CHECKPOINT_WRITE_BATCH_SIZE = 10
MIN_CHECKPOINT_WRITE_SECONDS = 0.001


class StreamCheckpointWriterMixin:
    """Persist live candle checkpoints without coupling that lifecycle to candle assembly."""

    def _queue_checkpoints(self, candles: Iterable[ClosedCandle]) -> None:
        for candle in candles:
            key = (candle.product_id, candle.timeframe)
            pending = self._pending_live_checkpoints.get(key)
            if pending is None or candle.start >= pending.start:
                self._pending_live_checkpoints[key] = candle
        if self._pending_live_checkpoints and (
            self._checkpoint_flush_task is None or self._checkpoint_flush_task.done()
        ):
            self._checkpoint_flush_task = asyncio.create_task(
                self._flush_checkpoint_queue(),
                name="stream-live-checkpoint-writer",
            )

    async def _flush_checkpoint_queue(self) -> None:
        await asyncio.sleep(0)
        while True:
            if not self._pending_live_checkpoints:
                self._checkpoint_flush_task = None
                return
            batch = tuple(self._pending_live_checkpoints.values())
            self._pending_live_checkpoints.clear()
            self._inflight_live_checkpoints = {
                (candle.product_id, candle.timeframe): candle
                for candle in batch
            }
            failed = await self._save_checkpoints(batch)
            self._inflight_live_checkpoints.clear()
            if failed:
                self.checkpoint_retries += 1
                self._queue_checkpoints(failed)
                logger.warning(
                    "Streaming candle checkpoint delivery delayed; retaining %d candles for retry",
                    len(failed),
                )
                if self.checkpoint_retry_delay_seconds:
                    await asyncio.sleep(self.checkpoint_retry_delay_seconds)
            await asyncio.sleep(0)

    async def flush_checkpoints(self) -> None:
        while self._checkpoint_flush_task is not None:
            await asyncio.shield(self._checkpoint_flush_task)

    async def stop_checkpoint_writer(self) -> None:
        task = self._checkpoint_flush_task
        if task is None:
            return
        try:
            await asyncio.wait_for(
                asyncio.shield(self.flush_checkpoints()),
                timeout=self.checkpoint_shutdown_timeout_seconds,
            )
            return
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        retained = dict(self._inflight_live_checkpoints)
        for key, candle in self._pending_live_checkpoints.items():
            current = retained.get(key)
            if current is None or candle.start >= current.start:
                retained[key] = candle
        self.checkpoint_failures += len(retained)
        self._inflight_live_checkpoints.clear()
        self._pending_live_checkpoints.clear()
        self._checkpoint_flush_task = None
        logger.error(
            "Timed out flushing stream checkpoints during shutdown; counted %d unpersisted candles",
            len(retained),
        )

    def checkpoint_telemetry(self) -> dict[str, int]:
        retained = dict(self._inflight_live_checkpoints)
        for key, candle in self._pending_live_checkpoints.items():
            current = retained.get(key)
            if current is None or candle.start >= current.start:
                retained[key] = candle
        return {
            "checkpoint_pending": len(retained),
            "checkpoint_retries": self.checkpoint_retries,
            "checkpoint_failures": self.checkpoint_failures,
        }

    async def _save_checkpoints(self, candles: Iterable[ClosedCandle]) -> tuple[ClosedCandle, ...]:
        batch = tuple(candles)
        if not batch:
            return ()
        failed: list[ClosedCandle] = []
        for offset in range(0, len(batch), LIVE_CHECKPOINT_WRITE_BATCH_SIZE):
            chunk = batch[offset:offset + LIVE_CHECKPOINT_WRITE_BATCH_SIZE]
            chunk_failed = await self._save_checkpoint_chunk(chunk)
            failed.extend(chunk_failed)
            if chunk_failed:
                failed.extend(batch[offset + len(chunk):])
                break
        return tuple(failed)

    async def _save_checkpoint_chunk(self, batch: tuple[ClosedCandle, ...]) -> tuple[ClosedCandle, ...]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.checkpoint_timeout_seconds
        try:
            await asyncio.wait_for(
                self._checkpoint_write_semaphore.acquire(),
                timeout=self.checkpoint_timeout_seconds,
            )
        except TimeoutError:
            return batch
        try:
            remaining = deadline - loop.time()
            if remaining <= MIN_CHECKPOINT_WRITE_SECONDS:
                return batch
            try:
                # The single writer snapshots trusted, fenced store contents at delivery time.
                # Same-start canonical corrections therefore follow publication order.
                if isinstance(self.checkpoints, CandleCheckpointStore):
                    latest = tuple(
                        bounds[1] if (bounds := self.store.bounds(candle.product_id, candle.timeframe)) else candle
                        for candle in batch
                    )
                    await self.checkpoints._save_checkpoints_from_store(
                        latest, self.store, timeout_seconds=remaining
                    )
                else:
                    # Test doubles and alternate checkpoint backends keep the
                    # public validated-history contract.
                    histories = {
                        (candle.product_id, candle.timeframe): self.store.get_history(
                            candle.product_id, candle.timeframe
                        )
                        for candle in batch
                    }
                    latest = tuple(
                        histories[(candle.product_id, candle.timeframe)][-1]
                        if histories[(candle.product_id, candle.timeframe)] else candle
                        for candle in batch
                    )
                    await self.checkpoints.save_checkpoints(
                        latest,
                        timeout_seconds=remaining,
                        histories=histories,
                    )
            except CheckpointBatchError as exc:
                failed_count = exc.failed_count
                if (
                    not isinstance(failed_count, int)
                    or isinstance(failed_count, bool)
                    or not 0 < failed_count <= len(batch)
                ):
                    return batch
                return batch[-failed_count:]
            except Exception as exc:
                logger.debug("Streaming candle checkpoint write attempt failed: %s", exc)
                return batch
            return ()
        finally:
            self._checkpoint_write_semaphore.release()
