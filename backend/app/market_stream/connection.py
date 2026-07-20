"""Deterministic connection sharding and Coinbase subscription planning."""

import asyncio
import json
from collections.abc import Iterable
from typing import Any, Awaitable, Callable


SUBSCRIPTION_CHANNELS = ("market_trades", "ticker", "status")
PUBLIC_USDC_STREAM_PRODUCTS = {"USDT-USDC", "EURC-USDC"}


def eligible_product_ids(products: Iterable[dict[str, Any]]) -> tuple[str, ...]:
    """Select public products that Coinbase reports as currently tradable."""
    eligible = {
        product.get("product_id")
        for product in products
        if isinstance(product.get("product_id"), str)
        and product["product_id"]
        and str(product.get("status", "")).lower() == "online"
        and product.get("trading_disabled") is False
        and (not product["product_id"].endswith("-USDC") or product["product_id"] in PUBLIC_USDC_STREAM_PRODUCTS)
    }
    return tuple(sorted(eligible))


def shard_products(product_ids: Iterable[str], shard_count: int) -> tuple[tuple[str, ...], ...]:
    if shard_count <= 0:
        raise ValueError("shard_count must be positive")
    products = sorted({product_id for product_id in product_ids if product_id})
    shards = [[] for _ in range(min(shard_count, len(products)))]
    for index, product_id in enumerate(products):
        shards[index % len(shards)].append(product_id)
    return tuple(tuple(shard) for shard in shards)


def build_subscription_messages(
    product_ids: Iterable[str],
    chunk_size: int,
    *,
    include_heartbeat: bool = True,
    channels: tuple[str, ...] = SUBSCRIPTION_CHANNELS,
) -> tuple[dict[str, Any], ...]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    products = sorted({product_id for product_id in product_ids if product_id})
    if not products:
        raise ValueError("at least one product is required")
    if not channels or len(set(channels)) != len(channels) or set(channels) - set(SUBSCRIPTION_CHANNELS):
        raise ValueError("channels must be a unique non-empty subset of supported subscription channels")

    messages: list[dict[str, Any]] = []
    if include_heartbeat:
        messages.append({"type": "subscribe", "channel": "heartbeats"})
    for channel in channels:
        for start in range(0, len(products), chunk_size):
            messages.append({
                "type": "subscribe",
                "channel": channel,
                "product_ids": products[start:start + chunk_size],
            })
    return tuple(messages)


async def send_subscription_messages(
    websocket: Any,
    messages: Iterable[dict[str, Any]],
    delay_seconds: float,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Send a prebuilt subscription plan with a delay between messages."""
    if delay_seconds < 0:
        raise ValueError("delay_seconds cannot be negative")
    plan = tuple(messages)
    for index, message in enumerate(plan):
        await websocket.send(json.dumps(message, separators=(",", ":")))
        if index < len(plan) - 1:
            await sleep(delay_seconds)
