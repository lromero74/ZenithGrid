"""Application lifecycle seam for the leader-owned Coinbase shadow stream."""

import socket
from functools import partial
from typing import Any

from app.market_stream.acceptance import StreamAcceptanceTracker
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.evaluation_coordinator import ShadowEvaluationCoordinator
from app.market_stream.gap_repair import BoundedCandleBackfill
from app.market_stream.parity import CandleParityService
from app.market_stream.requirements import StreamRequirementLoader
from app.market_stream.rest_budget import StreamRestRequestBudget
from app.market_stream.shadow_evaluator import ShadowStrategyEvaluator
from app.market_stream.shadow_state import ShadowStateStore
from app.market_stream.shadow_work_journal import ShadowWorkJournal
from app.market_stream.supervisor import CoinbaseStreamSupervisor


async def start_market_stream(app: Any, settings: Any, redis: Any) -> bool:
    app.state.market_stream_supervisor = None
    if not settings.stream_market_data_enabled:
        return False
    if "fedora.local" in socket.getfqdn().lower():
        raise RuntimeError("Coinbase market stream cannot start on the fedora.local warm standby")
    config = StreamMarketDataConfig.from_settings(settings)
    rest_budget = StreamRestRequestBudget()
    repair = BoundedCandleBackfill(
        max_requests_per_run=rest_budget.owner_limits["repair"],
        request_permit=rest_budget.reserve_request,
        request_owner="repair",
    )
    parity_service = (
        CandleParityService(
            reference_backfill=BoundedCandleBackfill(
                max_concurrency=1,
                max_requests_per_run=1,
                request_permit=rest_budget.reserve_request,
                request_owner="parity",
            ),
            max_requests_per_minute=min(
                config.parity_sample_size,
                rest_budget.owner_limits["parity"],
            ),
        )
        if config.parity_sample_size > 0
        else None
    )
    acceptance_tracker = StreamAcceptanceTracker(
        allowed_lateness_seconds=config.allowed_lateness_seconds,
    )
    shadow_evaluation_factory = None
    if config.shadow_evaluation_enabled is True:
        shadow_evaluation_factory = partial(
            ShadowEvaluationCoordinator,
            journal=ShadowWorkJournal(redis),
            state_store=ShadowStateStore(redis),
            handler=ShadowStrategyEvaluator(),
        )
    supervisor = CoinbaseStreamSupervisor(
        config,
        redis=redis,
        requirement_loader=StreamRequirementLoader(),
        backfill=repair,
        parity_service=parity_service,
        acceptance_tracker=acceptance_tracker,
        shadow_evaluation_factory=shadow_evaluation_factory,
    )
    try:
        started = await supervisor.start()
    except BaseException:
        await supervisor.stop()
        raise
    app.state.market_stream_supervisor = supervisor
    return started


async def stop_market_stream(app: Any) -> None:
    supervisor = getattr(app.state, "market_stream_supervisor", None)
    if supervisor is None:
        return
    try:
        await supervisor.stop()
    finally:
        app.state.market_stream_supervisor = None
