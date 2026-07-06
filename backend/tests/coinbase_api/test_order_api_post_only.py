"""order_api.create_limit_order must thread post_only into the Coinbase order
configuration — default False (current behavior), True for maker-only."""
from unittest.mock import AsyncMock

import pytest

from app.coinbase_api import order_api


async def _capture(post_only_kwarg):
    """Call create_limit_order with a mocked request_func; return the posted body."""
    request_func = AsyncMock(return_value={"success": True})
    kwargs = {} if post_only_kwarg is None else {"post_only": post_only_kwarg}
    await order_api.create_limit_order(
        request_func, "BTC-USD", "BUY", 50000.0, size="0.001", **kwargs,
    )
    # request_func("POST", "/api/v3/brokerage/orders", data=<body>)
    _, call_kwargs = request_func.call_args
    return call_kwargs["data"]["order_configuration"]


@pytest.mark.asyncio
async def test_default_is_not_post_only():
    """Happy/no-op: default omitted → post_only False (preserves current behavior)."""
    cfg = await _capture(None)
    assert cfg["limit_limit_gtc"]["post_only"] is False


@pytest.mark.asyncio
async def test_post_only_true_is_threaded():
    """Post-only mode: post_only=True → limit_limit_gtc.post_only true (maker-only)."""
    cfg = await _capture(True)
    assert cfg["limit_limit_gtc"]["post_only"] is True


@pytest.mark.asyncio
async def test_post_only_gtd_path():
    """Edge: GTD orders also carry post_only."""
    from datetime import datetime, timezone
    request_func = AsyncMock(return_value={"success": True})
    await order_api.create_limit_order(
        request_func, "BTC-USD", "SELL", 60000.0, size="0.001",
        time_in_force="gtd", end_time=datetime(2030, 1, 1, tzinfo=timezone.utc), post_only=True,
    )
    _, call_kwargs = request_func.call_args
    assert call_kwargs["data"]["order_configuration"]["limit_limit_gtd"]["post_only"] is True
