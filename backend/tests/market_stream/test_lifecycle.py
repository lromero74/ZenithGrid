import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.market_stream.acceptance import StreamAcceptanceTracker
from app.market_stream.close_finalizer import CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS
from app.market_stream.entry_authorizer import FinalEntryAuthorizer
from app.market_stream.lifecycle import _record_stream_rate_limit, start_market_stream, stop_market_stream
from app.market_stream.rest_budget import StreamRestRequestBudget
from app.market_stream.supervisor import CANONICAL_RAW_CLOSE_SETTLE_SECONDS


@pytest.mark.asyncio
async def test_disabled_lifecycle_does_not_create_supervisor():
    app = SimpleNamespace(state=SimpleNamespace())
    monitor = SimpleNamespace(_final_entry_authorizer=None)
    settings = MagicMock(stream_market_data_enabled=False)
    redis = AsyncMock()

    with patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor") as supervisor_class:
        assert await start_market_stream(app, settings, redis, rest_monitor=monitor) is False

    supervisor_class.assert_not_called()
    assert app.state.market_stream_supervisor is None
    assert isinstance(monitor._final_entry_authorizer, FinalEntryAuthorizer)
    assert monitor._final_entry_authorizer.redis is redis
    assert app.state.market_stream_entry_authorizer is monitor._final_entry_authorizer


@pytest.mark.asyncio
async def test_enabled_lifecycle_clears_entry_authorizer_when_config_build_fails():
    app = SimpleNamespace(state=SimpleNamespace())
    monitor = SimpleNamespace(_final_entry_authorizer=None)
    settings = MagicMock(stream_market_data_enabled=True)

    with patch(
        "app.market_stream.lifecycle.StreamMarketDataConfig.from_settings",
        side_effect=ValueError("invalid stream config"),
    ):
        with pytest.raises(ValueError, match="invalid stream config"):
            await start_market_stream(app, settings, AsyncMock(), rest_monitor=monitor)

    assert monitor._final_entry_authorizer is None
    assert app.state.market_stream_entry_monitor is None
    assert app.state.market_stream_entry_authorizer is None


@pytest.mark.asyncio
async def test_enabled_lifecycle_starts_and_stores_supervisor():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    supervisor = MagicMock()
    supervisor.start = AsyncMock(return_value=True)

    config = MagicMock(parity_sample_size=12)
    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker") as acceptance_class,
        patch("app.market_stream.lifecycle.CandleParityService") as parity_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    assert parity_class.call_args.kwargs["max_requests_per_minute"] == 12
    parity_backfill = parity_class.call_args.kwargs["reference_backfill"]
    repair_backfill = supervisor_class.call_args.kwargs["backfill"]
    assert parity_backfill.request_owner == "parity"
    assert repair_backfill.request_owner == "repair"
    assert parity_backfill.fetch_candles.keywords["priority"] is True
    assert repair_backfill.fetch_candles.keywords["priority"] is True
    assert repair_backfill.max_requests_per_run == 48
    assert repair_backfill.max_requests_per_batch == 8
    assert parity_backfill.max_requests_per_batch is None
    assert parity_backfill.max_requests_per_run == 48
    assert parity_backfill.request_permit.__self__ is repair_backfill.request_permit.__self__
    assert supervisor_class.call_args.kwargs["rest_budget"] is repair_backfill.request_permit.__self__
    assert supervisor_class.call_args.kwargs["parity_service"] is parity_class.return_value
    assert supervisor_class.call_args.kwargs["acceptance_tracker"] is acceptance_class.return_value
    assert acceptance_class.call_args.kwargs["close_settle_delay_seconds"] == CANONICAL_RAW_CLOSE_SETTLE_SECONDS
    repair_backfill.rate_limit_observer()
    assert repair_backfill.request_permit.__self__.snapshot()["rate_limit_events"] == 1
    acceptance_class.return_value.record_coinbase_rate_limit.assert_called_once()
    parity_class.return_value.reset_evidence.assert_called_once()
    supervisor.start.assert_awaited_once_with()
    assert app.state.market_stream_supervisor is supervisor


@pytest.mark.asyncio
async def test_lifecycle_sizes_repair_backfill_from_rest_profile():
    from app.market_stream.config import STREAM_REST_PROFILES, StreamMarketDataConfig

    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    supervisor = MagicMock(start=AsyncMock(return_value=True))
    config = StreamMarketDataConfig(enabled=True, rest_profile="standard")
    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    repair_backfill = supervisor_class.call_args.kwargs["backfill"]
    expected = STREAM_REST_PROFILES["standard"]
    assert repair_backfill.max_requests_per_batch == expected.repair_max_requests_per_batch
    assert repair_backfill.max_concurrency == expected.repair_max_concurrency


