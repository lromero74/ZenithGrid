"""Shadow-only Coinbase WebSocket supervisor with bounded reconnect behavior."""

import asyncio
import inspect
import logging
import random
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any

import websockets

from app.coinbase_api.public_market_data import list_products
from app.market_stream.acceptance import StreamAcceptanceTracker
from app.market_stream.candle_builder import ONE_MINUTE_SECONDS, OneMinuteCandleBuilder
from app.market_stream.close_capture import ShadowCloseCaptureWriter, queue_shadow_closes
from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_LOOKBACK,
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
    CanonicalCloseFinalizer,
)
from app.market_stream.coinbase_protocol import ParsedProtocolMessage
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.connection import (
    ProductSubscriptionPlan,
    assign_logical_products_to_shards,
    build_product_subscription_plan,
    build_subscription_messages,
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
    STREAM_RECOVERY_EXERCISE_CHANNEL,
    RecoveryExerciseCommand,
    recovery_exercise_authority_matches,
)
from app.market_stream.requirements import StreamRequirementLoader
from app.market_stream.rest_budget import (
    STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE,
    STREAM_REPLAY_REQUESTS_PER_MINUTE,
    StreamRestRequestBudget,
)
from app.market_stream.subscriptions import DEFAULT_MAX_SHADOW_ROUTES, StreamSubscriptionIndex
from app.market_stream.supervisor_runtime import StreamSupervisorRuntimeMixin


logger = logging.getLogger(__name__)

SHUTDOWN_HEALTH_TIMEOUT_SECONDS = 2.0
CLOSE_SWEEP_INTERVAL_SECONDS = 0.1
CANONICAL_RAW_CLOSE_SETTLE_SECONDS = 3.5


