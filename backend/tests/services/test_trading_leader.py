import asyncio
import shutil
import socket
import subprocess
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _discard_task(coro):
    coro.close()
    return MagicMock()


@pytest.mark.asyncio
async def test_leader_lease_acquires_and_releases_only_its_token():
    from app.services.trading_leader import _RELEASE_SCRIPT, TradingLeaderLease

    redis = AsyncMock()
    redis.set.return_value = True
    sync = MagicMock()
    sync.eval.return_value = 1
    lease = TradingLeaderLease(redis, token="leader-a", sync_redis=sync, renew_interval_seconds=3600)

    await lease.acquire()
    await lease.release()

    redis.set.assert_awaited_once_with("zenith:trading-leader", "leader-a", nx=True, ex=30)
    assert sync.eval.call_count == 1
    assert sync.eval.call_args.args == (_RELEASE_SCRIPT, 1, "zenith:trading-leader", "leader-a")


@pytest.mark.asyncio
async def test_leader_lease_fails_closed_when_another_process_holds_it():
    from app.services.trading_leader import TradingLeaderLease

    redis = AsyncMock()
    redis.set.return_value = None
    lease = TradingLeaderLease(redis, token="leader-b", sync_redis=MagicMock())

    with pytest.raises(RuntimeError, match="already active"):
        await lease.acquire()
    lease.lease_sync_client.close.assert_called_once_with()


@pytest.mark.asyncio
async def test_leader_lease_fails_closed_when_renewal_errors_past_ttl():
    """A Redis error during renewal must not silently kill the renew task — once
    the lease can no longer have been renewed within its TTL, fail closed."""
    from app.services.trading_leader import TradingLeaderLease

    redis = AsyncMock()
    redis.set.return_value = True
    sync = MagicMock()
    sync.eval.side_effect = ConnectionError("redis unreachable")
    fatal = MagicMock()
    lease = TradingLeaderLease(
        redis,
        token="leader-err",
        sync_redis=sync,
        renew_interval_seconds=0.01,
        ttl_seconds=0.2,
        on_lease_lost=fatal,
    )

    await lease.acquire()
    await lease.wait_until_stopped()

    assert sync.eval.call_count >= 1
    fatal.assert_called_once()
    sync.eval.side_effect = None
    sync.eval.return_value = 0
    await lease.release()


@pytest.mark.asyncio
async def test_leader_lease_invokes_fatal_callback_if_renewal_is_lost():
    from app.services.trading_leader import TradingLeaderLease

    redis = AsyncMock()
    redis.set.return_value = True
    sync = MagicMock()
    sync.eval.return_value = 0
    fatal = MagicMock()
    lease = TradingLeaderLease(
        redis,
        token="leader-c",
        sync_redis=sync,
        renew_interval_seconds=0.01,
        on_lease_lost=fatal,
    )

    await lease.acquire()
    await lease.wait_until_stopped()

    fatal.assert_called_once()


def test_process_role_rejects_unknown_values():
    from app.config import Settings

    assert Settings(process_role="web").process_role == "web"
    assert Settings(process_role="trader").process_role == "trader"
    with pytest.raises(ValueError):
        Settings(process_role="anything")


@pytest.mark.asyncio
async def test_health_reports_process_role_for_split_verification():
    from app.config import settings
    from app.routers.system_router import health_check

    with (
        patch.object(settings, "process_role", "web"),
        patch("app.routers.system_router.get_git_version_cached", return_value="v-test"),
    ):
        health = await health_check()

    assert health["process_role"] == "web"