@pytest.mark.asyncio
@pytest.mark.parametrize("capacity", [4, 48, 240])
async def test_lifecycle_request_pacing_can_deliver_configured_capacity_without_bursting(capacity):
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, canonical_close_requests_per_minute=capacity)
    supervisor = MagicMock(start=AsyncMock(return_value=True))
    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    budget = supervisor_class.call_args.kwargs["rest_budget"]
    now = 0.0

    async def advance(delay):
        nonlocal now
        now += delay

    budget.clock = lambda: now
    budget.sleep = advance
    reservations = []
    for owner, count in budget.owner_limits.items():
        for _ in range(count):
            await budget.reserve_request(owner)
            reservations.append(now)

    assert len(reservations) == capacity
    assert reservations[-1] < 60
    assert all(b - a == pytest.approx(60 / capacity) for a, b in zip(reservations, reservations[1:]))
    await budget.reserve_request("canonical")
    assert now >= 60
    budget.record_rate_limit()
    assert budget.snapshot()["effective_max_requests_per_minute"] < capacity or capacity <= 5
    assert budget.snapshot()["cooldown_remaining_seconds"] == 60


@pytest.mark.asyncio
async def test_public_market_stream_lifecycle_does_not_attach_authenticated_websocket_subscription():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    supervisor = MagicMock(start=AsyncMock(return_value=True))
    config = MagicMock(parity_sample_size=0, allowed_lateness_seconds=1)

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    assert "websocket_jwt_provider" not in supervisor_class.call_args.kwargs
    assert supervisor_class.call_args.kwargs["rest_budget"].shared_coordinator is None


@pytest.mark.asyncio
async def test_lifecycle_attaches_shared_rest_budget_only_when_explicitly_enabled():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(
        parity_sample_size=0,
        allowed_lateness_seconds=1,
        canonical_close_requests_per_minute=48,
        shared_rest_budget_enabled=True,
        rest_profile="conservative",
        native_canonical_enabled=False,
    )
    supervisor = MagicMock(start=AsyncMock(return_value=True))
    redis = AsyncMock()

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, redis) is True

    budget = supervisor_class.call_args.kwargs["rest_budget"]
    assert budget.shared_coordinator is not None
    assert budget.shared_coordinator.max_requests_per_minute == 48
    assert budget.shared_coordinator.min_interval_ms == 1250


@pytest.mark.asyncio
async def test_lifecycle_process_wide_public_rate_limit_feedback_is_cross_loop_safe_and_unsubscribed():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, allowed_lateness_seconds=1)
    supervisor = MagicMock(start=AsyncMock(return_value=True), stop=AsyncMock())
    unsubscribe = MagicMock()

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker") as acceptance_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
        patch(
            "app.market_stream.lifecycle.subscribe_public_rate_limits",
            return_value=unsubscribe,
        ) as subscribe,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True
        await asyncio.to_thread(subscribe.call_args.args[0])
        await asyncio.sleep(0)
        await stop_market_stream(app)

    budget = supervisor_class.call_args.kwargs["rest_budget"]
    assert budget.snapshot()["rate_limit_events"] == 1
    acceptance_class.return_value.record_coinbase_rate_limit.assert_called_once()
    unsubscribe.assert_called_once_with()


@pytest.mark.asyncio
async def test_lifecycle_does_not_subscribe_public_rate_limit_feedback_before_start_succeeds():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, allowed_lateness_seconds=1)
    supervisor = MagicMock(
        start=AsyncMock(side_effect=RuntimeError("stream failed")),
        stop=AsyncMock(),
    )
    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor),
        patch("app.market_stream.lifecycle.subscribe_public_rate_limits") as subscribe,
    ):
        with pytest.raises(RuntimeError, match="stream failed"):
            await start_market_stream(app, settings, AsyncMock())

    subscribe.assert_not_called()


def test_process_rate_limit_feedback_handles_successful_empty_requirement_cohort():
    budget = StreamRestRequestBudget()
    acceptance = StreamAcceptanceTracker()
    parity = MagicMock()

    _record_stream_rate_limit(budget, acceptance, parity)

    assert budget.snapshot()["rate_limit_events"] == 1
    assert acceptance.snapshot()["coinbase_rate_limit_count"] == 0
    parity.reset_evidence.assert_called_once()


