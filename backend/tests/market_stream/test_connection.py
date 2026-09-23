import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from app.market_stream.connection import (
    _cached_reverse_map,
    assign_logical_products_to_shards,
    build_product_subscription_plan,
    build_subscription_messages,
    channels_for_source,
    eligible_product_ids,
    send_subscription_messages,
    shard_logical_products,
    shard_products,
)
from app.market_stream.candle_builder import OneMinuteCandleBuilder
from app.market_stream.coinbase_protocol import ParsedProtocolMessage, parse_coinbase_message
from app.market_stream.models import ProductStatusEvent, TickerEvent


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


def test_primary_sources_subscribe_ticker_quotes_on_every_shard():
    assert channels_for_source(0, 0) == ("market_trades", "ticker", "status", "heartbeats")
    assert channels_for_source(3, 0) == ("market_trades", "ticker")
    assert channels_for_source(3, 1) == ("market_trades",)


def test_advanced_trade_subscription_plan_is_chunk_bounded_and_keeps_status_on_first_chunk():
    messages = build_subscription_messages(
        ["ADA-USD", "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"],
        chunk_size=2,
    )

    assert messages == (
        {"type": "subscribe", "channel": "market_trades", "product_ids": ["ADA-USD", "BTC-USD"]},
        {"type": "subscribe", "channel": "ticker", "product_ids": ["ADA-USD", "BTC-USD"]},
        {"type": "subscribe", "channel": "status", "product_ids": ["ADA-USD", "BTC-USD"]},
        {"type": "subscribe", "channel": "heartbeats"},
        {"type": "subscribe", "channel": "market_trades", "product_ids": ["ETH-USD", "SOL-USD"]},
        {"type": "subscribe", "channel": "ticker", "product_ids": ["ETH-USD", "SOL-USD"]},
        {"type": "subscribe", "channel": "market_trades", "product_ids": ["XRP-USD"]},
        {"type": "subscribe", "channel": "ticker", "product_ids": ["XRP-USD"]},
    )


def test_subscription_plan_rejects_empty_products():
    try:
        build_subscription_messages([], chunk_size=50)
    except ValueError as exc:
        assert "product" in str(exc)
    else:
        raise AssertionError("empty product list must be rejected")


def test_incremental_subscription_plan_uses_advanced_trade_channel_payloads():
    messages = build_subscription_messages(
        ["ETH-USD", "BTC-USD"],
        chunk_size=1,
        include_heartbeats=False,
    )

    assert len(messages) == 5
    assert all(message["type"] == "subscribe" for message in messages)
    assert all(set(message) == {"type", "channel", "product_ids"} for message in messages)
    assert [message["channel"] for message in messages] == [
        "market_trades", "ticker", "status", "market_trades", "ticker",
    ]


def test_market_trade_only_subscription_plan_omits_primary_only_channels():
    messages = build_subscription_messages(
        ["ETH-USD", "BTC-USD"],
        chunk_size=50,
        channels=("market_trades",),
    )

    assert messages == (
        {
            "type": "subscribe",
            "channel": "market_trades",
            "product_ids": ["BTC-USD", "ETH-USD"],
        },
    )


def test_subscription_plan_attaches_authentication_to_every_channel_message():
    messages = build_subscription_messages(["BTC-USD"], chunk_size=50, jwt="signed-token")

    assert messages == (
        {"type": "subscribe", "channel": "market_trades", "product_ids": ["BTC-USD"], "jwt": "signed-token"},
        {"type": "subscribe", "channel": "ticker", "product_ids": ["BTC-USD"], "jwt": "signed-token"},
        {"type": "subscribe", "channel": "status", "product_ids": ["BTC-USD"], "jwt": "signed-token"},
        {"type": "subscribe", "channel": "heartbeats", "jwt": "signed-token"},
    )


@pytest.mark.parametrize("jwt", ["", 1])
def test_subscription_plan_rejects_invalid_authentication(jwt):
    with pytest.raises(ValueError, match="JWT"):
        build_subscription_messages(["BTC-USD"], chunk_size=50, jwt=jwt)


@pytest.mark.parametrize("channels", [(), ("candles",), ("market_trades", "market_trades")])
def test_subscription_plan_rejects_invalid_channel_sets(channels):
    with pytest.raises(ValueError, match="channels"):
        build_subscription_messages(["BTC-USD"], chunk_size=50, channels=channels)


