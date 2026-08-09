"""Strict parsing for Coinbase Advanced Trade market-data messages."""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.market_stream.models import ProductStatusEvent, TickerEvent, TradeEvent


_GO_HEARTBEAT_TIME = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d{1,9})? \+0000 UTC(?: m=\+\d+(?:\.\d+)?)?$"
)


class ProtocolParseError(ValueError):
    """A Coinbase message cannot be safely converted to internal contracts."""


@dataclass(frozen=True)
class ParsedProtocolMessage:
    channel: str
    sequence_num: int | None
    published_at: datetime
    trades: tuple[TradeEvent, ...] = ()
    tickers: tuple[TickerEvent, ...] = ()
    statuses: tuple[ProductStatusEvent, ...] = ()
    subscriptions: tuple[tuple[str, tuple[str, ...]], ...] = ()
    heartbeat_trade_ids: tuple[tuple[str, int], ...] = ()
    trade_id_continuity_proven: bool = False
    heartbeat: bool = False
    unknown: bool = False


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp must be a non-empty string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _parse_decimal(value: Any) -> Decimal:
    parsed = Decimal(str(value))
    if not parsed.is_finite():
        raise ValueError("numeric value must be finite")
    return parsed


def _validate_heartbeat_time(value: Any) -> None:
    try:
        _parse_timestamp(value)
        return
    except ValueError:
        pass
    if not isinstance(value, str) or not _GO_HEARTBEAT_TIME.fullmatch(value):
        raise ValueError("heartbeat current_time is invalid")
    datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")


def _parse_trades(payload: dict[str, Any], sequence_num: int | None) -> tuple[TradeEvent, ...]:
    trades = []
    for event in payload["events"]:
        if not isinstance(event, dict) or not isinstance(event.get("trades"), list):
            raise ValueError("market_trades event must contain a trade list")
        event_type = event.get("type")
        if event_type not in {"snapshot", "update"}:
            raise ValueError("market_trades event type must be snapshot or update")
        for trade in event.get("trades", []):
            if not isinstance(trade, dict):
                raise ValueError("market_trades records must be objects")
            trades.append(TradeEvent(
                product_id=trade["product_id"],
                trade_id=trade["trade_id"],
                price=_parse_decimal(trade["price"]),
                size=_parse_decimal(trade["size"]),
                side=trade["side"],
                event_time=_parse_timestamp(trade["time"]),
                sequence_num=sequence_num,
                snapshot=event_type == "snapshot",
            ))
    return tuple(trades)


def _parse_tickers(payload: dict[str, Any], event_time: datetime) -> tuple[TickerEvent, ...]:
    tickers = []
    for event in payload["events"]:
        if not isinstance(event, dict) or not isinstance(event.get("tickers"), list):
            raise ValueError("ticker event must contain a ticker list")
        for ticker in event.get("tickers", []):
            if not isinstance(ticker, dict):
                raise ValueError("ticker records must be objects")
            tickers.append(TickerEvent(
                product_id=ticker["product_id"],
                price=_parse_decimal(ticker["price"]),
                best_bid=_parse_decimal(ticker["best_bid"]) if "best_bid" in ticker else None,
                best_ask=_parse_decimal(ticker["best_ask"]) if "best_ask" in ticker else None,
                event_time=event_time,
            ))
    return tuple(tickers)


def _parse_statuses(payload: dict[str, Any], event_time: datetime) -> tuple[ProductStatusEvent, ...]:
    statuses = []
    for event in payload["events"]:
        if not isinstance(event, dict) or not isinstance(event.get("products"), list):
            raise ValueError("status event must contain a product list")
        for product in event.get("products", []):
            if not isinstance(product, dict):
                raise ValueError("status records must be objects")
            trading_disabled = product.get("trading_disabled", False)
            if not isinstance(trading_disabled, bool):
                raise ValueError("status trading_disabled must be boolean")
            statuses.append(ProductStatusEvent(
                product_id=product["id"],
                status=product["status"],
                trading_disabled=trading_disabled,
                event_time=event_time,
            ))
    return tuple(statuses)


