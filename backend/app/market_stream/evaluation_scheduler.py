"""Bounded fixed-worker scheduling for unwired shadow evaluations."""

import asyncio
import logging
import math
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from uuid import uuid4

from app.market_stream.models import AsOfCandleSnapshot
from app.market_stream.shadow_state import (
    ShadowEvaluationResult,
    ShadowRoute,
    ShadowStatePendingError,
)
from app.market_stream.subscriptions import (
    DEFAULT_MAX_SHADOW_ROUTES,
    BotStreamSubscription,
    StreamSubscriptionIndex,
)
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)

DEFAULT_SHADOW_WORKERS = 4
DEFAULT_MAX_PENDING_WORK = 5_000
DEFAULT_MAX_PENDING_PER_ACCOUNT = 2_000
DEFAULT_WORK_TIMEOUT_SECONDS = 20.0
DEFAULT_REDIS_TIMEOUT_SECONDS = 2.0
DEFAULT_MAX_ATTEMPTS = 2
DEFAULT_RETRY_DELAY_SECONDS = 0.25
WORKER_RESTART_BASE_DELAY_SECONDS = 0.25
WORKER_RESTART_MAX_DELAY_SECONDS = 30.0
WORKER_RESTART_WINDOW_SECONDS = 60.0
MAX_WORKER_RESTARTS_PER_WINDOW = 5
# A worker that exhausts its restart budget is not dead forever: after one
# full restart window of probation it is revived with a fresh budget. The
# pre-fix behavior disabled the worker for the life of the process, so a
# transient crash burst (e.g. repeated task cancellations during warmup)
# permanently amputated the pool and shadow evaluation seized until the
# whole trader was restarted (2026-12-16 and 2026-12-17 seizures).
WORKER_REVIVAL_DELAY_SECONDS = WORKER_RESTART_WINDOW_SECONDS


class SchedulerCapacityError(RuntimeError):
    """The scheduler cannot admit the configured route or pending-work cardinality."""


class _StaleShadowWork(RuntimeError):
    """A reconciled subscription no longer matches queued shadow work."""


@dataclass(frozen=True)
class ShadowEvaluationWork:
    subscription: BotStreamSubscription
    trigger_timeframe: str
    trigger_start: int
    snapshot: AsOfCandleSnapshot
    previous_indicators: dict | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.subscription, BotStreamSubscription):
            raise ValueError("shadow work subscription is invalid")
        if self.trigger_timeframe not in TIMEFRAME_MAP:
            raise ValueError("shadow work trigger timeframe is unsupported")
        if (
            not isinstance(self.trigger_start, int)
            or isinstance(self.trigger_start, bool)
            or self.trigger_start < 0
            or self.trigger_start % TIMEFRAME_MAP[self.trigger_timeframe]
        ):
            raise ValueError("shadow work trigger start is invalid")
        if not isinstance(self.snapshot, AsOfCandleSnapshot):
            raise ValueError("shadow work snapshot is invalid")
        if self.previous_indicators is not None and not isinstance(self.previous_indicators, dict):
            raise ValueError("shadow work prior indicators are invalid")
        requirements = {
            timeframe: lookback
            for product_id, timeframe, lookback in self.subscription.evaluation_requirements
            if product_id == self.snapshot.product_id
        }
        if not requirements:
            raise ValueError("shadow work snapshot product is not subscribed")
        fastest = min(requirements, key=TIMEFRAME_MAP.__getitem__)
        if self.trigger_timeframe != fastest:
            raise ValueError("shadow work must use the subscribed product's fastest timeframe")
        if self.snapshot.as_of_end != self.trigger_start + TIMEFRAME_MAP[self.trigger_timeframe]:
            raise ValueError("shadow work snapshot boundary does not match its trigger")
        captured = {item.timeframe: item.required_lookback for item in self.snapshot.series}
        if any(captured.get(timeframe, 0) < lookback for timeframe, lookback in requirements.items()):
            raise ValueError("shadow work snapshot does not cover subscription lookbacks")

    @property
    def route_key(self) -> tuple[int, int, int, str, str]:
        return (
            self.subscription.account_id,
            self.subscription.bot_id,
            self.subscription.category_user_id,
            self.snapshot.product_id,
            self.trigger_timeframe,
        )

    @property
    def work_key(self) -> tuple[int, int, int, str, str, int]:
        return (*self.route_key, self.trigger_start)

    @property
    def shadow_route(self) -> ShadowRoute:
        return ShadowRoute(
            account_id=self.subscription.account_id,
            bot_id=self.subscription.bot_id,
            category_user_id=self.subscription.category_user_id,
            product_id=self.snapshot.product_id,
            timeframe=self.trigger_timeframe,
        )


