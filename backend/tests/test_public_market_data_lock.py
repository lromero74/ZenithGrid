"""
TDD tests for public_market_data._rate_lock thread safety.

Verifies that _rate_lock is a threading.Lock (loop-agnostic), so the
public market data rate limiter works correctly when called from both
the main event loop and the secondary event loop.
"""
import asyncio
import math
from types import SimpleNamespace
import threading
import time
import unittest.mock as mock


# ─── Lock type helpers ────────────────────────────────────────────────────────
_THREADING_LOCK_TYPE = type(threading.Lock())


# ─── Tests ────────────────────────────────────────────────────────────────────



class _FrozenModuleClock:
    """Stand-in for the ``time`` name inside public_market_data only.

    Patching the global ``time.monotonic`` also freezes asyncio's loop clock and hangs
    the test; this replaces only the module's reference and delegates everything else.
    """

    def __init__(self, now: float):
        self._now = now

    def monotonic(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds

    def __getattr__(self, name):
        return getattr(time, name)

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
    def setup_method(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._next_physical_ticket = 0
        public_market_data._pending_physical_requests.clear()
        public_market_data._active_physical_tickets.clear()
        public_market_data._consecutive_priority_requests = 0
        public_market_data._public_rate_limit_cooldown_until = 0.0
        public_market_data._priority_request_waiters = 0

    def test_public_requests_reuse_client_within_event_loop(self):
        from app.coinbase_api import public_market_data

        response = mock.MagicMock()
        response.status_code = 200
        response.json.return_value = {"ok": True}
        response.raise_for_status = mock.MagicMock()
        client = mock.AsyncMock()
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)
        client.get = mock.AsyncMock(return_value=response)

        async def run_requests():
            public_market_data.register_public_market_data_loop()
            tier_token = public_market_data.public_request_tier.set(public_market_data.TIER_HELD)
            try:
                with mock.patch(
                    "app.coinbase_api.public_market_data.httpx.AsyncClient",
                    return_value=client,
                ) as client_factory:
                    assert await public_market_data._public_request("/first") == {"ok": True}
                    assert await public_market_data._public_request("/second") == {"ok": True}
                    assert client_factory.call_count == 1
                    assert client.get.await_count == 2
                    limits = client_factory.call_args.kwargs["limits"]
                    assert limits.max_connections == public_market_data.PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT
                    assert limits.max_keepalive_connections == public_market_data.PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT
            finally:
                public_market_data.public_request_tier.reset(tier_token)

        asyncio.run(run_requests())

    def test_public_clients_are_isolated_between_event_loops(self):
        from app.coinbase_api import public_market_data

        first_client = mock.AsyncMock()
        second_client = mock.AsyncMock()

        async def get_client():
            public_market_data.register_public_market_data_loop()
            return public_market_data._get_public_market_data_client()

        with mock.patch(
            "app.coinbase_api.public_market_data.httpx.AsyncClient",
            side_effect=[first_client, second_client],
        ) as client_factory:
            first = asyncio.run(get_client())
            second = asyncio.run(get_client())

        assert first is first_client
        assert second is second_client
        assert first is not second
        assert client_factory.call_count == 2

    def test_close_public_client_closes_and_removes_current_loop_client(self):
        from app.coinbase_api import public_market_data

        client = mock.AsyncMock()
        client.is_closed = False

        async def close_client():
            public_market_data.register_public_market_data_loop()
            assert public_market_data._get_public_market_data_client() is client
            await public_market_data.close_public_market_data_clients()
            # Scope the removal assertion to this loop: other tests may leave
            # pooled clients on already-collected loops (weak-key zombies are
            # reaped only by GC), so global emptiness is order-dependent.
            assert asyncio.get_running_loop() not in public_market_data._PUBLIC_HTTP_CLIENTS

        with mock.patch(
            "app.coinbase_api.public_market_data.httpx.AsyncClient",
            return_value=client,
        ):
            asyncio.run(close_client())

        client.aclose.assert_awaited_once()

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
        public_market_data._public_rate_limit_cooldown_until = 0.0
        public_market_data._priority_request_waiters = 0

        sleep_calls = []
        last_time_at_sleep = []

        asyncio.sleep

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            last_time_at_sleep.append(public_market_data._last_request_time)
            # Don't really sleep: advance the fake clock instead, so the pacer's
            # deadline check terminates exactly as a real sleep would.
            fake_clock.advance(duration)

        # Freeze the clock the pacer reads: a real-clock "recent request" let event-loop
        # startup delay under load shrink the wait below the 0.2 s spacing (flaky 0.153).
        frozen_now = 1000.0
        fake_clock = _FrozenModuleClock(frozen_now)
        with mock.patch("app.coinbase_api.public_market_data.asyncio.sleep", side_effect=mock_sleep), \
             mock.patch.object(public_market_data, "time", fake_clock), \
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

            # Second call at the SAME frozen instant: wait must be exactly the 0.2 s spacing
            public_market_data._last_request_time = frozen_now  # Simulate recent request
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

    def test_physical_requests_overlap_up_to_pool_size_while_prior_response_in_flight(self):
        # Bounded-pool contract (PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT > 1): a
        # second request takes a free pool lane instead of waiting for the
        # prior response, so both are in flight at once (up to the pool size).
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._priority_request_waiters = 0
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        active_requests = 0
        peak_active_requests = 0

        async def physical_get(_url, params=None):
            nonlocal active_requests, peak_active_requests
            active_requests += 1
            peak_active_requests = max(peak_active_requests, active_requests)
            if not first_started.is_set():
                first_started.set()
                await release_first.wait()
            active_requests -= 1
            response = mock.MagicMock(status_code=200)
            response.json.return_value = {}
            response.raise_for_status = mock.MagicMock()
            return response

        client = mock.AsyncMock()
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)
        client.get = mock.AsyncMock(side_effect=physical_get)

        async def run_test():
            with (
                mock.patch(
                    "app.coinbase_api.public_market_data.PUBLIC_REQUEST_MIN_INTERVAL_SECONDS",
                    0.001,
                ),
                mock.patch("httpx.AsyncClient", return_value=client),
            ):
                first = asyncio.create_task(public_market_data._public_request("/first"))
                await first_started.wait()
                second = asyncio.create_task(public_market_data._public_request("/second"))
                await asyncio.sleep(0.01)
                assert client.get.await_count == 2
                release_first.set()
                await asyncio.gather(first, second)

        asyncio.run(run_test())

        assert peak_active_requests == 2
        assert client.get.await_count == 2

    def test_physical_429_cools_all_public_callers_before_another_endpoint_starts(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._priority_request_waiters = 0
        clock = {"now": 100.0}
        sleep_calls = []
        rate_limited = mock.MagicMock(status_code=429)
        success = mock.MagicMock(status_code=200)
        success.json.return_value = {}
        success.raise_for_status = mock.MagicMock()
        client = mock.AsyncMock()
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)
        client.get = mock.AsyncMock(side_effect=[rate_limited, success])

        async def mock_sleep(duration):
            sleep_calls.append(duration)
            clock["now"] += duration

        async def run_test():
            throttled = False
            with (
                mock.patch(
                    "app.coinbase_api.public_market_data.time.monotonic",
                    side_effect=lambda: clock["now"],
                ),
                mock.patch(
                    "app.coinbase_api.public_market_data.asyncio.sleep",
                    side_effect=mock_sleep,
                ),
                mock.patch("httpx.AsyncClient", return_value=client),
            ):
                try:
                    await public_market_data._public_request(
                        "/first",
                        retry_on_failure=False,
                        notify_rate_limit=False,
                    )
                except public_market_data.PublicRateLimitError:
                    throttled = True
                assert throttled
                await public_market_data._public_request("/second")

        asyncio.run(run_test())

        assert abs(sum(sleep_calls) - public_market_data.PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS) < 1e-9
        assert client.get.await_count == 2

    def test_cancelled_physical_ticket_cleans_up_and_does_not_block_the_next_caller(self):
        # Bounded-pool contract: with a free lane the cancelled request emits
        # immediately (it no longer waits behind the in-flight one), so it is
        # already done when cancel() lands. The regression under test is the
        # cleanup: its ticket leaves the pool/pending state and the next
        # caller still proceeds.
        from app.coinbase_api import public_market_data

        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def physical_get(url, params=None):
            if url.endswith("/first"):
                first_started.set()
                await release_first.wait()
            response = mock.MagicMock(status_code=200)
            response.json.return_value = {}
            response.raise_for_status = mock.MagicMock()
            return response

        client = mock.AsyncMock()
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)
        client.get = mock.AsyncMock(side_effect=physical_get)

        async def run_test():
            with (
                mock.patch(
                    "app.coinbase_api.public_market_data.PUBLIC_REQUEST_MIN_INTERVAL_SECONDS",
                    0.001,
                ),
                mock.patch("httpx.AsyncClient", return_value=client),
            ):
                first = asyncio.create_task(public_market_data._public_request("/first"))
                await first_started.wait()
                cancelled = asyncio.create_task(public_market_data._public_request("/cancelled"))
                await asyncio.sleep(0.01)
                cancelled.cancel()
                try:
                    await cancelled
                except asyncio.CancelledError:
                    pass
                third = asyncio.create_task(public_market_data._public_request("/third"))
                release_first.set()
                await asyncio.wait_for(asyncio.gather(first, third), timeout=1.0)

        asyncio.run(run_test())

        started_urls = [call.args[0] for call in client.get.await_args_list]
        assert started_urls == [
            f"{public_market_data.BASE_URL}/first",
            f"{public_market_data.BASE_URL}/cancelled",
            f"{public_market_data.BASE_URL}/third",
        ]
        assert public_market_data._pending_physical_requests == {}
        assert public_market_data._active_physical_tickets == set()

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
            mock.patch(
                "app.coinbase_api.public_market_data.asyncio.sleep",
                new=mock.AsyncMock(side_effect=AssertionError("serving ticket must not yield")),
            ) as sleep,
            mock.patch("httpx.AsyncClient", return_value=mock_client_instance),
        ):
            asyncio.run(public_market_data._public_request("/test", priority=True))

        sleep.assert_not_awaited()
        assert public_market_data._priority_request_waiters == 0
        mock_client_instance.get.assert_awaited_once()

    def test_serving_normal_ticket_does_not_deadlock_behind_later_priority_waiter(self):
        from app.coinbase_api import public_market_data

        public_market_data._last_request_time = 0.0
        public_market_data._last_physical_request_time = 0.0
        public_market_data._priority_request_waiters = 1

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
                return_value=100.0,
            ),
            mock.patch(
                "app.coinbase_api.public_market_data.asyncio.sleep",
                new=mock.AsyncMock(side_effect=AssertionError("serving ticket must not yield")),
            ) as sleep,
            mock.patch("httpx.AsyncClient", return_value=mock_client_instance),
        ):
            asyncio.run(public_market_data._public_request("/test"))

        sleep.assert_not_awaited()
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

    def test_queued_normal_request_uses_free_lane_while_earlier_request_in_flight(self):
        # Bounded-pool contract (PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT > 1): a
        # queued request takes a free pool lane (still paced >=0.2s) instead of
        # waiting behind an already-in-flight request, so a later priority
        # request emits after it. Priority still jumps the *queue* (see the
        # reserved-tail test above); it just no longer overtakes requests that
        # already found a free lane.
        #
        # Fully deterministic: a fake clock replaces wall-clock pacing, and
        # each step waits on a physical-start event instead of a sleep, so the
        # asserted order is forced, never raced.
        from app.coinbase_api import public_market_data

        interval = public_market_data.PUBLIC_REQUEST_MIN_INTERVAL_SECONDS
        public_market_data._consecutive_held_requests = 0
        clock = {"now": 1000.0}
        physical_starts = []
        first_request_started = asyncio.Event()
        queued_physically_started = asyncio.Event()
        release_first_request = asyncio.Event()

        async def physical_get(url, params=None):
            physical_starts.append((url.rsplit("/", 1)[-1], clock["now"]))
            if url.endswith("/normal-in-flight"):
                first_request_started.set()
                await release_first_request.wait()
            if url.endswith("/normal-queued"):
                queued_physically_started.set()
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

            async def fake_sleep(duration):
                clock["now"] += duration
                await real_sleep(0)

            with (
                mock.patch(
                    "app.coinbase_api.public_market_data.time.monotonic",
                    side_effect=lambda: clock["now"],
                ),
                mock.patch(
                    "app.coinbase_api.public_market_data.asyncio.sleep",
                    side_effect=fake_sleep,
                ),
                mock.patch("httpx.AsyncClient", return_value=client),
            ):
                normal_in_flight = asyncio.create_task(
                    public_market_data._public_request("/normal-in-flight"),
                )
                await first_request_started.wait()
                queued_normal = asyncio.create_task(
                    public_market_data._public_request("/normal-queued"),
                )
                # Forced order: priority exists only after the queued request
                # has physically started, so no schedule can invert them.
                # Real-time bound is a deadlock guard only, not an ordering
                # mechanism: on correct code the event fires without waiting.
                await asyncio.wait_for(queued_physically_started.wait(), timeout=10.0)
                priority = asyncio.create_task(
                    public_market_data._public_request("/priority", priority=True),
                )
                # Let the priority task register (ticket + waiter count) before
                # releasing: bounded real yields, no wall-clock timeout.
                for _ in range(10000):
                    if public_market_data._priority_request_waiters > 0:
                        break
                    await real_sleep(0)
                else:
                    raise AssertionError("priority request never registered")
                release_first_request.set()
                await asyncio.wait_for(
                    asyncio.gather(normal_in_flight, queued_normal, priority),
                    timeout=3.0,
                )

        asyncio.run(run_test())

        assert [name for name, _started in physical_starts] == [
            "normal-in-flight",
            "normal-queued",
            "priority",
        ]
        assert all(
            later - earlier >= interval
            for (_name, earlier), (_next_name, later) in zip(physical_starts, physical_starts[1:])
        )

    def test_sustained_priority_queue_gives_ordinary_requests_regular_turns(self):
        # Bounded-pool version: fill every pool lane with a blocked request
        # first, so the queued ordinary/priority requests genuinely wait and
        # the drain order is deterministic: priority burst first, then a
        # regular ordinary turn, then the rest.
        from app.coinbase_api import public_market_data

        interval = public_market_data.PUBLIC_REQUEST_MIN_INTERVAL_SECONDS
        pool_size = public_market_data.PUBLIC_REQUEST_MAX_PHYSICAL_IN_FLIGHT
        starts = []
        clock_ns = 1_000_000_000_000

        async def advance_clock(delay):
            nonlocal clock_ns
            await asyncio.sleep(0)
            clock_ns += max(1, math.ceil(delay * 1_000_000_000))

        release_blockers = asyncio.Event()

        async def physical_get(url, params=None):
            name = url.rsplit("/", 1)[-1]
            if name.startswith("blocker-"):
                await release_blockers.wait()
            response = mock.MagicMock(status_code=200)
            response.json.return_value = {}
            return response

        client = mock.AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = False
        client.get.side_effect = physical_get
        raw_get = client.get

        def recording_get(url, params=None):
            # Emission probe: client.get is CALLED inline at ticket
            # activation; the transport coroutine itself runs later as its
            # own task (ticket lifetime == connection lifetime), so recording
            # at coroutine-run time would bunch same-tick starts and hide the
            # paced emission order this test verifies. (A sync side_effect
            # returning a coroutine does NOT work: AsyncMock returns it raw.)
            starts.append((url.rsplit("/", 1)[-1], clock_ns / 1_000_000_000))
            return raw_get(url, params=params)

        client.get = recording_get

        async def run_test():
            # Keep the real event loop; only the limiter uses the controlled
            # clock, so mock callback scheduling cannot shorten measured gaps.
            with (
                mock.patch("httpx.AsyncClient", return_value=client),
                mock.patch.object(public_market_data, "time", SimpleNamespace(
                    monotonic=lambda: clock_ns / 1_000_000_000,
                )),
                mock.patch.object(public_market_data, "asyncio", SimpleNamespace(sleep=advance_clock)),
            ):
                blockers = [
                    asyncio.create_task(public_market_data._public_request(f"/blocker-{i}"))
                    for i in range(pool_size)
                ]
                while len(public_market_data._active_physical_tickets) < pool_size:
                    await asyncio.sleep(0)
                ordinary = [
                    asyncio.create_task(public_market_data._public_request(f"/ordinary-{i}")) for i in range(2)
                ]
                priority = [
                    asyncio.create_task(public_market_data._public_request(f"/priority-{i}", priority=True))
                    for i in range(8)
                ]
                # Every lane is held, so no waiter can emit: the concurrent
                # pending count reliably reaches all 10 queued requests.
                while len(public_market_data._pending_physical_requests) < 10:
                    await asyncio.sleep(0)
                release_blockers.set()
                await asyncio.wait_for(
                    asyncio.gather(*blockers, *ordinary, *priority), timeout=5
                )

        asyncio.run(asyncio.wait_for(run_test(), timeout=5))

        names = [name for name, _at in starts]
        assert names[:pool_size] == [f"blocker-{i}" for i in range(pool_size)]
        assert names[pool_size:pool_size + 4] == [f"priority-{i}" for i in range(4)]
        assert names.index("ordinary-0") == pool_size + 4
        assert names.index("ordinary-1") == pool_size + 9
        assert names.index("ordinary-0") < names.index("ordinary-1")
        assert names.index("priority-0") < names.index("ordinary-0")
        gaps = [later - earlier for (_, earlier), (_, later) in zip(starts, starts[1:])]
        assert all(gap >= interval for gap in gaps), gaps
        assert public_market_data._pending_physical_requests == {}
        assert public_market_data._active_physical_tickets == set()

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
