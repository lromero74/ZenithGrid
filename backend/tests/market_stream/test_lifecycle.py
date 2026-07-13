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

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=MagicMock()),
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor),
    ):
        assert await start_market_stream(app, settings, AsyncMock()) is True

    supervisor.start.assert_awaited_once_with()
    assert app.state.market_stream_supervisor is supervisor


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
