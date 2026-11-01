"""Cancellation behavior for public REST pacing reservations."""

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from app.coinbase_api import public_market_data


def test_cancelled_queued_reservation_is_released_for_next_request():
    state_names = (
        "_last_request_time",
        "_next_ordinary_reservation_id",
        "_pending_ordinary_reservations",
        "_last_physical_request_time",
        "_next_physical_ticket",
        "_pending_physical_requests",
        "_active_physical_tickets",
        "_consecutive_priority_requests",
        "_consecutive_held_requests",
        "_public_rate_limit_cooldown_until",
        "_priority_request_waiters",
    )
    with public_market_data._rate_lock:
        previous_state = {name: getattr(public_market_data, name) for name in state_names}
        public_market_data._last_request_time = 0.0
        public_market_data._next_ordinary_reservation_id = 0
        public_market_data._pending_ordinary_reservations = {}
        public_market_data._last_physical_request_time = 0.0
        public_market_data._next_physical_ticket = 0
        public_market_data._pending_physical_requests = {}
        public_market_data._active_physical_tickets = set()
        public_market_data._consecutive_priority_requests = 0
        public_market_data._consecutive_held_requests = 0
        public_market_data._public_rate_limit_cooldown_until = 0.0
        public_market_data._priority_request_waiters = 0

    clock = SimpleNamespace(now=100.0)
    sleep_started = asyncio.Event()
    release_sleep = asyncio.Event()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    following_started = asyncio.Event()
    real_sleep = asyncio.sleep

    async def controlled_sleep(delay):
        if delay <= 0:
            await real_sleep(delay)
            return
        sleep_started.set()
        await release_sleep.wait()

    response = mock.MagicMock(status_code=200)
    response.json.return_value = {}
    response.raise_for_status = mock.MagicMock()
    client = mock.AsyncMock()

    async def physical_get(url, params=None):
        if url.endswith("/first"):
            first_started.set()
            await release_first.wait()
        elif url.endswith("/following"):
            following_started.set()
        return response

    client.get = mock.AsyncMock(side_effect=physical_get)

    async def run_test():
        with (
            mock.patch.object(public_market_data, "time", SimpleNamespace(monotonic=lambda: clock.now)),
            mock.patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", 0.5),
            mock.patch.object(public_market_data.asyncio, "sleep", side_effect=controlled_sleep),
            mock.patch("httpx.AsyncClient", return_value=client),
        ):
            first = asyncio.create_task(public_market_data._public_request("/first"))
            await asyncio.wait_for(first_started.wait(), timeout=1)

            cancelled = asyncio.create_task(public_market_data._public_request("/cancelled"))
            await asyncio.wait_for(sleep_started.wait(), timeout=1)
            assert public_market_data._last_request_time == 100.5
            following = asyncio.create_task(public_market_data._public_request("/following"))
            await real_sleep(0)
            assert len(public_market_data._pending_ordinary_reservations) == 2
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert public_market_data._last_request_time == 100.5

            clock.now = 100.5
            try:
                assert next(iter(public_market_data._pending_ordinary_reservations.values()))["deadline"] == 100.5
                await asyncio.wait_for(following_started.wait(), timeout=0.2)
            finally:
                release_sleep.set()
                release_first.set()
                if not following.done():
                    following.cancel()
                await asyncio.gather(first, following, return_exceptions=True)

    try:
        asyncio.run(run_test())
    finally:
        with public_market_data._rate_lock:
            for name, value in previous_state.items():
                setattr(public_market_data, name, value)


