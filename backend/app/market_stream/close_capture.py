"""Non-blocking retained delivery of published closes to shadow evaluation."""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
import inspect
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
DELAYED_LOG_INTERVAL_SECONDS = 60.0


class ShadowCloseCaptureCapacityError(RuntimeError):
    """Published closes exceeded the retained pre-journal capacity."""


@dataclass(frozen=True)
class _QueuedClose:
    candle: ClosedCandle
    subscription_index: StreamSubscriptionIndex
    work_count: int
    accounts: tuple[tuple[int, int], ...] = ()


class ShadowCloseCaptureWriter:
    def __init__(
        self,
        coordinator: Any,
        *,
        max_pending: int = DEFAULT_MAX_PENDING_CAPTURE_WORK,
        retry_delay_seconds: float = DEFAULT_CAPTURE_RETRY_DELAY_SECONDS,
        shutdown_timeout_seconds: float = DEFAULT_CAPTURE_SHUTDOWN_TIMEOUT_SECONDS,
        min_capture_headroom: int | None = None,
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
        # Below this headroom a wake is not worth sorting the backlog and preparing
        # snapshots for a tiny batch; wait for more capacity (or the retry timeout).
        self.min_capture_headroom = (
            max(1, self.batch_work_limit // 20) if min_capture_headroom is None else min_capture_headroom
        )
        self._pending: dict[tuple[str, str, int], _QueuedClose] = {}
        # Number of retained closes touching each account, for O(accounts) blocked checks.
        self._pending_closes_by_account: dict[int, int] = {}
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
        self._next_delay_log_at = 0.0
        self._suppressed_delay_logs = 0

    @property
    def pending_count(self) -> int:
        return self._pending_work

    def _drop_pending(self, key: tuple[str, str, int], item: _QueuedClose) -> None:
        if self._pending.get(key) is item:
            del self._pending[key]
            self._pending_work -= item.work_count
            for account_id, _ in item.accounts:
                remaining = self._pending_closes_by_account[account_id] - 1
                if remaining:
                    self._pending_closes_by_account[account_id] = remaining
                else:
                    del self._pending_closes_by_account[account_id]

    def _clear_pending(self) -> None:
        self._pending.clear()
        self._pending_work = 0
        self._pending_closes_by_account.clear()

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
            subscriptions = capture_index.subscriptions_for_close(candle.product_id, candle.timeframe)
            work_count = len(subscriptions)
            if work_count:
                per_account: dict[int, int] = {}
                for subscription in subscriptions:
                    per_account[subscription.account_id] = per_account.get(subscription.account_id, 0) + 1
                staged[key] = _QueuedClose(candle, capture_index, work_count, tuple(per_account.items()))
                added += work_count
        if self._pending_work + added > self.max_pending:
            self.capture_failures += added
            raise ShadowCloseCaptureCapacityError("shadow close capture reached its bounded pending capacity")
        self._pending.update(staged)
        self._pending_work += added
        for item in staged.values():
            for account_id, _ in item.accounts:
                self._pending_closes_by_account[account_id] = self._pending_closes_by_account.get(account_id, 0) + 1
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

    def _coordinator_int(self, name: str, *args: Any) -> int | None:
        """Cheap in-memory headroom read; None when the coordinator has no such sync method."""
        method = getattr(self.coordinator, name, None)
        if method is None or inspect.iscoroutinefunction(method):
            return None
        value = method(*args)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _drain_event(self) -> asyncio.Event | None:
        event = getattr(self.coordinator, "drain_event", None)
        return event if isinstance(event, asyncio.Event) else None

    async def _wait_for_drain(self, drain: asyncio.Event | None) -> None:
        """Block until the scheduler frees capacity; retry_delay_seconds is the upper bound."""
        if drain is None:
            await asyncio.sleep(self.retry_delay_seconds)
            return
        try:
            await asyncio.wait_for(drain.wait(), timeout=self.retry_delay_seconds or None)
        except asyncio.TimeoutError:
            pass

    def _log_delayed(self, batch: tuple[ClosedCandle, ...]) -> None:
        now = asyncio.get_running_loop().time()
        if now < self._next_delay_log_at:
            self._suppressed_delay_logs += 1
            return
        suppressed, self._suppressed_delay_logs = self._suppressed_delay_logs, 0
        self._next_delay_log_at = now + DELAYED_LOG_INTERVAL_SECONDS
        logger.warning(
            "Streaming shadow close capture delayed; retaining %d closes for retry "
            "(%d similar warnings suppressed)",
            len(batch),
            suppressed,
        )
        if len(batch) == 1:
            logger.error(
                "Streaming shadow close capture: a single close cannot be captured "
                "(journal/scheduler at capacity); retrying %s %s",
                batch[0].product_id,
                batch[0].timeframe,
            )

    async def _run_capture_writer(self) -> None:
        while True:
            await self._capture_event.wait()
            self._capture_event.clear()
            batch_limit = self.batch_work_limit
            while self._pending:
                # Clear before reading headroom so an ack landing in between is not missed.
                drain = self._drain_event()
                if drain is not None:
                    drain.clear()
                headroom = self._coordinator_int("capture_headroom")
                if headroom is not None and (
                    headroom <= 0
                    or (headroom < self.min_capture_headroom and self.pending_count > headroom)
                ):
                    await self._wait_for_drain(drain)
                    continue
                keys, queued = self._next_batch(
                    batch_limit if headroom is None else min(batch_limit, headroom),
                    headroom,
                )
                if not queued:
                    await self._wait_for_drain(drain)
                    continue
                batch = tuple(item.candle for item in queued)
                try:
                    await self.coordinator.capture_closes(
                        batch,
                        subscription_index=queued[0].subscription_index,
                    )
                except asyncio.CancelledError:
                    raise
                except (OSError, RedisError, ShadowCaptureCapacityError, ShadowWorkJournalCapacityError) as exc:
                    self.capture_retries += 1
                    self._log_delayed(batch)
                    # A capacity error that survives the headroom precheck is a race; never
                    # retry an identical oversized batch, it would livelock.
                    if isinstance(exc, (ShadowCaptureCapacityError, ShadowWorkJournalCapacityError)):
                        batch_limit = max(1, sum(item.work_count for item in queued) // 2)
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
                batch_limit = min(batch_limit * 2, self.batch_work_limit)
                await asyncio.sleep(0)
            self._idle_event.set()

    def _next_batch(
        self, work_limit: int | None = None, headroom: int | None = None,
    ) -> tuple[tuple[tuple[str, str, int], ...], tuple[_QueuedClose, ...]]:
        """Pick the next batch; with a known ``headroom`` never exceed it (global or per account)."""
        work_limit = self.batch_work_limit if work_limit is None else work_limit
        account_room: dict[int, int | None] = {}
        account_headroom = getattr(self.coordinator, "account_capture_headroom", None)
        if (
            headroom is not None
            and self._pending_closes_by_account
            and callable(account_headroom)
            and not inspect.iscoroutinefunction(account_headroom)
        ):
            all_accounts_blocked = True
            for account_id in self._pending_closes_by_account:
                room = self._coordinator_int("account_capture_headroom", account_id)
                account_room[account_id] = room
                if room is None or room > 0:
                    all_accounts_blocked = False
            if all_accounts_blocked:
                return (), ()
        ordered_keys = sorted(
            self._pending,
            key=lambda item: (item[2], TIMEFRAME_MAP[item[1]], item[0]),
        )
        keys = []
        queued = []
        work_count = 0
        generation = None
        used_by_account: dict[int, int] = {}
        for key in ordered_keys:
            item = self._pending[key]
            if generation is None:
                generation = item.subscription_index
            if item.subscription_index is not generation:
                break
            if queued and work_count + item.work_count > work_limit:
                break
            if headroom is not None and item.work_count > headroom:
                continue
            if headroom is not None and not self._fits_headroom(item, used_by_account, account_room):
                continue
            keys.append(key)
            queued.append(item)
            work_count += item.work_count
        return tuple(keys), tuple(queued)

    def _fits_headroom(
        self,
        item: _QueuedClose,
        used_by_account: dict[int, int],
        account_room: dict[int, int | None],
    ) -> bool:
        for account_id, count in item.accounts:
            if account_id not in account_room:
                account_room[account_id] = self._coordinator_int("account_capture_headroom", account_id)
            room = account_room[account_id]
            if room is not None and used_by_account.get(account_id, 0) + count > room:
                return False
        for account_id, count in item.accounts:
            used_by_account[account_id] = used_by_account.get(account_id, 0) + count
        return True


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
