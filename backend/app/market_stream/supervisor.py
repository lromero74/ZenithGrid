"""Shadow-only Coinbase WebSocket supervisor with bounded reconnect behavior."""

import asyncio
import inspect
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import websockets

from app.coinbase_api.public_market_data import list_products
from app.market_stream.acceptance import ACCEPTANCE_TTL_SECONDS, StreamAcceptanceTracker
from app.market_stream.candle_builder import ONE_MINUTE_SECONDS, OneMinuteCandleBuilder
from app.market_stream.close_capture import ShadowCloseCaptureWriter, merge_capture_telemetry, queue_shadow_closes
from app.market_stream.close_finalizer import CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS, CanonicalCloseFinalizer
from app.market_stream.coinbase_protocol import ParsedProtocolMessage, ProtocolParseError, parse_coinbase_message
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.connection import (
    ProductSubscriptionPlan,
    assign_logical_products_to_shards,
    build_product_subscription_plan,
    build_subscription_messages,
    send_subscription_messages,
    shard_logical_products,
)
from app.market_stream.evidence_cohort import restore_evidence_cohort
from app.market_stream.exchange_trade_replay import ExchangeTradeReplay, ExchangeTradeReplayUnavailable
from app.market_stream.health import StreamHealthTracker
from app.market_stream.invalidation import STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.parity import CandleParityService
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.product_universe import ProductUniverseCoordinatorMixin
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
SHUTDOWN_HEALTH_TIMEOUT_SECONDS = 2.0
CLOSE_SWEEP_INTERVAL_SECONDS = 0.1
CANONICAL_RAW_CLOSE_SETTLE_SECONDS = 3.5