@pytest.mark.asyncio
async def test_web_role_never_starts_trading_monitors():
    from app.config import settings
    from app.main import app, startup_event

    price_monitor = MagicMock()
    price_monitor.start_async = AsyncMock()
    stream_start = AsyncMock()
    role_scheduler = MagicMock()
    register_jobs = MagicMock()
    with (
        patch.object(settings, "process_role", "web"),
        patch.object(settings, "jwt_secret_key", "test-secret-key-for-trading-leader-32b+"),
        patch("app.redis_client.init_redis", new=AsyncMock()),
        patch("app.main.TradingLeaderLease.create_sync_client") as sync_redis_factory,
        patch("app.main.init_db", new=AsyncMock()),
        patch("app.main.asyncio.create_task", side_effect=_discard_task),
        patch("app.registry._default_registry"),
        patch("app.auth_routers.rate_limit_backend.rate_limit_backend"),
        patch("app.services.broadcast_backend.broadcast_backend"),
        patch("app.main.price_monitor", price_monitor),
        patch("app.main.start_market_stream", new=stream_start),
        patch("app.main.build_changelog_cache"),
        patch("app.main.get_git_version_cached"),
        patch("app.main.get_latest_git_tag_cached"),
        patch("app.main._wire_event_bus_subscribers"),
        patch("app.monitor.scheduler.scheduler", role_scheduler),
        patch("app.monitor.scheduler.register_jobs", register_jobs),
    ):
        await startup_event()

    price_monitor.start_async.assert_not_awaited()
    stream_start.assert_not_awaited()
    sync_redis_factory.assert_not_called()
    register_jobs.assert_called_once()
    assert register_jobs.call_args.kwargs == {
        "scheduler": role_scheduler,
        "process_role": "web",
    }
    role_scheduler.start.assert_called_once_with()
    del app.state.redis_subscriber_task


@pytest.mark.asyncio
async def test_web_role_installs_cross_process_stream_invalidation_when_feature_enabled():
    from app.config import settings
    from app.main import app, startup_event

    publisher = MagicMock()
    role_scheduler = MagicMock()
    with (
        patch.object(settings, "process_role", "web"),
        patch.object(settings, "stream_market_data_enabled", True),
        patch.object(settings, "jwt_secret_key", "test-secret-key-for-trading-leader-32b+"),
        patch("app.redis_client.init_redis", new=AsyncMock()),
        patch("app.redis_client.get_redis", new=AsyncMock(return_value=AsyncMock())),
        patch("app.main.init_db", new=AsyncMock()),
        patch("app.main.asyncio.create_task", side_effect=_discard_task),
        patch("app.registry._default_registry"),
        patch("app.auth_routers.rate_limit_backend.rate_limit_backend"),
        patch("app.services.broadcast_backend.broadcast_backend"),
        patch("app.main.build_changelog_cache"),
        patch("app.main.get_git_version_cached"),
        patch("app.main.get_latest_git_tag_cached"),
        patch("app.main._wire_event_bus_subscribers"),
        patch("app.monitor.scheduler.scheduler", role_scheduler),
        patch("app.monitor.scheduler.register_jobs"),
        patch(
            "app.market_stream.invalidation.StreamSubscriptionInvalidationPublisher",
            return_value=publisher,
        ),
    ):
        await startup_event()

    publisher.install.assert_called_once_with()
    assert app.state.stream_subscription_invalidation_publisher is publisher
    publisher.close()
    app.state.stream_subscription_invalidation_publisher = None
    del app.state.redis_subscriber_task


@pytest.mark.asyncio
async def test_trader_role_does_not_start_monitors_without_leadership():
    from app.config import settings
    from app.main import app, startup_event

    price_monitor = MagicMock()
    price_monitor.start_async = AsyncMock()
    stream_start = AsyncMock()
    lease = MagicMock()
    lease.acquire = AsyncMock(side_effect=RuntimeError("another trading process is already active"))
    sync_client = MagicMock()
    lease_factory = MagicMock(return_value=lease)
    lease_factory.create_sync_client = MagicMock(return_value=sync_client)
    with (
        patch.object(settings, "process_role", "trader"),
        patch.object(settings, "jwt_secret_key", "test-secret-key-for-trading-leader-32b+"),
        patch("app.redis_client.init_redis", new=AsyncMock()),
        patch("app.redis_client.get_redis", new=AsyncMock()),
        patch("app.main.init_db", new=AsyncMock()),
        patch("app.main.asyncio.create_task", side_effect=_discard_task),
        patch("app.registry._default_registry"),
        patch("app.auth_routers.rate_limit_backend.rate_limit_backend"),
        patch("app.services.broadcast_backend.broadcast_backend"),
        patch("app.main.TradingLeaderLease", new=lease_factory),
        patch("app.main.price_monitor", price_monitor),
        patch("app.main.start_market_stream", new=stream_start),
    ):
        with pytest.raises(RuntimeError, match="already active"):
            await startup_event()

    price_monitor.start_async.assert_not_awaited()
    stream_start.assert_not_awaited()
    lease_factory.create_sync_client.assert_called_once_with(settings.redis_url)
    lease_factory.assert_called_once()
    assert lease_factory.call_args.kwargs["sync_redis"] is sync_client
    del app.state.redis_subscriber_task