@pytest.mark.asyncio
async def test_enabled_lifecycle_wires_rate_limit_observer_to_concrete_parity_backfill():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=12, allowed_lateness_seconds=1)
    supervisor = MagicMock(start=AsyncMock(return_value=True))

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    parity = supervisor_class.call_args.kwargs["parity_service"]
    repair = supervisor_class.call_args.kwargs["backfill"]
    assert parity._backfill.rate_limit_observer is repair.rate_limit_observer
    assert parity.initial_sample_delay_seconds == CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS
    assert parity.publication_lag_seconds == CANONICAL_CLOSE_PUBLICATION_GRACE_SECONDS


@pytest.mark.asyncio
async def test_zero_parity_budget_disables_parity_without_disabling_stream_ingestion():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0)
    supervisor = MagicMock()
    supervisor.start = AsyncMock(return_value=True)

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CandleParityService") as parity_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    parity_class.assert_not_called()
    assert supervisor_class.call_args.kwargs["parity_service"] is None


@pytest.mark.asyncio
async def test_lifecycle_passes_stopped_subscription_canaries_only_to_requirement_loader():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(
        parity_sample_size=0,
        shadow_evaluation_enabled=False,
        execution_enabled=False,
        canary_bot_ids=(41, 42),
        allowed_lateness_seconds=1,
    )
    supervisor = MagicMock(start=AsyncMock(return_value=True))

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamRequirementLoader") as loader_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    loader_class.assert_called_once_with(subscription_only_bot_ids=(41, 42))
    assert supervisor_class.call_args.kwargs["requirement_loader"] is loader_class.return_value


@pytest.mark.asyncio
async def test_shadow_evaluation_factory_is_only_wired_by_explicit_flag():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, shadow_evaluation_enabled=True, evaluation_workers=12)
    supervisor = MagicMock()
    supervisor.start = AsyncMock(return_value=True)

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.ShadowWorkJournal") as journal_class,
        patch("app.market_stream.lifecycle.ShadowStateStore") as state_class,
        patch("app.market_stream.lifecycle.ShadowStrategyEvaluator") as evaluator_class,
        patch("app.market_stream.lifecycle.ShadowCommittedDecisionObserver") as observer_class,
        patch("app.market_stream.lifecycle.StreamBotTelemetryStore") as telemetry_store_class,
        patch("app.market_stream.lifecycle.ShadowEvaluationCoordinator") as coordinator_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        redis = AsyncMock()
        assert await start_market_stream(app, settings, redis) is True
        factory = supervisor_class.call_args.kwargs["shadow_evaluation_factory"]
        index = MagicMock()
        pipeline = MagicMock()
        assert factory(index, pipeline) is coordinator_class.return_value

    journal_class.assert_called_once_with(redis)
    state_class.assert_called_once_with(redis)
    evaluator_class.assert_called_once_with()
    coordinator_class.assert_called_once_with(
        index,
        pipeline,
        journal=journal_class.return_value,
        state_store=state_class.return_value,
        handler=evaluator_class.return_value,
        committed_handler=observer_class.return_value,
        comparison_store=observer_class.call_args.args[0],
        rest_recorder=None,
        comparison_observer=observer_class.return_value,
        bot_telemetry_store=telemetry_store_class.return_value,
        worker_count=12,
    )


