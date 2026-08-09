import json
from datetime import timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.market_stream.coinbase_protocol import ProtocolParseError, parse_coinbase_message


FIXTURE_DIR = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURE_DIR / name).read_text()


@pytest.mark.parametrize("name", ["market_trades_snapshot.json", "market_trades_update_multiple.json"])
def test_trade_messages_parse_all_events_with_decimal_values(name):
    payload = json.loads(_fixture(name))

    result = parse_coinbase_message(_fixture(name))

    expected = len(payload["events"][0]["trades"])
    assert result.channel == "market_trades"
    assert result.published_at.isoformat() == payload["timestamp"].replace("Z", "+00:00")
    assert len(result.trades) == expected
    assert all(isinstance(trade.price, Decimal) for trade in result.trades)
    assert all(trade.event_time.tzinfo is timezone.utc for trade in result.trades)
    assert all(trade.sequence_num == payload["sequence_num"] for trade in result.trades)
    assert all(trade.snapshot is (payload["events"][0]["type"] == "snapshot") for trade in result.trades)


def test_ticker_missing_bid_and_ask_parses_as_optional_values():
    result = parse_coinbase_message(_fixture("ticker_missing_bid_ask.json"))

    assert len(result.tickers) == 1
    assert result.tickers[0].best_bid is None
    assert result.tickers[0].best_ask is None


def test_product_status_change_parses_as_typed_event():
    result = parse_coinbase_message(_fixture("status_update.json"))

    assert len(result.statuses) == 1
    assert result.statuses[0].product_id == "XYZ-USD"
    assert result.statuses[0].status == "offline"
    assert result.statuses[0].trading_disabled is True


def test_unknown_channel_is_countable_without_raising():
    result = parse_coinbase_message(_fixture("unknown_channel.json"))

    assert result.unknown is True
    assert result.channel == "future_channel"
    assert result.trades == ()
    assert result.tickers == ()


def test_malformed_numeric_raises_protocol_error_without_decimal_leak():
    with pytest.raises(ProtocolParseError, match="market_trades"):
        parse_coinbase_message(_fixture("malformed_numeric.json"))


@pytest.mark.parametrize("raw", ["not-json", "[]", '{"events": []}'])
def test_invalid_envelope_raises_protocol_error(raw):
    with pytest.raises(ProtocolParseError):
        parse_coinbase_message(raw)


@pytest.mark.parametrize(
    "payload",
    [
        {"channel": "ticker", "timestamp": "2026-07-12T12:00:00Z", "events": [None]},
        {
            "channel": "status",
            "timestamp": "2026-07-12T12:00:00Z",
            "events": [{"products": [{"id": "BTC-USD", "status": "online", "trading_disabled": "false"}]}],
        },
        {
            "channel": "heartbeats",
            "timestamp": "2026-07-12T12:00:00Z",
            "events": [{"current_time": 123}],
        },
    ],
)
def test_malformed_nested_records_raise_protocol_error(payload):
    with pytest.raises(ProtocolParseError):
        parse_coinbase_message(json.dumps(payload))


def test_heartbeat_message_is_recognized():
    raw = json.dumps({
        "channel": "heartbeats",
        "timestamp": "2026-07-12T12:00:07Z",
        "sequence_num": 108,
        "events": [{"current_time": "2026-07-12T12:00:07Z"}],
    })

    result = parse_coinbase_message(raw)

    assert result.heartbeat is True
    assert result.sequence_num == 108


def test_documented_coinbase_go_style_heartbeat_time_is_recognized():
    result = parse_coinbase_message(_fixture("heartbeat.json"))

    assert result.heartbeat is True
    assert result.channel == "heartbeats"


def test_live_coinbase_subscription_acknowledgement_is_strictly_parsed():
    result = parse_coinbase_message(_fixture("subscriptions.json"))

    assert result.channel == "subscriptions"
    assert result.subscriptions == (("market_trades", ("BTC-USD", "ETH-USD")),)
    assert result.unknown is False


