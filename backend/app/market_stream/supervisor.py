"""Shadow-only Coinbase WebSocket supervisor with bounded reconnect behavior."""

import asyncio
import inspect
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any

import websockets

from app.coinbase_api.public_market_data import list_products
from app.market_stream.acceptance import ACCEPTANCE_TTL_SECONDS, StreamAcceptanceTracker
from app.market_stream.candle_builder import OneMinuteCandleBuilder
from app.market_stream.close_capture import ShadowCloseCaptureWriter, merge_capture_telemetry, queue_shadow_closes
from app.market_stream.coinbase_protocol import ProtocolParseError, parse_coinbase_message
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.connection import (
    build_subscription_messages,
    eligible_product_ids,
    send_subscription_messages,
    shard_products,
)
from app.market_stream.health import StreamHealthTracker
from app.market_stream.invalidation import STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL
from app.market_stream.models import ProductStatusEvent
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.parity import CandleParityService
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.repair_coordination import LiveRepairTelemetry, log_repair_result, publish_parity_forever
from app.market_stream.repair_coordination import rebalance_rest_budget, update_repair_backoff
from app.market_stream.recovery_exercise import (
    RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS,
    RECOVERY_EXERCISE_COOLDOWN_SECONDS,
    RECOVERY_EXERCISE_RESULT_TTL_SECONDS,
    RECOVERY_EXERCISE_VERSION,
    STREAM_RECOVERY_EXERCISE_COOLDOWN_KEY,
    STREAM_RECOVERY_EXERCISE_CHANNEL,
    RecoveryExerciseCommand,
    recovery_exercise_telemetry_rejection_reason,
    parse_recovery_exercise_command,
    recovery_exercise_authority_matches,
    recovery_exercise_result_key,
)
from app.market_stream.requirements import StreamRequirementLoader
from app.market_stream.rest_budget import StreamRestRequestBudget
from app.market_stream.source_subscriptions import apply_source_subscription_deltas, begin_uncovered_observation
from app.market_stream.subscriptions import DEFAULT_MAX_SHADOW_ROUTES, StreamSubscriptionIndex
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)

COINBASE_MARKET_DATA_URL = "wss://advanced-trade-ws.coinbase.com"
SHADOW_TELEMETRY_TIMEOUT_SECONDS = 2.0


