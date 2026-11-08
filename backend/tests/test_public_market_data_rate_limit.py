import asyncio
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
    public_market_data._consecutive_held_requests = 0
    public_market_data._client_recycle_count = 0
    public_market_data._client_recycle_cooldown_until.clear()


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


# ---------------------------------------------------------------------------
# T-prod-pool-leak-v3643: ticket lifetime == connection lifetime
# ---------------------------------------------------------------------------


def _ok_response():
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={})
    return response


@pytest.mark.asyncio
async def test_cancelled_caller_holds_ticket_until_transport_completes():
    """Blocking transport + mid-get cancel: the ticket stays held until the
    transport completes, then releases. RED pre-fix: the finally releases
    the ticket on caller cancel while the connection is still stuck."""
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocking_get(url, params=None):
        entered.set()
        await release.wait()
        return _ok_response()

    client = AsyncMock()
    client.get.side_effect = blocking_get
    with patch.object(public_market_data.httpx, "AsyncClient", return_value=client):
        task = asyncio.create_task(public_market_data._public_request("/test"))
        assert await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Caller gone, transport still blocked: ticket must still be held.
        assert len(public_market_data._active_physical_tickets) == 1
        release.set()
        for _ in range(200):
            if not public_market_data._active_physical_tickets:
                break
            await asyncio.sleep(0.01)
        assert not public_market_data._active_physical_tickets


@pytest.mark.asyncio
async def test_eleven_cancels_leave_no_tickets_and_bounded_transports():
    """11 concurrent priority requests cancelled mid-flight: no stranded
    tickets, at most 4 concurrent transports, and every admitted transport
    runs to completion instead of being aborted by the caller cancel.
    RED pre-fix: caller cancel aborts the transport (completed == 0)."""
    current = 0
    max_seen = 0
    completed = 0
    release = asyncio.Event()

    async def gated_get(url, params=None):
        nonlocal current, max_seen, completed
        current += 1
        max_seen = max(max_seen, current)
        try:
            await release.wait()
            completed += 1
        finally:
            current -= 1
        return _ok_response()

    client = AsyncMock()
    client.get.side_effect = gated_get
    with patch.object(public_market_data.httpx, "AsyncClient", return_value=client):
        tasks = [
            asyncio.create_task(public_market_data._public_request("/test", priority=True))
            for _ in range(11)
        ]
        for _ in range(500):
            if current >= 4:
                break
            await asyncio.sleep(0.01)
        assert current == 4  # pool saturated before cancelling
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        release.set()
        for _ in range(500):
            if not public_market_data._active_physical_tickets and completed == 4:
                break
            await asyncio.sleep(0.01)
        assert not public_market_data._active_physical_tickets
        assert max_seen <= 4
        assert completed == 4


