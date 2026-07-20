"""Physical-source subscription deltas and logical observation coordination."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.connection import (
    SUBSCRIPTION_CHANNELS,
    build_subscription_messages,
    send_subscription_messages,
)


async def apply_source_subscription_deltas(
    *,
    shard_products: dict[int, set[str]],
    source_count: int,
    socket_products: dict[tuple[int, int], set[str]],
    active_websockets: dict[tuple[int, int], Any],
    source_locks: dict[tuple[int, int], Any],
    health: Any,
    chunk_size: int,
    delay_seconds: float,
    sleep: Callable[[float], Awaitable[None]],
) -> None:
    """Apply make-before-break product deltas to every physical source."""
    for shard_id, desired in shard_products.items():
        for source_id in range(source_count):
            source_key = (shard_id, source_id)
            channels = SUBSCRIPTION_CHANNELS if source_id == 0 else ("market_trades",)
            async with source_locks[source_key]:
                websocket = active_websockets.get(source_key)
                removed = tuple(sorted(socket_products[source_key] - desired))
                added = tuple(sorted(desired - socket_products[source_key]))
                if websocket is None:
                    continue
                if added:
                    health.record_subscription_added(shard_id, added, source_id=source_id)
                    messages = build_subscription_messages(
                        added, chunk_size, include_heartbeat=False, channels=channels,
                    )
                    await send_subscription_messages(websocket, messages, delay_seconds, sleep=sleep)
                    socket_products[source_key].update(added)
                if not removed:
                    continue
                messages = tuple(
                    {**message, "type": "unsubscribe"}
                    for message in build_subscription_messages(
                        removed, chunk_size, include_heartbeat=False, channels=channels,
                    )
                )
                await send_subscription_messages(websocket, messages, delay_seconds, sleep=sleep)
                socket_products[source_key].difference_update(removed)
                health.record_subscription_removed(shard_id, removed, source_id=source_id)


async def begin_uncovered_observation(
    *,
    connected_products: tuple[str, ...],
    health: Any,
    candle_pipeline: Any,
    observed_products: set[str],
    ever_observed_products: set[str],
) -> None:
    """Quarantine only products not already carried by a clean alternate source."""
    uncovered = health.products_without_confirmation(connected_products)
    newly_observed = tuple(product_id for product_id in uncovered if product_id not in observed_products)
    if not newly_observed:
        return
    planned_restart = not any(product_id in ever_observed_products for product_id in newly_observed)
    observed_products.update(newly_observed)
    ever_observed_products.update(newly_observed)
    await candle_pipeline.begin_observation(
        newly_observed,
        observed_at=datetime.now(timezone.utc),
        planned_restart=planned_restart,
    )
