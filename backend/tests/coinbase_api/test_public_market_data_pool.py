"""
Tests for the per-loop pooled public market data HTTP client.

Covers the explicit client pool added to
``backend/app/coinbase_api/public_market_data.py``:

1. Every owning loop closes its pool client on shutdown (main ``shutdown_event``,
   ``stop_secondary_loop``, and the monitor shutdown path).
2. Real-client lifecycle against a fake transport (no live network, and nothing
   mocked standing in for the pool itself).
3. Audit proving no nested ``asyncio.run`` exists in any pool path.
4. Weak-key retention: dead loops evict, new loops rebalance to a fresh client.
5. Close/reopen/shutdown/concurrency: double-close safe, reopen after close,
   per-loop isolation, concurrent borrow/return.
"""
import asyncio
import gc
import inspect
import re
import threading
import time
import weakref
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

# Captured before any test patches httpx.AsyncClient: factories below must build
# REAL clients (never the patched mock) so the pool itself stays under test.
_REAL_ASYNC_CLIENT = httpx.AsyncClient


@pytest.fixture(autouse=True)
def reset_pool_state():
    """Reset rate-limiter globals and drop pool entries this test added."""
    from app.coinbase_api import public_market_data

    public_market_data._last_request_time = 0.0
    public_market_data._last_physical_request_time = 0.0
    public_market_data._next_physical_ticket = 0
    public_market_data._pending_physical_requests.clear()
    public_market_data._active_physical_tickets.clear()
    public_market_data._consecutive_priority_requests = 0
    public_market_data._consecutive_held_requests = 0
    public_market_data._public_rate_limit_cooldown_until = 0.0
    public_market_data._priority_request_waiters = 0
    keys_before = set(map(id, public_market_data._PUBLIC_HTTP_CLIENTS.keys()))
    registered_before = set(map(id, public_market_data._REGISTERED_POOL_LOOPS))
    yield
    for key in list(public_market_data._PUBLIC_HTTP_CLIENTS.keys()):
        if id(key) not in keys_before:
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(key, None)
    for loop in list(public_market_data._REGISTERED_POOL_LOOPS):
        if id(loop) not in registered_before:
            public_market_data._REGISTERED_POOL_LOOPS.discard(loop)


async def _register_current_loop():
    """Opt the running loop into the pool (helper for run_until_complete tests)."""
    from app.coinbase_api import public_market_data
    public_market_data.register_public_market_data_loop()


def _real_client_factory(seen_requests=None, created=None, **overrides):
    """Build a factory producing REAL AsyncClients on a fake (no-network) transport."""

    def _handler(request):
        if seen_requests is not None:
            seen_requests.append(request)
        return httpx.Response(200, json={"price": "123.45"})

    def _factory(**kwargs):
        kwargs.update(overrides)
        client = _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(_handler), **kwargs)
        if created is not None:
            created.append((client, kwargs))
        return client

    return _factory


