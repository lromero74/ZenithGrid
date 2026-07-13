"""In-process health accounting and bounded Redis publication for market streams."""

import json
from datetime import datetime, timezone
from typing import Any

from app.market_stream.coinbase_protocol import ParsedProtocolMessage


HEALTH_REDIS_KEY = "zenith:market-stream:health"


class StreamHealthTracker:
    def __init__(self, *, stale_after_seconds: int, shadow_mode: bool) -> None:
        self.stale_after_seconds = stale_after_seconds
        self.shadow_mode = shadow_mode
        self.messages_received = 0
        self.unknown_messages = 0
        self.parse_failures = 0
        self.reconnects = 0
        self.last_message_at: datetime | None = None
        self.last_heartbeat_at: datetime | None = None
        self.registered_products: set[str] = set()
        self.product_last_event_at: dict[str, datetime] = {}
        self.shards: dict[int, dict[str, Any]] = {}

    def register_products(self, product_ids: list[str] | tuple[str, ...]) -> None:
        self.registered_products.update(product_ids)

    def record_message(self, message: ParsedProtocolMessage, *, received_at: datetime) -> None:
        self.messages_received += 1
        self.last_message_at = received_at
        if message.unknown:
            self.unknown_messages += 1
        if message.heartbeat:
            self.last_heartbeat_at = received_at
        product_ids = {
            event.product_id
            for event in (*message.trades, *message.tickers, *message.statuses)
        }
        for product_id in product_ids:
            self.product_last_event_at[product_id] = received_at

    def record_parse_failure(self) -> None:
        self.parse_failures += 1

    def record_connected(self, shard_id: int, product_count: int) -> None:
        state = self.shards.setdefault(shard_id, {"reconnects": 0})
        state.update({"connected": True, "product_count": product_count})

    def record_disconnected(self, shard_id: int) -> None:
        state = self.shards.setdefault(shard_id, {"reconnects": 0})
        state["connected"] = False

    def record_reconnect(self, shard_id: int) -> None:
        self.reconnects += 1
        state = self.shards.setdefault(shard_id, {"connected": False, "product_count": 0, "reconnects": 0})
        state["reconnects"] += 1

    def snapshot(self, *, now: datetime | None = None) -> dict[str, Any]:
        checked_at = now or datetime.now(timezone.utc)
        products = {
            product_id: {"state": "warming", "last_event_at": None, "age_seconds": None}
            for product_id in sorted(self.registered_products)
        }
        for product_id, last_event_at in sorted(self.product_last_event_at.items()):
            age = max(0.0, (checked_at - last_event_at).total_seconds())
            products[product_id] = {
                "state": "stale" if age > self.stale_after_seconds else "healthy",
                "last_event_at": last_event_at.isoformat(),
                "age_seconds": round(age, 3),
            }
        return {
            "shadow_mode": self.shadow_mode,
            "checked_at": checked_at.isoformat(),
            "messages_received": self.messages_received,
            "unknown_messages": self.unknown_messages,
            "parse_failures": self.parse_failures,
            "reconnects": self.reconnects,
            "last_message_at": self.last_message_at.isoformat() if self.last_message_at else None,
            "last_heartbeat_at": self.last_heartbeat_at.isoformat() if self.last_heartbeat_at else None,
            "products": products,
            "shards": {str(shard_id): dict(state) for shard_id, state in sorted(self.shards.items())},
        }

    async def publish(self, redis: Any, *, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            raise ValueError("health ttl_seconds must be positive")
        await redis.set(HEALTH_REDIS_KEY, json.dumps(self.snapshot(), separators=(",", ":")), ex=ttl_seconds)