def test_eligible_products_exclude_disabled_offline_and_malformed_records():
    products = [
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False, "alias_to": ["BTC-USDC"]},
        {"product_id": "ETH-USD", "status": "ONLINE", "trading_disabled": False},
        {"product_id": "DEAD-USD", "status": "online", "trading_disabled": True},
        {"product_id": "OLD-USD", "status": "delisted", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
        {"product_id": "USDT-USDC", "status": "online", "trading_disabled": False},
        {"product_id": "EURC-USDC", "status": "online", "trading_disabled": False},
        {"status": "online", "trading_disabled": False},
    ]

    assert eligible_product_ids(products) == (
        "BTC-USD", "BTC-USDC", "ETH-USD", "EURC-USDC", "USDT-USDC",
    )


def test_product_subscription_plan_deduplicates_alias_transport_and_expands_events():
    products = [
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
        {"product_id": "USDT-USDC", "status": "online", "trading_disabled": False},
    ]
    plan = build_product_subscription_plan(products)
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "sequence_num": 1,
        "timestamp": "2026-07-27T12:00:01Z",
        "events": [{
            "type": "update",
            "trades": [{
                "product_id": "BTC-USD",
                "trade_id": "trade-1",
                "price": "100",
                "size": "1",
                "side": "BUY",
                "time": "2026-07-27T12:00:00Z",
            }],
        }],
    }))

    assert plan.logical_products == ("BTC-USD", "BTC-USDC", "USDT-USDC")
    assert plan.transport_products(("BTC-USD", "BTC-USDC", "USDT-USDC")) == (
        "BTC-USD", "USDT-USDC",
    )
    expanded = plan.expand_message(message, allowed_products=("BTC-USD", "BTC-USDC"))
    assert [trade.product_id for trade in expanded.trades] == ["BTC-USD", "BTC-USDC"]


def test_one_canonical_trade_builds_distinct_logical_usd_and_usdc_candles():
    plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "sequence_num": 1,
        "timestamp": "2026-07-27T12:00:02Z",
        "events": [{
            "type": "update",
            "trades": [{
                "product_id": "BTC-USD",
                "trade_id": "shared-trade",
                "price": "100",
                "size": "2",
                "side": "BUY",
                "time": "2026-07-27T12:00:01Z",
            }],
        }],
    }))
    expanded = plan.expand_message(message)
    builder = OneMinuteCandleBuilder(allowed_lateness_seconds=2)
    received_at = datetime(2026, 7, 27, 12, 0, 2, tzinfo=timezone.utc)

    for trade in expanded.trades:
        builder.ingest_trade(trade, received_at=received_at, source_published_at=message.published_at)
    candles = builder.close_ready(now=received_at + timedelta(seconds=60))

    assert [candle.product_id for candle in candles] == ["BTC-USD", "BTC-USDC"]
    assert [(candle.close, candle.volume, candle.trade_count) for candle in candles] == [
        (expanded.trades[0].price, expanded.trades[0].size, 1),
        (expanded.trades[1].price, expanded.trades[1].size, 1),
    ]


def test_product_subscription_plan_fails_closed_when_alias_target_is_unavailable():
    products = [
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
        {"product_id": "BTC-USD", "status": "offline", "trading_disabled": False},
    ]

    plan = build_product_subscription_plan(products)

    assert plan.logical_products == ()
    assert eligible_product_ids(products) == ()


def test_product_subscription_plan_resolves_alias_chains_and_rejects_cycles():
    plan = build_product_subscription_plan([
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
        {
            "product_id": "BTC-USD",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC",
        },
        {"product_id": "BTC", "status": "online", "trading_disabled": False},
        {
            "product_id": "A-USD",
            "status": "online",
            "trading_disabled": False,
            "alias": "B-USD",
        },
        {
            "product_id": "B-USD",
            "status": "online",
            "trading_disabled": False,
            "alias": "A-USD",
        },
    ])

    assert plan.transport_products(("BTC-USDC",)) == ("BTC",)
    assert "A-USD" not in plan.logical_products
    assert "B-USD" not in plan.logical_products