@pytest.mark.asyncio
async def test_stream_startup_failure_releases_trading_leadership():
    from app.config import settings
    from app.main import app, startup_event

    lease = MagicMock()
    lease.acquire = AsyncMock()
    lease.release = AsyncMock()
    sync_client = MagicMock()
    lease_factory = MagicMock(return_value=lease)
    lease_factory.create_sync_client = MagicMock(return_value=sync_client)
    with (
        patch.object(settings, "process_role", "trader"),
        patch.object(settings, "jwt_secret_key", "test-secret-key-for-trading-leader-32b+"),
        patch("app.redis_client.init_redis", new=AsyncMock()),
        patch("app.redis_client.get_redis", new=AsyncMock()),
        patch("app.main.init_db", new=AsyncMock()),
        patch("app.main.asyncio.create_task", side_effect=_discard_task),
        patch("app.registry._default_registry"),
        patch("app.auth_routers.rate_limit_backend.rate_limit_backend"),
        patch("app.services.broadcast_backend.broadcast_backend"),
        patch("app.main.TradingLeaderLease", new=lease_factory),
        patch("app.main.start_market_stream", new=AsyncMock(side_effect=RuntimeError("stream failed"))),
    ):
        with pytest.raises(RuntimeError, match="stream failed"):
            await startup_event()

    lease.acquire.assert_awaited_once_with()
    lease.release.assert_awaited_once_with()
    lease_factory.create_sync_client.assert_called_once_with(settings.redis_url)
    lease_factory.assert_called_once()
    assert lease_factory.call_args.kwargs["sync_redis"] is sync_client
    assert app.state.trading_started is False
    del app.state.redis_subscriber_task


class _FakeClock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _renewal_lease(sync, *, now: float = 1000.0, **kwargs):
    from app.services.trading_leader import TradingLeaderLease

    clock = _FakeClock(now)
    lease = TradingLeaderLease(
        AsyncMock(), token="leader-x", sync_redis=sync, clock=clock, **kwargs
    )
    return lease, clock


def test_renewal_survives_35s_event_loop_stall():
    """The renewer is a thread: a loop blocked for 35s (above the 30s TTL) must not cost the lease."""
    sync = MagicMock()
    sync.eval.return_value = 1
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, loop_stall_limit_seconds=120.0)
    lease._stamp_loop_tick()
    for _ in range(7):
        clock.now += 5
        assert lease._renew_once() is True
    lost.assert_not_called()
    assert sync.eval.call_count == 7


def test_lease_lost_when_lua_renew_returns_zero():
    sync = MagicMock()
    sync.eval.return_value = 0
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost)
    lease._stamp_loop_tick()

    assert lease._renew_once() is False
    lost.assert_called_once()


def test_token_mismatch_is_reported_as_lost_with_token_checked_script():
    from app.services.trading_leader import _RENEW_SCRIPT

    sync = MagicMock()
    sync.eval.return_value = 0
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, ttl_seconds=30)
    lease._stamp_loop_tick()

    assert lease._renew_once() is False
    args = sync.eval.call_args.args
    assert args[0] == _RENEW_SCRIPT
    assert args[2:] == ("zenith:trading-leader", "leader-x", 30)
    lost.assert_called_once()


def test_lease_lost_when_loop_heartbeat_stale_past_limit_even_with_healthy_redis():
    """A truly dead loop must lose the lease: stop renewing once the loop has not ticked for N seconds."""
    sync = MagicMock()
    sync.eval.return_value = 1
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, loop_stall_limit_seconds=120.0)
    lease._stamp_loop_tick()
    clock.now += 121

    assert lease._renew_once() is False
    sync.eval.assert_not_called()
    lost.assert_called_once()


def test_redis_errors_retry_inside_ttl_then_fail_closed_after_it():
    sync = MagicMock()
    sync.eval.side_effect = ConnectionError("redis unreachable")
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, ttl_seconds=30)
    lease._stamp_loop_tick()

    clock.now += 5
    assert lease._renew_once() is True
    lost.assert_not_called()

    clock.now += 20
    assert lease._renew_once() is False
    lost.assert_called_once()
    assert sync.eval.call_count == 1