class TestMainShutdownClosesPoolClient:
    """Main-loop shutdown must close the pooled public HTTP client."""

    @pytest.mark.asyncio
    async def test_shutdown_event_without_trading_closes_pool_client(self):
        """Happy path: shutdown_event() awaits close with trading off."""
        import app.main as main_module
        from app.coinbase_api import public_market_data
        from app.main import app, shutdown_event

        saved = {}
        for attr in ("trading_started", "scheduler_started", "tts_executor"):
            saved[attr] = getattr(app.state, attr, None)
        app.state.trading_started = False
        app.state.scheduler_started = False
        app.state.tts_executor = MagicMock()
        try:
            with patch("app.main.limit_order_monitor_task", None), \
                 patch("app.main.order_reconciliation_monitor_task", None), \
                 patch("app.main.missing_order_detector_task", None), \
                 patch("app.main.loop_lag_sampler_task", None), \
                 patch("app.monitor.scheduler.scheduler"), \
                 patch("app.services.exchange_service.clear_exchange_client_cache"), \
                 patch("app.services.market_metrics_service.close_shared_session", new_callable=AsyncMock), \
                 patch("app.redis_client.close_redis", new_callable=AsyncMock), \
                 patch("app.main.stop_market_stream", new_callable=AsyncMock), \
                 patch.object(public_market_data, "close_public_market_data_clients",
                              new_callable=AsyncMock) as mock_close:
                await shutdown_event()

            mock_close.assert_awaited_once_with()
            assert main_module is not None  # keeps module binding used above honest
        finally:
            for attr, value in saved.items():
                if value is None:
                    try:
                        delattr(app.state, attr)
                    except AttributeError:
                        pass
                else:
                    setattr(app.state, attr, value)

    @pytest.mark.asyncio
    async def test_monitor_shutdown_stops_monitors_and_closes_pool_client(self):
        """Monitor path: trading shutdown stops every monitor AND closes the pool client."""
        import app.main as main_module
        from app.coinbase_api import public_market_data
        from app.main import app, shutdown_event

        saved = {}
        for attr in ("trading_started", "scheduler_started", "tts_executor"):
            saved[attr] = getattr(app.state, attr, None)
        app.state.trading_started = True
        app.state.scheduler_started = False
        app.state.tts_executor = MagicMock()
        try:
            with patch("app.main.shutdown_manager") as mock_sm, \
                 patch("app.main.price_monitor") as price_monitor, \
                 patch("app.main.perps_monitor") as perps_monitor, \
                 patch("app.main.stop_prop_guard_monitor", new_callable=AsyncMock) as mock_prop, \
                 patch("app.main.stop_speculative_calibration_monitor", new_callable=AsyncMock) as mock_spec, \
                 patch("app.main.stop_position_coin_audit_monitor", new_callable=AsyncMock) as mock_audit, \
                 patch("app.main.limit_order_monitor_task", None), \
                 patch("app.main.order_reconciliation_monitor_task", None), \
                 patch("app.main.missing_order_detector_task", None), \
                 patch("app.main.loop_lag_sampler_task", None), \
                 patch("app.monitor.scheduler.scheduler"), \
                 patch("app.services.exchange_service.clear_exchange_client_cache"), \
                 patch("app.services.market_metrics_service.close_shared_session", new_callable=AsyncMock), \
                 patch("app.redis_client.close_redis", new_callable=AsyncMock), \
                 patch("app.main.stop_market_stream", new_callable=AsyncMock), \
                 patch.object(public_market_data, "close_public_market_data_clients",
                              new_callable=AsyncMock) as mock_close:
                mock_sm.prepare_shutdown = AsyncMock(return_value={"ready": True, "message": "OK"})
                price_monitor.stop = AsyncMock()
                perps_monitor.stop = AsyncMock()
                await shutdown_event()

            price_monitor.stop.assert_awaited_once_with()
            perps_monitor.stop.assert_awaited_once_with()
            mock_prop.assert_awaited_once_with()
            mock_spec.assert_awaited_once_with()
            mock_audit.assert_awaited_once_with()
            mock_close.assert_awaited_once_with()
            assert main_module is not None
        finally:
            for attr, value in saved.items():
                if value is None:
                    try:
                        delattr(app.state, attr)
                    except AttributeError:
                        pass
                else:
                    setattr(app.state, attr, value)


class TestSecondaryLoopShutdownClosesPoolClient:
    """Secondary-loop shutdown must close that loop's pooled client."""

    def test_stop_secondary_loop_closes_pool_client(self):
        """Happy path: stop_secondary_loop() closes the secondary loop's client and loop."""
        import app.secondary_loop as secondary_loop
        from app.coinbase_api import public_market_data

        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        secondary_loop._loop = loop
        secondary_loop._thread = thread
        secondary_loop._engine = None
        secondary_loop._session_maker = None
        thread.start()
        deadline = time.monotonic() + 5.0
        while not loop.is_running() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert loop.is_running(), "secondary loop did not start"

        client = _REAL_ASYNC_CLIENT()

        async def _seed():
            public_market_data._PUBLIC_HTTP_CLIENTS[asyncio.get_running_loop()] = client

        try:
            asyncio.run_coroutine_threadsafe(_seed(), loop).result(timeout=5)
            assert public_market_data._PUBLIC_HTTP_CLIENTS.get(loop) is client
            assert not client.is_closed

            secondary_loop.stop_secondary_loop()

            assert client.is_closed, "pool client was not closed on secondary-loop stop"
            assert loop.is_closed()
            assert secondary_loop._loop is None
            assert secondary_loop._thread is None
            assert public_market_data._PUBLIC_HTTP_CLIENTS.get(loop) is None
        finally:
            secondary_loop._loop = None
            secondary_loop._thread = None
            secondary_loop._engine = None
            secondary_loop._session_maker = None
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(loop, None)
            if not loop.is_closed():
                loop.close()
            if not client.is_closed:
                closer = asyncio.new_event_loop()
                try:
                    closer.run_until_complete(client.aclose())
                finally:
                    closer.close()


