"""Shadow-only Coinbase WebSocket supervisor with bounded reconnect behavior."""

import asyncio
import inspect
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import websockets

from app.coinbase_api.public_market_data import list_products
from app.market_stream.requirements_publication import publish_stream_requirements
from app.market_stream.acceptance import StreamAcceptanceTracker
from app.market_stream.candle_builder import OneMinuteCandleBuilder
from app.market_stream.candle_store import CandleStore
from app.market_stream.models import ProductStreamState
from app.market_stream.checkpoint import CandleCheckpointStore
from app.market_stream.close_capture import ShadowCloseCaptureWriter, queue_shadow_closes
from app.market_stream.close_finalizer import (
    CANONICAL_CLOSE_LOOKBACK,
    CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
    CanonicalCloseFinalization,
    CanonicalCloseFinalizer,
    merge_canonical_finalizations,
)
from app.market_stream.config import StreamMarketDataConfig, resolve_stream_rest_profile
from app.market_stream.external_source import ExternalSourceConfig, ExternalSourceConsumer
from app.market_stream.connection import (
    ProductSubscriptionPlan,
    assign_logical_products_to_shards,
    build_product_subscription_plan,
    build_subscription_messages,
    shard_logical_products,
)
from app.market_stream.evidence_cohort import restore_evidence_cohort
from app.market_stream.exchange_trade_replay import ExchangeTradeReplay
from app.market_stream.health import StreamHealthTracker, pipeline_history_telemetry
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.parity import CandleParityService
from app.market_stream.pipeline import StreamCandlePipeline
from app.market_stream.product_universe import ProductUniverseCoordinatorMixin
from app.market_stream.repair_coordination import (
    LiveRepairTelemetry, StreamCandleRepairMixin, log_repair_result, publish_parity_forever,
)
from app.market_stream.repair_coordination import (
    PARKED_EXEMPT, DelistedProductQuarantine, dead_product_tracker, fillability_verdict,
    rebalance_rest_budget, stuck_live_gaps,
    update_repair_backoff,
)
from app.market_stream.recovery_exercise import (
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
from app.market_stream.supervisor_subscriptions import StreamSubscriptionListenerMixin
from app.market_stream.supervisor_trade_gaps import StreamTradeGapMixin
from app.market_stream.warmup import WarmupProgressTracker, confirmable_contiguous_count
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)

SHUTDOWN_HEALTH_TIMEOUT_SECONDS = 2.0
CLOSE_SWEEP_INTERVAL_SECONDS = 0.4
CANONICAL_FINALIZER_POLL_INTERVAL_SECONDS = 0.1
# Quiet minutes are confirmed by REST after the publication grace plus a
# finalizer pass; until then a hole is pending, not missing (warmup display).
WARMUP_CONFIRMATION_WINDOW_SECONDS = CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS + 120
CANONICAL_RAW_CLOSE_SETTLE_SECONDS = 3.5
# Concurrent background trade replays. The replay does bounded REST fetches
# that must never run inline in the websocket receive loop: one slow budget
# wait holds pongs past the ping timeout and drops every shard. Excess demand
# queues as tasks; the loop itself never waits.
MAX_CONCURRENT_TRADE_REPLAYS = 4