@pytest.mark.asyncio
async def test_release_stops_the_renewer_and_it_never_renews_after_release():
    redis = AsyncMock()
    redis.set.return_value = True
    redis.eval.return_value = 1
    sync = MagicMock()
    sync.eval.return_value = 1
    from app.services.trading_leader import _RELEASE_SCRIPT, TradingLeaderLease

    lease = TradingLeaderLease(
        redis, token="leader-r", sync_redis=sync, renew_interval_seconds=0.01
    )
    await lease.acquire()
    renewer_thread = lease._thread
    await asyncio.sleep(0.05)

    def assert_stopped_before_release(script, *_args):
        if script == _RELEASE_SCRIPT:
            assert renewer_thread is not None and not renewer_thread.is_alive()
        return 1

    sync.eval.side_effect = assert_stopped_before_release
    await lease.release()
    renewals_at_release = sync.eval.call_count
    await asyncio.sleep(0.05)

    assert sync.eval.call_count == renewals_at_release
    assert lease._thread is None or not lease._thread.is_alive()
    assert sync.eval.call_args.args[0] == _RELEASE_SCRIPT


@pytest.mark.asyncio
async def test_second_acquire_on_same_lease_is_refused_so_only_one_renewer_runs():
    redis = AsyncMock()
    redis.set.return_value = True
    sync = MagicMock()
    sync.eval.return_value = 1
    from app.services.trading_leader import TradingLeaderLease

    lease = TradingLeaderLease(redis, token="leader-d", sync_redis=sync, renew_interval_seconds=3600)
    await lease.acquire()
    first_thread = lease._thread

    with pytest.raises(RuntimeError, match="already renewing"):
        await lease.acquire()
    assert lease._thread is first_thread
    await lease.release()


def test_lease_api_is_account_agnostic():
    import inspect

    from app.services.trading_leader import TradingLeaderLease

    params = inspect.signature(TradingLeaderLease).parameters
    assert not any("account" in name for name in params)
    assert "sync_redis" in params
    assert params["ttl_seconds"].default == 30
    assert params["loop_stall_limit_seconds"].default == 120.0


def test_sync_client_factory_preserves_redis_url_and_disables_retries():
    from app.services.trading_leader import TradingLeaderLease

    client = TradingLeaderLease.create_sync_client("redis://127.0.0.1:16379/4")
    try:
        connection_kwargs = client.connection_pool.connection_kwargs
        assert connection_kwargs["host"] == "127.0.0.1"
        assert connection_kwargs["port"] == 16379
        assert connection_kwargs["db"] == 4
        assert connection_kwargs["socket_connect_timeout"] == 2
        assert connection_kwargs["socket_timeout"] == 2
        assert connection_kwargs["retry_on_timeout"] is False
        assert client.get_retry()._retries == 0
    finally:
        client.close()


