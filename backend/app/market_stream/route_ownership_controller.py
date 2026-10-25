"""Runtime activation and renewal for exact stream-owned base-order routes."""

import asyncio
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from app.market_stream.route_ownership import (
    OwnershipEngine,
    OwnershipHandbackOutcome,
    OwnershipLeaseAcquireOutcome,
    OwnershipLeaseReleaseOutcome,
    OwnershipLeaseRenewOutcome,
    OwnershipTransitionOutcome,
    RouteOwnershipScope,
    RouteOwnershipStore,
    StreamOwnershipLease,
    _is_valid_fencing_identity,
)
from app.market_stream.config import StreamMarketDataConfig
from app.market_stream.route_rollback import load_stream_ownership_records
from app.market_stream.subscriptions import (
    BotStreamSubscription,
    StreamSubscriptionIndex,
    subscription_fingerprint,
)
from app.utils.candle_utils import TIMEFRAME_MAP


logger = logging.getLogger(__name__)
DEFAULT_ROUTE_LEASE_RENEW_INTERVAL_SECONDS = 10.0
ROUTE_LEASE_RENEW_BATCH_SIZE = 64


@dataclass(frozen=True)
class StreamRouteFence:
    scope: RouteOwnershipScope
    epoch: int
    subscription_fingerprint: str
    leader_generation: str
    transition_token: str
    lease_token: str

    @property
    def lease_arguments(self) -> dict[str, int | str]:
        return {
            "epoch": self.epoch,
            "subscription_fingerprint": self.subscription_fingerprint,
            "leader_generation": self.leader_generation,
            "transition_token": self.transition_token,
            "lease_token": self.lease_token,
        }


