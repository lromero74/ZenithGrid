"""Deterministic connection sharding and Coinbase subscription planning."""

import asyncio
import functools
import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable

from app.market_stream.coinbase_protocol import ParsedProtocolMessage


SUBSCRIPTION_CHANNELS = ("market_trades", "ticker", "status", "heartbeats")


@functools.lru_cache(maxsize=64)
def _cached_reverse_map(
    logical_to_transport: tuple[tuple[str, str], ...],
    allowed: frozenset[str],
) -> dict[str, list[str]]:
    """Transport-to-logical product map for one plan and allowed set.

    Rebuilt only when the plan or allowed set changes; per-message expansion
    reuses the cached map. Treat the result as read-only.
    """
    reverse: dict[str, list[str]] = {}
    for logical_product, transport_product in logical_to_transport:
        if logical_product in allowed:
            reverse.setdefault(transport_product, []).append(logical_product)
    return reverse


@functools.lru_cache(maxsize=1024)
def _cached_logical_products_for(
    logical_to_transport: tuple[tuple[str, str], ...],
    transport_ids: frozenset[str],
    allowed: frozenset[str],
) -> tuple[str, ...]:
    """Sorted logical products for one plan, transport set, and allowed set."""
    return tuple(sorted(
        logical_product
        for logical_product, transport_product in logical_to_transport
        if logical_product in allowed and transport_product in transport_ids
    ))


def channels_for_source(shard_id: int, source_id: int) -> tuple[str, ...]:
    """Primary sources subscribe live ticker quotes; backups stay market-trades only."""
    if not isinstance(shard_id, int) or isinstance(shard_id, bool) or shard_id < 0:
        raise ValueError("shard_id must be a non-negative integer")
    if not isinstance(source_id, int) or isinstance(source_id, bool) or source_id < 0:
        raise ValueError("source_id must be a non-negative integer")
    if source_id != 0:
        return ("market_trades",)
    if shard_id == 0:
        return SUBSCRIPTION_CHANNELS
    return ("market_trades", "ticker")


@dataclass(frozen=True)
class ProductSubscriptionPlan:
    """Map logical trading pairs onto Coinbase's canonical websocket products."""

    logical_products: tuple[str, ...]
    logical_to_transport: tuple[tuple[str, str], ...]

    def transport_products(self, product_ids: Iterable[str]) -> tuple[str, ...]:
        mapping = dict(self.logical_to_transport)
        return tuple(sorted({
            mapping[product_id]
            for product_id in product_ids
            if product_id in mapping
        }))

    def logical_products_for(
        self,
        transport_product_ids: Iterable[str],
        *,
        allowed_products: Iterable[str] | None = None,
    ) -> tuple[str, ...]:
        if allowed_products is None:
            allowed = frozenset(self.logical_products)
        elif isinstance(allowed_products, frozenset):
            allowed = allowed_products
        else:
            allowed = frozenset(allowed_products)
        return _cached_logical_products_for(
            self.logical_to_transport,
            frozenset(transport_product_ids),
            allowed,
        )

    def expand_message(
        self,
        message: ParsedProtocolMessage,
        *,
        allowed_products: Iterable[str] | None = None,
    ) -> ParsedProtocolMessage:
        """Replace physical product IDs with the required logical product identities."""
        allowed = tuple(allowed_products) if allowed_products is not None else self.logical_products
        allowed_set = frozenset(allowed)
        reverse = _cached_reverse_map(self.logical_to_transport, allowed_set)

        def expand_events(events: Iterable[Any]) -> tuple[Any, ...]:
            expanded = []
            for event in events:
                logical_products = tuple(reverse.get(event.product_id, ()))
                if not logical_products and event.product_id in allowed_set:
                    logical_products = (event.product_id,)
                expanded.extend(replace(event, product_id=product_id) for product_id in logical_products)
            return tuple(expanded)

        def expand_statuses(events: Iterable[Any]) -> tuple[Any, ...]:
            status_events = tuple(events)
            direct_products = {
                event.product_id
                for event in status_events
                if event.product_id in allowed_set
            }
            expanded = []
            for event in status_events:
                logical_products = tuple(
                    product_id
                    for product_id in reverse.get(event.product_id, ())
                    if product_id == event.product_id or product_id not in direct_products
                )
                if not logical_products and event.product_id in allowed_set:
                    logical_products = (event.product_id,)
                expanded.extend(replace(event, product_id=product_id) for product_id in logical_products)
            return tuple(expanded)

        subscriptions = tuple(
            (
                channel,
                self.logical_products_for(product_ids, allowed_products=allowed),
            )
            for channel, product_ids in message.subscriptions
        )
        heartbeat_trade_ids = tuple(
            (product_id, trade_id)
            for transport_product_id, trade_id in message.heartbeat_trade_ids
            for product_id in self.logical_products_for(
                (transport_product_id,), allowed_products=allowed,
            )
        )
        return replace(
            message,
            trades=expand_events(message.trades),
            tickers=expand_events(message.tickers),
            statuses=expand_statuses(message.statuses),
            subscriptions=subscriptions,
            heartbeat_trade_ids=heartbeat_trade_ids,
        )