def normalize_current_snapshot_trades(
    message: ParsedProtocolMessage,
    *,
    observed_at: datetime,
) -> ParsedProtocolMessage:
    """Admit only current-bucket snapshot trades before live stream updates arrive."""
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("snapshot observation time must be timezone-aware")
    current_bucket = int(observed_at.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
    if not any(
        trade.snapshot
        and int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS == current_bucket
        for trade in message.trades
    ):
        return message
    trades = tuple(
        replace(trade, snapshot=False)
        if trade.snapshot
        and int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS == current_bucket
        else trade
        for trade in message.trades
    )
    return replace(message, trades=trades)


class CoinbaseStreamSupervisor(ProductUniverseCoordinatorMixin):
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
        trade_replay: ExchangeTradeReplay | None = None,
        shadow_evaluation_factory: Callable[[StreamSubscriptionIndex, StreamCandlePipeline], Any] | None = None,
        execution_evaluation_factory: Callable[[StreamSubscriptionIndex, StreamCandlePipeline], Any] | None = None,
        route_ownership_controller: Any = None,
        recovery_exercise_authorizer: Callable[[RecoveryExerciseCommand], bool] = recovery_exercise_authority_matches,
        websocket_jwt_provider: Callable[[], Awaitable[str]] | None = None,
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
        self.websocket_jwt_provider = websocket_jwt_provider
        self.candle_pipeline = candle_pipeline or StreamCandlePipeline(
            redis=redis,
            allowed_lateness_seconds=config.allowed_lateness_seconds,
            close_settle_delay_seconds=CANONICAL_RAW_CLOSE_SETTLE_SECONDS,
        )
        self.requirement_loader = requirement_loader
        self.subscription_index = StreamSubscriptionIndex(())
        self.backfill = backfill
        self.parity_service = parity_service
        self.acceptance_tracker = acceptance_tracker
        self.rest_budget = rest_budget
        self.trade_replay = trade_replay or (
            ExchangeTradeReplay(rest_budget=rest_budget) if rest_budget is not None else None
        )
        self.shadow_evaluation_factory = shadow_evaluation_factory
        self.execution_evaluation_factory = execution_evaluation_factory
        self.route_ownership_controller = route_ownership_controller
        self.recovery_exercise_authorizer = recovery_exercise_authorizer
        self.shadow_evaluation_coordinator = None
        self.shadow_close_capture_writer: ShadowCloseCaptureWriter | None = None
        self._evaluation_components_active = False
        self._requirements: dict[tuple[str, str], int] = {}
        self._acceptance_requirements: dict[tuple[str, str], int] = {}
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
        self._product_plan = ProductSubscriptionPlan((), ())
        self._pinned_product_transports: dict[str, str] = {}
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
        self._source_logical_products = {
            source_key: set()
            for source_key in self._socket_products
        }
        self._source_live_trade_products = {
            source_key: set()
            for source_key in self._socket_products
        }
        self._source_last_trade_ids = {
            source_key: {}
            for source_key in self._socket_products
        }
        self._source_trade_gap_targets = {
            source_key: {}
            for source_key in self._socket_products
        }
        self._snapshot_quarantine_buckets: set[tuple[tuple[int, int], str, int]] = set()
        self._failed_source_trade_gaps: set[tuple[tuple[int, int], str]] = set()
        self._source_trade_recoveries: set[tuple[tuple[int, int], str]] = set()
        self._trade_replay_telemetry = {"started": 0, "completed": 0, "failed": 0, "in_flight": 0}
        self._active_websockets: dict[tuple[int, int], Any] = {}
        self._connection_start_lock = asyncio.Lock()
        self._source_locks = {key: asyncio.Lock() for key in self._socket_products}
        self._source_update_events = {key: asyncio.Event() for key in self._socket_products}
        self._transport_observed_products: set[str] = set()
        self._ever_observed_products: set[str] = set()
        self._previewed_acceptance_keys: set[tuple[str, str, int]] = set()
        self._reconcile_lock = asyncio.Lock()
        self._product_reconcile_lock = asyncio.Lock()
        self.health = StreamHealthTracker(
            stale_after_seconds=config.stale_after_seconds,
            shadow_mode=config.shadow_mode,
            shadow_evaluation_enabled=config.shadow_evaluation_enabled,
            execution_enabled=config.execution_enabled,
            market_trade_sources=config.market_trade_sources,
        )
        canonical_request_limit = getattr(parity_service, "max_requests_per_minute", 20)
        if not isinstance(canonical_request_limit, int) or isinstance(canonical_request_limit, bool):
            canonical_request_limit = 20
        self.canonical_close_finalizer = (
            CanonicalCloseFinalizer(
                parity_service.canonical_reference_backfill,
                settle_delay_seconds=CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
                max_requests_per_minute=canonical_request_limit,
            )
            if parity_service is not None and backfill is not None
            else None
        )
        self._task: asyncio.Task | None = None

    def update_source_trade_observations(
        self,
        message: ParsedProtocolMessage,
        source_key: tuple[int, int],
    ) -> tuple[str, ...]:
        """Return products whose observed Exchange ID range needs authoritative replay proof."""
        if not message.trade_id_continuity_proven:
            return ()
        last_trade_ids = self._source_last_trade_ids[source_key]
        gap_targets = self._source_trade_gap_targets[source_key]
        new_gap_products = set()
        for trade in message.trades:
            if trade.snapshot:
                continue
            try:
                trade_id = int(trade.trade_id)
            except (TypeError, ValueError):
                continue
            observed_trade_id = last_trade_ids.get(trade.product_id)
            if observed_trade_id is None:
                last_trade_ids[trade.product_id] = trade_id
            elif trade_id > observed_trade_id + 1:
                previous_target = gap_targets.get(trade.product_id)
                if previous_target is None or trade_id > previous_target:
                    gap_targets[trade.product_id] = trade_id
                    new_gap_products.add(trade.product_id)
            elif trade_id > observed_trade_id:
                last_trade_ids[trade.product_id] = trade_id

        for product_id, heartbeat_trade_id in message.heartbeat_trade_ids:
            observed_trade_id = last_trade_ids.get(product_id)
            if observed_trade_id is None:
                last_trade_ids[product_id] = heartbeat_trade_id
            elif heartbeat_trade_id > observed_trade_id:
                previous_target = gap_targets.get(product_id)
                if previous_target is None or heartbeat_trade_id > previous_target:
                    gap_targets[product_id] = heartbeat_trade_id
                    new_gap_products.add(product_id)
        return tuple(sorted(new_gap_products))

    async def quarantine_uncovered_snapshot_buckets(
        self,
        message: ParsedProtocolMessage,
        *,
        source_key: tuple[int, int],
        observed_at: datetime,
    ) -> None:
        """Exclude a first-source snapshot's partial minute from raw candle construction."""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("snapshot observation time must be timezone-aware")
        observed_bucket_start = int(observed_at.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
        snapshots_by_bucket: dict[int, set[str]] = {}
        for trade in message.trades:
            if not trade.snapshot:
                continue
            bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
            if bucket_start != observed_bucket_start:
                continue
            snapshot_key = (source_key, trade.product_id, bucket_start)
            if snapshot_key in self._snapshot_quarantine_buckets:
                continue
            if self._has_confirmed_alternate_source(trade.product_id, source_key):
                continue
            self._snapshot_quarantine_buckets.add(snapshot_key)
            snapshots_by_bucket.setdefault(bucket_start, set()).add(trade.product_id)
        for bucket_start, product_ids in sorted(snapshots_by_bucket.items()):
            await self.candle_pipeline.quarantine_buckets(
                {(product_id, bucket_start) for product_id in product_ids},
            )

    def _has_confirmed_alternate_source(
        self,
        product_id: str,
        source_key: tuple[int, int],
    ) -> bool:
        for candidate_key, products in self._source_logical_products.items():
            is_active_alternate = candidate_key != source_key and candidate_key in self._active_websockets
            if not is_active_alternate or product_id not in products:
                continue
            if product_id in self._source_live_trade_products[candidate_key]:
                return True
        return False

    def record_live_trade_observations(
        self,
        message: ParsedProtocolMessage,
        source_key: tuple[int, int],
    ) -> None:
        """Record products proven by a source's non-snapshot trade delivery."""
        self._source_live_trade_products[source_key].update(
            trade.product_id for trade in message.trades if not trade.snapshot
        )

    async def recover_source_trade_gaps(
        self,
        *,
        source_key: tuple[int, int],
        product_ids: tuple[str, ...],
        received_at: datetime,
        source_published_at: datetime | None,
        subscribed_products: tuple[str, ...],
    ) -> None:
        """Replay a heartbeat or raw-ID candidate only after Exchange proves full coverage."""
        gap_targets = self._source_trade_gap_targets[source_key]
        for product_id in product_ids:
            observed_trade_id = self._source_last_trade_ids[source_key].get(product_id)
            target_trade_id = gap_targets.get(product_id)
            recovery_key = (source_key, product_id)
            if (
                observed_trade_id is None
                or target_trade_id is None
                or recovery_key in self._source_trade_recoveries
                or recovery_key in self._failed_source_trade_gaps
            ):
                continue
            self._source_trade_recoveries.add(recovery_key)
            self._trade_replay_telemetry["started"] += 1
            self._trade_replay_telemetry["in_flight"] = len(self._source_trade_recoveries)
            self.health.record_trade_replay(self._trade_replay_telemetry)
            outcome = None
            try:
                if self.trade_replay is None:
                    raise ExchangeTradeReplayUnavailable("Exchange trade replay is unavailable")
                recovered = await self.trade_replay.replay_missing_exchange_trades(
                    product_id=product_id,
                    observed_trade_id=observed_trade_id,
                    heartbeat_trade_id=target_trade_id,
                )
                published = await self.candle_pipeline.process_trades(
                    recovered,
                    received_at=received_at,
                    source_published_at=source_published_at or received_at,
                    source_key=source_key,
                    product_ids=subscribed_products,
                    sweep_rollups=False,
                )
                acceptance_active = self.requirement_loader is None or bool(self._requirements)
                if self.acceptance_tracker is not None and acceptance_active:
                    self.acceptance_tracker.record_trades(recovered)
                await self.handle_published_candles(
                    published,
                    published_at=received_at,
                    provisional=await self._drain_pipeline_provisional_closes(),
                )
                self._source_last_trade_ids[source_key][product_id] = target_trade_id
                gap_targets.pop(product_id, None)
                outcome = "completed"
                logger.info(
                    "Recovered %s Coinbase Exchange trades for %s on shard %s source %s",
                    len(recovered), product_id, source_key[0], source_key[1],
                )
            except Exception as exc:
                outcome = "failed"
                self._failed_source_trade_gaps.add(recovery_key)
                logger.warning(
                    "Coinbase stream heartbeat replay failed for %s on shard %s source %s: %s",
                    product_id, source_key[0], source_key[1], exc,
                )
                await self.candle_pipeline.quarantine_products((product_id,), observed_at=received_at)
            finally:
                self._source_trade_recoveries.discard(recovery_key)
                self._trade_replay_telemetry["in_flight"] = len(self._source_trade_recoveries)
                if outcome is not None:
                    self._trade_replay_telemetry[outcome] += 1
                self.health.record_trade_replay(self._trade_replay_telemetry)

    async def start(self) -> bool:
        if not self.config.enabled:
            return False
        if not self.config.shadow_mode and not self.config.execution_enabled:
            raise RuntimeError("Coinbase stream supervisor requires shadow or exact-canary execution mode")
        if self._task is not None and not self._task.done():
            return True
        self._product_plan = build_product_subscription_plan(await self.product_loader())
        self._pinned_product_transports = dict(self._product_plan.logical_to_transport)
        self._configure_product_transports()
        products = self._product_plan.logical_products
        if not products:
            raise RuntimeError("Coinbase stream has no eligible public products")
        self._product_universe = products
        await self._restore_product_status_checkpoint()
        products = tuple(product_id for product_id in products if product_id not in self._disabled_products)
        self._eligible_products = products
        self._desired_eligible_products = products
        if self.requirement_loader is not None:
            self.subscription_index = await self.requirement_loader.load_subscription_index(products)
            if self.config.acceptance_routes:
                self.subscription_index = self.subscription_index.for_routes(self.config.acceptance_routes)
            if self.subscription_index.route_count > DEFAULT_MAX_SHADOW_ROUTES:
                raise RuntimeError("Coinbase stream subscription routes exceed bounded capacity")
            requirements = self.subscription_index.requirements
            self._requirements = self.candle_pipeline.configure_requirements(requirements)
            self._acceptance_requirements = self._acceptance_requirements_for(
                self.subscription_index,
                self._requirements,
            )
            required_products = {product_id for product_id, _timeframe in self._requirements}
            products = tuple(product_id for product_id in products if product_id in required_products)
        acceptance_started_at = datetime.now(timezone.utc)
        await restore_evidence_cohort(
            acceptance_tracker=self.acceptance_tracker,
            parity_service=self.parity_service,
            redis=self.redis,
            requirements=self._acceptance_requirements,
            candle_pipeline=self.candle_pipeline,
            started_at=acceptance_started_at,
            logger=logger,
        )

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
        shards = shard_logical_products(
            self._product_plan,
            products,
            self.config.connection_shards,
        ) if products else ()
        for shard_id, shard in enumerate(shards):
            self._shard_products[shard_id].update(shard)
        longest_plan = max(
            len(build_subscription_messages(
                self._product_plan.transport_products(shard),
                self.config.subscribe_chunk_size,
            ))
            for shard in shards if shard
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

    def _acceptance_requirements_for(
        self,
        subscription_index: StreamSubscriptionIndex,
        stream_requirements: dict[tuple[str, str], int],
    ) -> dict[tuple[str, str], int]:
        if not self.config.acceptance_routes:
            return dict(stream_requirements)
        requirements = subscription_index.requirements_for_routes(self.config.acceptance_routes)
        if not set(requirements).issubset(stream_requirements):
            raise RuntimeError("stream acceptance route requirements are not subscribed")
        return requirements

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
        self._record_candle_health()
        try:
            await self.wait_for(
                self.health.publish(self.redis, ttl_seconds=max(15, self.config.stale_after_seconds * 3)),
                timeout=SHUTDOWN_HEALTH_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning("Coinbase stream pre-shutdown health publish failed: %s", exc)
        await self.candle_pipeline.stop_checkpoint_writer()
        self._record_candle_health()
        try:
            await self.wait_for(
                self.health.publish(self.redis, ttl_seconds=max(15, self.config.stale_after_seconds * 3)),
                timeout=SHUTDOWN_HEALTH_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning("Coinbase stream final health publish failed: %s", exc)
        await self._stop_execution_components()
        logger.info("Coinbase shadow stream stopped")

    def _record_candle_health(self) -> None:
        if isinstance(self.candle_pipeline.builder, OneMinuteCandleBuilder):
            self.health.record_candle_builder({
                **self.candle_pipeline.builder.dedup_telemetry(),
                **self.candle_pipeline.checkpoint_telemetry(),
            })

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
            tasks.create_task(self._run_close_sweep())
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
            if self.canonical_close_finalizer is not None:
                tasks.create_task(self._run_canonical_close_finalizer())

    async def _run_close_sweep(self) -> None:
        while True:
            await self.sleep(CLOSE_SWEEP_INTERVAL_SECONDS)
            try:
                await self.run_close_sweep()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Streaming candle close sweep failed: %s", exc)

    async def run_close_sweep(self) -> None:
        product_ids = tuple(sorted(self._desired_eligible_products))
        if not product_ids:
            return
        checked_at = datetime.now(timezone.utc)
        published = await self.candle_pipeline.process_trades(
            (),
            received_at=checked_at,
            product_ids=product_ids,
            sweep_rollups=True,
        )
        await self.handle_published_candles(
            published,
            published_at=checked_at,
            provisional=await self._drain_pipeline_provisional_closes(),
        )

    async def _run_canonical_close_finalizer(self) -> None:
        while True:
            await self.sleep(CLOSE_SWEEP_INTERVAL_SECONDS)
            try:
                await self.finalize_canonical_closes(now=datetime.now(timezone.utc))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Canonical stream close finalization failed: %s", exc)

    async def finalize_canonical_closes(self, *, now: datetime) -> None:
        finalizer = self.canonical_close_finalizer
        if finalizer is None:
            return
        request_limit = None
        if self.rest_budget is not None:
            owner_limit = self.rest_budget.snapshot().get("owner_limits", {}).get("parity")
            if isinstance(owner_limit, int) and not isinstance(owner_limit, bool) and owner_limit >= 0:
                request_limit = owner_limit
        result = await finalizer.finalize_ready_candles(now=now, request_limit=request_limit)
        if not result.finalized:
            return
        completed: dict[tuple[str, str], list[Any]] = {}
        for candle in result.finalized:
            completed.setdefault((candle.product_id, candle.timeframe), []).append(candle)
        await self.candle_pipeline.apply_backfill(
            {key: tuple(candles) for key, candles in completed.items()},
            recorded_at=now,
            repair_fences={},
        )
        await self.handle_published_candles(
            result.finalized,
            published_at=now,
            canonical_pairs=result.comparisons,
        )

    async def handle_published_candles(
        self,
        published: tuple[Any, ...],
        *,
        published_at: datetime,
        canonical_pairs: tuple[tuple[Any, Any], ...] = (),
        provisional: tuple[Any, ...] = (),
    ) -> None:
        acceptance_active = self.requirement_loader is None or bool(self._requirements)
        provisional_keys = {
            (candle.product_id, candle.timeframe, candle.start)
            for candle in provisional
        }
        if self.acceptance_tracker is not None and acceptance_active and provisional:
            self.acceptance_tracker.record_candles(provisional, published_at=published_at)
            self._previewed_acceptance_keys.update(provisional_keys)
        await self._apply_parity_invalidations(
            acceptance_active=acceptance_active,
            observed_at=published_at,
        )
        finalizer = self.canonical_close_finalizer
        if published and not canonical_pairs and finalizer is not None:
            finalizer.queue_canonical_closes(published, queued_at=published_at)
            remaining = tuple(
                candle for candle in published
                if (candle.product_id, candle.timeframe, candle.start) not in self._previewed_acceptance_keys
            )
            self._previewed_acceptance_keys.difference_update(
                (candle.product_id, candle.timeframe, candle.start) for candle in published
            )
            if self.acceptance_tracker is not None and acceptance_active and remaining:
                self.acceptance_tracker.record_candles(remaining, published_at=published_at)
            return
        if self.parity_service is not None:
            if canonical_pairs:
                self.parity_service.record_canonical_pairs(canonical_pairs, compared_at=published_at)
            elif published:
                self.parity_service.enqueue_candles(published)
        queue_shadow_closes(self.shadow_close_capture_writer, published)
        if self.acceptance_tracker is not None and acceptance_active and published and not canonical_pairs:
            unrecorded = tuple(
                candle for candle in published
                if (candle.product_id, candle.timeframe, candle.start) not in self._previewed_acceptance_keys
            )
            self._previewed_acceptance_keys.difference_update(
                (candle.product_id, candle.timeframe, candle.start) for candle in published
            )
            if unrecorded:
                self.acceptance_tracker.record_candles(unrecorded, published_at=published_at)

    async def _drain_pipeline_provisional_closes(self) -> tuple[Any, ...]:
        drain = getattr(self.candle_pipeline, "drain_provisional_closes", None)
        if not callable(drain):
            return ()
        provisional = drain()
        if inspect.isawaitable(provisional):
            provisional = await provisional
        return provisional if isinstance(provisional, tuple) else ()

    async def _apply_parity_invalidations(
        self,
        *,
        acceptance_active: bool,
        observed_at: datetime,
    ) -> None:
        if self.parity_service is None:
            return
        invalidations = await self.candle_pipeline.drain_parity_invalidations()
        if not invalidations:
            return
        invalidated = self.parity_service.invalidate_candles(invalidations)
        if not invalidated:
            return
        if (
            self.acceptance_tracker is not None
            and acceptance_active
            and self.acceptance_tracker.evidence_started_at is not None
        ):
            self.acceptance_tracker.configure_series(
                self._requirements,
                started_at=observed_at,
                reset_reason="late_repair",
            )
        self.parity_service.reset_evidence(observed_at)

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
                if self.rest_budget is not None:
                    self._rebalance_rest_budget()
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

    def _ensure_product_plan(self, product_ids: Iterable[str]) -> None:
        missing = set(product_ids) - set(self._product_plan.logical_products)
        if not missing:
            return
        mappings = set(self._product_plan.logical_to_transport)
        mappings.update(
            (product_id, self._pinned_product_transports.get(product_id, product_id))
            for product_id in missing
        )
        logical_to_transport = tuple(sorted(mappings))
        self._product_plan = ProductSubscriptionPlan(
            tuple(product_id for product_id, _transport in logical_to_transport),
            logical_to_transport,
        )
        self._configure_product_transports()

    async def reconcile_subscriptions(
        self,
        *,
        eligible_products: tuple[str, ...] | None = None,
    ) -> bool:
        async with self._reconcile_lock:
            products = (
                self._desired_eligible_products if self._product_universe else self._eligible_products
            ) if eligible_products is None else eligible_products
            return await self._reconcile_subscriptions_locked(products)

    async def _reconcile_subscriptions_locked(self, products: tuple[str, ...]) -> bool:
        if self.requirement_loader is None:
            return False
        if not products and not self._product_universe:
            return False
        self._ensure_product_plan(products)
        updated = await self.requirement_loader.load_subscription_index(products)
        if self.config.acceptance_routes:
            updated = updated.for_routes(self.config.acceptance_routes)
        if updated.route_count > DEFAULT_MAX_SHADOW_ROUTES:
            raise RuntimeError("Coinbase stream subscription routes exceed bounded capacity")
        changed = updated.subscriptions != self.subscription_index.subscriptions
        if changed:
            required_products = {product_id for product_id, _timeframe in updated.requirements}
            status_watch_products = self._disabled_products & set(self._product_universe)
            transport_products = required_products | status_watch_products
            planned_shards = assign_logical_products_to_shards(
                self._product_plan,
                transport_products,
                self._shard_products,
            )
            longest_plan = max(
                len(build_subscription_messages(
                    self._product_plan.transport_products(shard),
                    self.config.subscribe_chunk_size,
                ))
                for shard in planned_shards.values() if shard
            ) if any(planned_shards.values()) else 1
            subscription_seconds = (longest_plan - 1) * self.config.subscribe_delay_seconds
            if subscription_seconds > 5:
                raise RuntimeError("Coinbase stream subscription plan exceeds the five-second reconnect window")
            requirements_changed = updated.requirements != self.subscription_index.requirements
            acceptance_requirements = self._acceptance_requirements_for(
                updated,
                updated.requirements if requirements_changed else self._requirements,
            )
            if requirements_changed:
                previous_products = {product_id for product_id, _timeframe in self._requirements}
                requirements = await self.candle_pipeline.replace_requirements(updated.requirements)
                acceptance_requirements = self._acceptance_requirements_for(updated, requirements)
                series_changed = set(requirements) != set(self._requirements)
                required_products = {product_id for product_id, _timeframe in requirements}
                added_products = tuple(sorted(required_products - previous_products))
                added_series = tuple(
                    (product_id, timeframe, True)
                    for product_id, timeframe in requirements
                    if (product_id, timeframe) not in self._requirements
                )
                if self.parity_service is not None:
                    # Cohort changes preserve parity evidence; added series stay quarantined until independently proven.
                    self.parity_service.retain_series(acceptance_requirements)
                    if added_series:
                        acceptance_added_series = tuple(
                            series for series in added_series if series[:2] in acceptance_requirements
                        )
                        if acceptance_added_series:
                            await self.candle_pipeline.apply_parity_quarantine(acceptance_added_series)
                if added_products:
                    await self.candle_pipeline.begin_observation(
                        added_products,
                        observed_at=datetime.now(timezone.utc),
                    )
                if series_changed:
                    logger.info(
                        "Stream requirement cohort changed: %d series (+%d)", len(requirements), len(added_series),
                    )
                    if self.acceptance_tracker is not None:
                        if acceptance_requirements:
                            self.acceptance_tracker.retain_series(
                                acceptance_requirements, observed_at=datetime.now(timezone.utc),
                            )
                        else:
                            self.acceptance_tracker.clear_series()
                self._requirements = requirements
                self._acceptance_requirements = acceptance_requirements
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
        self._configure_product_transports()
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

    async def _subscribe_missing_products(self) -> None:
        required_products = {product_id for product_id, _timeframe in self._requirements}
        status_watch_products = self._disabled_products & set(self._product_universe)
        transport_products = required_products | status_watch_products
        self._ensure_product_plan(transport_products)
        planned_shards = assign_logical_products_to_shards(
            self._product_plan,
            transport_products,
            self._shard_products,
        )
        for shard_id, planned in planned_shards.items():
            if planned != self._shard_products[shard_id]:
                self._shard_products[shard_id] = planned
                for source_id in range(self.config.market_trade_sources):
                    self._source_update_events[(shard_id, source_id)].set()
        self.health.retain_products(tuple(sorted(required_products)))
        self.health.register_products(tuple(sorted(required_products)))

        await apply_source_subscription_deltas(
            shard_products=self._shard_products,
            source_count=self.config.market_trade_sources,
            socket_products=self._socket_products,
            source_logical_products=self._source_logical_products,
            source_live_trade_products=self._source_live_trade_products,
            product_plan=self._product_plan,
            active_websockets=self._active_websockets,
            source_locks=self._source_locks,
            health=self.health,
            chunk_size=self.config.subscribe_chunk_size,
            delay_seconds=self.config.subscribe_delay_seconds,
            sleep=self.sleep,
            websocket_jwt_provider=self.websocket_jwt_provider,
        )

    async def _run_shard(self, shard_id: int, products: tuple[str, ...] | None = None, *, source_id: int = 0) -> None:
        source_key = (shard_id, source_id)
        channels = None if source_id == 0 and shard_id == 0 else ("market_trades",)
        async with self._reconcile_lock:
            if products:
                self._shard_products[shard_id].update(products)
            self._ensure_product_plan(self._shard_products[shard_id])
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
                        transport_products = self._product_plan.transport_products(connected_products)
                        jwt = await self.websocket_jwt_provider() if self.websocket_jwt_provider is not None else None
                        messages = build_subscription_messages(
                            transport_products,
                            self.config.subscribe_chunk_size,
                            jwt=jwt,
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
                        self._socket_products[source_key] = set(transport_products)
                        self._source_logical_products[source_key] = set(connected_products)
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
                        message = self._product_plan.expand_message(
                            message,
                            allowed_products=self._source_logical_products[source_key],
                        )
                        received_at = datetime.now(timezone.utc)
                        message = normalize_current_snapshot_trades(message, observed_at=received_at)
                        await self.quarantine_uncovered_snapshot_buckets(
                            message,
                            source_key=source_key,
                            observed_at=received_at,
                        )
                        self.record_live_trade_observations(message, source_key)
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
                        source_gap_products = self.update_source_trade_observations(message, source_key)
                        if source_gap_products:
                            logger.warning(
                                "Coinbase stream shard %s source %s observed incomplete Exchange trade IDs for %s",
                                shard_id,
                                source_id,
                                ", ".join(source_gap_products),
                            )
                            desired_products = set(self._desired_eligible_products)
                            subscribed_products = tuple(sorted(self._shard_products[shard_id] & desired_products))
                            await self.recover_source_trade_gaps(
                                source_key=source_key,
                                product_ids=source_gap_products,
                                received_at=received_at,
                                source_published_at=message.published_at,
                                subscribed_products=subscribed_products,
                            )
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
                        await self.handle_published_candles(
                            published,
                            published_at=received_at,
                            provisional=await self._drain_pipeline_provisional_closes(),
                        )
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
                    self._source_logical_products[source_key].clear()
                    self._source_live_trade_products[source_key].clear()
                    self._source_last_trade_ids[source_key].clear()
                    self._source_trade_gap_targets[source_key].clear()
                    self._snapshot_quarantine_buckets = {
                        bucket for bucket in self._snapshot_quarantine_buckets if bucket[0] != source_key
                    }
                    self._failed_source_trade_gaps = {
                        key for key in self._failed_source_trade_gaps if key[0] != source_key
                    }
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
                        if self.acceptance_tracker is not None:
                            self.acceptance_tracker.begin_reconnect_recovery(
                                lost_products,
                                observed_at=datetime.now(timezone.utc),
                            )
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
                        generation_before = self.acceptance_tracker.window_started_at
                        evidence_before = self.acceptance_tracker.evidence_started_at
                        degraded, warming, restart_recovery = await self.candle_pipeline.get_acceptance_state()
                        self.acceptance_tracker.observe(
                            degraded_series=degraded,
                            warming_series=warming,
                            restart_recovery=restart_recovery,
                            now=checked_at,
                        )
                        # Only a genuine discontinuity (e.g. continuity gap) changes the
                        # window generation now; ordinary warming/restart pauses must not.
                        genuinely_reset = self.acceptance_tracker.window_started_at != generation_before
                        initial_evidence_ready = (
                            evidence_before is None
                            and self.acceptance_tracker.evidence_started_at is not None
                        )
                        if genuinely_reset and self.parity_service is not None:
                            self.parity_service.reset_evidence(self.acceptance_tracker.window_started_at)
                        elif initial_evidence_ready and self.parity_service is not None:
                            self.parity_service.reset_evidence(self.acceptance_tracker.evidence_started_at)
                        if genuinely_reset:
                            self._pending_reconnect_recoveries.clear()
                            self._live_shard_generations.clear()
                        else:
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
                        evidence_started_at = (
                            self.acceptance_tracker.window_started_at
                            if self.acceptance_tracker is not None
                            and self.acceptance_tracker.evidence_started_at is not None
                            else None
                        )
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
                self._record_candle_health()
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
            recovered_at = checked_at or datetime.now(timezone.utc)
            self.acceptance_tracker.record_reconnect_recovery(
                self._shard_products[shard_id],
                observed_at=recovered_at,
            )
            active = self._active_recovery_exercise
            if active is not None and active.get("shard_id") == shard_id:
                self._pending_recovery_exercise_completion = {
                    **active,
                    "status": "completed",
                    "completed_at": recovered_at.isoformat(),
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
