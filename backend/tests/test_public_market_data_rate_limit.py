from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.coinbase_api import public_market_data


@pytest.fixture(autouse=True)
def reset_public_rate_limiter():
    public_market_data._last_request_time = 0.0
    public_market_data._last_physical_request_time = 0.0
    public_market_data._next_physical_ticket = 0
    public_market_data._pending_physical_requests.clear()
    public_market_data._active_physical_tickets.clear()
    public_market_data._consecutive_priority_requests = 0
    public_market_data._public_rate_limit_cooldown_until = 0.0
    public_market_data._priority_request_waiters = 0


@pytest.mark.asyncio
async def test_strict_stream_request_does_not_retry_429_outside_coordinator_budget():
    response = MagicMock()
    response.status_code = 429
    response.request = httpx.Request("GET", "https://api.coinbase.com/test")
    response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "rate limited",
        request=response.request,
        response=response,
    )
    client = AsyncMock()
    client.get.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = client
    context.__aexit__.return_value = False

    with patch.object(public_market_data.httpx, "AsyncClient", return_value=context):
        with pytest.raises(public_market_data.PublicRateLimitError, match="/test"):
            await public_market_data._public_request("/test", retry_on_failure=False)

    client.get.assert_awaited_once_with("https://api.coinbase.com/test", params=None)


@pytest.mark.asyncio
async def test_strict_stream_request_does_not_retry_network_failure_outside_budget():
    client = AsyncMock()
    client.get.side_effect = httpx.ConnectError("network unavailable")
    context = AsyncMock()
    context.__aenter__.return_value = client
    context.__aexit__.return_value = False

    with patch.object(public_market_data.httpx, "AsyncClient", return_value=context):
        with pytest.raises(httpx.ConnectError, match="network unavailable"):
            await public_market_data._public_request("/test", retry_on_failure=False)

    client.get.assert_awaited_once_with("https://api.coinbase.com/test", params=None)


@pytest.mark.asyncio
async def test_normal_public_request_preserves_single_transport_retry():
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {"ok": True}
    client = AsyncMock()
    client.get.side_effect = [httpx.ConnectError("temporary failure"), response]
    context = AsyncMock()
    context.__aenter__.return_value = client
    context.__aexit__.return_value = False

    with (
        patch.object(public_market_data.httpx, "AsyncClient", return_value=context),
        patch.object(public_market_data.asyncio, "sleep", new=AsyncMock()),
    ):
        result = await public_market_data._public_request("/test")

    assert result == {"ok": True}
    assert client.get.await_count == 2


def test_stream_backfill_default_disables_hidden_public_retries_without_priority():
    from app.market_stream.gap_repair import BoundedCandleBackfill

    backfill = BoundedCandleBackfill()

    assert backfill.fetch_candles.keywords == {
        "notify_rate_limit": False,
        "priority": False,
        "retry_on_failure": False,
    }


def test_stream_backfill_priority_requires_coordinator_permit():
    from app.market_stream.gap_repair import BoundedCandleBackfill

    with pytest.raises(ValueError, match="priority backfill requires a request permit"):
        BoundedCandleBackfill(priority=True)


def test_coordinated_stream_backfill_enables_public_priority():
    from app.market_stream.gap_repair import BoundedCandleBackfill

    permit = AsyncMock()
    backfill = BoundedCandleBackfill(request_permit=permit, priority=True)

    assert backfill.fetch_candles.keywords == {
        "notify_rate_limit": False,
        "priority": True,
        "retry_on_failure": False,
    }