@dataclass(frozen=True)
class SchedulerEnqueueReport:
    accepted: int
    duplicates: int
    overflowed: int
    deferred: tuple[ShadowEvaluationWork, ...]
    superseded: tuple[ShadowEvaluationWork, ...] = ()


class ShadowEvaluationScheduler:
    def __init__(
        self,
        subscription_index: StreamSubscriptionIndex,
        state_store,
        handler: Callable[[ShadowEvaluationWork], Awaitable[ShadowEvaluationResult]],
        *,
        terminal_handler: Callable[[ShadowEvaluationWork, str], Awaitable[None]] | None = None,
        committed_handler: Callable[[ShadowEvaluationWork, ShadowEvaluationResult], Awaitable[None]] | None = None,
        worker_count: int = DEFAULT_SHADOW_WORKERS,
        max_routes: int = DEFAULT_MAX_SHADOW_ROUTES,
        max_pending: int = DEFAULT_MAX_PENDING_WORK,
        max_pending_per_account: int = DEFAULT_MAX_PENDING_PER_ACCOUNT,
        work_timeout_seconds: float = DEFAULT_WORK_TIMEOUT_SECONDS,
        redis_timeout_seconds: float = DEFAULT_REDIS_TIMEOUT_SECONDS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
    ) -> None:
        integer_limits = (worker_count, max_routes, max_pending, max_pending_per_account, max_attempts)
        if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in integer_limits):
            raise ValueError("shadow scheduler integer limits must be positive")
        if (
            not math.isfinite(work_timeout_seconds)
            or work_timeout_seconds <= 0
            or not math.isfinite(redis_timeout_seconds)
            or redis_timeout_seconds <= 0
            or not math.isfinite(retry_delay_seconds)
            or retry_delay_seconds < 0
        ):
            raise ValueError("shadow scheduler timing limits are invalid")
        state_methods = (
            "claim_route", "commit_result", "load_previous_indicators",
            "load_committed_result", "release_claim",
        )
        if (
            not isinstance(subscription_index, StreamSubscriptionIndex)
            or not callable(handler)
            or (terminal_handler is not None and not callable(terminal_handler))
            or (committed_handler is not None and not callable(committed_handler))
            or any(not callable(getattr(state_store, method, None)) for method in state_methods)
        ):
            raise ValueError("shadow scheduler requires a subscription index, state store, and handler")
        pending_lease_ms = getattr(state_store, "pending_lease_ms", None)
        if not isinstance(pending_lease_ms, int) or isinstance(pending_lease_ms, bool) or pending_lease_ms <= 0:
            raise ValueError("shadow scheduler state lease is invalid")
        lease_budget_seconds = (
            work_timeout_seconds
            + (3 * redis_timeout_seconds)
        )
        if lease_budget_seconds >= pending_lease_ms / 1000:
            raise ValueError("shadow scheduler time budget must remain within the state lease")
        if subscription_index.route_count > max_routes:
            raise SchedulerCapacityError("shadow scheduler route capacity exceeded")
        self._subscription_index = subscription_index
        self.state_store = state_store
        self.handler = handler
        self.terminal_handler = terminal_handler
        self.committed_handler = committed_handler
        self.worker_count = worker_count
        self.max_routes = max_routes
        self.max_pending = max_pending
        self.max_pending_per_account = max_pending_per_account
        self.work_timeout_seconds = work_timeout_seconds
        self.redis_timeout_seconds = redis_timeout_seconds
        self.max_attempts = max_attempts
        self.retry_delay_seconds = retry_delay_seconds
        self._queues = tuple(asyncio.Queue(maxsize=max_pending) for _ in range(worker_count))
        self._lifecycle_lock = asyncio.Lock()
        self._tasks: tuple[asyncio.Task, ...] = ()
        self._stopping = False
        self._restart_handles: dict[int, asyncio.TimerHandle] = {}
        self._restart_times: dict[int, list[float]] = {}
        self._unhealthy_workers: set[int] = set()
        self.worker_restarts = 0
        self.cancelled_work = 0
        self._known_work: set[tuple[int, int, int, str, str, int]] = set()
        self._claim_tokens: dict[tuple[int, int, int, str, str, int], str] = {}
        self._deferred_route_starts: dict[tuple[int, int, int, str, str], int] = {}
        self._latest_start_by_route: dict[tuple[int, int, int, str, str], int] = {}
        self._active_work: dict[int, ShadowEvaluationWork] = {}
        self._active_started_at: dict[int, float] = {}
        self._pending_by_account: dict[int, int] = {}
        self._terminal_pending_by_account: dict[int, int] = {}
        self.pending_work = 0
        self.terminal_pending_work = 0
        self.peak_pending_work = 0
        self.completed_work = 0
        self.deduplicated_work = 0
        self.failed_work = 0
        self.timed_out_work = 0
        self.overflowed_work = 0
        self.stale_work = 0
        self.commit_observer_failures = 0
        self.terminal_acknowledgement_failures = 0

    @property
    def subscription_index(self) -> StreamSubscriptionIndex:
        return self._subscription_index

    def replace_subscription_index(self, subscription_index: StreamSubscriptionIndex) -> None:
        if not isinstance(subscription_index, StreamSubscriptionIndex):
            raise ValueError("shadow scheduler subscription index is invalid")
        if subscription_index.route_count > self.max_routes:
            raise SchedulerCapacityError("shadow scheduler route capacity exceeded")
        self._subscription_index = subscription_index
        current_routes = set()
        for subscription in subscription_index.subscriptions:
            per_product: dict[str, list[str]] = {}
            for product_id, timeframe, _lookback in subscription.evaluation_requirements:
                per_product.setdefault(product_id, []).append(timeframe)
            for product_id, timeframes in per_product.items():
                current_routes.add((
                    subscription.account_id,
                    subscription.bot_id,
                    subscription.category_user_id,
                    product_id,
                    min(timeframes, key=TIMEFRAME_MAP.__getitem__),
                ))
        self._deferred_route_starts = {
            route: start
            for route, start in self._deferred_route_starts.items()
            if route in current_routes
        }
        self._latest_start_by_route = {
            route: start
            for route, start in self._latest_start_by_route.items()
            if route in current_routes
        }

    async def start(self) -> bool:
        async with self._lifecycle_lock:
            if self._restart_handles or (self._tasks and any(not task.done() for task in self._tasks)):
                return False
            if self._unhealthy_workers and not self._stopping:
                return False
            if self._stopping:
                self._restart_times.clear()
                self._unhealthy_workers.clear()
            self._stopping = False
            self._tasks = tuple(self._spawn_worker(worker_id) for worker_id in range(self.worker_count))
            return True

    def _spawn_worker(self, worker_id: int) -> asyncio.Task:
        task = asyncio.create_task(self.run_worker(worker_id), name=f"shadow-evaluator-{worker_id}")
        task.add_done_callback(lambda completed: self._worker_done(worker_id, completed))
        return task

    def _worker_done(self, worker_id: int, task: asyncio.Task) -> None:
        if self._stopping or self._tasks[worker_id] is not task:
            return
        now = asyncio.get_running_loop().time()
        restart_times = [
            restarted_at
            for restarted_at in self._restart_times.get(worker_id, ())
            if now - restarted_at < WORKER_RESTART_WINDOW_SECONDS
        ]
        self._restart_times[worker_id] = restart_times
        exception = None
        if not task.cancelled():
            exception = task.exception()
        if len(restart_times) >= MAX_WORKER_RESTARTS_PER_WINDOW:
            self._unhealthy_workers.add(worker_id)
            logger.critical(
                "Shadow evaluation worker %s exceeded %s restarts in %.0f seconds; "
                "respawning disabled for a %.0f second probation, then it will be revived",
                worker_id,
                MAX_WORKER_RESTARTS_PER_WINDOW,
                WORKER_RESTART_WINDOW_SECONDS,
                WORKER_REVIVAL_DELAY_SECONDS,
                exc_info=(type(exception), exception, exception.__traceback__) if exception is not None else None,
            )
            self._restart_handles[worker_id] = asyncio.get_running_loop().call_later(
                WORKER_REVIVAL_DELAY_SECONDS,
                self._revive_worker,
                worker_id,
                task,
            )
            return
        retry_delay = min(
            WORKER_RESTART_BASE_DELAY_SECONDS * (2 ** len(restart_times)),
            WORKER_RESTART_MAX_DELAY_SECONDS,
        )
        logger.error(
            "Shadow evaluation worker %s exited unexpectedly%s; restart scheduled in %.2f seconds",
            worker_id,
            f": {exception!r}" if exception is not None else "",
            retry_delay,
            exc_info=(type(exception), exception, exception.__traceback__) if exception is not None else None,
        )
        self._restart_handles[worker_id] = asyncio.get_running_loop().call_later(
            retry_delay,
            self._restart_worker,
            worker_id,
            task,
        )

    def _restart_worker(self, worker_id: int, previous_task: asyncio.Task) -> None:
        self._restart_handles.pop(worker_id, None)
        if self._stopping or self._tasks[worker_id] is not previous_task:
            return
        self._restart_times.setdefault(worker_id, []).append(asyncio.get_running_loop().time())
        workers = list(self._tasks)
        workers[worker_id] = self._spawn_worker(worker_id)
        self._tasks = tuple(workers)
        self.worker_restarts += 1

    def _revive_worker(self, worker_id: int, previous_task: asyncio.Task) -> None:
        self._restart_handles.pop(worker_id, None)
        if self._stopping or self._tasks[worker_id] is not previous_task:
            return
        # Probation served: clear the unhealthy mark and the restart history
        # so the worker restarts with a full budget instead of re-tripping
        # the limit on its first exit.
        self._unhealthy_workers.discard(worker_id)
        self._restart_times.pop(worker_id, None)
        workers = list(self._tasks)
        workers[worker_id] = self._spawn_worker(worker_id)
        self._tasks = tuple(workers)
        self.worker_restarts += 1
        logger.warning("Shadow evaluation worker %s revived after its restart-limit probation", worker_id)

    async def stop(self) -> tuple[ShadowEvaluationWork, ...]:
        async with self._lifecycle_lock:
            self._stopping = True
            for handle in self._restart_handles.values():
                handle.cancel()
            self._restart_handles.clear()
            tasks = self._tasks
            replay = list(self._active_work.values())
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks = ()
            for queue in self._queues:
                while True:
                    try:
                        work = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    replay.append(work)
                    self._known_work.discard(work.work_key)
                    self._claim_tokens.pop(work.work_key, None)
                    self.pending_work -= 1
                    self._decrement_account(work.subscription.account_id)
                    queue.task_done()
            unique_replay = {work.work_key: work for work in replay}
            for work in unique_replay.values():
                oldest = self._deferred_route_starts.get(work.route_key)
                if oldest is None or work.trigger_start < oldest:
                    self._deferred_route_starts[work.route_key] = work.trigger_start
            return tuple(unique_replay.values())

    async def join(self) -> None:
        await asyncio.gather(*(queue.join() for queue in self._queues))

    def worker_telemetry(self) -> dict[str, int | float]:
        now = asyncio.get_running_loop().time()
        active_since = min(self._active_started_at.values(), default=None)
        return {
            "workers_alive": sum(not task.done() for task in self._tasks),
            "workers_cancelling": sum(not task.done() and task.cancelling() > 0 for task in self._tasks),
            "workers_restarting": len(self._restart_handles),
            "workers_unhealthy": len(self._unhealthy_workers),
            "worker_restart_limit_reached": bool(self._unhealthy_workers),
            "worker_restarts": self.worker_restarts,
            "oldest_active_age": max(0.0, now - active_since) if active_since is not None else 0.0,
            "cancelled": self.cancelled_work,
        }

    def enqueue_snapshot(
        self,
        trigger_timeframe: str,
        trigger_start: int,
        snapshot: AsOfCandleSnapshot,
    ) -> SchedulerEnqueueReport:
        if trigger_timeframe not in TIMEFRAME_MAP or not isinstance(snapshot, AsOfCandleSnapshot):
            raise ValueError("shadow scheduler snapshot trigger is invalid")
        subscriptions = self.subscription_index.subscriptions_for_close(
            snapshot.product_id,
            trigger_timeframe,
        )
        return self.enqueue_work(*(
            ShadowEvaluationWork(subscription, trigger_timeframe, trigger_start, snapshot)
            for subscription in subscriptions
        ))

    def observe_latest_work(self, work: ShadowEvaluationWork) -> None:
        """Track a current captured close even when durable replay delays admission."""
        if not isinstance(work, ShadowEvaluationWork):
            raise ValueError("shadow scheduler work item is invalid")
        current = self.subscription_index.subscription_for_bot(work.subscription.bot_id)
        if current != work.subscription:
            raise ValueError("shadow scheduler work subscription is stale or unknown")
        latest_start = self._latest_start_by_route.get(work.route_key)
        if latest_start is None or work.trigger_start > latest_start:
            self._latest_start_by_route[work.route_key] = work.trigger_start

    def forget_deferred_start(self, route_key: tuple[int, int, int, str, str], trigger_start: int) -> bool:
        """Release only the exact deferred close that was permanently discarded."""
        if self._deferred_route_starts.get(route_key) != trigger_start:
            return False
        self._deferred_route_starts.pop(route_key)
        return True

    def enqueue_work(self, *items: ShadowEvaluationWork) -> SchedulerEnqueueReport:
        accepted = 0
        duplicates = 0
        overflowed = 0
        deferred = []
        superseded = []
        for work in items:
            self.observe_latest_work(work)
            if work.work_key in self._known_work:
                duplicates += 1
                continue
            interval = TIMEFRAME_MAP[work.trigger_timeframe]
            latest_start = self._latest_start_by_route[work.route_key]
            if work.trigger_start < latest_start - interval:
                self.forget_deferred_start(work.route_key, work.trigger_start)
                self.stale_work += 1
                superseded.append(work)
                continue
            deferred_start = self._deferred_route_starts.get(work.route_key)
            if deferred_start is not None and work.trigger_start > deferred_start:
                overflowed += 1
                self.overflowed_work += 1
                deferred.append(work)
                continue
            account_id = work.subscription.account_id
            account_pending = self._pending_by_account.get(account_id, 0)
            terminal_pending = self._terminal_pending_by_account.get(account_id, 0)
            if (
                self.pending_work + self.terminal_pending_work >= self.max_pending
                or account_pending + terminal_pending >= self.max_pending_per_account
            ):
                overflowed += 1
                self.overflowed_work += 1
                deferred.append(work)
                if deferred_start is None or work.trigger_start < deferred_start:
                    self._deferred_route_starts[work.route_key] = work.trigger_start
                continue
            queue = self._queues[self._worker_for(work)]
            queue.put_nowait(work)
            self._known_work.add(work.work_key)
            self._claim_tokens[work.work_key] = str(uuid4())
            self.pending_work += 1
            self.peak_pending_work = max(self.peak_pending_work, self.pending_work)
            self._pending_by_account[account_id] = account_pending + 1
            if deferred_start is not None and work.trigger_start <= deferred_start:
                self._deferred_route_starts.pop(work.route_key, None)
            accepted += 1
        return SchedulerEnqueueReport(
            accepted=accepted,
            duplicates=duplicates,
            overflowed=overflowed,
            deferred=tuple(deferred),
            superseded=tuple(superseded),
        )

    async def run_worker(self, worker_id: int) -> None:
        if not isinstance(worker_id, int) or isinstance(worker_id, bool) or not 0 <= worker_id < self.worker_count:
            raise ValueError("shadow scheduler worker identity is invalid")
        queue = self._queues[worker_id]
        while True:
            work = await queue.get()
            self._active_work[worker_id] = work
            self._active_started_at[worker_id] = asyncio.get_running_loop().time()
            outcome = None
            try:
                try:
                    try:
                        current = self.subscription_index.subscription_for_bot(work.subscription.bot_id)
                        if current != work.subscription:
                            outcome = "stale"
                        else:
                            outcome = await self._run_with_retries(work)
                    except asyncio.CancelledError:
                        self.cancelled_work += 1
                        raise
                    if outcome == "completed":
                        self.completed_work += 1
                    elif outcome == "deduplicated":
                        self.deduplicated_work += 1
                    elif outcome == "stale":
                        self.stale_work += 1
                    else:
                        self.failed_work += 1
                finally:
                    if outcome is None and not self._stopping:
                        queue.put_nowait(work)
                    else:
                        self._active_work.pop(worker_id, None)
                        self._known_work.discard(work.work_key)
                        self._claim_tokens.pop(work.work_key, None)
                        self.pending_work -= 1
                        self._decrement_account(work.subscription.account_id)
                        if outcome is not None:
                            self.terminal_pending_work += 1
                            terminal_pending = self._terminal_pending_by_account.get(work.subscription.account_id, 0)
                            self._terminal_pending_by_account[work.subscription.account_id] = terminal_pending + 1
                if outcome is not None:
                    terminal_acknowledged = False
                    try:
                        terminal_acknowledged = await self._notify_terminal(work, outcome)
                    finally:
                        self.terminal_pending_work -= 1
                        if terminal_acknowledged:
                            self._decrement_terminal(work.subscription.account_id)
            finally:
                self._active_work.pop(worker_id, None)
                self._active_started_at.pop(worker_id, None)
                queue.task_done()

    async def _run_with_retries(self, work: ShadowEvaluationWork) -> str:
        timed_out = False
        for attempt in range(self.max_attempts):
            try:
                processed = await self._process_work(work)
                return "completed" if processed else "deduplicated"
            except _StaleShadowWork:
                return "stale"
            except ShadowStatePendingError as exc:
                if attempt + 1 < self.max_attempts:
                    await asyncio.sleep(max(self.retry_delay_seconds, exc.retry_after_seconds))
                    continue
                logger.warning(
                    "Shadow evaluation remained pending for route=%s start=%s",
                    work.route_key,
                    work.trigger_start,
                )
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                timed_out = True
                logger.warning("Shadow evaluation timed out for route=%s start=%s", work.route_key, work.trigger_start)
            except Exception as exc:
                logger.warning(
                    "Shadow evaluation failed for route=%s start=%s: %s",
                    work.route_key,
                    work.trigger_start,
                    exc,
                )
            if attempt + 1 < self.max_attempts and self.retry_delay_seconds:
                await asyncio.sleep(self.retry_delay_seconds)
        if timed_out:
            self.timed_out_work += 1
        return "failed"

    async def _process_work(self, work: ShadowEvaluationWork) -> bool:
        if work.trigger_start < (
            self._latest_start_by_route.get(work.route_key, work.trigger_start)
            - TIMEFRAME_MAP[work.trigger_timeframe]
        ):
            if await self.recover_committed_result(work):
                return False
            raise _StaleShadowWork("shadow work was superseded before claiming its route")
        claim = await asyncio.wait_for(
            self.state_store.claim_route(
                work.shadow_route,
                work.trigger_start,
                token=self._claim_tokens[work.work_key],
            ),
            timeout=self.redis_timeout_seconds,
        )
        if claim is None:
            await self.recover_committed_result(work)
            return False
        try:
            current = self.subscription_index.subscription_for_bot(work.subscription.bot_id)
            if current != work.subscription:
                raise _StaleShadowWork("shadow work subscription changed while claiming its route")
            previous_indicators = await asyncio.wait_for(
                self.state_store.load_previous_indicators(work.shadow_route),
                timeout=self.redis_timeout_seconds,
            )
            work_with_prior = replace(work, previous_indicators=previous_indicators)
            result = await asyncio.wait_for(
                self.handler(work_with_prior),
                timeout=self.work_timeout_seconds,
            )
            if not isinstance(result, ShadowEvaluationResult):
                raise ValueError("shadow evaluation handler returned an invalid result")
            current = self.subscription_index.subscription_for_bot(work.subscription.bot_id)
            if current != work.subscription:
                raise _StaleShadowWork("shadow work subscription changed during strategy analysis")
            committed = await asyncio.wait_for(
                self.state_store.commit_result(claim, result),
                timeout=self.redis_timeout_seconds,
            )
            if not committed:
                raise RuntimeError("shadow evaluation result commit lost its claim")
            if not await self._notify_committed(work_with_prior, result):
                raise RuntimeError("committed shadow comparison observation remains pending")
            return True
        except BaseException:
            try:
                await asyncio.wait_for(
                    self.state_store.release_claim(claim),
                    timeout=self.redis_timeout_seconds,
                )
            except Exception as exc:
                logger.warning(
                    "Shadow evaluation claim release failed for route=%s start=%s: %s",
                    work.route_key,
                    work.trigger_start,
                    exc,
                )
            raise

    async def recover_committed_result(self, work: ShadowEvaluationWork) -> bool:
        """Recover a durable result's observer without claiming or rerunning strategy."""
        committed_result = await asyncio.wait_for(
            self.state_store.load_committed_result(work.shadow_route, work.trigger_start),
            timeout=self.redis_timeout_seconds,
        )
        current = self.subscription_index.subscription_for_bot(work.subscription.bot_id)
        if current != work.subscription:
            raise _StaleShadowWork("shadow work subscription changed while recovering its result")
        if committed_result is None:
            return False
        if not await self._notify_committed(work, committed_result):
            raise RuntimeError("committed shadow comparison observation remains pending")
        return True

    async def _notify_committed(
        self,
        work: ShadowEvaluationWork,
        result: ShadowEvaluationResult,
    ) -> bool:
        if self.committed_handler is None:
            return True
        try:
            await asyncio.wait_for(
                self.committed_handler(work, result),
                timeout=self.redis_timeout_seconds,
            )
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.commit_observer_failures += 1
            logger.warning(
                "Shadow evaluation commit observer failed for route=%s start=%s: %s",
                work.route_key,
                work.trigger_start,
                exc,
            )
            return False

    def _worker_for(self, work: ShadowEvaluationWork) -> int:
        route = ":".join(str(value) for value in work.route_key)
        return zlib.crc32(route.encode("ascii")) % self.worker_count

    async def _notify_terminal(self, work: ShadowEvaluationWork, outcome: str) -> bool:
        if self.terminal_handler is None:
            return True
        try:
            await self.terminal_handler(work, outcome)
            return True
        except Exception as exc:
            self.terminal_acknowledgement_failures += 1
            logger.warning(
                "Shadow evaluation terminal acknowledgement failed for route=%s start=%s: %s",
                work.route_key,
                work.trigger_start,
                exc,
            )
            return False

    def release_terminal_recovery(self, account_id: int) -> None:
        if not isinstance(account_id, int) or isinstance(account_id, bool) or account_id <= 0:
            raise ValueError("terminal recovery account must be a positive integer")
        if self._terminal_pending_by_account.get(account_id, 0) <= 0:
            raise ValueError("terminal recovery account has no retained capacity")
        self._decrement_terminal(account_id)

    def account_in_flight(self, account_id: int) -> int:
        return self._pending_by_account.get(account_id, 0) + self._terminal_pending_by_account.get(account_id, 0)

    def _decrement_account(self, account_id: int) -> None:
        pending = self._pending_by_account.get(account_id, 0) - 1
        if pending > 0:
            self._pending_by_account[account_id] = pending
        else:
            self._pending_by_account.pop(account_id, None)

    def _decrement_terminal(self, account_id: int) -> None:
        pending = self._terminal_pending_by_account.get(account_id, 0) - 1
        if pending > 0:
            self._terminal_pending_by_account[account_id] = pending
        else:
            self._terminal_pending_by_account.pop(account_id, None)
