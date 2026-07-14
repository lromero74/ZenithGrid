from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.market_stream.lifecycle import start_market_stream, stop_market_stream


@pytest.mark.asyncio
async def test_disabled_lifecycle_does_not_create_supervisor():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=False)

    with patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor") as supervisor_class:
        assert await start_market_stream(app, settings, AsyncMock()) is False

    supervisor_class.assert_not_called()
    assert app.state.market_stream_supervisor is None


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

    assert parity_class.call_args.kwargs["max_requests_per_minute"] == 10
    parity_backfill = parity_class.call_args.kwargs["reference_backfill"]
    repair_backfill = supervisor_class.call_args.kwargs["backfill"]
    assert parity_backfill.request_owner == "parity"
    assert repair_backfill.request_owner == "repair"
    assert repair_backfill.max_requests_per_run == 10
    assert parity_backfill.request_permit.__self__ is repair_backfill.request_permit.__self__
    assert supervisor_class.call_args.kwargs["parity_service"] is parity_class.return_value
    assert supervisor_class.call_args.kwargs["acceptance_tracker"] is acceptance_class.return_value
    supervisor.start.assert_awaited_once_with()
    assert app.state.market_stream_supervisor is supervisor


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
async def test_shadow_evaluation_factory_is_only_wired_by_explicit_flag():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(parity_sample_size=0, shadow_evaluation_enabled=True)
    supervisor = MagicMock()
    supervisor.start = AsyncMock(return_value=True)

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.ShadowWorkJournal") as journal_class,
        patch("app.market_stream.lifecycle.ShadowStateStore") as state_class,
        patch("app.market_stream.lifecycle.ShadowStrategyEvaluator") as evaluator_class,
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
    )


@pytest.mark.asyncio
async def test_stop_lifecycle_closes_and_clears_supervisor():
    supervisor = MagicMock()
    supervisor.stop = AsyncMock()
    app = SimpleNamespace(state=SimpleNamespace(market_stream_supervisor=supervisor))

    await stop_market_stream(app)

    supervisor.stop.assert_awaited_once_with()
    assert app.state.market_stream_supervisor is None


@pytest.mark.asyncio
async def test_enabled_lifecycle_refuses_warm_standby_host():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)

    with patch("app.market_stream.lifecycle.socket.getfqdn", return_value="fedora.local"):
        with pytest.raises(RuntimeError, match="warm standby"):
            await start_market_stream(app, settings, AsyncMock())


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
