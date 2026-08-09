"""Physical-source subscription deltas and logical observation coordination."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from app.market_stream.connection import (
    ProductSubscriptionPlan,
    SUBSCRIPTION_CHANNELS,
    build_subscription_messages,
    send_subscription_messages,
)


async def apply_source_subscription_deltas(
    *,
    shard_products: dict[int, set[str]],
    source_count: int,
    socket_products: dict[tuple[int, int], set[str]],
    source_logical_products: dict[tuple[int, int], set[str]],
    source_live_trade_products: dict[tuple[int, int], set[str]],
    product_plan: ProductSubscriptionPlan,
    active_websockets: dict[tuple[int, int], Any],
    source_locks: dict[tuple[int, int], Any],
    health: Any,
    chunk_size: int,
    delay_seconds: float,
    sleep: Callable[[float], Awaitable[None]],
    websocket_jwt_provider: Callable[[], Awaitable[str]] | None = None,
) -> None:
    """Apply make-before-break product deltas to every physical source."""
    for shard_id, desired_logical in shard_products.items():
        desired_transport = set(product_plan.transport_products(desired_logical))
        for source_id in range(source_count):
            source_key = (shard_id, source_id)
            channels = SUBSCRIPTION_CHANNELS if source_id == 0 and shard_id == 0 else ("market_trades",)
            async with source_locks[source_key]:
                websocket = active_websockets.get(source_key)
                if not source_logical_products[source_key] and socket_products[source_key]:
                    restored = health.requested_products(shard_id, source_id=source_id)
                    source_logical_products[source_key].update(
                        restored or product_plan.logical_products_for(socket_products[source_key])
                    )
                removed = tuple(sorted(socket_products[source_key] - desired_transport))
                added = tuple(sorted(desired_transport - socket_products[source_key]))
                logical_removed = tuple(sorted(source_logical_products[source_key] - desired_logical))
                logical_added = tuple(sorted(desired_logical - source_logical_products[source_key]))
                if websocket is None:
                    continue
                if logical_added:
                    confirmed_transports = set(product_plan.transport_products(
                        health.confirmed_products(shard_id, source_id=source_id)
                    ))
                    health.record_subscription_added(shard_id, logical_added, source_id=source_id)
                    inherited_confirmation = tuple(
                        product_id
                        for product_id in logical_added
                        if set(product_plan.transport_products((product_id,))) & confirmed_transports
                    )
                    if inherited_confirmation:
                        health.record_subscription_confirmed(
                            shard_id,
                            inherited_confirmation,
                            source_id=source_id,
                        )
                if added:
                    jwt = await websocket_jwt_provider() if websocket_jwt_provider is not None else None
                    messages = build_subscription_messages(
                        added, chunk_size, channels=channels, include_heartbeats=False, jwt=jwt,
                    )
                    await send_subscription_messages(websocket, messages, delay_seconds, sleep=sleep)
                    socket_products[source_key].update(added)
                source_logical_products[source_key].update(logical_added)
                if not removed:
                    if logical_removed:
                        source_logical_products[source_key].difference_update(logical_removed)
                        source_live_trade_products[source_key].difference_update(logical_removed)
                        health.record_subscription_removed(shard_id, logical_removed, source_id=source_id)
                    continue
                messages = tuple(
                    {**message, "type": "unsubscribe"}
                    for message in build_subscription_messages(
                        removed,
                        chunk_size,
                        channels=channels,
                        include_heartbeats=False,
                        jwt=(await websocket_jwt_provider()) if websocket_jwt_provider is not None else None,
                    )
                )
                await send_subscription_messages(websocket, messages, delay_seconds, sleep=sleep)
                socket_products[source_key].difference_update(removed)
                source_logical_products[source_key].difference_update(logical_removed)
                if logical_removed:
                    source_live_trade_products[source_key].difference_update(logical_removed)
                    health.record_subscription_removed(shard_id, logical_removed, source_id=source_id)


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
