from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.coinbase_api import public_market_data, public_request_health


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

    with patch.object(public_market_data.httpx, "AsyncClient", return_value=client):
        with pytest.raises(public_market_data.PublicRateLimitError, match="/test"):
            await public_market_data._public_request("/test", retry_on_failure=False)

    client.get.assert_awaited_once_with("https://api.coinbase.com/test", params=None)


@pytest.mark.asyncio
async def test_strict_stream_request_does_not_retry_network_failure_outside_budget():
    client = AsyncMock()
    client.get.side_effect = httpx.ConnectError("network unavailable")

    with patch.object(public_market_data.httpx, "AsyncClient", return_value=client):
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

    with (
        patch.object(public_market_data.httpx, "AsyncClient", return_value=client),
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


@pytest.mark.asyncio
async def test_retry_warning_logs_exception_class_and_repr(caplog):
    """Timeouts/transport failures must log WHO failed: exception class +
    repr, not just the endpoint (RED pre-fix: bare endpoint + str)."""
    import logging

    client = AsyncMock()
    client.get.side_effect = httpx.ConnectError("connection reset")
    with (
        patch.object(public_market_data.httpx, "AsyncClient", return_value=client),
        patch.object(public_market_data.asyncio, "sleep", new=AsyncMock()),
        caplog.at_level(logging.WARNING, logger="app.coinbase_api.public_market_data"),
    ):
        with pytest.raises(httpx.ConnectError):
            await public_market_data._public_request("/test")
    retry_lines = [
        record.getMessage()
        for record in caplog.records
        if "retrying" in record.getMessage()
    ]
    assert retry_lines, "no retry warning logged"
    assert "ConnectError" in retry_lines[0]
    assert "connection reset" in retry_lines[0]


@pytest.mark.asyncio
async def test_http_status_error_log_names_exception_class(caplog):
    """HTTP error logs name the exception class alongside status/body."""
    import logging

    response = MagicMock()
    response.status_code = 500
    response.text = "server exploded"
    response.request = httpx.Request("GET", "https://api.coinbase.com/test")
    response.raise_for_status.side_effect = httpx.HTTPStatusError(
        "boom", request=response.request, response=response
    )
    client = AsyncMock()
    client.get.return_value = response
    with (
        patch.object(public_market_data.httpx, "AsyncClient", return_value=client),
        caplog.at_level(logging.ERROR, logger="app.coinbase_api.public_market_data"),
    ):
        with pytest.raises(httpx.HTTPStatusError):
            await public_market_data._public_request("/test", retry_on_failure=False)
    error_lines = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert error_lines, "no error log emitted"
    assert "HTTPStatusError" in error_lines[0]


def test_endpoint_class_mapping():
    """Endpoint -> telemetry class mapping for the per-minute line."""
    classify = public_request_health._endpoint_class
    assert classify("/api/v3/brokerage/market/products/ETH-USD/ticker") == "ticker"
    assert classify("/api/v3/brokerage/market/products/ETH-USD/candles") == "candles"
    assert classify("/api/v3/brokerage/market/products") == "products"
    assert classify("/api/v3/brokerage/market/product_book") == "products"
    assert classify("/api/v3/brokerage/orders/historical/batch") == "other"


@pytest.mark.asyncio
async def test_minute_line_logs_counts_and_queue_depth(caplog):
    """The once-a-minute line carries per-class counts plus the ordinary
    reservation queue depth, then resets the buckets."""
    import logging

    # Reset first: other tests in the same process also record requests into
    # the shared minute bucket (seen as ticker=2 in the full suite).
    public_request_health._snapshot_endpoint_minute()
    public_request_health._record_endpoint_request(
        "/api/v3/brokerage/market/products/ETH-USD/ticker"
    )
    public_request_health._record_endpoint_request(
        "/api/v3/brokerage/market/products/ETH-USD/candles"
    )
    with caplog.at_level(logging.INFO, logger="app.coinbase_api.public_request_health"):
        line = await public_request_health.log_public_request_health(sample_delay=0.0)
    assert "ticker=1" in line and "candles=1" in line
    assert "ordinary_queue_depth=" in line
    after = public_request_health._snapshot_endpoint_minute()
    assert sum(after.values()) == 0, "buckets must reset after the minute line"


@pytest.mark.asyncio
async def test_loop_lag_overshoot_warns(caplog):
    """A loop-lag sample overshooting the threshold warns immediately."""
    import logging

    with caplog.at_level(logging.WARNING, logger="app.coinbase_api.public_request_health"):
        await public_request_health.log_public_request_health(
            sample_delay=0.0, lag_warning_threshold=-1.0
        )
    assert any("loop-lag" in record.getMessage() for record in caplog.records)
