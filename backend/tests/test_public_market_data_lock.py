"""
TDD tests for public_market_data._rate_lock thread safety.

Verifies that _rate_lock is a threading.Lock (loop-agnostic), so the
public market data rate limiter works correctly when called from both
the main event loop and the secondary event loop.
"""
import asyncio
import threading
import time
import unittest.mock as mock


# ─── Lock type helpers ────────────────────────────────────────────────────────
_THREADING_LOCK_TYPE = type(threading.Lock())


# ─── Tests ────────────────────────────────────────────────────────────────────


class TestRateLockType:
    def test_rate_lock_is_threading_lock(self):
        from app.coinbase_api import public_market_data
        assert type(public_market_data._rate_lock) is _THREADING_LOCK_TYPE

    def test_rate_lock_is_not_asyncio_lock(self):
        from app.coinbase_api import public_market_data
        assert not isinstance(public_market_data._rate_lock, asyncio.Lock)

    def test_rate_lock_supports_context_manager(self):
        """threading.Lock must work with plain `with` (no await)."""
        from app.coinbase_api import public_market_data
        acquired = False
        with public_market_data._rate_lock:
            acquired = True
        assert acquired


class TestRateLockCrossLoop:
    def test_rate_lock_acquirable_from_thread(self):
        """Lock must be acquirable inside a plain thread (no event loop)."""
        from app.coinbase_api import public_market_data

        errors = []

        def _thread_target():
            try:
                with public_market_data._rate_lock:
                    pass  # just acquire and release
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=_thread_target)
        t.start()
        t.join(timeout=2.0)
        assert not t.is_alive(), "thread timed out"
        assert errors == [], f"thread raised: {errors}"

    def test_rate_lock_acquirable_from_multiple_threads(self):
        """Multiple threads must be able to acquire the lock sequentially."""
        from app.coinbase_api import public_market_data

        acquired_count = []
        errors = []

        def _worker():
            try:
                with public_market_data._rate_lock:
                    acquired_count.append(1)
                    time.sleep(0.01)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)

        assert errors == [], f"threads raised: {errors}"
        assert len(acquired_count) == 5


