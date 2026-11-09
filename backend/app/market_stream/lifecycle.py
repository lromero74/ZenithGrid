"""Application lifecycle seam for the leader-owned Coinbase shadow stream."""

import asyncio
import logging
from datetime import datetime, timezone
from functools import partial
from typing import Any

from app.coinbase_api.public_market_data import subscribe_public_rate_limits
from app.database import noncritical_async_session_maker
from app.market_stream.acceptance import StreamAcceptanceTracker
from app.market_stream.config import StreamMarketDataConfig, resolve_stream_rest_profile
from app.market_stream.external_source import ExternalSourceConfig
from app.market_stream.close_finalizer import CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS
from app.market_stream.bot_telemetry import StreamBotTelemetryStore
from app.market_stream.decision_comparison_store import (
    BoundedRestDecisionRecorder,
    ShadowCommittedDecisionObserver,
    ShadowDecisionComparisonStore,
)
from app.market_stream.evaluation_coordinator import ShadowEvaluationCoordinator
from app.market_stream.entry_authorizer import FinalEntryAuthorizer
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.parity import CandleParityService
from app.market_stream.requirements import StreamRequirementLoader
from app.market_stream.route_ownership import RouteOwnershipStore, StreamOwnershipLease
from app.market_stream.route_ownership_controller import StreamRouteOwnershipController
from app.market_stream.rest_budget import (
    STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE,
    STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE,
    STREAM_REPLAY_REQUESTS_PER_MINUTE,
    SharedRedisRestRequestCoordinator,
    StreamRestRequestBudget,
)
from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator
from app.market_stream.shadow_state import ShadowStateStore
from app.market_stream.shadow_work_journal import ShadowWorkJournal
from app.market_stream.stream_base_order_handler import StreamBaseOrderHandler
from app.market_stream.supervisor import (
    CANONICAL_RAW_CLOSE_SETTLE_SECONDS,
    CoinbaseStreamSupervisor,
)


REST_COMPARISON_DRAIN_TIMEOUT_SECONDS = 5.0
logger = logging.getLogger(__name__)


def _record_stream_rate_limit(
    rest_budget: StreamRestRequestBudget,
    acceptance_tracker: StreamAcceptanceTracker,
    parity_service: CandleParityService | None,
) -> None:
    observed_at = datetime.now(timezone.utc)
    rest_budget.record_rate_limit()
    if acceptance_tracker.window_started_at is not None:
        acceptance_tracker.record_coinbase_rate_limit(observed_at=observed_at)
    if parity_service is not None:
        parity_service.reset_evidence(observed_at)


