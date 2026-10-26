"""Fail-closed Redis lease that permits exactly one trading process."""

import asyncio
import logging
import os
import threading
import time
from collections.abc import Callable
from uuid import uuid4

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry


logger = logging.getLogger(__name__)

_RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""
_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""

_LEASE_TTL_SECONDS = 30
_RENEW_INTERVAL_SECONDS = 5.0
_RENEWAL_FAILURE_SECONDS = 25.0
_RENEWAL_SAFETY_MARGIN_SECONDS = 5.0
_LOOP_HEARTBEAT_INTERVAL_SECONDS = 1.0
_LOOP_HEARTBEAT_STALE_SECONDS = 120.0
REDIS_SOCKET_TIMEOUT_SECONDS = 2.0


def _terminate_process() -> None:
    """Exit immediately if fencing is lost; another trader may start after TTL."""
    os._exit(70)


class TradingLeaderLease:
    """Own and renew a token-checked Redis lease for trading side effects."""

    @staticmethod
    def create_sync_client(redis_url: str):
        """Build a dedicated, bounded-retry Redis client for the lease thread."""
        return redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
            socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
            decode_responses=True,
            retry=Retry(NoBackoff(), 0),
            retry_on_timeout=False,
        )

    def __init__(
        self,
        redis,
        *,
        sync_redis,
        key: str = "zenith:trading-leader",
        token: str | None = None,
        ttl_seconds: int = _LEASE_TTL_SECONDS,
        renew_interval_seconds: float = _RENEW_INTERVAL_SECONDS,
        loop_stall_limit_seconds: float = _LOOP_HEARTBEAT_STALE_SECONDS,
        on_lease_lost: Callable[[], None] = _terminate_process,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.redis = redis
        self.lease_sync_client = sync_redis
        self.key = key
        self.token = token or str(uuid4())
        self.ttl_seconds = ttl_seconds
        self.renew_interval_seconds = renew_interval_seconds
        self.loop_stall_limit_seconds = loop_stall_limit_seconds
        self.on_lease_lost = on_lease_lost
        self._clock = clock
        self._renewal_failure_seconds = min(
            _RENEWAL_FAILURE_SECONDS,
            max(0.0, ttl_seconds - min(_RENEWAL_SAFETY_MARGIN_SECONDS, ttl_seconds / 6)),
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self._last_ok: float | None = clock()
        self._last_loop_tick: float | None = None
        self._acquired = False
        self._started = False
        self._lost = False
        self._sync_client_closed = False

    async def acquire(self) -> None:
        if self._started:
            raise RuntimeError("trading leader lease is already renewing or stopped")
        self._started = True
        request_started = self._clock()
        try:
            acquired = await self.redis.set(
                self.key,
                self.token,
                nx=True,
                ex=self.ttl_seconds,
            )
        except BaseException:
            self._close_sync_client()
            raise
        if not acquired:
            self._close_sync_client()
            raise RuntimeError("another trading process is already active")

        now = self._clock()
        self._acquired = True
        if now - request_started >= self._renewal_failure_seconds:
            logger.critical(
                "Trading leader acquire response exceeded the lease safety window (%.1fs); refusing leadership",
                now - request_started,
            )
            try:
                self.lease_sync_client.eval(_RELEASE_SCRIPT, 1, self.key, self.token)
            except Exception:
                logger.exception("Could not clean up delayed trading leader SET; the key will expire by TTL")
            finally:
                self._acquired = False
                self._close_sync_client()
            raise RuntimeError("trading leader acquire response exceeded the lease safety window")

        self._last_ok = request_started
        self._stamp_loop_tick(now)
        self._heartbeat_task = asyncio.create_task(self._lease_heartbeat_loop())
        self._thread = threading.Thread(
            target=self._renew_loop,
            name="trading-leader-lease-renewer",
            daemon=True,
        )
        self._thread.start()
        logger.info("Trading leader lease acquired (ttl=%ss)", self.ttl_seconds)

    async def _lease_heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(_LOOP_HEARTBEAT_INTERVAL_SECONDS)
            if not self._stop_event.is_set():
                self._stamp_loop_tick()

    def _stamp_loop_tick(self, now: float | None = None) -> None:
        self._last_loop_tick = self._clock() if now is None else now

    def _loop_heartbeat_is_stale(self, now: float) -> bool:
        return self._last_loop_tick is None or now - self._last_loop_tick > self.loop_stall_limit_seconds

    def _renew_loop(self) -> None:
        while not self._stop_event.wait(self.renew_interval_seconds):
            try:
                if not self._renew_once():
                    return
            except Exception:
                logger.exception("Unexpected trading leader renewal failure; fail-closed")
                self._fire_lease_lost()
                return

    def _renew_once(self) -> bool:
        now = self._clock()
        if self._loop_heartbeat_is_stale(now):
            logger.critical(
                "Trading leader event loop heartbeat stale (age=%.1fs limit=%.1fs); fail-closed",
                now - self._last_loop_tick if self._last_loop_tick is not None else float("inf"),
                self.loop_stall_limit_seconds,
            )
            self._fire_lease_lost()
            return False

        last_ok = self._last_ok
        if last_ok is None or now - last_ok >= self._renewal_failure_seconds:
            logger.critical(
                "Trading leader renewal deadline elapsed (ttl=%ss deadline=%.1fs); fail-closed",
                self.ttl_seconds,
                self._renewal_failure_seconds,
            )
            self._fire_lease_lost()
            return False

        request_started = now
        try:
            renewed = self.lease_sync_client.eval(
                _RENEW_SCRIPT,
                1,
                self.key,
                self.token,
                self.ttl_seconds,
            )
        except Exception as exc:
            response_at = self._clock()
            if self._loop_heartbeat_is_stale(response_at):
                logger.critical("Trading leader event loop heartbeat became stale during renewal; fail-closed")
                self._fire_lease_lost()
                return False
            elapsed = response_at - last_ok
            if elapsed >= self._renewal_failure_seconds:
                logger.critical(
                    "Trading leader renewal failing for %.1fs (deadline %.1fs); fail-closed: %s",
                    elapsed,
                    self._renewal_failure_seconds,
                    exc,
                )
                self._fire_lease_lost()
                return False
            logger.warning(
                "Trading leader renewal error (%.1fs since last success); will retry: %s",
                elapsed,
                exc,
            )
            return True

        completed_at = self._clock()
        if self._loop_heartbeat_is_stale(completed_at):
            logger.critical("Trading leader event loop heartbeat became stale during renewal; fail-closed")
            self._fire_lease_lost()
            return False
        if completed_at - last_ok >= self._renewal_failure_seconds:
            logger.critical(
                "Trading leader renewal response arrived after its deadline (%.1fs); fail-closed",
                completed_at - last_ok,
            )
            self._fire_lease_lost()
            return False
        if not renewed:
            logger.critical("Trading leader lease lost; terminating fail-closed")
            self._fire_lease_lost()
            return False

        self._last_ok = request_started
        return True

    def _fire_lease_lost(self) -> None:
        if self._lost:
            return
        self._lost = True
        self._stop_event.set()
        try:
            self.on_lease_lost()
        except Exception:
            logger.exception("Synchronous trading leader exit hook failed; forcing process exit")
            _terminate_process()

    async def wait_until_stopped(self) -> None:
        thread = self._thread
        if thread is not None:
            await asyncio.to_thread(thread.join)

    async def release(self) -> None:
        self._stop_event.set()
        heartbeat = self._heartbeat_task
        if heartbeat is not None:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
            self._heartbeat_task = None

        thread = self._thread
        if thread is not None:
            join_timeout = REDIS_SOCKET_TIMEOUT_SECONDS * 2 + self.renew_interval_seconds
            await asyncio.to_thread(thread.join, join_timeout)
            if thread.is_alive():
                logger.critical("Trading leader renewer did not stop before release; fail-closed")
                _terminate_process()
            self._thread = None

        try:
            if self._acquired:
                self.lease_sync_client.eval(_RELEASE_SCRIPT, 1, self.key, self.token)
                self._acquired = False
                logger.info("Trading leader lease released")
        finally:
            self._close_sync_client()

    def _close_sync_client(self) -> None:
        if not self._sync_client_closed:
            self._sync_client_closed = True
            self.lease_sync_client.close()