@pytest.mark.asyncio
async def test_orphaned_failed_transport_retrieves_exception_and_releases_ticket():
    """Caller cancelled (or 25s budget fired) then the shielded transport
    FAILS: the done-callback must retrieve the exception (no 'Task exception
    was never retrieved' noise / lost error) and still release the ticket.
    RED pre-fix: callback only releases; GC logs 'never retrieved'."""
    import gc

    entered = asyncio.Event()
    release = asyncio.Event()

    async def doomed_get(url, params=None):
        entered.set()
        await release.wait()
        raise httpx.ReadTimeout("server went quiet")

    client = AsyncMock()
    client.get.side_effect = doomed_get
    errors = []
    loop = asyncio.get_running_loop()
    old_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
    try:
        with patch.object(public_market_data.httpx, "AsyncClient", return_value=client):
            task = asyncio.create_task(public_market_data._public_request("/test"))
            assert await asyncio.wait_for(entered.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
            for _ in range(200):
                if not public_market_data._active_physical_tickets:
                    break
                await asyncio.sleep(0.01)
            assert not public_market_data._active_physical_tickets
            gc.collect()
            await asyncio.sleep(0.1)
            gc.collect()
            await asyncio.sleep(0.1)
    finally:
        loop.set_exception_handler(old_handler)
    never_retrieved = [ctx for ctx in errors if "never retrieved" in ctx.get("message", "")]
    assert not never_retrieved, never_retrieved


@pytest.mark.asyncio
async def test_pool_timeout_recycle_rate_limited_per_loop(monkeypatch):
    """A storm of simultaneous PoolTimeouts must recycle at most once per
    ~5s per loop — not one new client per failure. RED pre-fix: every
    PoolTimeout recycles unconditionally."""
    public_market_data.register_public_market_data_loop()
    try:
        loop = asyncio.get_running_loop()
        first = public_market_data._get_public_market_data_client()
        first.get = AsyncMock(side_effect=httpx.PoolTimeout("pool exhausted"))
        with pytest.raises(httpx.PoolTimeout):
            await public_market_data._public_request("/test", retry_on_failure=True)
        second = public_market_data._PUBLIC_HTTP_CLIENTS.get(loop)
        assert public_market_data._client_recycle_count == 1
        second.get = AsyncMock(side_effect=httpx.PoolTimeout("pool exhausted"))
        with pytest.raises(httpx.PoolTimeout):
            await public_market_data._public_request("/test", retry_on_failure=True)
        assert public_market_data._client_recycle_count == 1
        assert public_market_data._PUBLIC_HTTP_CLIENTS.get(loop) is second
    finally:
        public_market_data.unregister_public_market_data_loop()
        try:
            await public_market_data.close_public_market_data_clients()
        except RuntimeError:
            pass


@pytest.mark.asyncio
async def test_recycled_client_closed_after_bounded_drain(monkeypatch):
    """The replaced client stays open through a bounded drain (in-flight
    neighbours on it survive) and is aclosed after. RED pre-fix: aclosed
    immediately, killing neighbours' requests."""
    monkeypatch.setattr(public_market_data, "RECYCLED_CLIENT_DRAIN_SECONDS", 0.05)

    class FakeClient:
        def __init__(self):
            self.is_closed = False
            self.aclosed = asyncio.Event()

        async def aclose(self):
            self.is_closed = True
            self.aclosed.set()

    public_market_data.register_public_market_data_loop()
    try:
        loop = asyncio.get_running_loop()
        old = FakeClient()
        with public_market_data._public_http_client_lock:
            public_market_data._PUBLIC_HTTP_CLIENTS[loop] = old
        monkeypatch.setattr(
            public_market_data, "_new_public_market_data_client", FakeClient
        )
        assert public_market_data._recycle_public_market_data_client() is True
        assert old.is_closed is False  # drain window: neighbours survive
        assert await asyncio.wait_for(old.aclosed.wait(), timeout=5)
        assert old.is_closed is True
    finally:
        public_market_data.unregister_public_market_data_loop()
        try:
            await public_market_data.close_public_market_data_clients()
        except RuntimeError:
            pass


@pytest.mark.asyncio
async def test_shutdown_closes_pending_recycle_drain(monkeypatch):
    """Shutdown must not wait out the drain: closing cancels pending drain
    tasks and still closes the old client. RED pre-fix: no shutdown hook."""
    monkeypatch.setattr(public_market_data, "RECYCLED_CLIENT_DRAIN_SECONDS", 3600.0)

    class FakeClient:
        def __init__(self):
            self.is_closed = False
            self.aclosed = asyncio.Event()

        async def aclose(self):
            self.is_closed = True
            self.aclosed.set()

    public_market_data.register_public_market_data_loop()
    try:
        loop = asyncio.get_running_loop()
        old = FakeClient()
        with public_market_data._public_http_client_lock:
            public_market_data._PUBLIC_HTTP_CLIENTS[loop] = old
        monkeypatch.setattr(
            public_market_data, "_new_public_market_data_client", FakeClient
        )
        assert public_market_data._recycle_public_market_data_client() is True
        assert old.is_closed is False
        await asyncio.wait_for(
            public_market_data.close_public_market_data_clients(), timeout=5
        )
        assert await asyncio.wait_for(old.aclosed.wait(), timeout=5)
        assert old.is_closed is True
    finally:
        public_market_data.unregister_public_market_data_loop()


@pytest.mark.asyncio
async def test_pool_timeout_recycles_client_and_does_not_retry():
    """PoolTimeout on a pooled loop: replace the loop client (bounded
    background aclose of the old one), count the recycle, and fail to the
    caller — no immediate retry on a sick pool. RED pre-fix: retried once
    on the same client, no recycle."""
    public_market_data.register_public_market_data_loop()
    try:
        loop = asyncio.get_running_loop()
        old = public_market_data._get_public_market_data_client()
        old.get = AsyncMock(side_effect=httpx.PoolTimeout("pool exhausted"))
        with pytest.raises(httpx.PoolTimeout):
            await public_market_data._public_request("/test", retry_on_failure=True)
        assert old.get.await_count == 1
        assert public_market_data._client_recycle_count == 1
        new = public_market_data._PUBLIC_HTTP_CLIENTS.get(loop)
        assert new is not None and new is not old
    finally:
        public_market_data.unregister_public_market_data_loop()
        try:
            await public_market_data.close_public_market_data_clients()
        except RuntimeError:
            pass


@pytest.mark.asyncio
async def test_pool_timeout_on_own_client_raises_without_recycle():
    """PoolTimeout on a short-lived (unregistered-loop) client: raise to the
    caller with no retry and no recycle accounting."""
    client = AsyncMock()
    client.get = AsyncMock(side_effect=httpx.PoolTimeout("pool exhausted"))
    with patch.object(public_market_data.httpx, "AsyncClient", return_value=client):
        with pytest.raises(httpx.PoolTimeout):
            await public_market_data._public_request("/test", retry_on_failure=True)
    assert client.get.await_count == 1
    assert public_market_data._client_recycle_count == 0


@pytest.mark.asyncio
async def test_pool_stats_aggregate_across_all_registered_loops():
    """The minute line must see every loop's pool: candle traffic runs on a
    different registered loop than the probe, so sampling only the calling
    loop reads 0. RED pre-fix: only the calling loop's client is sampled."""
    from types import SimpleNamespace

    def fake_client(n_idle, n_busy):
        conns = (
            [SimpleNamespace(is_idle=lambda: True) for _ in range(n_idle)]
            + [SimpleNamespace(is_idle=lambda: False) for _ in range(n_busy)]
        )
        return SimpleNamespace(
            _transport=SimpleNamespace(_pool=SimpleNamespace(connections=conns))
        )

    running = asyncio.get_running_loop()
    other = asyncio.new_event_loop()
    try:
        with public_market_data._public_http_client_lock:
            public_market_data._PUBLIC_HTTP_CLIENTS[running] = fake_client(1, 2)
            public_market_data._PUBLIC_HTTP_CLIENTS[other] = fake_client(3, 0)
        stats = public_market_data._public_pool_stats()
        assert stats["pool_in_use"] == 2
        assert stats["pool_idle"] == 4
        assert stats["pool_loops"] == 2
    finally:
        with public_market_data._public_http_client_lock:
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(running, None)
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(other, None)
        other.close()


@pytest.mark.asyncio
async def test_minute_line_logged_at_warning_with_pool_stats(caplog):
    """The minute health line must survive prod's default WARNING root level
    and carry pool stats. RED pre-fix: emitted at INFO (dropped when
    LOG_LEVEL is unset) with no pool fields."""
    import logging

    public_market_data._active_physical_tickets.add(999)
    try:
        with caplog.at_level(logging.WARNING):
            line = await public_request_health.log_public_request_health(sample_delay=0.0)
    finally:
        public_market_data._active_physical_tickets.discard(999)
    assert "active_tickets=1" in line
    assert "pool_in_use=" in line and "pool_idle=" in line
    assert "client_recycles=" in line
    assert any(
        record.levelno == logging.WARNING and "Public request health" in record.getMessage()
        for record in caplog.records
    )


def test_client_pool_counts_reads_a_real_httpx_client(caplog):
    """No fake: the real httpx attribute path must exist and be read (no WARNING)."""
    import logging as _logging
    import httpx
    from app.coinbase_api import public_market_data as pmd

    from types import SimpleNamespace
    # No request is sent, so the client needs no close. Inject two connection
    # stubs into the REAL pool: one idle, one busy. A wrong attribute path
    # would read (0, 0) silently; the real path must report (1, 1).
    client = httpx.AsyncClient()
    pool = client._transport._pool
    pool._connections.extend([
        SimpleNamespace(is_idle=lambda: True),
        SimpleNamespace(is_idle=lambda: False),
    ])
    with caplog.at_level(_logging.WARNING, logger=pmd.logger.name):
        in_use, idle = pmd._client_pool_counts(client)
    assert (in_use, idle) == (1, 1)
    assert not [r for r in caplog.records if "pool stats unreadable" in r.getMessage()]


def test_client_pool_counts_warns_once_when_unreadable(caplog):
    import logging as _logging
    from types import SimpleNamespace
    from app.coinbase_api import public_market_data as pmd

    pmd._pool_read_warned = False
    broken = SimpleNamespace(_transport=SimpleNamespace(pool=SimpleNamespace()))
    with caplog.at_level(_logging.WARNING, logger=pmd.logger.name):
        assert pmd._client_pool_counts(broken) == (0, 0)
        assert pmd._client_pool_counts(broken) == (0, 0)
    warnings = [r for r in caplog.records if "pool stats unreadable" in r.getMessage()]
    assert len(warnings) == 1
    pmd._pool_read_warned = False