class CoinbaseStreamSupervisor(StreamSupervisorRuntimeMixin, ProductUniverseCoordinatorMixin):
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
        canonical_backfill: BoundedCandleBackfill | None = None,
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
        self.canonical_backfill = canonical_backfill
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
            self.rest_budget,
            self.candle_pipeline,
            self._repair_not_before,
            at=at,
            restart_recovery_pending=(
                self.acceptance_tracker.restart_recovery_pending
                if self.acceptance_tracker is not None
                else False
            ),
        )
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
        self._source_first_live_trade_buckets = {
            source_key: {}
            for source_key in self._socket_products
        }
        self._startup_first_live_products: set[str] = set()
        self._startup_quarantined_acceptance_buckets: set[tuple[str, int]] = set()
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
        self._initial_evidence_restart_backlog_sealed = False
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
        self.canonical_close_finalizer = (
            CanonicalCloseFinalizer(
                canonical_backfill or parity_service.canonical_reference_backfill,
                settle_delay_seconds=CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
                max_requests_per_minute=config.canonical_close_requests_per_minute,
            )
            if backfill is not None and (canonical_backfill is not None or parity_service is not None)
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
            if self._has_confirmed_alternate_source(trade.product_id, source_key, bucket_start):
                continue
            self._snapshot_quarantine_buckets.add(snapshot_key)
            snapshots_by_bucket.setdefault(bucket_start, set()).add(trade.product_id)
        for bucket_start, product_ids in sorted(snapshots_by_bucket.items()):
            await self.candle_pipeline.quarantine_buckets(
                {(product_id, bucket_start) for product_id in product_ids},
            )

    async def quarantine_startup_first_live_buckets(
        self,
        message: ParsedProtocolMessage,
        *,
        source_key: tuple[int, int],
        observed_at: datetime,
    ) -> set[tuple[str, int]]:
        """Exclude a startup source's first partial live minute from raw candle evidence."""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("startup live observation time must be timezone-aware")
        first_live_buckets = self._source_first_live_trade_buckets[source_key]
        first_live_products = {
            trade.product_id
            for trade in message.trades
            if (
                not trade.snapshot
                and trade.product_id in self._startup_first_live_products
                and trade.product_id not in first_live_buckets
            )
        }
        buckets = {
            (trade.product_id, int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS)
            for trade in message.trades
            if (
                not trade.snapshot
                and trade.product_id in first_live_products
                and not self._has_confirmed_alternate_source(
                    trade.product_id,
                    source_key,
                    int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS,
                )
            )
        }
        self._startup_first_live_products.difference_update(first_live_products)
        if not buckets:
            return set()
        self._startup_quarantined_acceptance_buckets.update(buckets)
        await self.candle_pipeline.quarantine_buckets(
            buckets,
            restart=True,
        )
        if self.acceptance_tracker is not None:
            self.acceptance_tracker.record_initial_restart_buckets(
                tuple(
                    (product_id, "ONE_MINUTE", bucket_start)
                    for product_id, bucket_start in buckets
                )
            )
        return buckets

    def _has_confirmed_alternate_source(
        self,
        product_id: str,
        source_key: tuple[int, int],
        bucket_start: int,
    ) -> bool:
        for candidate_key, products in self._source_logical_products.items():
            is_active_alternate = candidate_key != source_key and candidate_key in self._active_websockets
            if not is_active_alternate or product_id not in products:
                continue
            first_live_bucket = self._source_first_live_trade_buckets[candidate_key].get(product_id)
            if first_live_bucket is not None and first_live_bucket < bucket_start:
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
        first_live_buckets = self._source_first_live_trade_buckets[source_key]
        for trade in message.trades:
            if trade.snapshot:
                continue
            bucket_start = int(trade.event_time.timestamp() // ONE_MINUTE_SECONDS) * ONE_MINUTE_SECONDS
            first_live_buckets.setdefault(trade.product_id, bucket_start)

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
            canonical_capacity = self.config.canonical_close_requests_per_minute - (
                STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE
                + STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE
                + STREAM_REPLAY_REQUESTS_PER_MINUTE
            )
            if self.config.execution_enabled and len(required_products) > canonical_capacity:
                raise RuntimeError(
                    "stream execution canonical close capacity is below the eligible product universe"
                )
            products = tuple(product_id for product_id in products if product_id in required_products)
        acceptance_started_at = datetime.now(timezone.utc)
        fresh_evidence_generation = await restore_evidence_cohort(
            acceptance_tracker=self.acceptance_tracker,
            parity_service=self.parity_service,
            redis=self.redis,
            requirements=self._acceptance_requirements,
            candle_pipeline=self.candle_pipeline,
            started_at=acceptance_started_at,
            logger=logger,
        )

        self.health.register_products(products)
        self._startup_first_live_products = set(products)
        started_at = datetime.now(timezone.utc)
        await self.candle_pipeline.restore(products, started_at=started_at)
        self._initial_evidence_restart_backlog_sealed = not fresh_evidence_generation
        if self.backfill is not None and self._requirements:
            if self.rest_budget is not None:
                self._rebalance_rest_budget(at=started_at)
            repair_end = int(started_at.timestamp() // 60) * 60
            startup_gaps = self.candle_pipeline.get_gap_requirements()
            if startup_gaps:
                repair_fences = self.candle_pipeline.get_repair_fences(startup_gaps)
                gap_windows = self.candle_pipeline.get_repair_gap_windows(startup_gaps)
                repaired = await self.backfill.backfill_requirements(
                    startup_gaps,
                    end=repair_end, gap_windows=gap_windows,
                    priority_keys=set(gap_windows),
                )
                await self.candle_pipeline.apply_backfill(
                    repaired.completed,
                    recorded_at=datetime.fromtimestamp(repair_end, tz=timezone.utc),
                    repair_fences=repair_fences,
                    repair_windows=repaired.coverage_windows,
                    authoritative_empty_starts=repaired.authoritative_empty_starts,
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
        requirements = (
            subscription_index.requirements_for_routes(self.config.acceptance_routes)
            if self.config.acceptance_routes
            else stream_requirements
        )
        if self.config.acceptance_routes and not set(requirements).issubset(stream_requirements):
            raise RuntimeError("stream acceptance route requirements are not subscribed")
        return {
            key: CANONICAL_CLOSE_LOOKBACK
            for key in requirements
            if key[1] == "ONE_MINUTE"
        }

    async def capture_initial_evidence_restart_backlog(
        self,
        restart_recovery: tuple[dict[tuple[str, str], frozenset[int]], bool] | None = None,
    ) -> None:
        """Collect exact startup restart buckets and seal after they materialize."""
        if (
            self._initial_evidence_restart_backlog_sealed
            or self.acceptance_tracker is None
            or not self._acceptance_requirements
        ):
            return
        if restart_recovery is None:
            restart_recovery = await self.candle_pipeline.get_restart_quarantine_state_for(
                self._acceptance_requirements,
            )
        self.acceptance_tracker.set_initial_restart_backlog(restart_recovery)
        expected_sources = {
            (shard_id, source_id)
            for shard_id, products in self._shard_products.items()
            if products
            for source_id in range(self.config.market_trade_sources)
        }
        restart_quarantine_pending = restart_recovery[1]
        if expected_sources.issubset(self._active_websockets) and not restart_quarantine_pending:
            self.acceptance_tracker.seal_initial_restart_backlog()
            self._initial_evidence_restart_backlog_sealed = True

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
            owner_limit = self.rest_budget.snapshot().get("owner_limits", {}).get("canonical")
            if isinstance(owner_limit, int) and not isinstance(owner_limit, bool) and owner_limit >= 0:
                request_limit = owner_limit
        result = await finalizer.finalize_ready_candles(now=now, request_limit=request_limit)
        acceptance_active = self.requirement_loader is None or bool(self._requirements)
        if (
            self.acceptance_tracker is not None
            and acceptance_active
            and (
                self.acceptance_tracker.evidence_started_at is not None
                or self.acceptance_tracker.has_pending_restart_boundary
            )
        ):
            self.acceptance_tracker.record_canonical_closes(
                result.finalized,
                skipped=result.skipped,
                published_at=now,
                accrue_evidence=self.acceptance_tracker.evidence_started_at is not None,
            )
        if not result.finalized:
            return
        completed: dict[tuple[str, str], list[Any]] = {}
        for candle in result.finalized:
            completed.setdefault((candle.product_id, candle.timeframe), []).append(candle)
        published = await self.candle_pipeline.apply_canonical_backfill(
            {key: tuple(candles) for key, candles in completed.items()},
            recorded_at=now,
        )
        await self.handle_published_candles(
            published,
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
            live_gap_keys = attempted_live_keys = active_recovery_gap_keys = set()
            backfill_started = backfill_returned = False
            try:
                pending = self.candle_pipeline.get_repair_requirements(now=checked_at)
                get_gaps = self.candle_pipeline.get_gap_requirements
                gap_keys = set(get_gaps()) & set(pending) if pending else set()
                restart_gap_keys = set(get_gaps(restart_only=True)) & gap_keys if gap_keys else set()
                live_gap_keys = gap_keys - restart_gap_keys
                restart_recovery_pending = bool(
                    self.acceptance_tracker is not None
                    and self.acceptance_tracker.restart_recovery_pending
                )
                active_recovery_gap_keys = (
                    live_gap_keys | restart_gap_keys if restart_recovery_pending else live_gap_keys
                )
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
                    prior_candles = self.candle_pipeline.get_restart_repair_prior_candles(
                        restart_gap_keys,
                    )
                    backfill_started = True
                    result = await self.backfill.backfill_requirements(
                        pending, end=repair_end, gap_windows=gap_windows,
                        prior_candles=prior_candles,
                        priority_keys=restart_gap_keys if restart_recovery_pending else live_gap_keys,
                        secondary_priority_keys=live_gap_keys if restart_recovery_pending else restart_gap_keys,
                        request_limit=request_limit,
                    )
                    backfill_returned = True
                    attempted_live_keys = live_gap_keys & (set(result.completed) | set(result.errors))
                    degraded_after_apply = await self.candle_pipeline.apply_backfill(
                        result.completed,
                        recorded_at=datetime.fromtimestamp(repair_end, tz=timezone.utc),
                        repair_fences=repair_fences,
                        repair_windows=result.coverage_windows,
                        authoritative_empty_starts=result.authoritative_empty_starts,
                    )
                    log_repair_result(result, logger=logger)
                    update_repair_backoff(
                        set(result.completed) | set(result.errors), degraded_after_apply,
                        failures=self._repair_failures, not_before=self._repair_not_before,
                        interval_seconds=self.config.repair_interval_seconds,
                        checked_at=checked_at,
                        live_gap_keys=active_recovery_gap_keys | (gap_keys & set(result.completed)),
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
                    live_gap_keys=active_recovery_gap_keys,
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