@pytest.mark.asyncio
async def test_execution_lifecycle_wires_exact_leader_controller_handler_and_durable_coordinator():
    app = SimpleNamespace(state=SimpleNamespace(
        trading_leader_lease=SimpleNamespace(token="trading-leader-1"),
    ))
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(
        parity_sample_size=0,
        shadow_evaluation_enabled=False,
        execution_enabled=True,
        canary_bot_ids=(99,),
        canary_routes=((10, 41, 7),),
        evaluation_workers=12,
    )
    supervisor = MagicMock(start=AsyncMock(return_value=True))

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.RouteOwnershipStore") as store_class,
        patch("app.market_stream.lifecycle.StreamOwnershipLease") as lease_class,
        patch("app.market_stream.lifecycle.StreamRouteOwnershipController") as controller_class,
        patch("app.market_stream.lifecycle.StreamBaseOrderHandler") as handler_class,
        patch("app.market_stream.lifecycle.ShadowStrategyEvaluator") as evaluator_class,
        patch("app.market_stream.lifecycle.ShadowWorkJournal") as journal_class,
        patch("app.market_stream.lifecycle.ShadowStateStore") as state_class,
        patch("app.market_stream.lifecycle.StreamBotTelemetryStore") as telemetry_store_class,
        patch("app.market_stream.lifecycle.StreamRequirementLoader") as loader_class,
        patch("app.market_stream.lifecycle.ShadowEvaluationCoordinator") as coordinator_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        redis = AsyncMock()
        assert await start_market_stream(app, settings, redis) is True
        factory = supervisor_class.call_args.kwargs["execution_evaluation_factory"]
        index = MagicMock()
        pipeline = MagicMock()
        assert factory(index, pipeline) is coordinator_class.return_value

    lease_class.assert_called_once_with(redis, ttl_seconds=180)
    controller_class.assert_called_once_with(
        store=store_class.return_value,
        lease=lease_class.return_value,
        leader_generation="trading-leader-1",
        allowed_routes=((10, 41, 7),),
    )
    loader_class.assert_called_once_with(subscription_only_bot_ids=(99,))
    handler_class.assert_called_once_with(
        evaluator=evaluator_class.return_value,
        ownership_controller=controller_class.return_value,
        authorizer=app.state.market_stream_entry_authorizer,
    )
    coordinator_class.assert_called_once_with(
        index,
        pipeline,
        journal=journal_class.return_value,
        state_store=state_class.return_value,
        handler=handler_class.return_value,
        bot_telemetry_store=telemetry_store_class.return_value,
        worker_count=12,
    )
    assert supervisor_class.call_args.kwargs["route_ownership_controller"] is controller_class.return_value


@pytest.mark.asyncio
async def test_shadow_comparison_wires_both_sources_to_one_store():
    app = SimpleNamespace(state=SimpleNamespace())
    monitor = SimpleNamespace(_rest_decision_recorder=None)
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, shadow_evaluation_enabled=True)
    supervisor = MagicMock(start=AsyncMock(return_value=True))
    recorder = MagicMock(start=AsyncMock(return_value=True))

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.ShadowDecisionComparisonStore") as store_class,
        patch("app.market_stream.lifecycle.BoundedRestDecisionRecorder", return_value=recorder),
        patch("app.market_stream.lifecycle.ShadowCommittedDecisionObserver") as observer_class,
        patch("app.market_stream.lifecycle.ShadowEvaluationCoordinator") as coordinator_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        redis = AsyncMock()
        assert await start_market_stream(app, settings, redis, rest_monitor=monitor) is True
        factory = supervisor_class.call_args.kwargs["shadow_evaluation_factory"]
        index = MagicMock()
        pipeline = MagicMock()
        factory(index, pipeline)

    store_class.assert_called_once_with(redis)
    recorder.start.assert_awaited_once_with()
    assert monitor._rest_decision_recorder is recorder
    assert app.state.market_stream_rest_decision_recorder is recorder
    assert app.state.market_stream_rest_monitor is monitor
    coordinator_class.assert_called_once()
    assert coordinator_class.call_args.kwargs["committed_handler"] is observer_class.return_value
    assert coordinator_class.call_args.kwargs["comparison_store"] is store_class.return_value
    assert coordinator_class.call_args.kwargs["rest_recorder"] is recorder
    assert coordinator_class.call_args.kwargs["comparison_observer"] is observer_class.return_value


@pytest.mark.asyncio
async def test_shadow_comparison_is_detached_when_supervisor_start_fails():
    app = SimpleNamespace(state=SimpleNamespace())
    monitor = SimpleNamespace(_rest_decision_recorder=None)
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, shadow_evaluation_enabled=True)
    supervisor = MagicMock(
        start=AsyncMock(side_effect=RuntimeError("stream failed")),
        stop=AsyncMock(),
    )
    recorder = MagicMock(start=AsyncMock(return_value=True), stop=AsyncMock(return_value=()))

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.BoundedRestDecisionRecorder", return_value=recorder),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor),
    ):
        with pytest.raises(RuntimeError, match="stream failed"):
            await start_market_stream(app, settings, AsyncMock(), rest_monitor=monitor)

    supervisor.stop.assert_awaited_once_with()
    recorder.stop.assert_awaited_once_with()
    assert monitor._rest_decision_recorder is None
    assert app.state.market_stream_rest_decision_recorder is None
    assert app.state.market_stream_rest_monitor is None
    assert monitor._final_entry_authorizer is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["constructor", "false_start"])