class CoinbaseStreamSupervisor(
    StreamSubscriptionListenerMixin, StreamSupervisorRuntimeMixin, ProductUniverseCoordinatorMixin,
    StreamCandleRepairMixin, StreamTradeGapMixin,
):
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
        history_session_factory: Callable[[], Any] | None = None,
        external_source: ExternalSourceConfig | None = None,
    ) -> None:
        if (requirement_loader is None) != (backfill is None):
            raise ValueError("stream requirement loader and backfill coordinator must be configured together")
        if config.shadow_evaluation_enabled != (shadow_evaluation_factory is not None):
            raise ValueError("stream shadow evaluation flag and coordinator factory must match")
        execution_components_ready = execution_evaluation_factory is not None and route_ownership_controller is not None
        if config.execution_enabled != execution_components_ready:
            raise ValueError("stream execution flag, coordinator, and ownership controller must match")
        if (
            getattr(config, "shared_rest_budget_enabled", False) is True
            and (rest_budget is None or rest_budget.shared_coordinator is None)
        ):
            raise ValueError("shared stream REST budgeting requires the Redis coordinator")
        self.config = config
        self.redis = redis
        self.product_loader = product_loader
        self.connect = connect
        self.sleep = sleep
        self.wait_for = wait_for
        self.jitter, self.monotonic = jitter, monotonic
        self.websocket_jwt_provider = websocket_jwt_provider
        self.history_session_factory = history_session_factory
        self.candle_pipeline = candle_pipeline or StreamCandlePipeline(
            redis=redis,
            allowed_lateness_seconds=config.allowed_lateness_seconds,
            close_settle_delay_seconds=CANONICAL_RAW_CLOSE_SETTLE_SECONDS,
            checkpoint_store=(
                None if external_source is None
                else CandleCheckpointStore(redis, namespace=external_source.namespace, read_only=True)
            ),
            native_canonical_enabled=getattr(config, "native_canonical_enabled", False) is True,
        )
        self._external: ExternalSourceConsumer | None = (
            None if external_source is None else ExternalSourceConsumer(
                external_source,
                redis=redis,
                pipeline=self.candle_pipeline,
                on_candles=lambda candles: queue_shadow_closes(self.shadow_close_capture_writer, candles),
            )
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
        self._repair_quiet_keys: set[tuple[str, str]] = set()
        # Listed series REST proved have nothing older than their first candle (young listings).
        self._repair_young_keys: set[tuple[str, str]] = set()
        # 200-verified empty buckets per series (repair verdicts): the warmup
        # row counts them as covered so thin pairs can complete. Read only
        # when computing warmup rows; never parks, never gates evaluation.
        self._warmup_verified_empty: dict[tuple[str, str], frozenset[int]] = {}
        self._live_gap_unhealed: dict[tuple[str, str], int] = {}
        # P1d: consecutive-404 confirmation per product (stream-global
        # exchange truth, like the listing). Feeds from the repair loop AND
        # the high-rate price path (round 3 shares this instance); read when
        # computing parked_exempt for warmup.
        self._dead_tracker = dead_product_tracker
        self._delisted_quarantine = DelistedProductQuarantine()
        self.repair_telemetry = LiveRepairTelemetry(logger=logger)
        rest_profile = resolve_stream_rest_profile(getattr(self.config, "rest_profile", "conservative"))
        self._rebalance_rest_budget = lambda *, at=None: rebalance_rest_budget(
            self.rest_budget,
            self.candle_pipeline,
            self._repair_not_before,
            at=at,
            stuck_live_gap_keys=stuck_live_gaps(self._live_gap_unhealed),
            restart_recovery_pending=(
                self.acceptance_tracker.restart_recovery_pending
                if self.acceptance_tracker is not None
                else False
            ),
            recovery_exercise_pending=self._active_recovery_exercise is not None,
            canonical_product_count=len({
                self._pinned_product_transports.get(product_id, product_id)
                for product_id, _timeframe in self._requirements
            }),
            warmup_boost_enabled=rest_profile.warmup_boost_enabled,
            warmup_canonical_reserve_per_minute=rest_profile.warmup_canonical_reserve_per_minute,
        )
        self._parity_ticks = 0
        self._acceptance_ticks = 0
        self.shadow_evaluation_telemetry_failures = 0
        self._pending_reconnect_recoveries: set[int] = set()
        self._active_recovery_exercise: dict[str, Any] | None = None
        self._active_recovery_exercise_disconnected_sources: set[tuple[int, int]] = set()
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
        self._replay_tasks: set[asyncio.Task[None]] = set()
        self._replay_semaphore = asyncio.Semaphore(MAX_CONCURRENT_TRADE_REPLAYS)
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
        self.warmup_tracker = WarmupProgressTracker()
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
                native_canonical_enabled=getattr(config, "native_canonical_enabled", False) is True,
            )
            if backfill is not None and (canonical_backfill is not None or parity_service is not None)
            and external_source is None  # external mode: no REST finalization
            else None
        )
        self._task: asyncio.Task | None = None

    async def start(self) -> bool:
        if not self.config.enabled:
            return False
        if not self.config.shadow_mode and not self.config.execution_enabled:
            raise RuntimeError("Coinbase stream supervisor requires shadow or exact-canary execution mode")
        if self._task is not None and not self._task.done():
            return True
        if self.rest_budget is not None and self.rest_budget.shared_coordinator is not None:
            await self.rest_budget.shared_coordinator.reserve_request()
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
            self.subscription_index = self._scope_loaded_subscription_index(self.subscription_index)
            if self.subscription_index.route_count > DEFAULT_MAX_SHADOW_ROUTES:
                raise RuntimeError("Coinbase stream subscription routes exceed bounded capacity")
            requirements = self.subscription_index.requirements
            self._requirements = self.candle_pipeline.configure_requirements(requirements)
            await publish_stream_requirements(self.redis, self._requirements)
            self._acceptance_requirements = self._acceptance_requirements_for(
                self.subscription_index,
                self._requirements,
            )
            required_products = {product_id for product_id, _timeframe in self._requirements}
            self._validate_execution_capacity(requirements)
            products = tuple(product_id for product_id in products if product_id in required_products)
        if self._external is not None:
            return await self._start_external(products)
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
        if self.history_session_factory is not None:
            self.candle_pipeline.configure_history_persistence(self.history_session_factory)
            # The single history writer task runs on the trader only: the
            # factory above is set solely by the trader-role lifecycle, and
            # start_history_flusher itself no-ops without one (web safe).
            self.candle_pipeline.start_history_flusher()
        await self.candle_pipeline.restore(products, started_at=started_at)
        if self.canonical_close_finalizer is not None:
            self.canonical_close_finalizer.seed_canonical_priors(
                self.candle_pipeline.latest_one_minute_closes(products)
            )
            if getattr(self.config, "native_canonical_enabled", False) is True:
                self.canonical_close_finalizer.seed_canonical_priors(
                    self.candle_pipeline.latest_native_closes(products)
                )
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
                for key, starts in repaired.authoritative_empty_starts.items():
                    self._warmup_verified_empty[key] = self._warmup_verified_empty.get(key, frozenset()) | starts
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
        await self._start_evaluation_components()
        self._task = asyncio.create_task(self._run_guarded(), name="coinbase-market-stream")
        self._task.add_done_callback(self._observe_task)
        logger.info("Coinbase shadow stream starting: products=%s shards=%s", len(products), len(shards))
        return True

    async def _start_evaluation_components(self) -> None:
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

    async def _start_external(self, products: tuple[str, ...]) -> bool:
        """External source: restore from the producer histories, then follow its feed.

        No websocket ingest, history/checkpoint writers, repair, finalizer or
        REST backfill is started: the producer is the only writer.
        """
        self.health.register_products(products)
        started_at = datetime.now(timezone.utc)
        restored = await self._external.start(products, started_at=started_at)
        await self._start_evaluation_components()
        self._task = asyncio.create_task(self._run_guarded(), name="coinbase-market-stream")
        self._task.add_done_callback(self._observe_task)
        logger.info("External market stream following %s: products=%s restored=%s",
                    self._external.config.stream_key, len(products), restored)
        return True

    def _scope_loaded_subscription_index(
        self,
        subscription_index: StreamSubscriptionIndex,
    ) -> StreamSubscriptionIndex:
        """Keep acceptance and live-canary cohorts from expanding to every active bot."""
        if self.config.acceptance_routes:
            return subscription_index.for_routes(self.config.acceptance_routes)
        if self.config.execution_enabled:
            return StreamSubscriptionIndex(
                subscription for subscription in subscription_index.subscriptions
                if subscription.execution_enabled_for(self.config)
            )
        return subscription_index

    def _validate_execution_capacity(self, requirements: dict[tuple[str, str], int]) -> None:
        """Apply the same public transport budget at startup and hot enrollment."""
        if not self.config.execution_enabled:
            return
        required_transports = {
            self._pinned_product_transports.get(product_id, product_id)
            for product_id, _timeframe in requirements
        }
        canonical_capacity = self.config.canonical_close_requests_per_minute - (
            STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE
            + STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE
            + STREAM_REPLAY_REQUESTS_PER_MINUTE
        )
        if len(required_transports) > canonical_capacity:
            raise RuntimeError("stream execution canonical close capacity is below the eligible product universe")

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
        initial_gap_baseline: set[tuple[str, str]] | None = None,
    ) -> None:
        """Collect bounded startup exclusions and seal after sockets are ready."""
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
        if initial_gap_baseline is None:
            initial_gap_baseline = await self.candle_pipeline.get_initial_evidence_gap_baseline_for(
                self._acceptance_requirements,
            )
        self.acceptance_tracker.set_initial_restart_backlog(restart_recovery)
        self.acceptance_tracker.set_initial_evidence_gap_baseline(initial_gap_baseline)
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
        if self._replay_tasks:
            for task in tuple(self._replay_tasks):
                task.cancel()
            await asyncio.gather(*self._replay_tasks, return_exceptions=True)
            self._replay_tasks.clear()
        self._record_candle_health()
        try:
            await self.wait_for(
                self.health.publish(self.redis, ttl_seconds=max(15, self.config.stale_after_seconds * 3)),
                timeout=SHUTDOWN_HEALTH_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning("Coinbase stream pre-shutdown health publish failed: %s", exc)
        await self.candle_pipeline.stop_checkpoint_writer()
        # Drain buffered history inside the named shutdown cap before the
        # final health publish reflects the drained state.
        await self.candle_pipeline.stop_history_flusher()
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
        store = getattr(self.candle_pipeline, "store", None)
        if isinstance(store, CandleStore):
            now = datetime.now(timezone.utc)
            # Parked series (stuck live gaps, proven-quiet backoffs) whose
            # product is missing from the cached exchange listing are
            # delisted: repair can never fill them, so they leave the
            # warmup denominator instead of holding the bar open.
            # P1d: confirmed-dead products force-include even when they never
            # entered parked (a subscribed dead pair reads as "listed", so
            # the verdict alone can never exempt it).
            parked = stuck_live_gaps(self._live_gap_unhealed) | self._repair_quiet_keys
            eligible = set(self._desired_eligible_products) | set(self._eligible_products)
            dead = getattr(self, "_dead_tracker", None)
            dead_keys = (
                {key for key in self._requirements if dead.confirmed(key[0])}
                if dead is not None else set()
            )
            exempt = {
                key for key in parked
                if key in self._requirements
                and fillability_verdict(key, eligible_products=eligible) == PARKED_EXEMPT
            } | dead_keys | (self._repair_young_keys & set(self._requirements))
            self.health.record_warmup(self.warmup_tracker.observe(
                (
                    self._warmup_row(
                        store, product_id, timeframe, lookback, now,
                        authoritative_empty_starts=self._warmup_verified_empty.get((product_id, timeframe)),
                    )
                    for (product_id, timeframe), lookback in self._requirements.items()
                ),
                now=now,
                parked_exempt=exempt,
            ))
        history_telemetry = pipeline_history_telemetry(self.candle_pipeline)
        if history_telemetry is not None:
            self.health.record_history_telemetry(history_telemetry)

    @staticmethod
    def _warmup_row(store: CandleStore, product_id: str, timeframe: str, lookback: int, now: datetime,
                    authoritative_empty_starts: frozenset[int] | None = None):
        """One warmup row; a quiet minute still awaiting REST confirmation is
        not counted as missing history (display only: evaluation gates are
        unchanged). Buckets gap_repair 200-verified as empty count as covered;
        they never park the series, they complete it."""
        held = store.contiguous_count(product_id, timeframe, lookback)
        state = store.get_health(product_id, timeframe).value
        if held < lookback and state == ProductStreamState.WARMING.value:
            bounds = store.bounds(product_id, timeframe)
            held = confirmable_contiguous_count(
                store.start_times(product_id, timeframe, limit=lookback),
                TIMEFRAME_MAP[timeframe], now_ts=now.timestamp(),
                window_seconds=WARMUP_CONFIRMATION_WINDOW_SECONDS,
                authoritative_empty_starts=authoritative_empty_starts,
                oldest_stored_start=bounds[0].start if bounds else None,
                count_limit=lookback,
            )
            if held >= lookback:
                state = ProductStreamState.HEALTHY.value
        return product_id, timeframe, lookback, held, state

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

    async def _run_external(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._external.run())
            tasks.create_task(self._publish_health())

    async def _run(self) -> None:
        if self._external is not None:
            return await self._run_external()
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
        """Fetch canonical references continuously; publish them from a separate task.

        Publication (rollups, store, parity, evaluation hand-off) can take far
        longer than the REST pacing, so it must not gate the next fetch pass or the
        owner's REST allowance goes unused. Results queue up and the publisher
        merges whatever accumulated into one publication pass.
        """
        backlog: list[tuple[datetime, CanonicalCloseFinalization]] = []
        wake = asyncio.Event()

        async def publisher() -> None:
            while True:
                await wake.wait()
                wake.clear()
                batch, backlog[:] = list(backlog), []
                if not batch:
                    continue
                merged = merge_canonical_finalizations(result for _now, result in batch)
                try:
                    await self._publish_canonical_closes(merged, now=batch[-1][0])
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Canonical stream close publication failed: %s", exc)

        publisher_task = asyncio.create_task(publisher())
        try:
            while True:
                await self.sleep(CANONICAL_FINALIZER_POLL_INTERVAL_SECONDS)
                try:
                    now = datetime.now(timezone.utc)
                    result = await self._fetch_canonical_closes(now=now)
                    if result is not None:
                        backlog.append((now, result))
                        wake.set()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Canonical stream close finalization failed: %s", exc)
        finally:
            publisher_task.cancel()
            await asyncio.gather(publisher_task, return_exceptions=True)

    async def finalize_canonical_closes(self, *, now: datetime) -> None:
        result = await self._fetch_canonical_closes(now=now)
        if result is not None:
            await self._publish_canonical_closes(result, now=now)

    async def _fetch_canonical_closes(self, *, now: datetime) -> CanonicalCloseFinalization | None:
        """REST stage: spend the canonical allowance and record telemetry/acceptance."""
        finalizer = self.canonical_close_finalizer
        if finalizer is None:
            return None
        if self.requirement_loader is not None:
            watermarks = self.candle_pipeline.get_close_watermarks()
            if inspect.isawaitable(watermarks):
                watermarks = await watermarks
            finalizer.queue_quiet_closes(
                {product for product, timeframe in self._requirements if timeframe == "ONE_MINUTE"},
                queued_at=now, close_watermarks=watermarks if isinstance(watermarks, dict) else {},
            )
        if getattr(self.config, "native_canonical_enabled", False) is True:
            # T-cutover2 seq1038: fetch each native slow series' own candle at
            # close. Queued after the quiet sweep so its entries survive it.
            snapshot = self.candle_pipeline.native_close_snapshot(
                {product for product, _timeframe in self._requirements}, now=now,
            )
            if inspect.isawaitable(snapshot):
                snapshot = await snapshot
            finalizer.queue_native_closes(snapshot, now=now)
        request_limit = None
        if self.rest_budget is not None:
            owner_limit = self.rest_budget.snapshot().get("owner_limits", {}).get("canonical")
            if isinstance(owner_limit, int) and not isinstance(owner_limit, bool) and owner_limit >= 0:
                request_limit = owner_limit
        result = await finalizer.finalize_ready_candles(now=now, request_limit=request_limit)
        self.health.record_canonical_finalizer(finalizer.finalization_telemetry(now=now))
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
        return result

    async def _publish_canonical_closes(self, result: CanonicalCloseFinalization, *, now: datetime) -> None:
        """Publication stage: parity, canonical rollups and evaluation hand-off."""
        if not result.finalized:
            return
        acceptance_active = self.requirement_loader is None or bool(self._requirements)
        if self.parity_service is not None:
            await self._apply_parity_invalidations(acceptance_active=acceptance_active, observed_at=now)
            paired = {
                (reference.product_id, reference.timeframe, reference.start)
                for _raw, reference in result.comparisons
            }
            self.parity_service.record_canonical_references(
                tuple(candle for candle in result.finalized
                      if (candle.product_id, candle.timeframe, candle.start) not in paired),
                compared_at=now,
            )
            await self.candle_pipeline.apply_parity_quarantine(self.parity_service.drain_quarantine_transitions())
        completed: dict[tuple[str, str], list[Any]] = {}
        for candle in result.finalized:
            completed.setdefault((candle.product_id, candle.timeframe), []).append(candle)
        one_minute_completed = {
            key: tuple(candles) for key, candles in completed.items() if key[1] == "ONE_MINUTE"
        }
        native_completed = {
            key: tuple(candles) for key, candles in completed.items() if key[1] != "ONE_MINUTE"
        }
        published: tuple[Any, ...] = ()
        if one_minute_completed:
            published += await self.candle_pipeline.apply_canonical_backfill(
                one_minute_completed,
                recorded_at=now,
            )
        if native_completed:
            published += await self.candle_pipeline.apply_native_backfill(
                native_completed,
                recorded_at=now,
            )
        await self.handle_published_candles(
            published,
            published_at=now,
            canonical_pairs=result.comparisons,
            canonical=True,
        )

    async def handle_published_candles(
        self,
        published: tuple[Any, ...],
        *,
        published_at: datetime,
        canonical_pairs: tuple[tuple[Any, Any], ...] = (),
        canonical: bool = False,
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
        if published and not canonical and finalizer is not None:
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
            if self.config.execution_enabled:
                queue_shadow_closes(self.shadow_close_capture_writer, published)
            return
        if self.parity_service is not None:
            if canonical_pairs:
                self.parity_service.record_canonical_pairs(canonical_pairs, compared_at=published_at)
            elif published and not canonical:
                self.parity_service.enqueue_candles(published)
        queue_shadow_closes(self.shadow_close_capture_writer, published)
        if self.acceptance_tracker is not None and acceptance_active and published and not canonical:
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
        updated = self._scope_loaded_subscription_index(updated)
        if updated.route_count > DEFAULT_MAX_SHADOW_ROUTES:
            raise RuntimeError("Coinbase stream subscription routes exceed bounded capacity")
        self._validate_execution_capacity(updated.requirements)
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
                await publish_stream_requirements(self.redis, self._requirements)
                self._repair_failures = {
                    key: value for key, value in self._repair_failures.items() if key in requirements
                }
                self._repair_not_before = {
                    key: value for key, value in self._repair_not_before.items() if key in requirements
                }
                self._repair_quiet_keys = {
                    key for key in self._repair_quiet_keys if key in requirements
                }
                self._warmup_verified_empty = {
                    key: starts for key, starts in self._warmup_verified_empty.items() if key in requirements
                }
                self._repair_young_keys &= set(requirements)
            if self.route_ownership_controller is not None:
                await self.route_ownership_controller.replace_subscription_index(updated)
            if self.shadow_evaluation_coordinator is not None:
                await self.shadow_evaluation_coordinator.replace_subscription_index(updated)
            self.subscription_index = updated
        elif self.route_ownership_controller is not None:
            # Lease loss revokes local execution fences without changing the
            # subscription cohort. Retry exact-route recovery on every normal
            # reconciliation, while preserving the scheduler and candle state.
            await self.route_ownership_controller.replace_subscription_index(updated)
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
