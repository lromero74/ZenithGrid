"""Non-blocking retained delivery of published closes to shadow evaluation."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
import logging
import math
from typing import Any

from redis.exceptions import RedisError

from app.market_stream.evaluation_coordinator import ShadowCaptureCapacityError
from app.market_stream.evaluation_scheduler import DEFAULT_MAX_PENDING_WORK
from app.market_stream.models import ClosedCandle
from app.market_stream.shadow_work_journal import ShadowWorkJournalCapacityError
from app.market_stream.subscriptions import StreamSubscriptionIndex
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)

DEFAULT_CAPTURE_RETRY_DELAY_SECONDS = 1.0
DEFAULT_CAPTURE_SHUTDOWN_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_PENDING_CAPTURE_WORK = DEFAULT_MAX_PENDING_WORK * 10


class ShadowCloseCaptureCapacityError(RuntimeError):
    """Published closes exceeded the retained pre-journal capacity."""


@dataclass(frozen=True)
class _QueuedClose:
    candle: ClosedCandle
    subscription_index: StreamSubscriptionIndex
    work_count: int


class ShadowCloseCaptureWriter:
    def __init__(
        self,
        coordinator: Any,
        *,
        max_pending: int = DEFAULT_MAX_PENDING_CAPTURE_WORK,
        retry_delay_seconds: float = DEFAULT_CAPTURE_RETRY_DELAY_SECONDS,
        shutdown_timeout_seconds: float = DEFAULT_CAPTURE_SHUTDOWN_TIMEOUT_SECONDS,
    ) -> None:
        if not callable(getattr(coordinator, "capture_closes", None)):
            raise ValueError("shadow close capture writer requires a coordinator")
        if not isinstance(max_pending, int) or isinstance(max_pending, bool) or max_pending <= 0:
            raise ValueError("shadow close capture pending capacity must be a positive integer")
        coordinator_capacity = getattr(coordinator, "max_pending", None)
        self.batch_work_limit = (
            coordinator_capacity
            if isinstance(coordinator_capacity, int)
            and not isinstance(coordinator_capacity, bool)
            and coordinator_capacity > 0
            else DEFAULT_MAX_PENDING_WORK
        )
        delays = (retry_delay_seconds, shutdown_timeout_seconds)
        if any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value < 0
            for value in delays
        ) or shutdown_timeout_seconds == 0:
            raise ValueError("shadow close capture timing must be finite and non-negative with a positive shutdown")
        self.coordinator = coordinator
        self.max_pending = max_pending
        self.retry_delay_seconds = float(retry_delay_seconds)
        self.shutdown_timeout_seconds = float(shutdown_timeout_seconds)
        self._pending: dict[tuple[str, str, int], _QueuedClose] = {}
        # Running sum of work_count over _pending. Every mutation goes through
        # _drop_pending/_clear_pending/queue_closes so this stays exact; the
        # hot path must never re-scan the backlog (O(n) per close pinned the
        # trader's event loop when the backlog reached ~25k closes).
        self._pending_work = 0
        self._capture_event = asyncio.Event()
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self._task: asyncio.Task | None = None
        self.capture_retries = 0
        self.capture_failures = 0
        self.peak_pending_count = 0

    @property
    def pending_count(self) -> int:
        return self._pending_work

    def _drop_pending(self, key: tuple[str, str, int], item: _QueuedClose) -> None:
        if self._pending.get(key) is item:
            del self._pending[key]
            self._pending_work -= item.work_count

    def _clear_pending(self) -> None:
        self._pending.clear()
        self._pending_work = 0

    async def start(self) -> bool:
        if self._task is not None and not self._task.done():
            return False
        self._task = asyncio.create_task(self._run_capture_writer(), name="stream-shadow-close-capture")
        if self._pending:
            self._idle_event.clear()
            self._capture_event.set()
        return True

    async def stop(self) -> None:
        if self._task is None:
            return
        if self._pending or not self._idle_event.is_set():
            try:
                await asyncio.wait_for(
                    asyncio.shield(self.flush()),
                    timeout=self.shutdown_timeout_seconds,
                )
            except TimeoutError:
                lost = self.pending_count
                self.capture_failures += lost
                self._clear_pending()
                self._idle_event.set()
                logger.error(
                    "Timed out flushing shadow close capture during shutdown; counted %d unpublished routes",
                    lost,
                )
        current_task = self._task
        self._task = None
        if current_task is not None:
            current_task.cancel()
            await asyncio.gather(current_task, return_exceptions=True)

    def queue_closes(
        self,
        candles: Iterable[ClosedCandle],
        *,
        subscription_index: StreamSubscriptionIndex | None = None,
    ) -> int:
        capture_index = subscription_index or getattr(self.coordinator, "subscription_index", None)
        if not isinstance(capture_index, StreamSubscriptionIndex):
            raise ValueError("shadow close capture requires a publication subscription index")
        # Stage new closes separately so a capacity rejection leaves the
        # backlog untouched (all-or-nothing, as before) without copying it.
        staged: dict[tuple[str, str, int], _QueuedClose] = {}
        added = 0
        for candle in candles:
            if not isinstance(candle, ClosedCandle):
                raise ValueError("shadow close capture requires closed candles")
            key = (candle.product_id, candle.timeframe, candle.start)
            if key in self._pending or key in staged:
                continue
            work_count = len(capture_index.subscriptions_for_close(candle.product_id, candle.timeframe))
            if work_count:
                staged[key] = _QueuedClose(candle, capture_index, work_count)
                added += work_count
        if self._pending_work + added > self.max_pending:
            self.capture_failures += added
            raise ShadowCloseCaptureCapacityError("shadow close capture reached its bounded pending capacity")
        self._pending.update(staged)
        self._pending_work += added
        if self._pending:
            self.peak_pending_count = max(self.peak_pending_count, self.pending_count)
            self._idle_event.clear()
            self._capture_event.set()
        return added

    async def flush(self) -> None:
        if self._task is None or self._task.done():
            await self.start()
        if self._pending:
            self._capture_event.set()
        await self._idle_event.wait()

    def telemetry(self) -> dict[str, int]:
        return {
            "capture_pending": self.pending_count,
            "capture_pending_closes": len(self._pending),
            "capture_pending_capacity": self.max_pending,
            "capture_peak_pending": self.peak_pending_count,
            "capture_retries": self.capture_retries,
            "capture_failures": self.capture_failures,
        }

    async def _run_capture_writer(self) -> None:
        while True:
            await self._capture_event.wait()
            self._capture_event.clear()
            while self._pending:
                keys, queued = self._next_batch()
                batch = tuple(item.candle for item in queued)
                try:
                    await self.coordinator.capture_closes(
                        batch,
                        subscription_index=queued[0].subscription_index,
                    )
                except asyncio.CancelledError:
                    raise
                except (OSError, RedisError, ShadowCaptureCapacityError, ShadowWorkJournalCapacityError):
                    self.capture_retries += 1
                    logger.warning(
                        "Streaming shadow close capture delayed; retaining %d closes for retry",
                        len(batch),
                    )
                    if self.retry_delay_seconds:
                        await asyncio.sleep(self.retry_delay_seconds)
                    continue
                except Exception:
                    failed = sum(item.work_count for item in queued)
                    self.capture_failures += failed
                    for key, item in zip(keys, queued):
                        self._drop_pending(key, item)
                    logger.exception(
                        "Streaming shadow close capture rejected invalid work; counted %d failed routes",
                        failed,
                    )
                    continue
                for key, item in zip(keys, queued):
                    self._drop_pending(key, item)
                await asyncio.sleep(0)
            self._idle_event.set()

    def _next_batch(self) -> tuple[tuple[tuple[str, str, int], ...], tuple[_QueuedClose, ...]]:
        ordered_keys = sorted(
            self._pending,
            key=lambda item: (item[2], TIMEFRAME_MAP[item[1]], item[0]),
        )
        keys = []
        queued = []
        work_count = 0
        generation = None
        for key in ordered_keys:
            item = self._pending[key]
            if generation is None:
                generation = item.subscription_index
            if item.subscription_index is not generation:
                break
            if queued and work_count + item.work_count > self.batch_work_limit:
                break
            keys.append(key)
            queued.append(item)
            work_count += item.work_count
        return tuple(keys), tuple(queued)


def queue_shadow_closes(writer: ShadowCloseCaptureWriter | None, candles: Iterable[ClosedCandle]) -> int:
    if writer is None:
        return 0
    try:
        return writer.queue_closes(candles)
    except ShadowCloseCaptureCapacityError as exc:
        logger.error("Streaming shadow close capture capacity exhausted without interrupting ingestion: %s", exc)
        return 0


def merge_capture_telemetry(
    writer: ShadowCloseCaptureWriter | None,
    telemetry: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(telemetry)
    if writer is not None:
        capture = writer.telemetry()
        merged.update(capture)
        merged["failures"] += capture["capture_failures"]
    return merged