@pytest.mark.asyncio
async def test_thread_renews_while_event_loop_is_blocked_longer_than_scaled_ttl():
    """A blocked loop cannot prevent a separate renewal thread from refreshing the lease."""
    from app.services.trading_leader import TradingLeaderLease

    redis = AsyncMock()
    redis.set.return_value = True
    sync = MagicMock()
    sync.eval.return_value = 1
    lost = MagicMock()
    lease = TradingLeaderLease(
        redis,
        token="leader-stall",
        sync_redis=sync,
        ttl_seconds=2,
        renew_interval_seconds=0.05,
        loop_stall_limit_seconds=120.0,
        on_lease_lost=lost,
    )

    await lease.acquire()
    time.sleep(2.2)  # Deliberately block the event loop beyond the scaled lease TTL.

    assert sync.eval.call_count >= 2
    lost.assert_not_called()
    await lease.release()


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("redis-server") is None, reason="redis-server is not installed")
async def test_real_redis_key_survives_event_loop_block_past_scaled_ttl(tmp_path):
    """A live Redis key is renewed by the worker while the event loop is blocked."""
    import redis
    import redis.asyncio as aioredis
    from app.services.trading_leader import TradingLeaderLease

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    process = subprocess.Popen(
        [
            shutil.which("redis-server"),
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--save",
            "",
            "--appendonly",
            "no",
            "--dir",
            str(tmp_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"redis://127.0.0.1:{port}/0"
    sync = redis.Redis.from_url(url, socket_connect_timeout=0.2, socket_timeout=0.2)
    async_client = aioredis.Redis.from_url(
        url,
        socket_connect_timeout=0.2,
        socket_timeout=0.2,
        decode_responses=True,
    )
    lease = None
    try:
        for _ in range(100):
            try:
                if sync.ping():
                    break
            except redis.RedisError:
                time.sleep(0.02)
        else:
            pytest.fail("temporary Redis server did not become ready")

        lost = MagicMock()
        lease = TradingLeaderLease(
            async_client,
            token="leader-real-redis",
            sync_redis=sync,
            ttl_seconds=2,
            renew_interval_seconds=0.05,
            loop_stall_limit_seconds=120.0,
            on_lease_lost=lost,
        )
        await lease.acquire()
        time.sleep(2.2)  # Block longer than Redis TTL; the synchronous worker must renew it.

        assert await async_client.get("zenith:trading-leader") == "leader-real-redis"
        assert await async_client.ttl("zenith:trading-leader") > 0
        lost.assert_not_called()
        await lease.release()
        assert await async_client.get("zenith:trading-leader") is None
    finally:
        if lease is not None and not lease._sync_client_closed:
            await lease.release()
        else:
            await async_client.aclose()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_late_redis_success_after_renewal_deadline_is_rejected():
    sync = MagicMock()
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, ttl_seconds=30)
    lease._stamp_loop_tick()

    def delayed_success(*_args):
        clock.now += 25
        return 1

    sync.eval.side_effect = delayed_success
    assert lease._renew_once() is False
    lost.assert_called_once()


def test_renewal_success_anchors_deadline_to_request_start():
    sync = MagicMock()
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, ttl_seconds=30)
    lease._stamp_loop_tick()

    def successful_round_trip(*_args):
        clock.now += 2
        return 1

    sync.eval.side_effect = successful_round_trip
    assert lease._renew_once() is True
    assert lease._last_ok == 1000.0
    lost.assert_not_called()


def test_renewal_response_rechecks_heartbeat_after_redis_call():
    sync = MagicMock()
    lost = MagicMock()
    lease, clock = _renewal_lease(sync, on_lease_lost=lost, ttl_seconds=30)
    lease._stamp_loop_tick()
    lease._last_ok = 1115.0
    clock.now = 1119.0

    def response_after_heartbeat_limit(*_args):
        clock.now += 2
        return 1

    sync.eval.side_effect = response_after_heartbeat_limit
    assert lease._renew_once() is False
    lost.assert_called_once()


@pytest.mark.asyncio
async def test_delayed_acquire_success_is_rejected_from_request_start():
    from app.services.trading_leader import _RELEASE_SCRIPT, TradingLeaderLease

    clock = _FakeClock(1000.0)
    redis = AsyncMock()

    async def delayed_success(*_args, **_kwargs):
        clock.now += 31
        return True

    redis.set.side_effect = delayed_success
    sync = MagicMock()
    lease = TradingLeaderLease(redis, token="leader-delayed-acquire", sync_redis=sync, clock=clock)

    with pytest.raises(RuntimeError, match="acquire response exceeded the lease safety window"):
        await lease.acquire()

    assert lease._thread is None
    assert lease._heartbeat_task is None
    assert sync.eval.call_args.args == (
        _RELEASE_SCRIPT,
        1,
        "zenith:trading-leader",
        "leader-delayed-acquire",
    )  # Token-checked cleanup of any late SET.
    sync.close.assert_called_once_with()


@pytest.mark.asyncio
async def test_acquire_stamps_heartbeat_and_release_cancels_heartbeat_task():
    from app.services.trading_leader import TradingLeaderLease

    redis = AsyncMock()
    redis.set.return_value = True
    sync = MagicMock()
    sync.eval.return_value = 1
    lease = TradingLeaderLease(redis, token="leader-heartbeat", sync_redis=sync)

    await lease.acquire()

    assert lease._last_loop_tick is not None
    assert lease._heartbeat_task is not None and not lease._heartbeat_task.done()
    await lease.release()
    assert lease._heartbeat_task is None


def test_lost_callback_exception_uses_sync_process_exit_fallback():
    sync = MagicMock()
    sync.eval.return_value = 0
    lost = MagicMock(side_effect=RuntimeError("exit hook failed"))
    lease, _clock = _renewal_lease(sync, on_lease_lost=lost)
    lease._stamp_loop_tick()

    with patch("app.services.trading_leader.os._exit") as process_exit:
        assert lease._renew_once() is False

    lost.assert_called_once()
    process_exit.assert_called_once_with(70)