async def start_market_stream(app: Any, settings: Any, redis: Any, *, rest_monitor: Any = None) -> bool:
    app.state.market_stream_supervisor = None
    app.state.market_stream_rest_decision_recorder = None
    app.state.market_stream_rest_monitor = None
    app.state.market_stream_entry_monitor = rest_monitor
    app.state.market_stream_entry_authorizer = None
    app.state.market_stream_rate_limit_unsubscribe = None
    entry_authorizer = FinalEntryAuthorizer(redis)
    app.state.market_stream_entry_authorizer = entry_authorizer
    if rest_monitor is not None:
        rest_monitor._final_entry_authorizer = entry_authorizer
    if not settings.stream_market_data_enabled:
        return False
    try:
        config = StreamMarketDataConfig.from_settings(settings)
    except BaseException:
        if rest_monitor is not None:
            rest_monitor._final_entry_authorizer = None
        app.state.market_stream_entry_monitor = None
        app.state.market_stream_entry_authorizer = None
        raise
    canonical_capacity = getattr(config, "canonical_close_requests_per_minute", 48)
    if not isinstance(canonical_capacity, int) or isinstance(canonical_capacity, bool):
        canonical_capacity = 48
    replay_capacity = min(STREAM_REPLAY_REQUESTS_PER_MINUTE, canonical_capacity - 1)
    available_capacity = canonical_capacity - replay_capacity
    parity_capacity = min(STREAM_PARITY_DIAGNOSTIC_REQUESTS_PER_MINUTE, available_capacity - 1)
    repair_capacity = min(STREAM_HISTORY_REPAIR_REQUESTS_PER_MINUTE, available_capacity - parity_capacity - 1)
    canonical_owner_capacity = available_capacity - parity_capacity - repair_capacity
    shared_coordinator = (
        SharedRedisRestRequestCoordinator(
            redis,
            max_requests_per_minute=canonical_capacity,
            min_interval_seconds=60 / canonical_capacity,
        )
        if getattr(config, "shared_rest_budget_enabled", False) is True
        else None
    )
    rest_budget = StreamRestRequestBudget(
        max_requests_per_minute=canonical_capacity,
        min_interval_seconds=60 / canonical_capacity,
        repair_requests_per_minute=repair_capacity,
        canonical_requests_per_minute=canonical_owner_capacity,
        parity_requests_per_minute=parity_capacity,
        replay_requests_per_minute=replay_capacity,
        shared_coordinator=shared_coordinator,
    )
    acceptance_tracker = StreamAcceptanceTracker(
        allowed_lateness_seconds=config.allowed_lateness_seconds,
        close_settle_delay_seconds=CANONICAL_RAW_CLOSE_SETTLE_SECONDS,
        canonical_requests_per_minute=canonical_owner_capacity,
    )
    rest_profile = resolve_stream_rest_profile(getattr(config, "rest_profile", "conservative"))
    native_canonical = getattr(config, "native_canonical_enabled", False) is True
    repair = BoundedCandleBackfill(
        max_concurrency=rest_profile.repair_max_concurrency,
        max_requests_per_run=rest_budget.max_requests_per_minute,
        max_requests_per_batch=rest_profile.repair_max_requests_per_batch,
        request_permit=rest_budget.reserve_request,
        request_owner="repair",
        priority=True,
        native_canonical_enabled=native_canonical,
    )
    canonical_backfill = BoundedCandleBackfill(
        max_concurrency=1,
        max_requests_per_run=rest_budget.max_requests_per_minute,
        request_permit=rest_budget.reserve_request,
        request_owner="canonical",
        priority=True,
        native_canonical_enabled=native_canonical,
    )
    parity_backfill = (
        BoundedCandleBackfill(
            max_concurrency=1,
            max_requests_per_run=rest_budget.max_requests_per_minute,
            request_permit=rest_budget.reserve_request,
            request_owner="parity",
            priority=True,
        )
        if config.parity_sample_size > 0 and parity_capacity > 0
        else None
    )
    parity_service = (
        CandleParityService(
            reference_backfill=parity_backfill,
            max_requests_per_minute=min(
                config.parity_sample_size,
                rest_budget.max_requests_per_minute,
            ),
            initial_sample_delay_seconds=CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
            publication_lag_seconds=CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS,
        )
        if config.parity_sample_size > 0 and parity_backfill is not None
        else None
    )
    rate_limit_observer = partial(
        _record_stream_rate_limit,
        rest_budget,
        acceptance_tracker,
        parity_service,
    )
    repair.rate_limit_observer = rate_limit_observer
    canonical_backfill.rate_limit_observer = rate_limit_observer
    if parity_backfill is not None:
        parity_backfill.rate_limit_observer = rate_limit_observer
    rate_limit_unsubscribe = None
    shadow_evaluation_factory = None
    execution_evaluation_factory = None
    route_ownership_controller = None
    rest_decision_recorder = None
    supervisor = None
    try:
        if config.shadow_evaluation_enabled is True:
            comparison_store = ShadowDecisionComparisonStore(redis)
            committed_observer = ShadowCommittedDecisionObserver(comparison_store)
            if rest_monitor is not None:
                rest_decision_recorder = BoundedRestDecisionRecorder(
                    comparison_store,
                    route_predicate=comparison_store.accepts_route,
                )
                await rest_decision_recorder.start()
            shadow_evaluation_factory = partial(
                ShadowEvaluationCoordinator,
                journal=ShadowWorkJournal(redis),
                state_store=ShadowStateStore(redis),
                handler=ShadowStrategyEvaluator(),
                committed_handler=committed_observer,
                comparison_store=comparison_store,
                rest_recorder=rest_decision_recorder,
                comparison_observer=committed_observer,
                bot_telemetry_store=StreamBotTelemetryStore(redis),
                worker_count=config.evaluation_workers,
            )
        elif config.execution_enabled is True:
            leader_lease = getattr(app.state, "trading_leader_lease", None)
            leader_generation = getattr(leader_lease, "token", None)
            if not isinstance(leader_generation, str) or not leader_generation:
                raise RuntimeError("stream execution requires the active trading leader generation")
            route_ownership_controller = StreamRouteOwnershipController(
                store=RouteOwnershipStore(redis),
                lease=StreamOwnershipLease(redis, ttl_seconds=180),
                leader_generation=leader_generation,
                allowed_routes=config.canary_routes,
            )
            execution_evaluation_factory = partial(
                ShadowEvaluationCoordinator,
                journal=ShadowWorkJournal(redis),
                state_store=ShadowStateStore(redis),
                handler=StreamBaseOrderHandler(
                    evaluator=ShadowStrategyEvaluator(),
                    ownership_controller=route_ownership_controller,
                    authorizer=entry_authorizer,
                ),
                bot_telemetry_store=StreamBotTelemetryStore(redis),
                worker_count=config.evaluation_workers,
            )
        supervisor = CoinbaseStreamSupervisor(
            config,
            redis=redis,
            requirement_loader=StreamRequirementLoader(
                subscription_only_bot_ids=config.canary_bot_ids,
            ),
            backfill=repair,
            rest_budget=rest_budget,
            parity_service=parity_service,
            canonical_backfill=canonical_backfill,
            acceptance_tracker=acceptance_tracker,
            shadow_evaluation_factory=shadow_evaluation_factory,
            execution_evaluation_factory=execution_evaluation_factory,
            route_ownership_controller=route_ownership_controller,
            # start_market_stream only runs on trading-role processes (main.py
            # returns early for PROCESS_ROLE=web), so the durable candle window
            # is written by the trader alone.
            history_session_factory=noncritical_async_session_maker,
            external_source=ExternalSourceConfig.from_settings(settings),
        )
        started = await supervisor.start()
        if not started:
            try:
                await supervisor.stop()
            finally:
                if rest_decision_recorder is not None:
                    rest_decision_recorder.close_admission()
                    await rest_decision_recorder.stop()
                    rest_monitor._rest_decision_recorder = None
                    app.state.market_stream_rest_decision_recorder = None
                    app.state.market_stream_rest_monitor = None
            return False
        loop = asyncio.get_running_loop()
        rate_limit_unsubscribe = subscribe_public_rate_limits(
            partial(loop.call_soon_threadsafe, rate_limit_observer),
        )
        app.state.market_stream_rate_limit_unsubscribe = rate_limit_unsubscribe
    except BaseException:
        try:
            if supervisor is not None:
                await supervisor.stop()
        finally:
            if rate_limit_unsubscribe is not None:
                rate_limit_unsubscribe()
                app.state.market_stream_rate_limit_unsubscribe = None
            if rest_decision_recorder is not None:
                rest_decision_recorder.close_admission()
                await rest_decision_recorder.stop()
                rest_monitor._rest_decision_recorder = None
                app.state.market_stream_rest_decision_recorder = None
                app.state.market_stream_rest_monitor = None
            if rest_monitor is not None:
                rest_monitor._final_entry_authorizer = None
            app.state.market_stream_entry_monitor = None
            app.state.market_stream_entry_authorizer = None
        raise
    if rest_decision_recorder is not None:
        rest_monitor._rest_decision_recorder = rest_decision_recorder
        app.state.market_stream_rest_decision_recorder = rest_decision_recorder
        app.state.market_stream_rest_monitor = rest_monitor
    app.state.market_stream_supervisor = supervisor
    return started


