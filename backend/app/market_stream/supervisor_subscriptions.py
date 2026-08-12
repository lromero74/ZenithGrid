"""Subscription invalidation listener for the Coinbase stream supervisor."""

import asyncio
import inspect
import logging
from collections.abc import Iterable

from app.market_stream.connection import ProductSubscriptionPlan
from app.market_stream.invalidation import STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL
from app.market_stream.recovery_exercise import STREAM_RECOVERY_EXERCISE_CHANNEL


logger = logging.getLogger(__name__)


class StreamSubscriptionListenerMixin:
    """Receive subscription changes without coupling listener lifecycle to stream execution."""

    def request_subscription_reconciliation(self) -> None:
        self._subscription_invalidated.set()

    def _ensure_product_plan(self, product_ids: Iterable[str]) -> None:
        missing = set(product_ids) - set(self._product_plan.logical_products)
        if not missing:
            return
        mappings = set(self._product_plan.logical_to_transport)
        mappings.update(
            (product_id, self._pinned_product_transports.get(product_id, product_id))
            for product_id in missing
        )
        logical_to_transport = tuple(sorted(mappings))
        self._product_plan = ProductSubscriptionPlan(
            tuple(product_id for product_id, _transport in logical_to_transport),
            logical_to_transport,
        )
        self._configure_product_transports()

    async def _listen_for_subscription_invalidations(self) -> None:
        pubsub = self.redis.pubsub()
        if inspect.isawaitable(pubsub):
            pubsub = await pubsub
        try:
            await pubsub.subscribe(
                STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL,
                STREAM_RECOVERY_EXERCISE_CHANNEL,
            )
            while True:
                message = await pubsub.get_message(timeout=1.0)
                if not isinstance(message, dict):
                    await self.sleep(0.1)
                    continue
                if message.get("type") != "message":
                    continue
                channel = message.get("channel")
                if isinstance(channel, bytes):
                    channel = channel.decode()
                if channel == STREAM_RECOVERY_EXERCISE_CHANNEL:
                    await self._handle_recovery_exercise_message(message.get("data"))
                elif channel == STREAM_SUBSCRIPTION_INVALIDATION_CHANNEL:
                    self.request_subscription_reconciliation()
        finally:
            await pubsub.aclose()

    async def _run_subscription_invalidation_listener(self) -> None:
        while True:
            try:
                await self._listen_for_subscription_invalidations()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "Stream subscription invalidation listener failed; periodic fallback remains active: %s", exc,
                )
            await self.sleep(1)
