"""The shared cross-process REST budget is default OFF: with the flag off the stream lifecycle never
builds the Redis coordinator and never touches Redis for it."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.market_stream.lifecycle import start_market_stream


@pytest.mark.asyncio
async def test_lifecycle_flag_off_never_constructs_shared_coordinator():
    app = SimpleNamespace(state=SimpleNamespace())
    settings = MagicMock(stream_market_data_enabled=True)
    config = MagicMock(
        parity_sample_size=0,
        allowed_lateness_seconds=1,
        canonical_close_requests_per_minute=48,
        shared_rest_budget_enabled=False,
        rest_profile="conservative",
        native_canonical_enabled=False,
    )
    supervisor = MagicMock(start=AsyncMock(return_value=True))
    redis = AsyncMock()

    with (
        patch("app.market_stream.lifecycle.StreamMarketDataConfig.from_settings", return_value=config),
        patch("app.market_stream.lifecycle.StreamAcceptanceTracker"),
        patch("app.market_stream.lifecycle.SharedRedisRestRequestCoordinator") as coordinator_class,
        patch("app.market_stream.lifecycle.CoinbaseStreamSupervisor", return_value=supervisor) as supervisor_class,
    ):
        assert await start_market_stream(app, settings, redis) is True

    coordinator_class.assert_not_called()
    assert supervisor_class.call_args.kwargs["rest_budget"].shared_coordinator is None
    redis.eval.assert_not_called()