class TestRateLimitFunctionality:
    def test_rate_limit_slot_reserved_before_sleep(self):
        """
        _last_request_time must be advanced (slot reserved) BEFORE
        asyncio.sleep is awaited, so concurrent callers don't compute
        the same wait and pile up.
        """
        from app.coinbase_api import public_market_data

        # Reset state
        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._priority_request_waiters = 0

        sleep_calls = []
        last_time_at_sleep = []

        asyncio.sleep

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            last_time_at_sleep.append(public_market_data._last_request_time)
            # Don't actually sleep

        with mock.patch("app.coinbase_api.public_market_data.asyncio.sleep", side_effect=mock_sleep), \
             mock.patch("httpx.AsyncClient") as mock_client_cls:
            # Mock httpx so _public_request doesn't actually make HTTP calls
            mock_resp = mock.MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {}
            mock_resp.raise_for_status = mock.MagicMock()
            mock_client_instance = mock.AsyncMock()
            mock_client_instance.__aenter__ = mock.AsyncMock(return_value=mock_client_instance)
            mock_client_instance.__aexit__ = mock.AsyncMock(return_value=False)
            mock_client_instance.get = mock.AsyncMock(return_value=mock_resp)
            mock_client_cls.return_value = mock_client_instance

            # First call: sets _last_request_time
            asyncio.run(
                public_market_data._public_request("/test")
            )
            first_time = public_market_data._last_request_time
            assert first_time > 0, "_last_request_time should be set after first call"

            # Second call immediately: should trigger sleep and reserve slot
            public_market_data._last_request_time = time.monotonic()  # Simulate recent request
            asyncio.run(
                public_market_data._public_request("/test")
            )

        # If sleep was called, the slot must have been reserved before sleep
        # (i.e., _last_request_time was already advanced when sleep started)
        if sleep_calls:
            assert all(d > 0 for d in sleep_calls), "sleep duration should be positive"
            assert max(sleep_calls) >= 0.19, "public Coinbase requests must retain five-per-second pacing"
            # Slot should be reserved BEFORE sleep — not zero
            assert all(t > 0 for t in last_time_at_sleep), \
                "_last_request_time must be set before asyncio.sleep is awaited"

    def test_transport_retry_reserves_a_new_public_request_slot(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        sleep_calls = []
        clock = {"now": 100.0}

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            clock["now"] += duration
            if duration == 0.5:
                public_market_data._last_request_time = 101.0

        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {}
        mock_resp.raise_for_status = mock.MagicMock()
        mock_client_instance = mock.AsyncMock()
        mock_client_instance.__aenter__ = mock.AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = mock.AsyncMock(return_value=False)
        mock_client_instance.get = mock.AsyncMock(side_effect=[RuntimeError("network failure"), mock_resp])

        with (
            mock.patch(
                "app.coinbase_api.public_market_data.time.monotonic",
                side_effect=lambda: clock["now"],
            ),
            mock.patch("app.coinbase_api.public_market_data.asyncio.sleep", side_effect=mock_sleep),
            mock.patch("httpx.AsyncClient", return_value=mock_client_instance),
        ):
            asyncio.run(public_market_data._public_request("/test"))

        assert len(sleep_calls) == 2
        assert sleep_calls[0] == 0.5
        assert abs(sleep_calls[1] - 0.7) < 1e-9

    def test_delayed_slot_cannot_start_inside_previous_physical_request_interval(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 100.0
        sleep_calls = []
        clock = {"now": 100.05}

        def mock_monotonic():
            return clock["now"]

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            clock["now"] += duration

        mock_resp = mock.MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {}
        mock_resp.raise_for_status = mock.MagicMock()
        mock_client_instance = mock.AsyncMock()
        mock_client_instance.__aenter__ = mock.AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = mock.AsyncMock(return_value=False)
        mock_client_instance.get = mock.AsyncMock(return_value=mock_resp)

        with mock.patch(
            "app.coinbase_api.public_market_data.time.monotonic",
            side_effect=mock_monotonic,
        ), mock.patch(
            "app.coinbase_api.public_market_data.asyncio.sleep", side_effect=mock_sleep,
        ), mock.patch(
            "httpx.AsyncClient", return_value=mock_client_instance,
        ):
            asyncio.run(public_market_data._public_request("/test"))

        assert len(sleep_calls) == 1
        assert abs(sleep_calls[0] - 0.15) < 1e-9
        mock_client_instance.get.assert_awaited_once()

    def test_priority_request_bypasses_legacy_future_reservation_tail(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 1000.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._priority_request_waiters = 0
        mock_resp = mock.MagicMock(status_code=200)
        mock_resp.json.return_value = {}
        mock_resp.raise_for_status = mock.MagicMock()
        mock_client_instance = mock.AsyncMock()
        mock_client_instance.__aenter__ = mock.AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = mock.AsyncMock(return_value=False)
        mock_client_instance.get = mock.AsyncMock(return_value=mock_resp)

        with (
            mock.patch("app.coinbase_api.public_market_data.time.monotonic", return_value=100.0),
            mock.patch("app.coinbase_api.public_market_data.asyncio.sleep", new=mock.AsyncMock()) as sleep,
            mock.patch("httpx.AsyncClient", return_value=mock_client_instance),
        ):
            asyncio.run(public_market_data._public_request("/test", priority=True))

        sleep.assert_not_awaited()
        assert public_market_data._priority_request_waiters == 0
        mock_client_instance.get.assert_awaited_once()

    def test_normal_request_yields_to_waiting_priority_request(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._priority_request_waiters = 1
        clock = {"now": 100.0}
        sleep_calls = []

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            clock["now"] += duration
            public_market_data._priority_request_waiters = 0

        mock_resp = mock.MagicMock(status_code=200)
        mock_resp.json.return_value = {}
        mock_resp.raise_for_status = mock.MagicMock()
        mock_client_instance = mock.AsyncMock()
        mock_client_instance.__aenter__ = mock.AsyncMock(return_value=mock_client_instance)
        mock_client_instance.__aexit__ = mock.AsyncMock(return_value=False)
        mock_client_instance.get = mock.AsyncMock(return_value=mock_resp)

        with (
            mock.patch(
                "app.coinbase_api.public_market_data.time.monotonic",
                side_effect=lambda: clock["now"],
            ),
            mock.patch("app.coinbase_api.public_market_data.asyncio.sleep", side_effect=mock_sleep),
            mock.patch("httpx.AsyncClient", return_value=mock_client_instance),
        ):
            asyncio.run(public_market_data._public_request("/test"))

        assert sleep_calls == [public_market_data.PUBLIC_REQUEST_MIN_INTERVAL_SECONDS]
        mock_client_instance.get.assert_awaited_once()

    def test_priority_overtakes_reserved_normal_tail_without_exceeding_physical_rate(self):
        from app.coinbase_api import public_market_data

        interval = public_market_data.PUBLIC_REQUEST_MIN_INTERVAL_SECONDS
        public_market_data._last_request_time = 100.0
        public_market_data._last_physical_request_time = 100.0 - interval
        public_market_data._priority_request_waiters = 0
        clock = {"now": 100.0}
        reservations_started = asyncio.Event()
        release_reservations = asyncio.Event()
        reservation_count = 0
        physical_starts = []

        async def physical_get(url, params=None):
            physical_starts.append((url.rsplit("/", 1)[-1], clock["now"]))
            response = mock.MagicMock(status_code=200)
            response.json.return_value = {}
            response.raise_for_status = mock.MagicMock()
            return response

        client = mock.AsyncMock()
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)
        client.get = mock.AsyncMock(side_effect=physical_get)

        async def run_test():
            real_sleep = asyncio.sleep

            async def sleep_without_recursion(duration):
                nonlocal reservation_count
                task = asyncio.current_task()
                if task is not None and task.get_name().startswith("normal-") \
                        and not release_reservations.is_set():
                    reservation_count += 1
                    if reservation_count == 2:
                        reservations_started.set()
                    await release_reservations.wait()
                clock["now"] += duration
                await real_sleep(0)

            with (
                mock.patch(
                    "app.coinbase_api.public_market_data.time.monotonic",
                    side_effect=lambda: clock["now"],
                ),
                mock.patch(
                    "app.coinbase_api.public_market_data.asyncio.sleep",
                    side_effect=sleep_without_recursion,
                ),
                mock.patch("httpx.AsyncClient", return_value=client),
            ):
                normal_one = asyncio.create_task(
                    public_market_data._public_request("/normal-one"),
                    name="normal-one",
                )
                normal_two = asyncio.create_task(
                    public_market_data._public_request("/normal-two"),
                    name="normal-two",
                )
                await reservations_started.wait()
                priority = asyncio.create_task(
                    public_market_data._public_request("/priority", priority=True),
                    name="priority",
                )
                await priority
                release_reservations.set()
                await asyncio.gather(normal_one, normal_two)

        asyncio.run(run_test())

        assert [name for name, _started in physical_starts] == ["priority", "normal-one", "normal-two"]
        assert all(
            later - earlier >= interval
            for (_name, earlier), (_next_name, later) in zip(physical_starts, physical_starts[1:])
        )
        assert public_market_data._priority_request_waiters == 0

    def test_cancelled_priority_request_releases_waiter_registration(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = time.monotonic()
        public_market_data._priority_request_waiters = 0
        sleep_started = asyncio.Event()

        async def blocking_sleep(_duration):
            sleep_started.set()
            await asyncio.Event().wait()

        async def run_test():
            with (
                mock.patch("app.coinbase_api.public_market_data.asyncio.sleep", side_effect=blocking_sleep),
                mock.patch("httpx.AsyncClient"),
            ):
                task = asyncio.create_task(public_market_data._public_request("/test", priority=True))
                await sleep_started.wait()
                assert public_market_data._priority_request_waiters == 1
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        asyncio.run(run_test())

        assert public_market_data._priority_request_waiters == 0