class TestNoNestedAsyncioRun:
    """No pool path may nest asyncio.run (deadlock on a running loop)."""

    def test_pool_paths_contain_no_nested_asyncio_run(self):
        """Audit: introducing asyncio.run in any pool path fails this test."""
        import app.coinbase_api.public_market_data as pool_module
        import app.main as main_module
        import app.secondary_loop as secondary_loop

        nested_run = re.compile(r"asyncio\s*\.\s*run\s*\(")
        assert not nested_run.search(inspect.getsource(pool_module)), \
            "asyncio.run() must never appear in the pooled public-market-data module"
        assert not nested_run.search(inspect.getsource(secondary_loop.stop_secondary_loop)), \
            "asyncio.run() must never appear in the secondary-loop pool-close path"
        assert not nested_run.search(inspect.getsource(main_module.shutdown_event)), \
            "asyncio.run() must never appear in the main shutdown pool-close path"

    def test_pool_module_imports_no_run_helper(self):
        """Edge case: `from asyncio import run` alias would dodge the dotted-name audit."""
        import app.coinbase_api.public_market_data as pool_module

        assert getattr(pool_module, "run", None) is None, \
            "pool module must not alias asyncio.run into its namespace"


class TestRealClientLifecycle:
    """End-to-end pool behavior with a REAL client on a fake transport."""

    @pytest.mark.asyncio
    async def test_pooled_requests_reuse_bounded_real_client(self):
        """Happy path: two requests share one real bounded client; no live network."""
        from app.coinbase_api import public_market_data

        seen_requests = []
        created = []
        public_market_data.register_public_market_data_loop()
        with patch.object(public_market_data.httpx, "AsyncClient",
                          side_effect=_real_client_factory(seen_requests, created)), \
             patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", 0.0):
            try:
                first = await public_market_data._public_request("/markets", priority=True)
                second = await public_market_data._public_request("/markets", priority=True)
            finally:
                await public_market_data.close_public_market_data_clients()

        assert first == {"price": "123.45"}
        assert second == {"price": "123.45"}
        assert len(seen_requests) == 2, "each request must hit the (fake) transport"
        assert len(created) == 1, "pool must create exactly one client per loop"
        client, kwargs = created[0]
        assert isinstance(client, _REAL_ASYNC_CLIENT)
        assert client.is_closed, "teardown close must close the real client"
        assert kwargs["timeout"] == 10.0
        assert kwargs["limits"].max_connections == public_market_data.PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT
        assert kwargs["limits"].max_keepalive_connections == \
            public_market_data.PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT

    @pytest.mark.asyncio
    async def test_real_client_error_propagates_without_retry_when_disabled(self):
        """Failure case: transport errors surface (no silent swallow by the pool)."""
        from app.coinbase_api import public_market_data

        def _failing(request):
            raise httpx.ConnectError("fake transport down")

        def _factory(**kwargs):
            return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(_failing), **kwargs)

        public_market_data.register_public_market_data_loop()
        with patch.object(public_market_data.httpx, "AsyncClient", side_effect=_factory), \
             patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", 0.0):
            try:
                with pytest.raises(httpx.ConnectError, match="fake transport down"):
                    await public_market_data._public_request("/markets", retry_on_failure=False)
            finally:
                await public_market_data.close_public_market_data_clients()