def _parse_subscriptions(payload: dict[str, Any]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    subscriptions: dict[str, set[str]] = {}
    for event in payload["events"]:
        if not isinstance(event, dict) or not isinstance(event.get("subscriptions"), dict):
            raise ValueError("subscriptions event must contain a channel mapping")
        for channel, products in event["subscriptions"].items():
            if not isinstance(channel, str) or not channel or not isinstance(products, list):
                raise ValueError("subscription channels and product lists are invalid")
            if any(not isinstance(product, str) or not product for product in products):
                raise ValueError("subscription product IDs must be non-empty strings")
            subscriptions.setdefault(channel, set()).update(products)
    return tuple(
        (channel, tuple(sorted(products)))
        for channel, products in sorted(subscriptions.items())
    )


def _parse_exchange_message(payload: dict[str, Any]) -> ParsedProtocolMessage:
    """Translate Coinbase Exchange feed messages into stream contracts."""
    message_type = payload.get("type")
    if not isinstance(message_type, str) or not message_type:
        raise ValueError("exchange message type must be a non-empty string")
    observed_at = datetime.now(timezone.utc)

    if message_type in {"match", "last_match"}:
        sequence_num = payload.get("sequence")
        if not isinstance(sequence_num, int) or isinstance(sequence_num, bool) or sequence_num < 0:
            raise ValueError("exchange match sequence must be a non-negative integer")
        side = payload.get("side")
        if not isinstance(side, str) or side.upper() not in {"BUY", "SELL"}:
            raise ValueError("exchange match side must be BUY or SELL")
        trade_id = payload.get("trade_id")
        if not isinstance(trade_id, (int, str)) or isinstance(trade_id, bool) or not str(trade_id):
            raise ValueError("exchange match trade_id must be a non-empty string or integer")
        trade = TradeEvent(
            product_id=payload["product_id"],
            trade_id=str(trade_id),
            price=_parse_decimal(payload["price"]),
            size=_parse_decimal(payload["size"]),
            side=side.upper(),
            event_time=_parse_timestamp(payload["time"]),
            sequence_num=sequence_num,
            snapshot=message_type == "last_match",
        )
        return ParsedProtocolMessage(
            "market_trades",
            None,
            trade.event_time,
            trades=(trade,),
            trade_id_continuity_proven=True,
        )

    if message_type == "heartbeat":
        event_time = _parse_timestamp(payload["time"])
        sequence_num = payload.get("sequence")
        if sequence_num is not None and (
            not isinstance(sequence_num, int) or isinstance(sequence_num, bool) or sequence_num < 0
        ):
            raise ValueError("exchange heartbeat sequence must be a non-negative integer")
        product_id = payload.get("product_id")
        last_trade_id = payload.get("last_trade_id")
        if not isinstance(product_id, str) or not product_id:
            raise ValueError("exchange heartbeat product_id must be a non-empty string")
        if not isinstance(last_trade_id, int) or isinstance(last_trade_id, bool) or last_trade_id < 0:
            raise ValueError("exchange heartbeat last_trade_id must be a non-negative integer")
        return ParsedProtocolMessage(
            "heartbeats",
            None,
            event_time,
            heartbeat_trade_ids=((product_id, last_trade_id),),
            trade_id_continuity_proven=True,
            heartbeat=True,
        )

    if message_type == "subscriptions":
        channels = payload.get("channels")
        if not isinstance(channels, list):
            raise ValueError("exchange subscriptions must contain a channel list")
        subscriptions = []
        for channel in channels:
            if not isinstance(channel, dict):
                raise ValueError("exchange subscription channel must be an object")
            if channel.get("name") != "matches":
                continue
            products = channel.get("product_ids")
            if not isinstance(products, list) or any(
                not isinstance(product, str) or not product for product in products
            ):
                raise ValueError("exchange matches subscription must contain product IDs")
            subscriptions.append(("market_trades", tuple(sorted(set(products)))))
        return ParsedProtocolMessage("subscriptions", None, observed_at, subscriptions=tuple(subscriptions))

    if message_type == "status":
        products = payload.get("products")
        if not isinstance(products, list):
            raise ValueError("exchange status must contain a product list")
        statuses = []
        for product in products:
            if not isinstance(product, dict):
                raise ValueError("exchange status product must be an object")
            status = product.get("status")
            if not isinstance(status, str) or not status:
                raise ValueError("exchange status product must contain a status")
            statuses.append(ProductStatusEvent(
                product_id=product["id"],
                status=status,
                trading_disabled=status.lower() != "online",
                event_time=observed_at,
            ))
        return ParsedProtocolMessage("status", None, observed_at, statuses=tuple(statuses))

    return ParsedProtocolMessage(message_type, None, observed_at, unknown=True)


def parse_coinbase_message(raw_message: str) -> ParsedProtocolMessage:
    """Parse one public market-data message without allowing partial records."""
    channel = "unknown"
    try:
        payload = json.loads(raw_message)
        if not isinstance(payload, dict):
            raise ValueError("message envelope must be an object")
        if "channel" not in payload and "type" in payload:
            return _parse_exchange_message(payload)
        channel = payload.get("channel")
        if not isinstance(channel, str) or not channel:
            raise ValueError("message channel must be a non-empty string")
        events = payload.get("events")
        if not isinstance(events, list) or not events:
            raise ValueError("message events must be a non-empty list")
        sequence_num = payload.get("sequence_num")
        if sequence_num is not None and (
            not isinstance(sequence_num, int) or isinstance(sequence_num, bool) or sequence_num < 0
        ):
            raise ValueError("sequence_num must be a non-negative integer")
        event_time = _parse_timestamp(payload["timestamp"])

        if channel == "market_trades":
            return ParsedProtocolMessage(
                channel, sequence_num, event_time, trades=_parse_trades(payload, sequence_num),
            )
        if channel == "ticker":
            return ParsedProtocolMessage(channel, sequence_num, event_time, tickers=_parse_tickers(payload, event_time))
        if channel == "status":
            return ParsedProtocolMessage(
                channel, sequence_num, event_time, statuses=_parse_statuses(payload, event_time),
            )
        if channel == "heartbeats":
            if any(not isinstance(event, dict) or "current_time" not in event for event in events):
                raise ValueError("heartbeat events must contain current_time")
            for event in events:
                _validate_heartbeat_time(event["current_time"])
            return ParsedProtocolMessage(channel, sequence_num, event_time, heartbeat=True)
        if channel == "subscriptions":
            return ParsedProtocolMessage(
                channel,
                sequence_num,
                event_time,
                subscriptions=_parse_subscriptions(payload),
            )
        return ParsedProtocolMessage(channel, sequence_num, event_time, unknown=True)
    except (InvalidOperation, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ProtocolParseError(f"invalid Coinbase {channel} message: {exc}") from exc