def build_product_subscription_plan(products: Iterable[dict[str, Any]]) -> ProductSubscriptionPlan:
    """Build a fail-closed logical-to-transport plan from Coinbase product metadata."""
    eligible = {
        product["product_id"]: product
        for product in products
        if isinstance(product.get("product_id"), str)
        and product["product_id"]
        and str(product.get("status", "")).lower() == "online"
        and product.get("trading_disabled") is False
    }
    mappings = []
    for product_id in eligible:
        transport_product = product_id
        visited = set()
        while transport_product in eligible and transport_product not in visited:
            visited.add(transport_product)
            alias = eligible[transport_product].get("alias")
            if not isinstance(alias, str) or not alias:
                mappings.append((product_id, transport_product))
                break
            transport_product = alias
    logical_to_transport = tuple(sorted(mappings))
    return ProductSubscriptionPlan(
        logical_products=tuple(product_id for product_id, _transport in logical_to_transport),
        logical_to_transport=logical_to_transport,
    )


def eligible_product_ids(products: Iterable[dict[str, Any]]) -> tuple[str, ...]:
    """Select public products that Coinbase reports as currently tradable."""
    return build_product_subscription_plan(products).logical_products


def shard_products(product_ids: Iterable[str], shard_count: int) -> tuple[tuple[str, ...], ...]:
    if shard_count <= 0:
        raise ValueError("shard_count must be positive")
    products = sorted({product_id for product_id in product_ids if product_id})
    shards = [[] for _ in range(min(shard_count, len(products)))]
    for index, product_id in enumerate(products):
        shards[index % len(shards)].append(product_id)
    return tuple(tuple(shard) for shard in shards)


def shard_logical_products(
    plan: ProductSubscriptionPlan,
    product_ids: Iterable[str],
    shard_count: int,
) -> tuple[tuple[str, ...], ...]:
    """Shard canonical transports while keeping their logical aliases together."""
    requested = set(product_ids)
    transport_shards = shard_products(plan.transport_products(requested), shard_count)
    return tuple(
        plan.logical_products_for(transport_shard, allowed_products=requested)
        for transport_shard in transport_shards
    )


def assign_logical_products_to_shards(
    plan: ProductSubscriptionPlan,
    product_ids: Iterable[str],
    current_shards: dict[int, set[str]],
) -> dict[int, set[str]]:
    """Preserve shard placement while co-locating aliases of one transport."""
    if not current_shards:
        raise ValueError("at least one shard is required")
    requested = set(product_ids) & set(plan.logical_products)
    planned = {
        shard_id: set(products) & requested
        for shard_id, products in current_shards.items()
    }
    for transport_product in plan.transport_products(requested):
        aliases = set(plan.logical_products_for((transport_product,), allowed_products=requested))
        occupied = sorted(
            shard_id
            for shard_id, products in planned.items()
            if products & aliases
        )
        if len(occupied) <= 1:
            continue
        target = occupied[0]
        for shard_id in occupied[1:]:
            planned[shard_id].difference_update(aliases)
        planned[target].update(aliases)
    assigned = set().union(*planned.values())
    for product_id in sorted(requested - assigned):
        transport = plan.transport_products((product_id,))
        matching_shards = [
            shard_id
            for shard_id, products in planned.items()
            if set(plan.transport_products(products)) & set(transport)
        ]
        if matching_shards:
            shard_id = min(matching_shards)
        else:
            shard_id = min(
                planned,
                key=lambda candidate: (
                    len(plan.transport_products(planned[candidate])),
                    candidate,
                ),
            )
        planned[shard_id].add(product_id)
    return planned


def build_subscription_messages(
    product_ids: Iterable[str],
    chunk_size: int,
    *,
    channels: tuple[str, ...] = SUBSCRIPTION_CHANNELS,
    include_heartbeats: bool = True,
    jwt: str | None = None,
) -> tuple[dict[str, Any], ...]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    products = sorted({product_id for product_id in product_ids if product_id})
    if not products:
        raise ValueError("at least one product is required")
    if not channels or len(set(channels)) != len(channels) or set(channels) - set(SUBSCRIPTION_CHANNELS):
        raise ValueError("channels must be a unique non-empty subset of supported subscription channels")
    if jwt is not None and (not isinstance(jwt, str) or not jwt):
        raise ValueError("subscription JWT must be a non-empty string when provided")

    def subscribe(channel: str, product_ids: list[str] | None = None) -> dict[str, Any]:
        message: dict[str, Any] = {"type": "subscribe", "channel": channel}
        if product_ids is not None:
            message["product_ids"] = product_ids
        if jwt is not None:
            message["jwt"] = jwt
        return message

    messages: list[dict[str, Any]] = []
    for start in range(0, len(products), chunk_size):
        product_chunk = products[start:start + chunk_size]
        messages.append(subscribe("market_trades", product_chunk))
        if "ticker" in channels:
            messages.append(subscribe("ticker", product_chunk))
        if start == 0 and "status" in channels:
            messages.append(subscribe("status", product_chunk))
        if start == 0 and include_heartbeats and "heartbeats" in channels:
            messages.append(subscribe("heartbeats"))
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