async def test_shadow_comparison_cleans_up_for_supervisor_construction_or_false_start(failure_mode):
    app = SimpleNamespace(state=SimpleNamespace())
    monitor = SimpleNamespace(_rest_decision_recorder=None)
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, shadow_evaluation_enabled=True)
    recorder = MagicMock(
        start=AsyncMock(return_value=True),
        stop=AsyncMock(return_value=()),
        close_admission=MagicMock(),
    )
    supervisor = MagicMock(start=AsyncMock(return_value=False), stop=AsyncMock())
    supervisor_result = RuntimeError("constructor failed") if failure_mode == "constructor" else supervisor

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.BoundedRestDecisionRecorder", return_value=recorder),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", side_effect=(
            RuntimeError("constructor failed") if failure_mode == "constructor" else None
        ), return_value=(supervisor_result if failure_mode != "constructor" else None)),
    ):
        if failure_mode == "constructor":
            with pytest.raises(RuntimeError, match="constructor failed"):
                await start_market_stream(app, settings, AsyncMock(), rest_monitor=monitor)
        else:
            assert await start_market_stream(app, settings, AsyncMock(), rest_monitor=monitor) is False

    recorder.close_admission.assert_called_once_with()
    recorder.stop.assert_awaited_once_with()
    assert monitor._rest_decision_recorder is None


@pytest.mark.asyncio
async def test_stop_lifecycle_closes_and_clears_supervisor():
    supervisor = MagicMock()
    supervisor.stop = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(market_stream_supervisor=supervisor))

    await stop_market_stream(app)

    supervisor.stop.assert_awaited_once_with()
    assert app.state.market_stream_supervisor is None


@pytest.mark.asyncio
async def test_stop_lifecycle_drains_comparisons_and_detaches_monitor():
    events = []
    supervisor = MagicMock()
    supervisor.stop = AsyncMock(side_effect=lambda: events.append("supervisor"))
    recorder = MagicMock()
    recorder.close_admission = MagicMock(side_effect=lambda: events.append("close"))

    async def join():
        assert monitor._rest_decision_recorder is None
        events.append("join")

    recorder.join = AsyncMock(side_effect=join)
    recorder.stop = AsyncMock(side_effect=lambda: events.append("recorder"), return_value=())
    monitor = SimpleNamespace(
        _rest_decision_recorder=recorder,
        _final_entry_authorizer=MagicMock(),
    )
    app = SimpleNamespace(state=SimpleNamespace(
        market_stream_supervisor=supervisor,
        market_stream_rest_decision_recorder=recorder,
        market_stream_rest_monitor=monitor,
        market_stream_entry_monitor=monitor,
        market_stream_entry_authorizer=monitor._final_entry_authorizer,
    ))

    await stop_market_stream(app)

    assert events == ["close", "supervisor", "join", "recorder"]
    assert monitor._rest_decision_recorder is None
    assert app.state.market_stream_rest_decision_recorder is None
    assert app.state.market_stream_rest_monitor is None
    assert monitor._final_entry_authorizer is None
    assert app.state.market_stream_entry_monitor is None
    assert app.state.market_stream_entry_authorizer is None


@pytest.mark.asyncio
async def test_enabled_lifecycle_allows_current_fedora_production_host():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0)
    supervisor = MagicMock()
    supervisor.start = AsyncMock(return_value=True)

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor),
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    supervisor.start.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_enabled_lifecycle_wires_history_persistence_to_noncritical_pool():
    """Durable candle history must not occupy trading write-pool connections:
    it uses the noncritical maker (backend/tests/test_pool_isolation.py).
    Honest limit: a separate pool isolates connection capacity only - it cannot
    promise the elimination of all DB or CPU starvation."""
    from app.database import async_session_maker, noncritical_async_session_maker

    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0)
    supervisor = MagicMock()
    supervisor.start = AsyncMock(return_value=True)

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    factory = supervisor_class.call_args.kwargs["history_session_factory"]
    assert factory is noncritical_async_session_maker
    assert factory is not async_session_maker


@pytest.mark.asyncio
async def test_application_lifespan_runs_shutdown_after_startup_failure():
    from app.main import _lifespan

    with (
        patch("app.main.startup_event", new=AsyncMock(side_effect=RuntimeError("startup failed"))),
        patch("app.main.shutdown_event", new=AsyncMock()) as shutdown,
    ):
        with pytest.raises(RuntimeError, match="startup failed"):
            async with _lifespan(MagicMock()):
                pass

    shutdown.assert_awaited_once_with()
