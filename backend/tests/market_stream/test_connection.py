import json
from unittest.mock import AsyncMock

import pytest

from app.market_stream.connection import (
    build_subscription_messages,
    eligible_product_ids,
    send_subscription_messages,
    shard_products,
)


def test_sharding_is_deterministic_balanced_and_deduplicated():
    products = ["SOL-USD", "BTC-USD", "ETH-USD", "BTC-USD", "ADA-USD"]

    first = shard_products(products, shard_count=3)
    second = shard_products(reversed(products), shard_count=3)

    assert first == second
    assert sorted(product for shard in first for product in shard) == [
        "ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD",
    ]
    assert max(map(len, first)) - min(map(len, first)) <= 1


def test_sharding_omits_empty_shards():
    assert shard_products(["BTC-USD"], shard_count=6) == (("BTC-USD",),)


def test_subscription_plan_is_heartbeat_first_and_chunk_bounded():
    messages = build_subscription_messages(
        ["ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"],
        chunk_size=2,
    )

    assert messages[0] == {"type": "subscribe", "channel": "heartbeats"}
    assert [message["channel"] for message in messages[1:]] == [
        "market_trades", "market_trades", "market_trades",
        "ticker", "ticker", "ticker",
        "status", "status", "status",
    ]
    assert all(len(message["product_ids"]) <= 2 for message in messages[1:])
    assert all(message["product_ids"] == sorted(message["product_ids"]) for message in messages[1:])


def test_subscription_plan_rejects_empty_products():
    try:
        build_subscription_messages([], chunk_size=50)
    except ValueError as exc:
        assert "product" in str(exc)
    else:
        raise AssertionError("empty product list must be rejected")


def test_incremental_subscription_plan_omits_duplicate_heartbeat():
    messages = build_subscription_messages(
        ["ETH-USD", "BTC-USD"],
        chunk_size=1,
        include_heartbeat=False,
    )

    assert len(messages) == 6
    assert all(message["type"] == "subscribe" for message in messages)
    assert all(message["channel"] != "heartbeats" for message in messages)


def test_market_trade_only_subscription_plan_omits_primary_only_channels():
    messages = build_subscription_messages(
        ["ETH-USD", "BTC-USD"],
        chunk_size=50,
        channels=("market_trades",),
    )

    assert messages == (
        {"type": "subscribe", "channel": "heartbeats"},
        {
            "type": "subscribe",
            "channel": "market_trades",
            "product_ids": ["BTC-USD", "ETH-USD"],
        },
    )


@pytest.mark.parametrize("channels", [(), ("candles",), ("market_trades", "market_trades")])
def test_subscription_plan_rejects_invalid_channel_sets(channels):
    with pytest.raises(ValueError, match="channels"):
        build_subscription_messages(["BTC-USD"], chunk_size=50, channels=channels)


def test_eligible_products_exclude_disabled_offline_and_malformed_records():
    products = [
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {"product_id": "ETH-USD", "status": "ONLINE", "trading_disabled": False},
        {"product_id": "DEAD-USD", "status": "online", "trading_disabled": True},
        {"product_id": "OLD-USD", "status": "delisted", "trading_disabled": False},
        {"product_id": "BTC-USDC", "status": "online", "trading_disabled": False},
        {"product_id": "USDT-USDC", "status": "online", "trading_disabled": False},
        {"product_id": "EURC-USDC", "status": "online", "trading_disabled": False},
        {"status": "online", "trading_disabled": False},
    ]

    assert eligible_product_ids(products) == ("BTC-USD", "ETH-USD", "EURC-USDC", "USDT-USDC")


@pytest.mark.asyncio
async def test_subscription_sender_paces_after_heartbeat_without_trailing_sleep():
    websocket = AsyncMock()
    sleep = AsyncMock()
    messages = build_subscription_messages(["BTC-USD"], chunk_size=50)

    await send_subscription_messages(websocket, messages, delay_seconds=0.25, sleep=sleep)

    sent = [json.loads(call.args[0]) for call in websocket.send.await_args_list]
    assert sent == list(messages)
    assert sleep.await_count == len(messages) - 1
    sleep.assert_awaited_with(0.25)
