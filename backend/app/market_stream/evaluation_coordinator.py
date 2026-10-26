"""Durable close capture and replay for shadow strategy evaluation."""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from time import monotonic

from app.market_stream.evaluation_scheduler import (
    DEFAULT_MAX_PENDING_WORK,
    ShadowEvaluationScheduler,
    ShadowEvaluationWork,
)
from app.market_stream.models import AsOfCandleSnapshot, ClosedCandle
from app.market_stream.bot_telemetry import StreamBotTelemetryStore, StreamBotTelemetryTracker
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.shadow_state import ShadowEvaluationResult
from app.market_stream.shadow_work_journal import ShadowPendingWork
from app.market_stream.subscriptions import (
    BotStreamSubscription,
    StreamSubscriptionIndex,
    subscription_fingerprint,
)
from app.utils.candle_utils import TIMEFRAME_MAP


SHADOW_USAGE_REFRESH_SECONDS = 60.0
# Every N per-subscription snapshot evaluations inside capture_closes, yield to
# the event loop once so a single large close batch can't monopolize it and
# starve other coroutines (evaluation workers, canonical finalizer, repair).
CAPTURE_YIELD_BATCH_SIZE = 250
logger = logging.getLogger(__name__)
DEFAULT_TERMINAL_ACKNOWLEDGEMENT_ATTEMPTS = 5
DEFAULT_TERMINAL_ACKNOWLEDGEMENT_RETRY_DELAY_SECONDS = 1.0
_DECISION_EVIDENCE_FIELDS = (
    "decision_comparisons",
    "decision_matches",
    "decision_divergences",
    "input_mismatches",
    "config_mismatches",
    "prior_mismatches",
    "position_mismatches",
)


@dataclass(frozen=True)
class ShadowCaptureReport:
    reserved: int
    admitted: int
    replayed: int
    deferred: int


class ShadowCaptureCapacityError(RuntimeError):
    """Captured close fan-out cannot fit the bounded durable work allocation."""