class TestWeakKeyRetention:
    """Dead loops must not pin clients; new loops rebalance to a fresh client."""

    def test_dead_loop_entry_evicts_and_new_loop_gets_fresh_client(self):
        """Happy path: closing a loop evicts its entry; the next loop gets a new bounded client."""
        from app.coinbase_api import public_market_data

        created = []
        keys_before = set(map(id, public_market_data._PUBLIC_HTTP_CLIENTS.keys()))

        async def _get_client():
            return public_market_data._get_public_market_data_client()

        loop_a = asyncio.new_event_loop()
        loop_ref = weakref.ref(loop_a)
        loop_b = asyncio.new_event_loop()
        try:
            with patch.object(public_market_data.httpx, "AsyncClient",
                              side_effect=_real_client_factory(created=created)):
                loop_a.run_until_complete(_register_current_loop())
                client_a = loop_a.run_until_complete(_get_client())
                loop_b.run_until_complete(_register_current_loop())
                assert public_market_data._PUBLIC_HTTP_CLIENTS.get(loop_a) is client_a

                loop_a.close()
                del loop_a
                gc.collect()

                assert loop_ref() is None, "closed loop must be collectable (weak keys only)"
                assert set(map(id, public_market_data._PUBLIC_HTTP_CLIENTS.keys())) == keys_before, \
                    "dead loop entry must be evicted"
                assert list(public_market_data._REGISTERED_POOL_LOOPS) == [loop_b], \
                    "dead loop registration must be evicted"
                assert len(created) == 1

                client_b = loop_b.run_until_complete(_get_client())
                assert client_b is not client_a, "pool must rebalance to a fresh client"
                assert len(created) == 2
                _, kwargs_b = created[1]
                assert kwargs_b["limits"].max_connections == \
                    public_market_data.PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT
        finally:
            closer = asyncio.new_event_loop()
            try:
                for client, _ in created:
                    if not client.is_closed:
                        closer.run_until_complete(client.aclose())
            finally:
                closer.close()
            if not loop_b.is_closed():
                loop_b.close()

    def test_live_loop_entry_survives_gc(self):
        """Edge case: GC must not evict the entry of a loop that is still alive."""
        from app.coinbase_api import public_market_data

        async def _get_client():
            return public_market_data._get_public_market_data_client()

        loop = asyncio.new_event_loop()
        client = None
        try:
            with patch.object(public_market_data.httpx, "AsyncClient",
                              side_effect=_real_client_factory()):
                loop.run_until_complete(_register_current_loop())
                client = loop.run_until_complete(_get_client())
                gc.collect()
                assert public_market_data._PUBLIC_HTTP_CLIENTS.get(loop) is client
        finally:
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(loop, None)
            loop.close()
            if client is not None and not client.is_closed:
                closer = asyncio.new_event_loop()
                try:
                    closer.run_until_complete(client.aclose())
                finally:
                    closer.close()