def test_exchange_match_builds_a_non_snapshot_trade_event():
    result = parse_coinbase_message(json.dumps({
        "type": "match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100.25",
        "size": "0.5",
        "side": "buy",
        "time": "2026-08-09T11:23:01.123456Z",
        "sequence": 99,
    }))

    assert result.channel == "market_trades"
    assert result.sequence_num is None
    assert result.trades[0].trade_id == "42"
    assert result.trades[0].side == "BUY"
    assert result.trades[0].snapshot is False


def test_exchange_last_match_is_a_snapshot_trade_event():
    result = parse_coinbase_message(json.dumps({
        "type": "last_match",
        "trade_id": 42,
        "product_id": "BTC-USD",
        "price": "100.25",
        "size": "0.5",
        "side": "sell",
        "time": "2026-08-09T11:23:01.123456Z",
        "sequence": 99,
    }))

    assert result.channel == "market_trades"
    assert result.trades[0].snapshot is True


def test_exchange_heartbeat_retains_product_latest_trade_id():
    result = parse_coinbase_message(json.dumps({
        "type": "heartbeat",
        "product_id": "BTC-USD",
        "last_trade_id": 42,
        "sequence": 99,
        "time": "2026-08-09T11:23:01.123456Z",
    }))

    assert result.heartbeat is True
    assert result.heartbeat_trade_ids == (("BTC-USD", 42),)
    assert result.trade_id_continuity_proven is True


def test_advanced_market_trades_do_not_claim_exchange_trade_id_continuity():
    result = parse_coinbase_message(json.dumps({
        "channel": "market_trades",
        "timestamp": "2026-08-09T11:23:01.123456Z",
        "sequence_num": 99,
        "events": [{
            "type": "update",
            "trades": [{
                "trade_id": "42",
                "product_id": "BTC-USD",
                "price": "100.25",
                "size": "0.5",
                "side": "SELL",
                "time": "2026-08-09T11:23:01.123456Z",
            }],
        }],
    }))

    assert result.trade_id_continuity_proven is False


def test_exchange_subscription_acknowledgement_maps_matches_to_market_trades():
    result = parse_coinbase_message(json.dumps({
        "type": "subscriptions",
        "channels": [
            {"name": "matches", "product_ids": ["BTC-USD"]},
            {"name": "heartbeat", "product_ids": ["BTC-USD"]},
        ],
    }))

    assert result.channel == "subscriptions"
    assert result.subscriptions == (("market_trades", ("BTC-USD",)),)


@pytest.mark.parametrize(
    "channel,event",
    [
        ("market_trades", {}),
        ("ticker", {"trades": []}),
        ("status", {"tickers": []}),
        ("heartbeats", None),
        ("subscriptions", {"subscriptions": {"market_trades": [123]}}),
    ],
)
def test_known_channels_reject_wrong_event_shape(channel, event):
    raw = json.dumps({
        "channel": channel,
        "timestamp": "2026-07-12T12:00:07Z",
        "sequence_num": 108,
        "events": [event],
    })

    with pytest.raises(ProtocolParseError):
        parse_coinbase_message(raw)


def test_boolean_sequence_number_is_rejected():
    raw = json.dumps({
        "channel": "heartbeats",
        "timestamp": "2026-07-12T12:00:07Z",
        "sequence_num": True,
        "events": [{"current_time": "2026-07-12T12:00:07Z"}],
    })

    with pytest.raises(ProtocolParseError, match="sequence_num"):
        parse_coinbase_message(raw)


def test_empty_present_bid_is_rejected_instead_of_treated_as_missing():
    payload = json.loads(_fixture("ticker_missing_bid_ask.json"))
    payload["events"][0]["tickers"][0]["best_bid"] = ""

    with pytest.raises(ProtocolParseError):
        parse_coinbase_message(json.dumps(payload))


def test_non_string_trade_id_is_rejected_instead_of_coerced():
    payload = json.loads(_fixture("market_trades_snapshot.json"))
    payload["events"][0]["trades"][0]["trade_id"] = 9001

    with pytest.raises(ProtocolParseError, match="trade_id"):
        parse_coinbase_message(json.dumps(payload))