def test_direct_logical_status_takes_precedence_over_canonical_status_fanout():
    plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    observed_at = datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc)
    canonical = ProductStatusEvent("BTC-USD", "offline", True, observed_at)
    logical = ProductStatusEvent("BTC-USDC", "online", False, observed_at)

    for statuses in ((canonical, logical), (logical, canonical)):
        expanded = plan.expand_message(ParsedProtocolMessage(
            channel="status",
            sequence_num=1,
            published_at=observed_at,
            statuses=statuses,
        ))
        by_product = {status.product_id: status for status in expanded.statuses}

        assert len(expanded.statuses) == 2
        assert by_product["BTC-USD"].trading_disabled is True
        assert by_product["BTC-USDC"].trading_disabled is False


def test_ticker_and_ack_expansion_respect_logical_product_filter():
    plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    observed_at = datetime(2026, 7, 27, 12, 0, tzinfo=timezone.utc)
    ticker = TickerEvent("BTC-USD", Decimal("100"), Decimal("99"), Decimal("101"), observed_at)
    message = ParsedProtocolMessage(
        channel="ticker",
        sequence_num=1,
        published_at=observed_at,
        tickers=(ticker,),
        subscriptions=(("market_trades", ("BTC-USD",)),),
    )

    expanded = plan.expand_message(message, allowed_products=("BTC-USDC",))

    assert [event.product_id for event in expanded.tickers] == ["BTC-USDC"]
    assert expanded.subscriptions == (("market_trades", ("BTC-USDC",)),)


def test_logical_aliases_are_kept_on_one_shard_without_duplicate_transport():
    plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
        {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
    ])

    shards = shard_logical_products(plan, plan.logical_products, shard_count=2)

    assert any(set(shard) == {"BTC-USD", "BTC-USDC"} for shard in shards)
    transports = [
        transport
        for shard in shards
        for transport in plan.transport_products(shard)
    ]
    assert len(transports) == len(set(transports))


def test_logical_shard_assignment_preserves_existing_transport_placement():
    plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
        {"product_id": "ETH-USD", "status": "online", "trading_disabled": False},
    ])
    current = {0: {"BTC-USD"}, 1: {"BTC-USDC", "ETH-USD"}}

    assigned = assign_logical_products_to_shards(
        plan,
        ("BTC-USD", "BTC-USDC", "ETH-USD"),
        current,
    )

    assert assigned == {
        0: {"BTC-USD", "BTC-USDC"},
        1: {"ETH-USD"},
    }


@pytest.mark.asyncio
async def test_subscription_sender_skips_sleep_for_single_exchange_subscription():
    websocket = AsyncMock()
    sleep = AsyncMock()
    messages = build_subscription_messages(["BTC-USD"], chunk_size=50)

    await send_subscription_messages(websocket, messages, delay_seconds=0.25, sleep=sleep)

    sent = [json.loads(call.args[0]) for call in websocket.send.await_args_list]
    assert sent == list(messages)
    assert sleep.await_count == len(messages) - 1


def test_expand_message_reuses_cached_reverse_map_for_same_allowed_set():
    plan = build_product_subscription_plan([
        {"product_id": "BTC-USD", "status": "online", "trading_disabled": False},
        {
            "product_id": "BTC-USDC",
            "status": "online",
            "trading_disabled": False,
            "alias": "BTC-USD",
        },
    ])
    message = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "sequence_num": 1,
        "timestamp": "2026-07-27T12:00:01Z",
        "events": [{
            "type": "update",
            "trades": [{
                "product_id": "BTC-USD",
                "trade_id": "trade-1",
                "price": "100",
                "size": "1",
                "side": "BUY",
                "time": "2026-07-27T12:00:00Z",
            }],
        }],
    }))

    _cached_reverse_map.cache_clear()
    first = plan.expand_message(message, allowed_products=("BTC-USD", "BTC-USDC"))
    misses_after_first = _cached_reverse_map.cache_info().misses
    second = plan.expand_message(message, allowed_products=("BTC-USD", "BTC-USDC"))

    assert [trade.product_id for trade in first.trades] == ["BTC-USD", "BTC-USDC"]
    assert [trade.product_id for trade in second.trades] == ["BTC-USD", "BTC-USDC"]
    assert misses_after_first == 1
    assert _cached_reverse_map.cache_info().hits >= 1