class ShadowEvaluationCoordinator:
    def __init__(
        self,
        subscription_index: StreamSubscriptionIndex,
        candle_pipeline: StreamCandlePipeline,
        journal,
        state_store,
        handler: Callable[[ShadowEvaluationWork], Awaitable[ShadowEvaluationResult]],
        *,
        max_pending: int = DEFAULT_MAX_PENDING_WORK,
        comparison_store=None,
        rest_recorder=None,
        comparison_observer=None,
        bot_telemetry_store: StreamBotTelemetryStore | None = None,
        terminal_acknowledgement_attempts: int = DEFAULT_TERMINAL_ACKNOWLEDGEMENT_ATTEMPTS,
        terminal_acknowledgement_retry_delay_seconds: float = (
            DEFAULT_TERMINAL_ACKNOWLEDGEMENT_RETRY_DELAY_SECONDS
        ),
        **scheduler_options,
    ) -> None:
        if (
            not isinstance(subscription_index, StreamSubscriptionIndex)
            or not isinstance(candle_pipeline, StreamCandlePipeline)
            or any(not callable(getattr(journal, name, None)) for name in (
                "reserve_many", "acknowledge", "load_account", "pending_account_ids",
            ))
        ):
            raise ValueError("shadow coordinator requires an index, pipeline, and durable journal")
        if not isinstance(max_pending, int) or isinstance(max_pending, bool) or max_pending <= 0:
            raise ValueError("shadow coordinator pending limit must be a positive integer")
        if (
            not isinstance(terminal_acknowledgement_attempts, int)
            or isinstance(terminal_acknowledgement_attempts, bool)
            or terminal_acknowledgement_attempts <= 0
            or not isinstance(terminal_acknowledgement_retry_delay_seconds, (int, float))
            or isinstance(terminal_acknowledgement_retry_delay_seconds, bool)
            or not math.isfinite(terminal_acknowledgement_retry_delay_seconds)
            or terminal_acknowledgement_retry_delay_seconds < 0
        ):
            raise ValueError("terminal acknowledgement retry limits are invalid")
        self.subscription_index = subscription_index
        self.candle_pipeline = candle_pipeline
        self.journal = journal
        self.max_pending = max_pending
        self.terminal_acknowledgement_attempts = terminal_acknowledgement_attempts
        self.terminal_acknowledgement_retry_delay_seconds = float(
            terminal_acknowledgement_retry_delay_seconds
        )
        if comparison_store is not None and any(
            not callable(getattr(comparison_store, method, None))
            for method in ("comparison_telemetry", "configure_route_capacities")
        ):
            raise ValueError("shadow coordinator comparison store is invalid")
        self.comparison_store = comparison_store
        if self.comparison_store is not None:
            self.comparison_store.configure_route_capacities(subscription_index)
        self.rest_recorder = rest_recorder
        self.comparison_observer = comparison_observer
        if bot_telemetry_store is not None and not isinstance(bot_telemetry_store, StreamBotTelemetryStore):
            raise ValueError("shadow coordinator bot telemetry store is invalid")
        self.bot_telemetry = (
            StreamBotTelemetryTracker(bot_telemetry_store, subscription_index)
            if bot_telemetry_store is not None
            else None
        )
        self.committed_handler = scheduler_options.pop("committed_handler", None)
        if self.committed_handler is not None and not callable(self.committed_handler):
            raise ValueError("shadow coordinator committed handler is invalid")
        self._coordination_lock = asyncio.Lock()
        # Set whenever the scheduler finishes work, so waiting capture writers re-check headroom.
        self.drain_event = asyncio.Event()
        self._next_snapshot_diagnostic_at = 0.0
        self._deferred: dict[tuple[int, int, int, str, str, int], ShadowPendingWork] = {}
        self._terminal_recovery: asyncio.Queue[ShadowPendingWork] = asyncio.Queue(maxsize=max_pending)
        self._replaying_routes: set[tuple[int, int, int, str, str]] = set()
        self._journal_usage = None
        self._journal_usage_refreshed_at = 0.0
        self._comparison_usage = None
        self._comparison_usage_refreshed_at = 0.0
        self._decision_evidence_started_at: datetime | None = None
        self._decision_evidence_baseline: dict[str, int] | None = None
        self.stale_journal_work = 0
        self.journal_conflict_skipped = 0
        self.terminal_acknowledgement_retries = 0
        self.scheduler = ShadowEvaluationScheduler(
            subscription_index,
            state_store,
            handler,
            terminal_handler=self._acknowledge_terminal,
            committed_handler=(
                self._observe_committed
                if self.bot_telemetry is not None or self.committed_handler is not None
                else None
            ),
            max_pending=max_pending,
            **scheduler_options,
        )

    async def start(self) -> bool:
        if self.bot_telemetry is not None:
            await self.bot_telemetry.start()
        try:
            await self.restore_pending()
            return await self.scheduler.start()
        except BaseException:
            if self.bot_telemetry is not None:
                await self.bot_telemetry.stop()
            raise

    async def stop(self) -> tuple[ShadowEvaluationWork, ...]:
        try:
            return await self.scheduler.stop()
        finally:
            if self.bot_telemetry is not None:
                await self.bot_telemetry.stop()

    async def telemetry(
        self,
        decision_evidence_started_at: datetime | None = None,
    ) -> dict[str, int | float | bool | str]:
        if decision_evidence_started_at is not None and (
            decision_evidence_started_at.tzinfo is None
            or decision_evidence_started_at.utcoffset() is None
        ):
            raise ValueError("decision evidence start must be timezone-aware")
        now = asyncio.get_running_loop().time()
        if (
            self._journal_usage is None
            or now - self._journal_usage_refreshed_at >= SHADOW_USAGE_REFRESH_SECONDS
        ):
            self._journal_usage = await self.journal.usage(max_accounts=self.max_pending)
            self._journal_usage_refreshed_at = now
        journal_usage = self._journal_usage
        terminal_recovery_pending = self._terminal_recovery.qsize()
        bot_telemetry_publish_failures = (
            self.bot_telemetry.publish_failures
            if self.bot_telemetry is not None
            else 0
        )
        bot_telemetry_publish_retries = (
            self.bot_telemetry.publish_retries
            if self.bot_telemetry is not None
            else 0
        )
        telemetry = {
            "enabled": True,
            "routes": self.subscription_index.route_count,
            "route_capacity": self.scheduler.max_routes,
            "pending": (
                self.scheduler.pending_work
                + self.scheduler.terminal_pending_work
                + len(self._deferred)
                + terminal_recovery_pending
            ),
            "peak_scheduler_pending": self.scheduler.peak_pending_work,
            "pending_capacity": self.max_pending,
            "scheduler_pending": self.scheduler.pending_work,
            "terminal_pending": self.scheduler.terminal_pending_work,
            "deferred_pending": len(self._deferred),
            "terminal_recovery_pending": terminal_recovery_pending,
            "durable_pending": journal_usage.pending_work,
            "durable_accounts": journal_usage.account_count,
            "durable_memory_bytes": journal_usage.memory_bytes,
            "completed": self.scheduler.completed_work,
            "deduplicated": self.scheduler.deduplicated_work,
            "failed": self.scheduler.failed_work,
            "timed_out": self.scheduler.timed_out_work,
            "overflowed": self.scheduler.overflowed_work,
            "stale": self.scheduler.stale_work + self.stale_journal_work,
            "conflict_skipped": self.journal_conflict_skipped,
            "journal_acknowledge_conflicts": self.journal.acknowledge_conflicts,
            "commit_observer_failures": self.scheduler.commit_observer_failures,
            "terminal_acknowledgement_retries": self.terminal_acknowledgement_retries,
            "terminal_acknowledgement_failures": self.scheduler.terminal_acknowledgement_failures,
            "bot_telemetry_publish_retries": bot_telemetry_publish_retries,
            "bot_telemetry_publish_failures": bot_telemetry_publish_failures,
            "failures": (
                self.scheduler.failed_work
                + self.scheduler.commit_observer_failures
                + self.scheduler.terminal_acknowledgement_failures
                + bot_telemetry_publish_failures
            ),
        }
        telemetry.update(self.scheduler.worker_telemetry())
        if self.comparison_store is not None:
            evidence_generation_changed = (
                decision_evidence_started_at is not None
                and decision_evidence_started_at != self._decision_evidence_started_at
            )
            if evidence_generation_changed:
                self._comparison_usage = None
            if (
                self._comparison_usage is None
                or now - self._comparison_usage_refreshed_at >= SHADOW_USAGE_REFRESH_SECONDS
            ):
                account_ids = tuple(sorted({item.account_id for item in self.subscription_index.subscriptions}))
                self._comparison_usage = await self.comparison_store.comparison_telemetry(account_ids)
                self._comparison_usage_refreshed_at = now
            telemetry.update(self._comparison_usage)
            if decision_evidence_started_at is not None:
                current = {field: self._comparison_usage[field] for field in _DECISION_EVIDENCE_FIELDS}
                if evidence_generation_changed or self._decision_evidence_baseline is None:
                    self._decision_evidence_started_at = decision_evidence_started_at
                    self._decision_evidence_baseline = current
                if any(current[field] < self._decision_evidence_baseline[field]
                       for field in _DECISION_EVIDENCE_FIELDS):
                    raise RuntimeError("decision comparison counters regressed within the evidence generation")
                telemetry.update({
                    "decision_evidence_version": 1,
                    "decision_evidence_started_at": self._decision_evidence_started_at.isoformat(),
                    **{
                        f"decision_evidence_{field.removeprefix('decision_')}": (
                            current[field] - self._decision_evidence_baseline[field]
                        )
                        for field in _DECISION_EVIDENCE_FIELDS
                    },
                })
        if self.rest_recorder is not None:
            telemetry.update({
                "rest_comparison_accepted": self.rest_recorder.accepted,
                "rest_comparison_completed": self.rest_recorder.completed,
                "rest_comparison_failed": self.rest_recorder.failed,
                "rest_comparison_overflowed": self.rest_recorder.overflowed,
                "rest_comparison_not_comparable": self.rest_recorder.not_comparable,
                "rest_comparison_rejected": self.rest_recorder.rejected,
            })
        if self.comparison_observer is not None:
            telemetry.update({
                "stream_comparison_recorded": self.comparison_observer.recorded,
                "stream_comparison_not_comparable": self.comparison_observer.not_comparable,
            })
        return telemetry

    async def replace_subscription_index(self, subscription_index: StreamSubscriptionIndex) -> None:
        async with self._coordination_lock:
            self.scheduler.replace_subscription_index(subscription_index)
            self.subscription_index = subscription_index
            if self.bot_telemetry is not None:
                self.bot_telemetry.replace_subscription_index(subscription_index)
            self._comparison_usage = None
            self._decision_evidence_started_at = None
            self._decision_evidence_baseline = None
            if self.comparison_store is not None:
                self.comparison_store.configure_route_capacities(subscription_index)

    def capture_headroom(self) -> int:
        """In-memory global headroom for new durable work (no Redis, no snapshot work)."""
        return max(0, self.max_pending - (
            self.scheduler.pending_work
            + self.scheduler.terminal_pending_work
            + len(self._deferred)
            + self._terminal_recovery.qsize()
        ))

    def account_capture_headroom(self, account_id: int) -> int:
        """Approximate per-account journal headroom from in-memory counts (journal == pending + deferred)."""
        in_flight = (
            self.scheduler.account_in_flight(account_id)
            + sum(1 for key in self._deferred if key[0] == account_id)
        )
        return max(0, self.scheduler.max_pending_per_account - in_flight)

    async def restore_pending(self) -> int:
        async with self._coordination_lock:
            pending = []
            for account_id in await self.journal.pending_account_ids():
                pending.extend(await self.journal.load_account(account_id))
                if len(pending) > self.max_pending:
                    raise ShadowCaptureCapacityError("shadow evaluator global durable work capacity exceeded")
            self._deferred = {pending_work_key(item): item for item in pending}
            return await self._admit_deferred()

    async def capture_closes(
        self,
        candles: Iterable[ClosedCandle],
        *,
        subscription_index: StreamSubscriptionIndex | None = None,
    ) -> ShadowCaptureReport:
        capture_index = subscription_index or self.subscription_index
        if not isinstance(capture_index, StreamSubscriptionIndex):
            raise ValueError("shadow close capture subscription index is invalid")
        prepared: list[tuple[ShadowEvaluationWork, ShadowPendingWork]] = []
        ordered = sorted(candles, key=lambda item: (item.start, TIMEFRAME_MAP[item.timeframe], item.product_id))
        # Subscriptions on the same product usually have DIFFERENT lookbacks
        # (and sometimes different timeframe subsets), so a per-subscription
        # (product, requirements, as-of end) cache barely hits. Instead:
        # resolve every candle's subscriptions first (pass 1), fetch one
        # shared as-of snapshot per (product, as-of end) using the union of
        # every matched subscription's lookback per timeframe (pass 2), then
        # slice each subscription's own view out of that shared snapshot
        # (pass 3) — O(products x timeframes) store reads/validation for the
        # batch, not O(subscriptions x candles).
        close_events: list[tuple[ClosedCandle, tuple[BotStreamSubscription, ...]]] = []
        group_requirements: dict[tuple[str, int], dict[str, int]] = {}
        for candle in ordered:
            subscriptions = capture_index.subscriptions_for_close(candle.product_id, candle.timeframe)
            subscriptions = tuple(
                subscription
                for subscription in subscriptions
                if self.subscription_index.subscription_for_bot(subscription.bot_id) == subscription
            )
            if not subscriptions:
                continue
            as_of_end = candle.start + TIMEFRAME_MAP[candle.timeframe]
            group_key = (candle.product_id, as_of_end)
            union = group_requirements.setdefault(group_key, {})
            for subscription in subscriptions:
                for timeframe, lookback in self._snapshot_requirements(subscription, candle.product_id).items():
                    if lookback > union.get(timeframe, 0):
                        union[timeframe] = lookback
            close_events.append((candle, subscriptions))

        group_snapshots: dict[tuple[str, int], AsOfCandleSnapshot] = {}
        for (group_product_id, group_as_of_end), requirements in group_requirements.items():
            group_snapshots[(group_product_id, group_as_of_end)] = await self.candle_pipeline.snapshot_as_of(
                group_product_id, requirements, as_of_end=group_as_of_end,
            )

        evaluated_subscriptions = 0
        for candle, subscriptions in close_events:
            as_of_end = candle.start + TIMEFRAME_MAP[candle.timeframe]
            group_snapshot = group_snapshots[(candle.product_id, as_of_end)]
            for subscription in subscriptions:
                requirements = self._snapshot_requirements(subscription, candle.product_id)
                snapshot = self.candle_pipeline.narrow_snapshot(group_snapshot, requirements)
                evaluated_subscriptions += 1
                if evaluated_subscriptions % CAPTURE_YIELD_BATCH_SIZE == 0:
                    await asyncio.sleep(0)
                if not snapshot.ready:
                    if self.bot_telemetry is not None:
                        await self.bot_telemetry.record_waiting(ShadowEvaluationWork(
                            subscription, candle.timeframe, candle.start, snapshot,
                        ))
                    observed_at = monotonic()
                    if observed_at >= self._next_snapshot_diagnostic_at:
                        self._next_snapshot_diagnostic_at = observed_at + 60
                        logger.warning(
                            "Streaming evaluation snapshot blocked: account=%s bot=%s product=%s "
                            "close=%s reasons=%s histories=%s",
                            subscription.account_id, subscription.bot_id, candle.product_id,
                            snapshot.as_of_end, ",".join(snapshot.blocked_reasons),
                            "; ".join(
                                f"{series.timeframe}:available={len(series.candles)} "
                                f"required={series.required_lookback} "
                                f"health={series.health.value} "
                                f"latest={series.candles[-1].start if series.candles else None}"
                                for series in snapshot.series
                            ),
                        )
                    continue
                work = ShadowEvaluationWork(subscription, candle.timeframe, candle.start, snapshot)
                prepared.append((work, self._pending_for_work(work)))
        async with self._coordination_lock:
            while not self._terminal_recovery.empty():
                pending = self._terminal_recovery.get_nowait()
                self._deferred[pending_work_key(pending)] = pending
                self._replaying_routes.discard(pending_work_key(pending)[:-1])
                self.scheduler.release_terminal_recovery(pending.route.account_id)
            replayed = await self._admit_deferred()
            reserved = 0
            admitted = 0
            by_account: dict[int, list[tuple[ShadowEvaluationWork, ShadowPendingWork]]] = {}
            for work, pending in prepared:
                if self.subscription_index.subscription_for_bot(work.subscription.bot_id) != work.subscription:
                    continue
                by_account.setdefault(work.subscription.account_id, []).append((work, pending))
            captured_count = sum(len(account_work) for account_work in by_account.values())
            if (
                self.scheduler.pending_work
                + self.scheduler.terminal_pending_work
                + len(self._deferred)
                + self._terminal_recovery.qsize()
                + captured_count
                > self.max_pending
            ):
                raise ShadowCaptureCapacityError("shadow evaluator global durable work capacity exceeded")
            for account_work in by_account.values():
                reserve_result = await self.journal.reserve_many(
                    tuple(pending for _work, pending in account_work)
                )
                reserved += reserve_result.reserved
                if reserve_result.conflicts:
                    self.journal_conflict_skipped += len(reserve_result.conflicts)
                    conflict_fields = {conflict.work_field for conflict in reserve_result.conflicts}
                    account_work = [
                        (work, pending) for work, pending in account_work
                        if pending.work_field not in conflict_fields
                    ]
                for work, pending in account_work:
                    self._deferred[work.work_key] = pending
                    self.scheduler.observe_latest_work(work)
                for work, pending in account_work:
                    if work.route_key in self._replaying_routes:
                        self._deferred[work.work_key] = pending
                        continue
                    report = self.scheduler.enqueue_work(work)
                    admitted += report.accepted
                    if report.superseded:
                        await self.scheduler.recover_committed_result(work)
                        await asyncio.wait_for(
                            self.journal.acknowledge(pending),
                            timeout=self.scheduler.redis_timeout_seconds,
                        )
                        self._deferred.pop(work.work_key, None)
                        self.stale_journal_work += 1
                    elif not report.deferred:
                        self._deferred.pop(work.work_key, None)
            if self.bot_telemetry is not None:
                await self.bot_telemetry.record_captures(tuple(
                    work
                    for account_work in by_account.values()
                    for work, _pending in account_work
                ))
            return ShadowCaptureReport(reserved, admitted, replayed, len(self._deferred))

    async def _admit_deferred(self) -> int:
        admitted = 0
        for key, pending in sorted(self._deferred.items(), key=lambda item: (item[1].candle_start, item[0])):
            route_key = key[:-1]
            if route_key in self._replaying_routes:
                continue
            subscription = self.subscription_index.subscription_for_bot(pending.route.bot_id)
            if not self._subscription_matches_pending(subscription, pending):
                await asyncio.wait_for(
                    self.journal.acknowledge(pending),
                    timeout=self.scheduler.redis_timeout_seconds,
                )
                self._deferred.pop(key, None)
                self.scheduler.forget_deferred_start(route_key, pending.candle_start)
                self.stale_journal_work += 1
                continue
            work = await self._work_from_pending(subscription, pending)
            if work is None:
                await asyncio.wait_for(
                    self.journal.acknowledge(pending),
                    timeout=self.scheduler.redis_timeout_seconds,
                )
                self._deferred.pop(key, None)
                self.scheduler.forget_deferred_start(route_key, pending.candle_start)
                self.stale_journal_work += 1
                continue
            report = self.scheduler.enqueue_work(work)
            if report.superseded:
                await self.scheduler.recover_committed_result(work)
                await asyncio.wait_for(
                    self.journal.acknowledge(pending),
                    timeout=self.scheduler.redis_timeout_seconds,
                )
                self._deferred.pop(key, None)
                self.scheduler.forget_deferred_start(route_key, pending.candle_start)
                self.stale_journal_work += 1
                continue
            if report.accepted or report.duplicates:
                self._deferred.pop(key, None)
                self._replaying_routes.add(route_key)
                admitted += report.accepted
        return admitted

    @staticmethod
    def _snapshot_requirements(subscription: BotStreamSubscription, product_id: str) -> dict[str, int]:
        return {
            timeframe: lookback
            for required_product, timeframe, lookback in subscription.evaluation_requirements
            if required_product == product_id
        }

    async def _snapshot_for_subscription(
        self,
        subscription: BotStreamSubscription,
        product_id: str,
        *,
        as_of_end: int,
    ) -> AsOfCandleSnapshot:
        requirements = self._snapshot_requirements(subscription, product_id)
        return await self.candle_pipeline.snapshot_as_of(
            product_id, requirements, as_of_end=as_of_end,
        )

    async def _work_from_pending(
        self,
        subscription: BotStreamSubscription,
        pending: ShadowPendingWork,
    ) -> ShadowEvaluationWork | None:
        snapshot = await self._snapshot_for_subscription(
            subscription, pending.route.product_id,
            as_of_end=pending.candle_start + TIMEFRAME_MAP[pending.route.timeframe],
        )
        if not snapshot.ready:
            if self.bot_telemetry is not None:
                await self.bot_telemetry.record_waiting(ShadowEvaluationWork(
                    subscription, pending.route.timeframe, pending.candle_start, snapshot,
                ))
            return None
        return ShadowEvaluationWork(subscription, pending.route.timeframe, pending.candle_start, snapshot)

    async def _acknowledge_terminal(self, work: ShadowEvaluationWork, outcome: str) -> None:
        pending = self._pending_for_work(work)
        try:
            for attempt in range(self.terminal_acknowledgement_attempts):
                try:
                    async with self._coordination_lock:
                        if outcome == "failed":
                            self._deferred[work.work_key] = pending
                            self._replaying_routes.discard(work.route_key)
                        else:
                            await asyncio.wait_for(
                                self.journal.acknowledge(pending),
                                timeout=self.scheduler.redis_timeout_seconds,
                            )
                            self._deferred.pop(work.work_key, None)
                            self._replaying_routes.discard(work.route_key)
                    if outcome != "failed":
                        async with self._coordination_lock:
                            await self._admit_deferred()
                    break
                except asyncio.TimeoutError:
                    if attempt + 1 >= self.terminal_acknowledgement_attempts:
                        raise
                    self.terminal_acknowledgement_retries += 1
                    if self.terminal_acknowledgement_retry_delay_seconds:
                        await asyncio.sleep(self.terminal_acknowledgement_retry_delay_seconds)
            if self.bot_telemetry is not None:
                await self.bot_telemetry.record_terminal(work, outcome)
        except BaseException:
            self._terminal_recovery.put_nowait(pending)
            raise
        finally:
            self.drain_event.set()

    async def _observe_committed(
        self,
        work: ShadowEvaluationWork,
        result: ShadowEvaluationResult,
    ) -> None:
        if self.bot_telemetry is not None:
            await self.bot_telemetry.record_result(work, result)
        if self.committed_handler is not None:
            await self.committed_handler(work, result)

    def _pending_for_work(self, work: ShadowEvaluationWork) -> ShadowPendingWork:
        return ShadowPendingWork(
            route=work.shadow_route,
            candle_start=work.trigger_start,
            subscription_fingerprint=subscription_fingerprint(work.subscription),
        )

    @staticmethod
    def _subscription_matches_pending(
        subscription: BotStreamSubscription | None,
        pending: ShadowPendingWork,
    ) -> bool:
        if subscription is None or subscription_fingerprint(subscription) != pending.subscription_fingerprint:
            return False
        products: dict[str, list[str]] = {}
        for product_id, timeframe, _lookback in subscription.evaluation_requirements:
            products.setdefault(product_id, []).append(timeframe)
        timeframes = products.get(pending.route.product_id, [])
        return (
            subscription.account_id == pending.route.account_id
            and subscription.category_user_id == pending.route.category_user_id
            and bool(timeframes)
            and min(timeframes, key=TIMEFRAME_MAP.__getitem__) == pending.route.timeframe
        )


def pending_work_key(work: ShadowPendingWork) -> tuple[int, int, int, str, str, int]:
    return (
        work.route.account_id,
        work.route.bot_id,
        work.route.category_user_id,
        work.route.product_id,
        work.route.timeframe,
        work.candle_start,
    )