class TestCloseReopenConcurrency:
    """Double-close safety, reopen-after-close, isolation, concurrent borrow/return."""

    @pytest.mark.asyncio
    async def test_double_close_is_safe(self):
        """Edge case: closing twice neither raises nor creates a second client."""
        from app.coinbase_api import public_market_data

        created = []
        public_market_data.register_public_market_data_loop()
        with patch.object(public_market_data.httpx, "AsyncClient",
                          side_effect=_real_client_factory(created=created)):
            client = public_market_data._get_public_market_data_client()
            await public_market_data.close_public_market_data_clients()
            assert client.is_closed
            await public_market_data.close_public_market_data_clients()

        assert len(created) == 1, "double close must not create a replacement client"
        assert client.is_closed

    @pytest.mark.asyncio
    async def test_reopen_after_close_creates_fresh_client(self):
        """Happy path: after close, the next borrow opens a new usable client."""
        from app.coinbase_api import public_market_data

        created = []
        public_market_data.register_public_market_data_loop()
        with patch.object(public_market_data.httpx, "AsyncClient",
                          side_effect=_real_client_factory(created=created)):
            try:
                first = public_market_data._get_public_market_data_client()
                await public_market_data.close_public_market_data_clients()
                assert first.is_closed

                public_market_data.register_public_market_data_loop()
                second = public_market_data._get_public_market_data_client()
                assert second is not first
                assert not second.is_closed
                assert len(created) == 2
            finally:
                await public_market_data.close_public_market_data_clients()

        assert second.is_closed

    def test_close_leaves_other_loop_client_open(self):
        """Edge case: closing one loop's client never touches another loop's client."""
        from app.coinbase_api import public_market_data

        async def _get_client():
            return public_market_data._get_public_market_data_client()

        async def _close_own_client():
            await public_market_data.close_public_market_data_clients()

        loop_a = asyncio.new_event_loop()
        loop_b = asyncio.new_event_loop()
        client_b = None
        try:
            with patch.object(public_market_data.httpx, "AsyncClient",
                              side_effect=_real_client_factory()):
                loop_a.run_until_complete(_register_current_loop())
                loop_b.run_until_complete(_register_current_loop())
                client_a = loop_a.run_until_complete(_get_client())
                client_b = loop_b.run_until_complete(_get_client())
                assert client_a is not client_b

                loop_a.run_until_complete(_close_own_client())

                assert client_a.is_closed
                assert not client_b.is_closed
                assert public_market_data._PUBLIC_HTTP_CLIENTS.get(loop_b) is client_b
        finally:
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(loop_a, None)
            public_market_data._PUBLIC_HTTP_CLIENTS.pop(loop_b, None)
            if client_b is not None and not client_b.is_closed:
                closer = asyncio.new_event_loop()
                try:
                    closer.run_until_complete(client_b.aclose())
                finally:
                    closer.close()
            loop_a.close()
            loop_b.close()

    @pytest.mark.asyncio
    async def test_concurrent_borrow_returns_single_shared_client(self):
        """Concurrency: many tasks borrowing at once share exactly one client."""
        from app.coinbase_api import public_market_data

        created = []

        async def _borrow():
            return public_market_data._get_public_market_data_client()

        public_market_data.register_public_market_data_loop()
        with patch.object(public_market_data.httpx, "AsyncClient",
                          side_effect=_real_client_factory(created=created)):
            try:
                clients = await asyncio.gather(*(_borrow() for _ in range(16)))
            finally:
                await public_market_data.close_public_market_data_clients()

        assert len(created) == 1, "concurrent borrowers must share one pooled client"
        assert all(client is clients[0] for client in clients)


class TestOneShotLoopLifecycle:
    """Terra BLOCKING finding: a one-shot asyncio.run loop must not leak a pooled client."""

    def test_oneshot_asyncio_run_leaves_no_open_pooled_client(self):
        """Repro: asyncio.run(_public_request(...)) left client.is_closed False."""
        from app.coinbase_api import public_market_data

        created = []
        with patch.object(public_market_data.httpx, "AsyncClient",
                          side_effect=_real_client_factory(created=created)), \
             patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", 0.0):
            result = asyncio.run(public_market_data._public_request("/markets", priority=True))

        assert result == {"price": "123.45"}
        assert len(created) == 1, "one request must build exactly one short-lived client"
        client, _ = created[0]
        assert client.is_closed, "one-shot request must close its short-lived client"

    @pytest.mark.asyncio
    async def test_registered_loop_reuses_one_pooled_client(self):
        """Opted-in loops keep pooling: two requests share one client that outlives the calls."""
        from app.coinbase_api import public_market_data

        created = []
        public_market_data.register_public_market_data_loop()
        try:
            with patch.object(public_market_data.httpx, "AsyncClient",
                              side_effect=_real_client_factory(created=created)), \
                 patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", 0.0):
                first = await public_market_data._public_request("/markets", priority=True)
                second = await public_market_data._public_request("/markets", priority=True)
        finally:
            await public_market_data.close_public_market_data_clients()

        assert first == {"price": "123.45"}
        assert second == {"price": "123.45"}
        assert len(created) == 1, "registered loop must reuse one pooled client"
        client, _ = created[0]
        assert client.is_closed, "teardown close must close the pooled client"