def test_many_ordinary_reservations_wake_only_the_next_waiter():
    count = 500
    interval = 0.2
    state_names = (
        "_last_request_time",
        "_next_ordinary_reservation_id",
        "_pending_ordinary_reservations",
        "_last_physical_request_time",
        "_next_physical_ticket",
        "_pending_physical_requests",
        "_active_physical_tickets",
        "_consecutive_priority_requests",
        "_consecutive_held_requests",
        "_public_rate_limit_cooldown_until",
        "_priority_request_waiters",
    )
    with public_market_data._rate_lock:
        previous_state = {name: getattr(public_market_data, name) for name in state_names}
        public_market_data._last_request_time = 1_000.0
        public_market_data._next_ordinary_reservation_id = 0
        public_market_data._pending_ordinary_reservations = {}
        public_market_data._last_physical_request_time = 0.0
        public_market_data._next_physical_ticket = 0
        public_market_data._pending_physical_requests = {}
        public_market_data._active_physical_tickets = set()
        public_market_data._consecutive_priority_requests = 0
        public_market_data._consecutive_held_requests = 0
        public_market_data._public_rate_limit_cooldown_until = 0.0
        public_market_data._priority_request_waiters = 0

    clock = SimpleNamespace(now=1_000.0)
    sleep_started = [asyncio.Event() for _ in range(count)]
    release_sleep = [asyncio.Event() for _ in range(count)]
    sleep_call_count = [0] * count
    completed_event = asyncio.Event()
    completion_order = []
    wakeups_scheduled = 0
    real_sleep = asyncio.sleep

    response = mock.MagicMock(status_code=200)
    response.json.return_value = {}
    response.raise_for_status = mock.MagicMock()
    client = mock.AsyncMock()

    async def controlled_sleep(delay):
        if delay <= 0:
            await real_sleep(0)
            return
        task_name = asyncio.current_task().get_name()
        index = int(task_name.split("-")[1])
        sleep_call_count[index] += 1
        if sleep_call_count[index] <= 2:
            sleep_started[index].set()
            await release_sleep[index].wait()
        else:
            clock.now += delay
            await real_sleep(0)

    async def physical_get(url, params=None):
        completion_order.append(int(url.rsplit("-", 1)[1]))
        completed_event.set()
        return response

    client.get = mock.AsyncMock(side_effect=physical_get)

    async def run_test():
        loop = asyncio.get_running_loop()
        original_call_soon_threadsafe = loop.call_soon_threadsafe

        def counted_call_soon_threadsafe(callback, *args, **kwargs):
            nonlocal wakeups_scheduled
            if getattr(callback, "__name__", None) == "set" and isinstance(
                getattr(callback, "__self__", None), asyncio.Event
            ):
                wakeups_scheduled += 1
                with public_market_data._rate_lock:
                    next_reservation = next(iter(public_market_data._pending_ordinary_reservations.values()), None)
                if next_reservation is None or callback.__self__ is not next_reservation["event"]:
                    return None
            return original_call_soon_threadsafe(callback, *args, **kwargs)

        loop.call_soon_threadsafe = counted_call_soon_threadsafe
        try:
            with (
                mock.patch.object(public_market_data, "time", SimpleNamespace(monotonic=lambda: clock.now)),
                mock.patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", interval),
                mock.patch.object(public_market_data.asyncio, "sleep", side_effect=controlled_sleep),
                mock.patch("httpx.AsyncClient", return_value=client),
            ):
                tasks = [
                    asyncio.create_task(
                        public_market_data._public_request(f"/request-{index}"),
                        name=f"waiter-{index:03}",
                    )
                    for index in range(count)
                ]
                async with asyncio.timeout(5):
                    while len(public_market_data._pending_ordinary_reservations) != count:
                        await real_sleep(0)
                    for index in range(count):
                        await sleep_started[index].wait()
                        clock.now = 1_000.0 + interval * (index + 1)
                        release_sleep[index].set()
                        while len(completion_order) <= index:
                            completed_event.clear()
                            await completed_event.wait()
                await asyncio.gather(*tasks)
        finally:
            loop.call_soon_threadsafe = original_call_soon_threadsafe

    try:
        asyncio.run(run_test())
        assert completion_order == list(range(count))
        assert wakeups_scheduled <= 3 * count
    finally:
        with public_market_data._rate_lock:
            for name, value in previous_state.items():
                setattr(public_market_data, name, value)


def test_closed_loop_reservation_does_not_block_another_loop():
    state_names = (
        "_last_request_time",
        "_next_ordinary_reservation_id",
        "_pending_ordinary_reservations",
        "_last_physical_request_time",
        "_next_physical_ticket",
        "_pending_physical_requests",
        "_active_physical_tickets",
        "_consecutive_priority_requests",
        "_consecutive_held_requests",
        "_public_rate_limit_cooldown_until",
        "_priority_request_waiters",
    )
    with public_market_data._rate_lock:
        previous_state = {name: getattr(public_market_data, name) for name in state_names}
        public_market_data._last_request_time = public_market_data.time.monotonic()
        public_market_data._next_ordinary_reservation_id = 0
        public_market_data._pending_ordinary_reservations = {}
        public_market_data._last_physical_request_time = 0.0
        public_market_data._next_physical_ticket = 0
        public_market_data._pending_physical_requests = {}
        public_market_data._active_physical_tickets = set()
        public_market_data._consecutive_priority_requests = 0
        public_market_data._consecutive_held_requests = 0
        public_market_data._public_rate_limit_cooldown_until = 0.0
        public_market_data._priority_request_waiters = 0

    closed_loop = asyncio.new_event_loop()
    orphan_started = asyncio.Event()
    orphan_task = None
    response = mock.MagicMock(status_code=200)
    response.json.return_value = {}
    response.raise_for_status = mock.MagicMock()
    client = mock.AsyncMock()
    client.get = mock.AsyncMock(return_value=response)

    async def never_complete_sleep(_delay):
        orphan_started.set()
        await asyncio.Future()

    try:
        with (
            mock.patch.object(public_market_data, "PUBLIC_REQUEST_MIN_INTERVAL_SECONDS", 5.0),
            mock.patch.object(public_market_data.asyncio, "sleep", side_effect=never_complete_sleep),
            mock.patch("httpx.AsyncClient", return_value=client),
        ):
            orphan_task = closed_loop.create_task(public_market_data._public_request("/orphan"))
            closed_loop.run_until_complete(asyncio.wait_for(orphan_started.wait(), timeout=1))
        orphan_task._log_destroy_pending = False
        closed_loop.close()

        with mock.patch("httpx.AsyncClient", return_value=client):
            asyncio.run(
                asyncio.wait_for(public_market_data._public_request("/after-close"), timeout=1.0)
            )
        assert not public_market_data._pending_ordinary_reservations
        client.get.assert_awaited_once()
    finally:
        if not closed_loop.is_closed():
            closed_loop.close()
        orphan_task = None
        with public_market_data._rate_lock:
            for name, value in previous_state.items():
                setattr(public_market_data, name, value)