async def stop_market_stream(app: Any) -> None:
    supervisor = getattr(app.state, "market_stream_supervisor", None)
    recorder = getattr(app.state, "market_stream_rest_decision_recorder", None)
    rest_monitor = getattr(app.state, "market_stream_rest_monitor", None)
    entry_monitor = getattr(app.state, "market_stream_entry_monitor", None)
    rate_limit_unsubscribe = getattr(app.state, "market_stream_rate_limit_unsubscribe", None)
    if rate_limit_unsubscribe is not None:
        rate_limit_unsubscribe()
        app.state.market_stream_rate_limit_unsubscribe = None
    if recorder is not None:
        recorder.close_admission()
    if rest_monitor is not None:
        rest_monitor._rest_decision_recorder = None
    if entry_monitor is not None:
        entry_monitor._final_entry_authorizer = None
    try:
        if supervisor is not None:
            await supervisor.stop()
    finally:
        try:
            if recorder is not None:
                try:
                    await asyncio.wait_for(recorder.join(), timeout=REST_COMPARISON_DRAIN_TIMEOUT_SECONDS)
                except asyncio.TimeoutError:
                    logger.warning("REST decision comparison drain timed out; cancelling remaining evidence writes")
                await recorder.stop()
        finally:
            app.state.market_stream_supervisor = None
            app.state.market_stream_rest_decision_recorder = None
            app.state.market_stream_rest_monitor = None
            app.state.market_stream_entry_monitor = None
            app.state.market_stream_entry_authorizer = None
            app.state.market_stream_rate_limit_unsubscribe = None