class StreamRouteOwnershipController:
    """Publish live fences only for durably stream-owned routes with valid leases."""

    def __init__(
        self,
        *,
        store: RouteOwnershipStore,
        lease: StreamOwnershipLease,
        leader_generation: str,
        allowed_routes: tuple[tuple[int, int, int], ...],
        renew_interval_seconds: float = DEFAULT_ROUTE_LEASE_RENEW_INTERVAL_SECONDS,
        token_factory: Callable[[], str] = lambda: str(uuid4()),
        ownership_records_loader: Callable = load_stream_ownership_records,
    ) -> None:
        if any(not callable(getattr(store, name, None)) for name in (
            "initialize_rest", "begin_stream_transition", "hand_back_to_rest", "load",
        )):
            raise ValueError("stream route ownership store is invalid")
        if any(not callable(getattr(lease, name, None)) for name in (
            "activate_and_acquire", "renew", "release",
        )):
            raise ValueError("stream route ownership lease is invalid")
        if not _is_valid_fencing_identity(leader_generation):
            raise ValueError("stream route leader generation is invalid")
        invalid_routes = (
            not isinstance(allowed_routes, tuple)
            or any(
                not isinstance(route, tuple)
                or len(route) != 3
                or any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in route)
                for route in allowed_routes
            )
        )
        if invalid_routes or len(set(allowed_routes)) != len(allowed_routes):
            raise ValueError("stream route exact canary allowlist is invalid")
        if (
            not isinstance(renew_interval_seconds, (int, float))
            or isinstance(renew_interval_seconds, bool)
            or not math.isfinite(renew_interval_seconds)
            or renew_interval_seconds <= 0
            or not isinstance(getattr(lease, "ttl_seconds", None), int)
            or renew_interval_seconds > lease.ttl_seconds / 3
        ):
            raise ValueError("stream route lease renewal interval is invalid")
        if not callable(token_factory):
            raise ValueError("stream route token factory is invalid")
        self.store = store
        self.lease = lease
        self.leader_generation = leader_generation
        self.allowed_routes = frozenset(allowed_routes)
        self.execution_config = StreamMarketDataConfig(
            enabled=True, shadow_mode=False, execution_enabled=True, canary_routes=allowed_routes,
        )
        self.renew_interval_seconds = float(renew_interval_seconds)
        self.token_factory = token_factory
        self.ownership_records_loader = ownership_records_loader
        self._known_scopes: set[RouteOwnershipScope] = set()
        self._fences: dict[RouteOwnershipScope, StreamRouteFence] = {}
        self._renew_task: asyncio.Task | None = None
        self._target_routes = 0
        self._activation_failures = 0
        self._renewal_failures = 0
        self._renewal_losses = 0
        self._handback_failures = 0
        self._renewal_sweep_seconds = 0.0
        self._renewal_sweep_max_seconds = 0.0

    @property
    def active_scopes(self) -> tuple[RouteOwnershipScope, ...]:
        return tuple(sorted(
            self._fences,
            key=lambda scope: (
                scope.account_id, scope.bot_id, scope.category_user_id,
                scope.product_id, TIMEFRAME_MAP[scope.timeframe],
            ),
        ))

    def fence_for(self, scope: RouteOwnershipScope) -> StreamRouteFence | None:
        if not isinstance(scope, RouteOwnershipScope):
            raise ValueError("stream route fence lookup requires an ownership scope")
        return self._fences.get(scope)

    def execution_telemetry(self) -> dict[str, int | float | bool]:
        return {
            "enabled": True,
            "target_routes": self._target_routes,
            "active_routes": len(self._fences),
            "renewal_running": self._renew_task is not None and not self._renew_task.done(),
            "activation_failures": self._activation_failures,
            "renewal_failures": self._renewal_failures,
            "renewal_losses": self._renewal_losses,
            "handback_failures": self._handback_failures,
            "renewal_sweep_seconds": self._renewal_sweep_seconds,
            "renewal_sweep_max_seconds": self._renewal_sweep_max_seconds,
        }

    async def activate_index(self, subscription_index: StreamSubscriptionIndex) -> int:
        if not isinstance(subscription_index, StreamSubscriptionIndex):
            raise ValueError("stream route activation requires a subscription index")
        if self._fences:
            raise RuntimeError("stream route ownership is already active")
        self._target_routes = 0
        try:
            records = await self.ownership_records_loader(self.store.redis)
            self._known_scopes.update(record.scope for record in records if record.engine is not OwnershipEngine.REST)
            desired = {
                scope for subscription in subscription_index.subscriptions
                if subscription.execution_enabled_for(self.execution_config)
                for scope in self._scopes_for_subscription(subscription)
            }
            await self._hand_back_orphaned_scopes(desired)
            for subscription in subscription_index.subscriptions:
                if not subscription.execution_enabled_for(self.execution_config):
                    continue
                scopes = self._scopes_for_subscription(subscription)
                self._target_routes += len(scopes)
                for scope in scopes:
                    fence = await self._activate_scope(scope, subscription)
                    self._fences[scope] = fence
        except BaseException:
            self._activation_failures += 1
            await self._hand_back_all()
            raise
        return len(self._fences)

    async def replace_subscription_index(self, subscription_index: StreamSubscriptionIndex) -> int:
        if not isinstance(subscription_index, StreamSubscriptionIndex):
            raise ValueError("stream route replacement requires a subscription index")
        desired = {}
        for subscription in subscription_index.subscriptions:
            if not subscription.execution_enabled_for(self.execution_config):
                continue
            fingerprint = subscription_fingerprint(subscription)
            for scope in self._scopes_for_subscription(subscription):
                desired[scope] = (subscription, fingerprint)
        target_routes = len(desired)

        retiring = tuple(
            fence
            for scope, fence in self._fences.items()
            if scope not in desired or desired[scope][1] != fence.subscription_fingerprint
        )
        for fence in retiring:
            outcome = await self.store.hand_back_to_rest(fence.scope, **fence.lease_arguments)
            if outcome is OwnershipHandbackOutcome.IN_FLIGHT:
                self._handback_failures += 1
                raise RuntimeError("stream route replacement is blocked by an active entry attempt")
            if outcome not in (
                OwnershipHandbackOutcome.HANDED_BACK,
                OwnershipHandbackOutcome.ALREADY_REST,
            ):
                self._handback_failures += 1
                raise RuntimeError(f"stream route replacement handback failed: {outcome.value}")
            self._fences.pop(fence.scope, None)
            self._known_scopes.discard(fence.scope)

        await self._hand_back_orphaned_scopes(set(desired))
        for scope, (subscription, _fingerprint) in desired.items():
            if scope not in self._fences:
                self._fences[scope] = await self._activate_scope(scope, subscription)
        self._target_routes = target_routes
        if self._fences:
            await self.start()
        return len(self._fences)

    async def start(self) -> bool:
        if not self._fences:
            return False
        if self._renew_task is not None and not self._renew_task.done():
            return True
        self._renew_task = asyncio.create_task(self._renew_loop(), name="stream-route-lease-renewal")
        return True

    async def renew_once(self) -> None:
        started = time.monotonic()
        fences = tuple(self._fences.items())
        try:
            for offset in range(0, len(fences), ROUTE_LEASE_RENEW_BATCH_SIZE):
                batch = fences[offset:offset + ROUTE_LEASE_RENEW_BATCH_SIZE]
                renew_batch = getattr(type(self.lease), "renew_batch", None)
                if callable(renew_batch):
                    try:
                        results = await self.lease.renew_batch(tuple(
                            (scope, fence.lease_arguments) for scope, fence in batch
                        ))
                    except Exception as exc:
                        results = [exc] * len(batch)
                else:
                    results = await asyncio.gather(
                        *(self.lease.renew(scope, **fence.lease_arguments) for scope, fence in batch),
                        return_exceptions=True,
                    )
                if len(results) != len(batch):
                    results = [RuntimeError("stream ownership lease batch returned invalid result count")] * len(batch)
                for (scope, fence), result in zip(batch, results):
                    if self._fences.get(scope) is not fence:
                        continue
                    if isinstance(result, BaseException):
                        logger.error("Stream route lease renewal failed for %s: %s", scope, result)
                        self._renewal_failures += 1
                        self._fences.pop(scope, None)
                        continue
                    if result is not OwnershipLeaseRenewOutcome.RENEWED:
                        logger.error("Stream route lease lost for %s: %s", scope, result.value)
                        self._renewal_losses += 1
                        self._fences.pop(scope, None)
        finally:
            self._renewal_sweep_seconds = time.monotonic() - started
            self._renewal_sweep_max_seconds = max(
                self._renewal_sweep_max_seconds, self._renewal_sweep_seconds,
            )

    async def stop(self) -> None:
        if self._renew_task is not None:
            self._renew_task.cancel()
            try:
                await self._renew_task
            except asyncio.CancelledError:
                pass
            self._renew_task = None
        await self._release_all()

    async def abort_startup(self) -> None:
        """Explicitly restore REST when execution workers never became operational."""
        if self._renew_task is not None:
            self._renew_task.cancel()
            try:
                await self._renew_task
            except asyncio.CancelledError:
                pass
            self._renew_task = None
        await self._hand_back_all()

    async def _activate_scope(
        self,
        scope: RouteOwnershipScope,
        subscription: BotStreamSubscription,
    ) -> StreamRouteFence:
        self._known_scopes.add(scope)
        fingerprint = subscription_fingerprint(subscription)
        transition_token = self._new_token("transition")
        lease_token = self._new_token("lease")
        await self._reconcile_previous_leader(scope)
        await self.store.initialize_rest(scope)
        transition = await self.store.begin_stream_transition(
            scope,
            subscription_fingerprint=fingerprint,
            leader_generation=self.leader_generation,
            transition_token=transition_token,
        )
        if transition not in (
            OwnershipTransitionOutcome.STARTED,
            OwnershipTransitionOutcome.RESUMED,
            OwnershipTransitionOutcome.ALREADY_STREAM,
        ):
            raise RuntimeError(f"stream route ownership transition is unavailable: {transition.value}")
        record = await self.store.load(scope)
        if record is None:
            raise RuntimeError("stream route ownership disappeared during activation")
        fence = StreamRouteFence(
            scope=scope,
            epoch=record.epoch,
            subscription_fingerprint=fingerprint,
            leader_generation=self.leader_generation,
            transition_token=transition_token,
            lease_token=lease_token,
        )
        try:
            outcome = await self.lease.activate_and_acquire(scope, **fence.lease_arguments)
            if outcome not in (OwnershipLeaseAcquireOutcome.ACQUIRED, OwnershipLeaseAcquireOutcome.RESUMED):
                raise RuntimeError(f"stream route live lease is unavailable: {outcome.value}")
            active_record = await self.store.load(scope)
            self._validate_active_record(active_record, fence)
        except BaseException:
            await self._hand_back_fence(fence)
            raise
        return fence

    async def _hand_back_orphaned_scopes(self, desired: set[RouteOwnershipScope]) -> None:
        """Retire durable scopes even after renewal loss removed their local fence."""
        for scope in tuple(self._known_scopes - desired - set(self._fences)):
            try:
                await self._reconcile_previous_leader(scope)
            except Exception:
                self._handback_failures += 1
                raise
            self._known_scopes.discard(scope)

    async def _reconcile_previous_leader(self, scope: RouteOwnershipScope) -> None:
        # A renewal failure revokes the local fence but leaves durable STREAM
        # ownership behind, including when this leader is still running. Recover
        # that record through the same fenced handback as a previous leader;
        # it refuses a still-live lease or an in-flight entry attempt.
        record = await self.store.load(scope)
        if (
            record is None
            or record.engine is OwnershipEngine.REST
        ):
            return
        outcome = await self.store.hand_back_to_rest(
            scope,
            epoch=record.epoch,
            subscription_fingerprint=record.subscription_fingerprint,
            leader_generation=record.leader_generation,
            transition_token=record.transition_token,
            lease_token=self._new_token("reconciliation lease"),
        )
        if outcome not in (
            OwnershipHandbackOutcome.HANDED_BACK,
            OwnershipHandbackOutcome.ALREADY_REST,
        ):
            raise RuntimeError(f"stream route reconciliation is unavailable: {outcome.value}")

    @staticmethod
    def _validate_active_record(active_record, fence: StreamRouteFence) -> None:
        expected = (
            OwnershipEngine.STREAM,
            OwnershipEngine.STREAM,
            fence.epoch,
            fence.subscription_fingerprint,
            fence.leader_generation,
            fence.transition_token,
        )
        if active_record is None or (
            active_record.engine,
            active_record.target_engine,
            active_record.epoch,
            active_record.subscription_fingerprint,
            active_record.leader_generation,
            active_record.transition_token,
        ) != expected:
            raise RuntimeError("stream route ownership fence changed during activation")

    async def _renew_loop(self) -> None:
        while self._fences:
            await asyncio.sleep(self.renew_interval_seconds)
            await self.renew_once()

    async def _release_all(self) -> None:
        fences = tuple(self._fences.values())
        self._fences.clear()
        for fence in fences:
            try:
                outcome = await self.lease.release(fence.scope, **fence.lease_arguments)
                if outcome not in (
                    OwnershipLeaseReleaseOutcome.RELEASED,
                    OwnershipLeaseReleaseOutcome.MISSING,
                ):
                    logger.warning("Stream route lease release was refused for %s", fence.scope)
            except Exception as exc:
                logger.warning("Stream route lease release failed for %s: %s", fence.scope, exc)

    async def _finish_uninterruptibly(self, fences, operation) -> None:
        """Run per-fence cleanup to completion even under cancellation.

        SIGTERM during trader startup cancels the lifespan task. Fence
        cleanup only catches Exception, so CancelledError used to break
        out of the loop — every remaining fence kept a fresh 180s lease
        and the next attempt died reconciling it. With restarts arriving
        faster than expiry, that never converged. Finish every fence,
        then re-raise so shutdown is still honored.
        """
        cancelled = False
        for fence in fences:
            while True:
                try:
                    await operation(fence)
                    break
                except asyncio.CancelledError:
                    cancelled = True
                    task = asyncio.current_task()
                    if task is not None:
                        task.uncancel()
        if cancelled:
            raise asyncio.CancelledError()

    async def _hand_back_all(self) -> None:
        fences = tuple(self._fences.values())
        self._fences.clear()
        await self._finish_uninterruptibly(fences, self._hand_back_fence)

    async def _hand_back_fence(self, fence: StreamRouteFence) -> None:
        try:
            outcome = await self.store.hand_back_to_rest(fence.scope, **fence.lease_arguments)
        except Exception as exc:
            logger.critical("Explicit stream route handback failed for %s: %s", fence.scope, exc)
            self._handback_failures += 1
            return
        if outcome not in (
            OwnershipHandbackOutcome.HANDED_BACK,
            OwnershipHandbackOutcome.ALREADY_REST,
            OwnershipHandbackOutcome.STALE,
        ):
            logger.critical("Explicit stream route handback was blocked for %s: %s", fence.scope, outcome.value)
            self._handback_failures += 1

    def _new_token(self, name: str) -> str:
        token = self.token_factory()
        if not _is_valid_fencing_identity(token):
            raise ValueError(f"stream route {name} token is invalid")
        return token

    @staticmethod
    def _scopes_for_subscription(
        subscription: BotStreamSubscription,
    ) -> tuple[RouteOwnershipScope, ...]:
        per_product: dict[str, list[str]] = {}
        for product_id, timeframe, _lookback in subscription.evaluation_requirements:
            per_product.setdefault(product_id, []).append(timeframe)
        return tuple(
            RouteOwnershipScope(
                account_id=subscription.account_id,
                bot_id=subscription.bot_id,
                category_user_id=subscription.category_user_id,
                product_id=product_id,
                timeframe=min(timeframes, key=TIMEFRAME_MAP.__getitem__),
                phase="base_order",
            )
            for product_id, timeframes in sorted(per_product.items())
        )