class CoinbaseStreamSupervisor:
    def __init__(
        self,
        config: StreamMarketDataConfig,
        *,
        redis: Any,
        product_loader: Callable[[], Awaitable[list[dict[str, Any]]]] = list_products,
        connect: Callable[[str], Any] = websockets.connect,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wait_for: Callable[..., Awaitable[Any]] = asyncio.wait_for,
        jitter: Callable[[float, float], float] = random.uniform,
        monotonic: Callable[[], float] = time.monotonic,
        candle_pipeline: StreamCandlePipeline | None = None,
        requirement_loader: StreamRequirementLoader | None = None,
        backfill: BoundedCandleBackfill | None = None,
        parity_service: CandleParityService | None = None,
        acceptance_tracker: StreamAcceptanceTracker | None = None,
        rest_budget: StreamRestRequestBudget | None = None,
        shadow_evaluation_factory: Callable[[StreamSubscriptionIndex, StreamCandlePipeline], Any] | None = None,
        execution_evaluation_factory: Callable[[StreamSubscriptionIndex, StreamCandlePipeline], Any] | None = None,
        route_ownership_controller: Any = None,
        recovery_exercise_authorizer: Callable[[RecoveryExerciseCommand], bool] = recovery_exercise_authority_matches,
    ) -> None:
        if (requirement_loader is None) != (backfill is None):
            raise ValueError("stream requirement loader and backfill coordinator must be configured together")
        if config.shadow_evaluation_enabled != (shadow_evaluation_factory is not None):
            raise ValueError("stream shadow evaluation flag and coordinator factory must match")
        execution_components_ready = execution_evaluation_factory is not None and route_ownership_controller is not None
        if config.execution_enabled != execution_components_ready:
            raise ValueError("stream execution flag, coordinator, and ownership controller must match")
        self.config = config
        self.redis = redis
        self.product_loader = product_loader
        self.connect = connect
        self.sleep = sleep
        self.wait_for = wait_for
        self.jitter, self.monotonic = jitter, monotonic
        self.candle_pipeline = candle_pipeline or StreamCandlePipeline(
            redis=redis,
            allowed_lateness_seconds=config.allowed_lateness_seconds,
        )
        self.requirement_loader = requirement_loader
        self.subscription_index = StreamSubscriptionIndex(())
        self.backfill = backfill
        self.parity_service = parity_service
        self.acceptance_tracker = acceptance_tracker
        self.rest_budget = rest_budget
        self.shadow_evaluation_factory = shadow_evaluation_factory
        self.execution_evaluation_factory = execution_evaluation_factory
        self.route_ownership_controller = route_ownership_controller
        self.recovery_exercise_authorizer = recovery_exercise_authorizer
        self.shadow_evaluation_coordinator = None
        self.shadow_close_capture_writer: ShadowCloseCaptureWriter | None = None
        self._evaluation_components_active = False
        self._requirements: dict[tuple[str, str], int] = {}
        self._repair_failures: dict[tuple[str, str], int] = {}
        self._repair_not_before: dict[tuple[str, str], float] = {}
        self.repair_telemetry = LiveRepairTelemetry(logger=logger)
        self._rebalance_rest_budget = lambda *, at=None: rebalance_rest_budget(
            self.rest_budget, self.candle_pipeline, self._repair_not_before, at=at)
        self._parity_ticks = 0
        self._acceptance_ticks = 0
        self.shadow_evaluation_telemetry_failures = 0
        self._pending_reconnect_recoveries: set[int] = set()
        self._active_recovery_exercise: dict[str, Any] | None = None
        self._pending_recovery_exercise_completion: dict[str, Any] | None = None
        self._live_shard_generations: dict[int, datetime] = {}
        self._eligible_products: tuple[str, ...] = ()
        self._desired_eligible_products: tuple[str, ...] = ()
        self._product_universe: tuple[str, ...] = ()
        self._disabled_products: set[str] = set()
        self._status_event_times: dict[str, datetime] = {}
        self._subscription_invalidated = asyncio.Event()
        self._product_status_invalidated = asyncio.Event()
        self._shard_products = {shard_id: set() for shard_id in range(config.connection_shards)}
        self._socket_products = {
            (shard_id, source_id): set()
            for shard_id in range(config.connection_shards)
            for source_id in range(config.market_trade_sources)
        }
        self._active_websockets: dict[tuple[int, int], Any] = {}
        self._connection_start_lock = asyncio.Lock()
        self._source_locks = {key: asyncio.Lock() for key in self._socket_products}
        self._source_update_events = {key: asyncio.Event() for key in self._socket_products}
        self._transport_observed_products: set[str] = set()
        self._ever_observed_products: set[str] = set()
        self._reconcile_lock = asyncio.Lock()
        self._product_reconcile_lock = asyncio.Lock()
        self.health = StreamHealthTracker(
            stale_after_seconds=config.stale_after_seconds,
            shadow_mode=config.shadow_mode,
            shadow_evaluation_enabled=config.shadow_evaluation_enabled,
            execution_enabled=config.execution_enabled,
            market_trade_sources=config.market_trade_sources,
        )
        self._task: asyncio.Task | None = None

    async def start(self) -> bool:
        if not self.config.enabled:
            return False
        if not self.config.shadow_mode and not self.config.execution_enabled:
            raise RuntimeError("Coinbase stream supervisor requires shadow or exact-canary execution mode")
        if self._task is not None and not self._task.done():
            return True
        products = eligible_product_ids(await self.product_loader())
        if not products:
            raise RuntimeError("Coinbase stream has no eligible public products")
        self._eligible_products = products
        self._desired_eligible_products = products
        self._product_universe = products
        if self.requirement_loader is not None:
            self.subscription_index = await self.requirement_loader.load_subscription_index(products)
            if self.subscription_index.route_count > DEFAULT_MAX_SHADOW_ROUTES:
                raise RuntimeError("Coinbase stream subscription routes exceed bounded capacity")
            requirements = self.subscription_index.requirements
            self._requirements = self.candle_pipeline.configure_requirements(requirements)
            required_products = {product_id for product_id, _timeframe in self._requirements}
            products = tuple(product_id for product_id in products if product_id in required_products)
        acceptance_started_at = datetime.now(timezone.utc)
        if self.acceptance_tracker is not None:
            if self._requirements:
                try:
                    await self.acceptance_tracker.restore_snapshot(
                        self.redis,
                        self._requirements,
                        now=acceptance_started_at,
                    )
                except Exception as exc:
                    logger.warning("Streaming acceptance snapshot restore failed; starting a new window: %s", exc)
                    self.acceptance_tracker.configure_series(
                        self._requirements, started_at=acceptance_started_at,
                        reset_reason="snapshot_restore_failed",
                    )
            else:
                self.acceptance_tracker.clear_series()
        if self.parity_service is not None:
            evidence_started_at = (
                self.acceptance_tracker.window_started_at
                if self.acceptance_tracker is not None
                and isinstance(self.acceptance_tracker.window_started_at, datetime)
                else acceptance_started_at
            )
            self.parity_service.retain_series(
                self._requirements,
                evidence_started_at=evidence_started_at,
            )
            transitions = tuple(
                (product_id, timeframe, True)
                for product_id, timeframe in self._requirements
            )
            try:
                await self.parity_service.restore_snapshot(self.redis, now=acceptance_started_at)
            except Exception as exc:
                logger.warning("Streaming candle parity snapshot restore failed; retaining fail-closed state: %s", exc)
            transitions += self.parity_service.drain_quarantine_transitions()
            if self.parity_service.capacity_exhausted is True:
                transitions += tuple(
                    (product_id, timeframe, True)
                    for product_id, timeframe in self._requirements
                )
            await self.candle_pipeline.apply_parity_quarantine(transitions)
        self.health.register_products(products)
        started_at = datetime.now(timezone.utc)
        await self.candle_pipeline.restore(products, started_at=started_at)
        if self.backfill is not None and self._requirements:
            if self.rest_budget is not None:
                self._rebalance_rest_budget(at=started_at)
            repair_end = int(started_at.timestamp() // 60) * 60
            repair_fences = self.candle_pipeline.get_repair_fences(self._requirements)
            gap_windows = self.candle_pipeline.get_repair_gap_windows(self._requirements)
            repaired = await self.backfill.backfill_requirements(
                self._requirements,
                end=repair_end, gap_windows=gap_windows,
                priority_keys=set(gap_windows),
            )
            await self.candle_pipeline.apply_backfill(
                repaired.completed,
                recorded_at=datetime.fromtimestamp(repair_end, tz=timezone.utc),
                repair_fences=repair_fences,
                repair_windows=repaired.coverage_windows,
            )
            log_repair_result(repaired, logger=logger)
            update_repair_backoff(
                set(repaired.completed) | set(repaired.errors),
                self.candle_pipeline.get_repair_requirements(now=started_at),
                failures=self._repair_failures,
                not_before=self._repair_not_before,
                interval_seconds=self.config.repair_interval_seconds,
                checked_at=started_at,
            )
        shards = shard_products(products, self.config.connection_shards) if products else ()
        for shard_id, shard in enumerate(shards):
            self._shard_products[shard_id].update(shard)
        longest_plan = max(
            len(build_subscription_messages(shard, self.config.subscribe_chunk_size)) for shard in shards if shard
        ) if shards else 1
        subscription_seconds = (longest_plan - 1) * self.config.subscribe_delay_seconds
        if subscription_seconds > 5:
            raise RuntimeError("Coinbase stream subscription plan exceeds the five-second startup window")
        evaluation_factory = self.shadow_evaluation_factory or self.execution_evaluation_factory
        if evaluation_factory is not None:
            try:
                if self.route_ownership_controller is not None:
                    await self.route_ownership_controller.activate_index(self.subscription_index)
                    await self.route_ownership_controller.start()
                self.shadow_evaluation_coordinator = evaluation_factory(
                    self.subscription_index,
                    self.candle_pipeline,
                )
                await self.shadow_evaluation_coordinator.start()
                self.shadow_close_capture_writer = ShadowCloseCaptureWriter(self.shadow_evaluation_coordinator)
                await self.shadow_close_capture_writer.start()
                self._evaluation_components_active = True
            except BaseException:
                if self.shadow_close_capture_writer is not None:
                    await self.shadow_close_capture_writer.stop()
                    self.shadow_close_capture_writer = None
                if self.shadow_evaluation_coordinator is not None:
                    await self.shadow_evaluation_coordinator.stop()
                    self.shadow_evaluation_coordinator = None
                if self.route_ownership_controller is not None:
                    await self.route_ownership_controller.abort_startup()
                raise
        self._task = asyncio.create_task(self._run_guarded(), name="coinbase-market-stream")
        self._task.add_done_callback(self._observe_task)
        logger.info("Coinbase shadow stream starting: products=%s shards=%s", len(products), len(shards))
        return True

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Coinbase shadow stream task failed during shutdown")
            self._task = None
        await self.candle_pipeline.flush_checkpoints()
        await self._stop_execution_components()
        logger.info("Coinbase shadow stream stopped")

    @staticmethod
    def _observe_task(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        try:
            exception = task.exception()
        except asyncio.CancelledError:
            return
        if exception is not None:
            logger.critical("Coinbase shadow stream task terminated unexpectedly", exc_info=exception)

    async def _run_guarded(self) -> None:
        try:
            await self._run()
        except asyncio.CancelledError:
            raise
        except BaseException:
            await self._stop_execution_components()
            raise

    async def _stop_execution_components(self) -> None:
        if not self._evaluation_components_active:
            return
        self._evaluation_components_active = False
        coordinator = self.shadow_evaluation_coordinator
        capture_writer = self.shadow_close_capture_writer
        self.shadow_evaluation_coordinator = None
        self.shadow_close_capture_writer = None
        try:
            try:
                if capture_writer is not None:
                    await capture_writer.stop()
            finally:
                if coordinator is not None:
                    await coordinator.stop()
        finally:
            if self.route_ownership_controller is not None:
                await self.route_ownership_controller.stop()

    async def _run(self) -> None:
        for source_key in self._source_locks:
            await self.candle_pipeline.set_close_source_active(source_key, active=True)
        async with asyncio.TaskGroup() as tasks:
            for source_id in range(self.config.market_trade_sources):
                for shard_id in range(self.config.connection_shards):
                    tasks.create_task(self._run_shard(shard_id, source_id=source_id))
            tasks.create_task(self._publish_health())
            if self.backfill is not None:
                tasks.create_task(self._repair_candles())
            if self.requirement_loader is not None:
                tasks.create_task(self._reconcile_subscriptions())
                tasks.create_task(self._run_subscription_invalidation_listener())
                tasks.create_task(self._reconcile_product_universe())
            tasks.create_task(self._reconcile_pending_product_statuses())
            if self.parity_service is not None:
                tasks.create_task(self._run_parity())
                tasks.create_task(publish_parity_forever(
                    self.parity_service, self.redis, sleep=self.sleep, logger=logger))

    async def _repair_candles(self) -> None:
        while True:
            iteration_started_at = self.monotonic()
            checked_at = datetime.now(timezone.utc)
            pending, gap_windows = {}, {}
            live_gap_keys = attempted_live_keys = set()
            backfill_started = backfill_returned = False
            try:
                pending = self.candle_pipeline.get_repair_requirements(now=checked_at)
                get_gaps = self.candle_pipeline.get_gap_requirements
                gap_keys = set(get_gaps()) & set(pending) if pending else set()
                restart_gap_keys = set(get_gaps(restart_only=True)) & gap_keys if gap_keys else set()
                live_gap_keys = gap_keys - restart_gap_keys
                self.repair_telemetry.retain(live_gap_keys)
                pending = {
                    key: lookback for key, lookback in pending.items()
                    if key in live_gap_keys or self._repair_not_before.get(key, 0) <= checked_at.timestamp()
                }
                restart_gap_keys &= set(pending)
                request_limit = None
                if self.rest_budget is not None:
                    self._rebalance_rest_budget(at=checked_at)
                    budget_snapshot = self.rest_budget.snapshot()
                    request_limit = min(
                        budget_snapshot["effective_max_requests_per_minute"],
                        budget_snapshot["owner_limits"]["repair"],
                    )
                if pending:
                    repair_end = int(checked_at.timestamp() // 60) * 60
                    repair_fences = self.candle_pipeline.get_repair_fences(pending)
                    gap_windows = self.candle_pipeline.get_repair_gap_windows(pending)
                    backfill_started = True
                    result = await self.backfill.backfill_requirements(
                        pending, end=repair_end, gap_windows=gap_windows,
                        priority_keys=live_gap_keys, secondary_priority_keys=restart_gap_keys,
                        request_limit=request_limit,
                    )
                    backfill_returned = True
                    attempted_live_keys = live_gap_keys & (set(result.completed) | set(result.errors))
                    degraded_after_apply = await self.candle_pipeline.apply_backfill(
                        result.completed,
                        recorded_at=datetime.fromtimestamp(repair_end, tz=timezone.utc),
                        repair_fences=repair_fences,
                        repair_windows=result.coverage_windows,
                    )
                    log_repair_result(result, logger=logger)
                    update_repair_backoff(
                        set(result.completed) | set(result.errors), degraded_after_apply,
                        failures=self._repair_failures, not_before=self._repair_not_before,
                        interval_seconds=self.config.repair_interval_seconds,
                        checked_at=checked_at, live_gap_keys=live_gap_keys | (gap_keys & set(result.completed)),
                    )
                    self.repair_telemetry.record_result(
                        live_gap_keys=live_gap_keys, gap_windows=gap_windows,
                        completed=set(result.completed), deferred=set(result.deferred), errors=set(result.errors),
                        degraded=set(degraded_after_apply), checked_at=checked_at,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                update_repair_backoff(
                    set(pending), pending, failures=self._repair_failures, not_before=self._repair_not_before,
                    interval_seconds=self.config.repair_interval_seconds, checked_at=checked_at,
                    live_gap_keys=live_gap_keys,
                )
                if backfill_started and not backfill_returned:
                    attempted_live_keys = set(live_gap_keys)
                self.repair_telemetry.record_iteration_failure(
                    live_gap_keys=live_gap_keys, attempted_live_keys=attempted_live_keys, gap_windows=gap_windows,
                    checked_at=checked_at,
                )
                logger.warning("Streaming candle repair iteration failed: %s", exc)
            elapsed = max(0.0, self.monotonic() - iteration_started_at)
            await self.sleep(max(0.0, self.config.repair_interval_seconds - elapsed))

    async def _run_parity(self) -> None:
        while True:
            try:
                warming = False
                if self.rest_budget is not None:
                    warming = bool(self.candle_pipeline.get_warming_requirements())
                    self._rebalance_rest_budget()
                if not warming:
                    await self.parity_service.run_ready()
                transitions = self.parity_service.drain_quarantine_transitions()
                if self.parity_service.capacity_exhausted is True:
                    transitions += tuple(
                        (product_id, timeframe, True)
                        for product_id, timeframe in self._requirements
                    )
                await self.candle_pipeline.apply_parity_quarantine(
                    transitions,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Streaming candle parity iteration failed: %s", exc)
            self._parity_ticks += 1
            await self.sleep(5)

    def request_subscription_reconciliation(self) -> None:
        self._subscription_invalidated.set()

    async def reconcile_subscriptions(
        self,
        *,
        eligible_products: tuple[str, ...] | None = None,
    ) -> bool:
        if self.requirement_loader is None:
            return False
        if eligible_products is None:
            products = self._desired_eligible_products if self._product_universe else self._eligible_products
        else:
            products = eligible_products
        if not products and not self._product_universe:
            return False
        async with self._reconcile_lock:
            updated = await self.requirement_loader.load_subscription_index(products)
            if updated.route_count > DEFAULT_MAX_SHADOW_ROUTES:
                raise RuntimeError("Coinbase stream subscription routes exceed bounded capacity")
            changed = updated.subscriptions != self.subscription_index.subscriptions
            if changed:
                required_products = {product_id for product_id, _timeframe in updated.requirements}
                status_watch_products = self._disabled_products & set(self._product_universe)
                transport_products = required_products | status_watch_products
                planned_shards = {
                    shard_id: set(products) & transport_products
                    for shard_id, products in self._shard_products.items()
                }
                assigned = set().union(*planned_shards.values())
                for product_id in sorted(transport_products - assigned):
                    shard_id = min(
                        planned_shards,
                        key=lambda candidate: (len(planned_shards[candidate]), candidate),
                    )
                    planned_shards[shard_id].add(product_id)
                longest_plan = max(
                    len(build_subscription_messages(products, self.config.subscribe_chunk_size))
                    for products in planned_shards.values() if products
                ) if any(planned_shards.values()) else 1
                subscription_seconds = (longest_plan - 1) * self.config.subscribe_delay_seconds
                if subscription_seconds > 5:
                    raise RuntimeError("Coinbase stream subscription plan exceeds the five-second reconnect window")
                requirements_changed = updated.requirements != self.subscription_index.requirements
                if requirements_changed:
                    previous_products = {product_id for product_id, _timeframe in self._requirements}
                    requirements = await self.candle_pipeline.replace_requirements(updated.requirements)
                    series_changed = set(requirements) != set(self._requirements)
                    generation_started_at = datetime.now(timezone.utc) if series_changed else None
                    required_products = {product_id for product_id, _timeframe in requirements}
                    added_products = tuple(sorted(required_products - previous_products))
                    added_series = tuple(
                        (product_id, timeframe, True)
                        for product_id, timeframe in requirements
                        if (product_id, timeframe) not in self._requirements
                    )
                    if self.parity_service is not None:
                        if series_changed:
                            self.parity_service.retain_series(
                                requirements,
                                evidence_started_at=generation_started_at,
                            )
                        else:
                            self.parity_service.retain_series(requirements)
                        if added_series:
                            await self.candle_pipeline.apply_parity_quarantine(added_series)
                    if added_products:
                        await self.candle_pipeline.begin_observation(
                            added_products,
                            observed_at=datetime.now(timezone.utc),
                        )
                    if series_changed:
                        self._pending_reconnect_recoveries.clear()
                        self._live_shard_generations.clear()
                        if self.acceptance_tracker is not None:
                            if requirements:
                                self.acceptance_tracker.configure_series(
                                    requirements, started_at=generation_started_at,
                                    reset_reason="requirements_changed",
                                )
                            else:
                                self.acceptance_tracker.clear_series()
                    self._requirements = requirements
                    self._repair_failures = {
                        key: value for key, value in self._repair_failures.items() if key in requirements
                    }
                    self._repair_not_before = {
                        key: value for key, value in self._repair_not_before.items() if key in requirements
                    }
                if self.route_ownership_controller is not None:
                    await self.route_ownership_controller.replace_subscription_index(updated)
                if self.shadow_evaluation_coordinator is not None:
                    await self.shadow_evaluation_coordinator.replace_subscription_index(updated)
                self.subscription_index = updated
            self._eligible_products = products
            await self._subscribe_missing_products()
            return changed

    async def _reconcile_subscriptions(self) -> None:
        while True:
            if not self._subscription_invalidated.is_set():
                invalidation_wait = asyncio.create_task(self._subscription_invalidated.wait())
                try:
                    await self.wait_for(
                        invalidation_wait,
                        timeout=self.config.subscription_reconcile_seconds,
                    )
                except asyncio.TimeoutError:
                    pass
                finally:
                    if not invalidation_wait.done():
                        invalidation_wait.cancel()
                        try:
                            await invalidation_wait
                        except asyncio.CancelledError:
                            pass
            self._subscription_invalidated.clear()
            try:
                await self.reconcile_subscriptions()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream subscription reconciliation failed: %s", exc)

    async def _listen_for_subscription_invalidations(self) -> None:
        pubsub = self.redis.pubsub()
        if inspect.isawaitable(pubsub):
            pubsub = await pubsub
        try:
            await pubsub.subscribe(
                STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL,
                STREAM_RECOVERY_EXERCISE_CHANNEL,
            )
            while True:
                # Production redis-py 8.0.0 applies a read deadline to blocking
                # listen(); idle channels then disconnect every five seconds.
                # Polling keeps the subscription healthy while surfacing errors.
                message = await pubsub.get_message(timeout=1.0)
                if not isinstance(message, dict):
                    await self.sleep(0.1)
                    continue
                if message.get("type") != "message":
                    continue
                channel = message.get("channel")
                if isinstance(channel, bytes):
                    channel = channel.decode()
                if channel == STREAM_RECOVERY_EXERCISE_CHANNEL:
                    await self._handle_recovery_exercise_message(message.get("data"))
                elif channel == STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL:
                    self.request_subscription_reconciliation()
        finally:
            await pubsub.aclose()

    async def _run_subscription_invalidation_listener(self) -> None:
        while True:
            try:
                await self._listen_for_subscription_invalidations()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Stream subscription invalidation listener failed; periodic fallback remains active: %s", exc,
                )
            await self.sleep(1)

    async def _publish_recovery_exercise_result(self, token: str, result: dict[str, Any]) -> None:
        await self.redis.set(
            recovery_exercise_result_key(token),
            json.dumps(result, separators=(",", ":")),
            ex=RECOVERY_EXERCISE_RESULT_TTL_SECONDS,
        )

    async def _reject_recovery_exercise(
        self,
        command: RecoveryExerciseCommand,
        reason: str,
        checked_at: datetime,
    ) -> bool:
        await self._publish_recovery_exercise_result(command.token, {
            "version": RECOVERY_EXERCISE_VERSION,
            "status": "rejected",
            "token": command.token,
            "reason": reason,
            "rejected_at": checked_at.isoformat(),
        })
        return False

    def _recovery_exercise_rejection_reason(
        self,
        command: RecoveryExerciseCommand,
        checked_at: datetime,
        acceptance: dict[str, Any],
        health: dict[str, Any],
    ) -> str | None:
        age_seconds = (checked_at - command.requested_at).total_seconds()
        if not 0 <= age_seconds <= RECOVERY_EXERCISE_COMMAND_MAX_AGE_SECONDS:
            return "stale_command"
        if not self.config.shadow_mode or self.config.execution_enabled:
            return "shadow_only"
        if self.shadow_close_capture_writer is not None and self.shadow_close_capture_writer.pending_count:
            return "shadow_capture_pending"
        telemetry_reason = recovery_exercise_telemetry_rejection_reason(
            health,
            acceptance,
            command.shard_id,
        )
        if telemetry_reason is not None:
            return telemetry_reason
        if self.candle_pipeline.get_warming_requirements():
            return "history_not_ready"
        if self.candle_pipeline.get_gap_requirements():
            return "existing_gap"
        if not all(
            (command.shard_id, source_id) in self._active_websockets
            for source_id in range(self.config.market_trade_sources)
        ):
            return "shard_not_connected"
        if self._pending_reconnect_recoveries or self._active_recovery_exercise is not None:
            return "recovery_already_pending"
        if checked_at.second > 15:
            return "unsafe_minute_window"
        bucket_end = ((int(checked_at.timestamp()) // 60) + 1) * 60
        shard_timeframes = {
            timeframe
            for product_id, timeframe in self._requirements
            if product_id in self._shard_products[command.shard_id]
        }
        if any(
            timeframe != "ONE_MINUTE" and bucket_end % TIMEFRAME_MAP[timeframe] == 0
            for timeframe in shard_timeframes
        ):
            return "unsafe_timeframe_boundary"
        return None

    async def _handle_recovery_exercise_message(
        self,
        raw: Any,
        *,
        received_at: datetime | None = None,
    ) -> bool:
        checked_at = received_at or datetime.now(timezone.utc)
        try:
            command = parse_recovery_exercise_command(raw)
        except ValueError as exc:
            logger.warning("Rejected malformed stream recovery exercise command: %s", exc)
            return False
        if self.acceptance_tracker is None or not self._requirements:
            return await self._reject_recovery_exercise(command, "acceptance_unavailable", checked_at)
        if not self.recovery_exercise_authorizer(command):
            return await self._reject_recovery_exercise(command, "operator_authority_missing", checked_at)
        acceptance = self.acceptance_tracker.snapshot(now=checked_at)
        health = self.health.snapshot()
        reason = self._recovery_exercise_rejection_reason(command, checked_at, acceptance, health)
        if reason is not None:
            return await self._reject_recovery_exercise(command, reason, checked_at)
        cooldown_claimed = await self.redis.set(
            STREAM_RECOVERY_EXERCISE_COOLDOWN_KEY,
            command.token,
            ex=RECOVERY_EXERCISE_COOLDOWN_SECONDS,
            nx=True,
        )
        if not cooldown_claimed:
            return await self._reject_recovery_exercise(command, "cooldown_active", checked_at)
        shard_health = health.get("shards", {}).get(
            str(command.shard_id),
            health.get("shards", {}).get(command.shard_id, {}),
        )
        result = {
            "version": RECOVERY_EXERCISE_VERSION,
            "status": "accepted",
            "token": command.token,
            "shard_id": command.shard_id,
            "accepted_at": checked_at.isoformat(),
            "baseline_reconnects": health.get("reconnects", 0),
            "baseline_shard_reconnects": shard_health.get("reconnects", 0),
            "baseline_repaired_gap_count": acceptance.get("repaired_gap_count", 0),
            "baseline_reconnect_recovery_count": acceptance.get("reconnect_recovery_count", 0),
        }
        self._active_recovery_exercise = result
        try:
            websockets = tuple(
                self._active_websockets[(command.shard_id, source_id)]
                for source_id in range(self.config.market_trade_sources)
            )
            await asyncio.gather(*(
                self.wait_for(
                    websocket.close(code=1012, reason="bounded operator recovery exercise"),
                    timeout=5,
                )
                for websocket in websockets
            ))
        except Exception as exc:
            if self._active_recovery_exercise is None:
                return True
            self._active_recovery_exercise = None
            self._pending_recovery_exercise_completion = None
            logger.warning("Stream recovery exercise could not close shard %s: %s", command.shard_id, exc)
            return await self._reject_recovery_exercise(command, "socket_close_failed", checked_at)
        if self._active_recovery_exercise is None:
            return True
        await self._publish_recovery_exercise_result(command.token, result)
        logger.warning("Accepted bounded operator recovery exercise for stream shard %s", command.shard_id)
        return True

    async def refresh_product_universe(self) -> bool:
        refreshed = eligible_product_ids(await self.product_loader())
        if not refreshed:
            raise RuntimeError("Coinbase stream product refresh returned no eligible products")
        async with self._product_reconcile_lock:
            universe_changed = refreshed != self._product_universe
            retained = set(refreshed)
            self._disabled_products.intersection_update(retained)
            self._status_event_times = {
                product_id: event_time
                for product_id, event_time in self._status_event_times.items()
                if product_id in retained
            }
            self._product_universe = refreshed
            desired = tuple(product_id for product_id in refreshed if product_id not in self._disabled_products)
            self._desired_eligible_products = desired
            index_changed = await self.reconcile_subscriptions(eligible_products=desired)
            return universe_changed or index_changed

    async def _reconcile_product_universe(self) -> None:
        while True:
            await self.sleep(self.config.product_reconcile_seconds)
            try:
                await self.refresh_product_universe()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream product-universe reconciliation failed: %s", exc)

    async def reconcile_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> bool:
        async with self._product_reconcile_lock:
            changed = self._apply_product_statuses(statuses)
            if changed:
                await self.reconcile_subscriptions(eligible_products=self._desired_eligible_products)
            return changed

    def queue_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> None:
        if self._apply_product_statuses(statuses):
            self._product_status_invalidated.set()

    def _apply_product_statuses(self, statuses: Iterable[ProductStatusEvent]) -> bool:
        for status in statuses:
            previous = self._status_event_times.get(status.product_id)
            if previous is not None and status.event_time <= previous:
                continue
            self._status_event_times[status.product_id] = status.event_time
            if status.status.lower() == "online" and not status.trading_disabled:
                self._disabled_products.discard(status.product_id)
            else:
                self._disabled_products.add(status.product_id)
        desired = tuple(
            product_id for product_id in self._product_universe
            if product_id not in self._disabled_products
        )
        changed = desired != self._desired_eligible_products
        self._desired_eligible_products = desired
        return changed

    async def _reconcile_pending_product_statuses(self) -> None:
        while True:
            await self._product_status_invalidated.wait()
            self._product_status_invalidated.clear()
            try:
                await self.reconcile_subscriptions(eligible_products=self._desired_eligible_products)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream product-status reconciliation failed; retrying: %s", exc)
                self._product_status_invalidated.set()
                await self.sleep(1)

    async def _subscribe_missing_products(self) -> None:
        required_products = {product_id for product_id, _timeframe in self._requirements}
        status_watch_products = self._disabled_products & set(self._product_universe)
        transport_products = required_products | status_watch_products
        for products in self._shard_products.values():
            products.intersection_update(transport_products)
        assigned = set().union(*self._shard_products.values())
        for product_id in sorted(transport_products - assigned):
            shard_id = min(
                self._shard_products,
                key=lambda candidate: (len(self._shard_products[candidate]), candidate),
            )
            self._shard_products[shard_id].add(product_id)
            for source_id in range(self.config.market_trade_sources):
                self._source_update_events[(shard_id, source_id)].set()
        self.health.retain_products(tuple(sorted(required_products)))
        self.health.register_products(tuple(sorted(required_products)))

        await apply_source_subscription_deltas(
            shard_products=self._shard_products,
            source_count=self.config.market_trade_sources,
            socket_products=self._socket_products,
            active_websockets=self._active_websockets,
            source_locks=self._source_locks,
            health=self.health,
            chunk_size=self.config.subscribe_chunk_size,
            delay_seconds=self.config.subscribe_delay_seconds,
            sleep=self.sleep,
        )

    async def _run_shard(self, shard_id: int, products: tuple[str, ...] | None = None, *, source_id: int = 0) -> None:
        source_key, channels = (shard_id, source_id), (None if source_id == 0 else ("market_trades",))
        if products:
            self._shard_products[shard_id].update(products)
        self.health.register_products(tuple(sorted(self._shard_products[shard_id])))
        reconnect_attempt = 0
        while True:
            while not self._shard_products[shard_id]:
                await self._source_update_events[source_key].wait()
                self._source_update_events[source_key].clear()
            handshake_locked = False
            try:
                await self._connection_start_lock.acquire()
                handshake_locked = True
                async with self.connect(COINBASE_MARKET_DATA_URL) as websocket:
                    await self.candle_pipeline.set_close_source_active(source_key, active=True)
                    async with self._source_locks[source_key]:
                        connected_products = tuple(sorted(self._shard_products[shard_id]))
                        messages = build_subscription_messages(
                            connected_products,
                            self.config.subscribe_chunk_size,
                            **({} if channels is None else {"channels": channels}),
                        )
                        self.health.record_connected(shard_id, len(connected_products), source_id=source_id)
                        await send_subscription_messages(
                            websocket,
                            messages,
                            self.config.subscribe_delay_seconds,
                            sleep=self.sleep,
                        )
                        self.health.record_subscription_requested(
                            shard_id, connected_products, source_id=source_id,
                        )
                        await begin_uncovered_observation(
                            connected_products=connected_products,
                            health=self.health,
                            candle_pipeline=self.candle_pipeline,
                            observed_products=self._transport_observed_products,
                            ever_observed_products=self._ever_observed_products,
                        )
                        self._active_websockets[source_key] = websocket
                        self._socket_products[source_key] = set(connected_products)
                    self._connection_start_lock.release()
                    handshake_locked = False
                    async for raw_message in websocket:
                        raw_size = len(raw_message.encode()) if isinstance(raw_message, str) else len(raw_message)
                        self.health.record_raw_message(raw_size)
                        try:
                            message = parse_coinbase_message(raw_message)
                        except ProtocolParseError as exc:
                            self.health.record_parse_failure()
                            if self.health.parse_failures == 1 or self.health.parse_failures % 100 == 0:
                                logger.warning("Coinbase stream parse failure on shard %s: %s", shard_id, exc)
                            continue
                        received_at = datetime.now(timezone.utc)
                        sequence_gaps = self.health.record_message(
                            message,
                            received_at=received_at,
                            shard_id=shard_id,
                            source_id=source_id,
                        )
                        if sequence_gaps:
                            uncovered = self.health.products_without_confirmation(sequence_gaps)
                            if uncovered:
                                self._transport_observed_products.difference_update(uncovered)
                                await self.candle_pipeline.quarantine_products(
                                    uncovered,
                                    observed_at=received_at,
                                )
                            raise RuntimeError("Coinbase stream source sequence gap")
                        if message.statuses:
                            self.queue_product_statuses(message.statuses)
                        desired_products = set(self._desired_eligible_products)
                        subscribed_products = tuple(sorted(self._shard_products[shard_id] & desired_products))
                        published = await self.candle_pipeline.process_trades(
                            message.trades,
                            received_at=received_at,
                            source_published_at=message.published_at,
                            source_key=source_key,
                            product_ids=subscribed_products,
                            sweep_rollups=message.heartbeat,
                        )
                        acceptance_active = self.requirement_loader is None or bool(self._requirements)
                        if self.acceptance_tracker is not None and acceptance_active and message.trades:
                            self.acceptance_tracker.record_trades(message.trades)
                        if self.parity_service is not None and published:
                            self.parity_service.enqueue_candles(published)
                        queue_shadow_closes(self.shadow_close_capture_writer, published)
                        if self.acceptance_tracker is not None and acceptance_active and published:
                            self.acceptance_tracker.record_candles(published, published_at=received_at)
                        if not message.unknown:
                            generation = (
                                self.acceptance_tracker.window_started_at
                                if self.acceptance_tracker is not None
                                else None
                            )
                            if isinstance(generation, datetime):
                                self._live_shard_generations[shard_id] = generation
                            reconnect_attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream shard %s source %s disconnected: %s", shard_id, source_id, exc)
            finally:
                if handshake_locked:
                    self._connection_start_lock.release()
                lost_products = self.health.record_disconnected(shard_id, source_id=source_id)
                async with self._source_locks[source_key]:
                    self._active_websockets.pop(source_key, None)
                    self._socket_products[source_key].clear()
                await self.candle_pipeline.set_close_source_active(source_key, active=False)
                if lost_products:
                    self._transport_observed_products.difference_update(lost_products)
                    generation = (
                        self.acceptance_tracker.window_started_at
                        if self.acceptance_tracker is not None
                        else None
                    )
                    if isinstance(generation, datetime) and self._live_shard_generations.get(shard_id) == generation:
                        self._pending_reconnect_recoveries.add(shard_id)
                try:
                    dropped = 0
                    if lost_products:
                        dropped = await self.candle_pipeline.quarantine_products(
                            lost_products,
                            observed_at=datetime.now(timezone.utc),
                        )
                    if isinstance(dropped, int) and dropped:
                        logger.warning(
                            "Coinbase stream shard %s source %s quarantined %s incomplete candle buckets",
                            shard_id, source_id, dropped,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Coinbase stream shard %s source %s candle quarantine failed: %s",
                        shard_id, source_id, exc,
                    )
            self.health.record_reconnect(shard_id, source_id=source_id)
            base_delay = min(2 ** min(reconnect_attempt, 10), self.config.reconnect_max_seconds)
            delay = min(base_delay * self.jitter(0.8, 1.2), self.config.reconnect_max_seconds)
            reconnect_attempt = min(reconnect_attempt + 1, 10)
            await self.sleep(delay)

    async def _publish_health(self) -> None:
        interval = max(1.0, min(5.0, self.config.stale_after_seconds / 2))
        while True:
            checked_at = datetime.now(timezone.utc)
            if self.acceptance_tracker is not None:
                try:
                    if self.requirement_loader is None or self._requirements:
                        degraded, warming, restart_recovery = await self.candle_pipeline.get_acceptance_state()
                        continuous = self.acceptance_tracker.observe(
                            degraded_series=degraded,
                            warming_series=warming,
                            restart_recovery=restart_recovery,
                            now=checked_at,
                        )
                        if not continuous and self.parity_service is not None:
                            self.parity_service.reset_evidence(checked_at)
                        if not continuous:
                            self._pending_reconnect_recoveries.clear()
                            self._live_shard_generations.clear()
                        if continuous:
                            await self._record_recovered_reconnects(degraded, warming, checked_at=checked_at)
                    if self._acceptance_ticks % 4 == 0:
                        await self.acceptance_tracker.publish(
                            self.redis, ttl_seconds=ACCEPTANCE_TTL_SECONDS, now=checked_at,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Coinbase stream acceptance publication failed: %s", exc)
                self._acceptance_ticks += 1
            try:
                if self.shadow_evaluation_coordinator is not None:
                    try:
                        evidence_started_at = getattr(self.acceptance_tracker, "window_started_at", None)
                        telemetry = await self.wait_for(
                            self.shadow_evaluation_coordinator.telemetry(evidence_started_at),
                            timeout=SHADOW_TELEMETRY_TIMEOUT_SECONDS,
                        )
                        telemetry = merge_capture_telemetry(self.shadow_close_capture_writer, telemetry)
                        self.health.record_shadow_evaluation(telemetry)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self.shadow_evaluation_telemetry_failures += 1
                        self.health.record_shadow_evaluation_failure()
                        logger.warning("Coinbase shadow evaluation telemetry failed: %s", exc)
                if self.route_ownership_controller is not None:
                    try:
                        self.health.record_execution(self.route_ownership_controller.execution_telemetry())
                    except Exception as exc:
                        self.health.record_execution_failure()
                        logger.warning("Coinbase stream execution telemetry failed: %s", exc)
                if self.rest_budget is not None:
                    self.health.record_rest_budget(self.rest_budget.snapshot())
                self.health.record_repair_telemetry(self.repair_telemetry())
                if isinstance(self.candle_pipeline.builder, OneMinuteCandleBuilder):
                    self.health.record_candle_builder(self.candle_pipeline.builder.dedup_telemetry())
                await self.health.publish(self.redis, ttl_seconds=max(15, self.config.stale_after_seconds * 3))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Coinbase stream health publish failed: %s", exc)
            await self.sleep(interval)

    async def _record_recovered_reconnects(
        self,
        degraded: set[tuple[str, str]],
        warming: set[tuple[str, str]],
        *,
        checked_at: datetime | None = None,
    ) -> None:
        await self._publish_pending_recovery_exercise_completion()
        if not self._pending_reconnect_recoveries or self.acceptance_tracker is None:
            return
        subscription = self.health.snapshot().get("subscription", {})
        if subscription.get("coverage_pct") != 100.0 or subscription.get("redundant_coverage_pct") != 100.0:
            return
        unavailable = degraded | warming
        recovered_shards = []
        for shard_id in sorted(self._pending_reconnect_recoveries):
            shard_requirements = {
                key for key in self._requirements
                if key[0] in self._shard_products[shard_id]
            }
            if (
                shard_requirements
                and all(
                    (shard_id, source_id) in self._active_websockets
                    for source_id in range(self.config.market_trade_sources)
                )
                and not (shard_requirements & unavailable)
            ):
                recovered_shards.append(shard_id)
        for shard_id in recovered_shards:
            self._pending_reconnect_recoveries.discard(shard_id)
            self.acceptance_tracker.record_reconnect_recovery()
            active = self._active_recovery_exercise
            if active is not None and active.get("shard_id") == shard_id:
                self._pending_recovery_exercise_completion = {
                    **active,
                    "status": "completed",
                    "completed_at": (checked_at or datetime.now(timezone.utc)).isoformat(),
                }
        await self._publish_pending_recovery_exercise_completion()

    async def _publish_pending_recovery_exercise_completion(self) -> None:
        completion = self._pending_recovery_exercise_completion
        if completion is None:
            return
        try:
            await self._publish_recovery_exercise_result(completion["token"], completion)
        except Exception as exc:
            logger.warning("Stream recovery exercise completion publication failed: %s", exc)
            return
        self._pending_recovery_exercise_completion = None
        active = self._active_recovery_exercise
        if active is not None and active.get("token") == completion["token"]:
            self._active_recovery_exercise = None
