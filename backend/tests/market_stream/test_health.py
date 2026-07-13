import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.market_stream.coinbase_protocol import parse_coinbase_message
from app.market_stream.health import StreamHealthTracker


FIXTURE_DIR = Path(__file__).parent / "fixtures"


def test_health_snapshot_tracks_messages_products_and_staleness():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    received_at = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    message = parse_coinbase_message((FIXTURE_DIR / "market_trades_snapshot.json").read_text())

    tracker.record_message(message, received_at=received_at)
    healthy = tracker.snapshot(now=received_at + timedelta(seconds=5))
    stale = tracker.snapshot(now=received_at + timedelta(seconds=11))

    assert healthy["products"]["BTC-USD"]["state"] == "healthy"
    assert stale["products"]["BTC-USD"]["state"] == "stale"
    assert healthy["messages_received"] == 1
    assert healthy["shadow_mode"] is True


def test_health_counts_unknown_parse_failures_and_reconnects():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)
    now = datetime(2026, 7, 12, 12, 0, tzinfo=timezone.utc)
    unknown = parse_coinbase_message((FIXTURE_DIR / "unknown_channel.json").read_text())

    tracker.record_message(unknown, received_at=now)
    tracker.record_parse_failure()
    tracker.record_reconnect(shard_id=2)
    snapshot = tracker.snapshot(now=now)

    assert snapshot["unknown_messages"] == 1
    assert snapshot["parse_failures"] == 1
    assert snapshot["reconnects"] == 1
    assert snapshot["shards"]["2"]["reconnects"] == 1


def test_registered_product_is_warming_until_first_event():
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    tracker.register_products(["ETH-USD", "BTC-USD"])
    snapshot = tracker.snapshot()

    assert snapshot["products"]["BTC-USD"] == {"state": "warming", "last_event_at": None, "age_seconds": None}
    assert snapshot["products"]["ETH-USD"]["state"] == "warming"


@pytest.mark.asyncio
async def test_health_publish_uses_bounded_redis_ttl():
    redis = AsyncMock()
    tracker = StreamHealthTracker(stale_after_seconds=10, shadow_mode=True)

    await tracker.publish(redis, ttl_seconds=15)

    redis.set.assert_awaited_once()
    key, payload = redis.set.await_args.args
    assert key == "zenith:market-stream:health"
    assert json.loads(payload)["shadow_mode"] is True
    assert redis.set.await_args.kwargs == {"ex": 15}
