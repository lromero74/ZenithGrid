//! Port of market_stream/coinbase_protocol.py: strict parsing of Coinbase
//! Advanced Trade market-data frames (plus the Exchange-feed shapes, which
//! Advanced Trade also uses for `{"type": "error", ...}` frames). A frame is
//! accepted whole or rejected whole; no partial records.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::LazyLock;

use chrono::{DateTime, NaiveDateTime, Timelike, Utc};
use regex::Regex;
use rust_decimal::Decimal;
use serde_json::{Map, Value};

use super::models::TradeEvent;
use super::pydecimal::parse_py_decimal;

static GO_HEARTBEAT_TIME: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d{1,9})? \+0000 UTC(?: m=\+\d+(?:\.\d+)?)?$",
    )
    .unwrap()
});

/// models.TickerEvent.
#[derive(Debug, Clone, PartialEq)]
pub struct Ticker {
    pub product_id: String,
    pub price: Decimal,
    pub best_bid: Option<Decimal>,
    pub best_ask: Option<Decimal>,
    pub event_time: DateTime<Utc>,
}

/// models.ProductStatusEvent.
#[derive(Debug, Clone, PartialEq)]
pub struct ProductStatus {
    pub product_id: String,
    pub status: String,
    pub trading_disabled: bool,
    pub event_time: DateTime<Utc>,
}

/// coinbase_protocol.ParsedProtocolMessage.
#[derive(Debug, Clone, PartialEq)]
pub struct Parsed {
    pub channel: String,
    pub sequence_num: Option<i64>,
    pub published_at: DateTime<Utc>,
    pub trades: Vec<TradeEvent>,
    pub tickers: Vec<Ticker>,
    pub statuses: Vec<ProductStatus>,
    /// (channel, sorted unique product ids), sorted by channel.
    pub subscriptions: Vec<(String, Vec<String>)>,
    pub heartbeat_trade_ids: Vec<(String, i64)>,
    pub trade_id_continuity_proven: bool,
    pub heartbeat: bool,
    pub unknown: bool,
}

impl Parsed {
    fn new(channel: &str, sequence_num: Option<i64>, published_at: DateTime<Utc>) -> Self {
        Self {
            channel: channel.into(),
            sequence_num,
            published_at,
            trades: Vec::new(),
            tickers: Vec::new(),
            statuses: Vec::new(),
            subscriptions: Vec::new(),
            heartbeat_trade_ids: Vec::new(),
            trade_id_continuity_proven: false,
            heartbeat: false,
            unknown: false,
        }
    }
}

type R<T> = Result<T, String>;

/// `datetime.fromisoformat(value.replace("Z", "+00:00"))`, tz required,
/// fractional seconds truncated to microseconds.
pub fn parse_timestamp(v: &Value) -> R<DateTime<Utc>> {
    let s = v
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or("timestamp must be a non-empty string")?;
    let dt = DateTime::parse_from_rfc3339(&s.replace('Z', "+00:00"))
        .map_err(|e| format!("invalid timestamp: {e}"))?
        .with_timezone(&Utc);
    let micros = dt.nanosecond() / 1_000 * 1_000;
    Ok(dt.with_nanosecond(micros).unwrap_or(dt))
}

fn validate_heartbeat_time(v: &Value) -> R<()> {
    if parse_timestamp(v).is_ok() {
        return Ok(());
    }
    let s = v.as_str().ok_or("heartbeat current_time is invalid")?;
    if !GO_HEARTBEAT_TIME.is_match(s) {
        return Err("heartbeat current_time is invalid".into());
    }
    NaiveDateTime::parse_from_str(&s[..19], "%Y-%m-%d %H:%M:%S").map_err(|e| e.to_string())?;
    Ok(())
}

fn field<'a>(o: &'a Map<String, Value>, k: &str) -> R<&'a Value> {
    o.get(k).ok_or_else(|| format!("missing {k}"))
}

/// A model string field: must be a non-empty JSON string.
fn nonempty_str(v: &Value, msg: &str) -> R<String> {
    v.as_str()
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .ok_or_else(|| msg.to_string())
}

/// `_parse_decimal`: Decimal(str(value)), finite.
fn decimal(v: &Value) -> R<Decimal> {
    parse_py_decimal(v)
}

/// A JSON integer (never bool / float) that is >= 0.
fn nonneg_int(v: Option<&Value>) -> Option<i64> {
    match v {
        Some(Value::Number(n)) if !n.is_f64() => n.as_i64().filter(|i| *i >= 0),
        _ => None,
    }
}

/// TradeEvent.__post_init__.
fn validate_trade(t: &TradeEvent) -> R<()> {
    if t.price <= Decimal::ZERO || t.size <= Decimal::ZERO {
        return Err("trade price and size must be finite and positive".into());
    }
    if t.side != "BUY" && t.side != "SELL" {
        return Err("trade side must be BUY or SELL".into());
    }
    if t.sequence_num.is_some_and(|s| s < 0) {
        return Err("trade sequence_num cannot be negative".into());
    }
    Ok(())
}

fn events(payload: &Map<String, Value>) -> R<&Vec<Value>> {
    payload
        .get("events")
        .and_then(Value::as_array)
        .filter(|e| !e.is_empty())
        .ok_or_else(|| "message events must be a non-empty list".into())
}

fn event_list<'a>(
    event: &'a Value,
    key: &str,
    msg: &str,
) -> R<(&'a Map<String, Value>, &'a Vec<Value>)> {
    let ev = event.as_object().ok_or(msg)?;
    let list = ev.get(key).and_then(Value::as_array).ok_or(msg)?;
    Ok((ev, list))
}

fn parse_trades(payload: &Map<String, Value>, seq: Option<i64>) -> R<Vec<TradeEvent>> {
    let mut out = Vec::new();
    for event in events(payload)? {
        let (ev, trades) = event_list(
            event,
            "trades",
            "market_trades event must contain a trade list",
        )?;
        let snapshot = match ev.get("type").and_then(Value::as_str) {
            Some("snapshot") => true,
            Some("update") => false,
            _ => return Err("market_trades event type must be snapshot or update".into()),
        };
        for t in trades {
            let t = t
                .as_object()
                .ok_or("market_trades records must be objects")?;
            let ids = "trade product_id and trade_id must be non-empty strings";
            let trade = TradeEvent {
                product_id: nonempty_str(field(t, "product_id")?, ids)?,
                trade_id: nonempty_str(field(t, "trade_id")?, ids)?,
                price: decimal(field(t, "price")?)?,
                size: decimal(field(t, "size")?)?,
                side: field(t, "side")?.as_str().unwrap_or_default().to_string(),
                event_time: parse_timestamp(field(t, "time")?)?,
                sequence_num: seq,
                snapshot,
            };
            validate_trade(&trade)?;
            out.push(trade);
        }
    }
    Ok(out)
}

fn parse_tickers(payload: &Map<String, Value>, event_time: DateTime<Utc>) -> R<Vec<Ticker>> {
    let mut out = Vec::new();
    for event in events(payload)? {
        let (_, tickers) = event_list(event, "tickers", "ticker event must contain a ticker list")?;
        for t in tickers {
            let t = t.as_object().ok_or("ticker records must be objects")?;
            let opt = |k: &str| t.get(k).map(decimal).transpose();
            let ticker = Ticker {
                product_id: nonempty_str(
                    field(t, "product_id")?,
                    "ticker product_id must be non-empty",
                )?,
                price: decimal(field(t, "price")?)?,
                best_bid: opt("best_bid")?,
                best_ask: opt("best_ask")?,
                event_time,
            };
            let prices = [Some(ticker.price), ticker.best_bid, ticker.best_ask];
            if prices.iter().flatten().any(|p| *p <= Decimal::ZERO) {
                return Err("ticker prices must be finite and positive".into());
            }
            if let (Some(bid), Some(ask)) = (ticker.best_bid, ticker.best_ask)
                && bid > ask
            {
                return Err("ticker best_bid cannot exceed best_ask".into());
            }
            out.push(ticker);
        }
    }
    Ok(out)
}

fn status_event(
    product: &Map<String, Value>,
    status: &Value,
    disabled: bool,
    at: DateTime<Utc>,
) -> R<ProductStatus> {
    let msg = "status product_id and status must be non-empty strings";
    Ok(ProductStatus {
        product_id: nonempty_str(field(product, "id")?, msg)?,
        status: nonempty_str(status, msg)?,
        trading_disabled: disabled,
        event_time: at,
    })
}

fn parse_statuses(
    payload: &Map<String, Value>,
    event_time: DateTime<Utc>,
) -> R<Vec<ProductStatus>> {
    let mut out = Vec::new();
    for event in events(payload)? {
        let (_, products) = event_list(
            event,
            "products",
            "status event must contain a product list",
        )?;
        for p in products {
            let p = p.as_object().ok_or("status records must be objects")?;
            let disabled = match p.get("trading_disabled") {
                None => false,
                Some(Value::Bool(b)) => *b,
                Some(_) => return Err("status trading_disabled must be boolean".into()),
            };
            out.push(status_event(p, field(p, "status")?, disabled, event_time)?);
        }
    }
    Ok(out)
}

fn product_ids(list: &Value, msg: &str) -> R<Vec<String>> {
    list.as_array()
        .ok_or(msg)?
        .iter()
        .map(|p| nonempty_str(p, msg))
        .collect()
}

fn parse_subscriptions(payload: &Map<String, Value>) -> R<Vec<(String, Vec<String>)>> {
    let mut merged: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for event in events(payload)? {
        let subs = event
            .as_object()
            .and_then(|e| e.get("subscriptions"))
            .and_then(Value::as_object)
            .ok_or("subscriptions event must contain a channel mapping")?;
        for (channel, products) in subs {
            if channel.is_empty() || !products.is_array() {
                return Err("subscription channels and product lists are invalid".into());
            }
            let ids = product_ids(
                products,
                "subscription product IDs must be non-empty strings",
            )?;
            merged.entry(channel.clone()).or_default().extend(ids);
        }
    }
    Ok(merged
        .into_iter()
        .map(|(c, p)| (c, p.into_iter().collect()))
        .collect())
}

/// `_parse_exchange_message`: Coinbase Exchange feed shapes (`type`, no `channel`).
fn parse_exchange(payload: &Map<String, Value>, observed_at: DateTime<Utc>) -> R<Parsed> {
    let message_type = payload
        .get("type")
        .and_then(Value::as_str)
        .filter(|t| !t.is_empty())
        .ok_or("exchange message type must be a non-empty string")?;
    match message_type {
        "match" | "last_match" => {
            let sequence = nonneg_int(payload.get("sequence"))
                .ok_or("exchange match sequence must be a non-negative integer")?;
            let side = payload
                .get("side")
                .and_then(Value::as_str)
                .map(str::to_uppercase)
                .filter(|s| s == "BUY" || s == "SELL")
                .ok_or("exchange match side must be BUY or SELL")?;
            let trade_id = match payload.get("trade_id") {
                Some(Value::String(s)) if !s.is_empty() => s.clone(),
                Some(Value::Number(n)) if !n.is_f64() => n.to_string(),
                _ => {
                    return Err(
                        "exchange match trade_id must be a non-empty string or integer".into(),
                    );
                }
            };
            let trade = TradeEvent {
                product_id: nonempty_str(
                    field(payload, "product_id")?,
                    "trade product_id must be non-empty",
                )?,
                trade_id,
                price: decimal(field(payload, "price")?)?,
                size: decimal(field(payload, "size")?)?,
                side,
                event_time: parse_timestamp(field(payload, "time")?)?,
                sequence_num: Some(sequence),
                snapshot: message_type == "last_match",
            };
            validate_trade(&trade)?;
            let mut p = Parsed::new("market_trades", None, trade.event_time);
            p.trades.push(trade);
            p.trade_id_continuity_proven = true;
            Ok(p)
        }
        "heartbeat" => {
            let event_time = parse_timestamp(field(payload, "time")?)?;
            if !matches!(payload.get("sequence"), None | Some(Value::Null))
                && nonneg_int(payload.get("sequence")).is_none()
            {
                return Err("exchange heartbeat sequence must be a non-negative integer".into());
            }
            let product_id = nonempty_str(
                payload.get("product_id").unwrap_or(&Value::Null),
                "exchange heartbeat product_id must be a non-empty string",
            )?;
            let last_trade_id = nonneg_int(payload.get("last_trade_id"))
                .ok_or("exchange heartbeat last_trade_id must be a non-negative integer")?;
            let mut p = Parsed::new("heartbeats", None, event_time);
            p.heartbeat_trade_ids.push((product_id, last_trade_id));
            p.trade_id_continuity_proven = true;
            p.heartbeat = true;
            Ok(p)
        }
        "subscriptions" => {
            let channels = payload
                .get("channels")
                .and_then(Value::as_array)
                .ok_or("exchange subscriptions must contain a channel list")?;
            let mut p = Parsed::new("subscriptions", None, observed_at);
            for channel in channels {
                let channel = channel
                    .as_object()
                    .ok_or("exchange subscription channel must be an object")?;
                if channel.get("name").and_then(Value::as_str) != Some("matches") {
                    continue;
                }
                let msg = "exchange matches subscription must contain product IDs";
                let ids: BTreeSet<String> =
                    product_ids(channel.get("product_ids").unwrap_or(&Value::Null), msg)?
                        .into_iter()
                        .collect();
                p.subscriptions
                    .push(("market_trades".into(), ids.into_iter().collect()));
            }
            Ok(p)
        }
        "status" => {
            let products = payload
                .get("products")
                .and_then(Value::as_array)
                .ok_or("exchange status must contain a product list")?;
            let mut p = Parsed::new("status", None, observed_at);
            for product in products {
                let product = product
                    .as_object()
                    .ok_or("exchange status product must be an object")?;
                let status = product
                    .get("status")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .ok_or("exchange status product must contain a status")?;
                let disabled = status.to_lowercase() != "online";
                p.statuses.push(status_event(
                    product,
                    &Value::from(status),
                    disabled,
                    observed_at,
                )?);
            }
            Ok(p)
        }
        other => {
            let mut p = Parsed::new(other, None, observed_at);
            p.unknown = true;
            Ok(p)
        }
    }
}

/// parse_coinbase_message; Err mirrors ProtocolParseError.
pub fn parse_message(raw: &str) -> R<Parsed> {
    parse_message_at(raw, Utc::now())
}

/// parse_message with an explicit wall clock for Exchange-feed frames that
/// carry no timestamp of their own.
pub fn parse_message_at(raw: &str, observed_at: DateTime<Utc>) -> R<Parsed> {
    let payload: Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    let payload = payload
        .as_object()
        .ok_or("message envelope must be an object")?;
    if !payload.contains_key("channel") && payload.contains_key("type") {
        return parse_exchange(payload, observed_at);
    }
    let channel = payload
        .get("channel")
        .and_then(Value::as_str)
        .filter(|c| !c.is_empty())
        .ok_or("message channel must be a non-empty string")?;
    events(payload)?;
    let seq = match payload.get("sequence_num") {
        None | Some(Value::Null) => None,
        v => Some(nonneg_int(v).ok_or("sequence_num must be a non-negative integer")?),
    };
    let published_at = parse_timestamp(field(payload, "timestamp")?)?;
    let mut p = Parsed::new(channel, seq, published_at);
    match channel {
        "market_trades" => p.trades = parse_trades(payload, seq)?,
        "ticker" => p.tickers = parse_tickers(payload, published_at)?,
        "status" => p.statuses = parse_statuses(payload, published_at)?,
        "heartbeats" => {
            let evs = events(payload)?;
            let times: Vec<&Value> = evs
                .iter()
                .map(|e| e.as_object().and_then(|e| e.get("current_time")))
                .collect::<Option<_>>()
                .ok_or("heartbeat events must contain current_time")?;
            for t in times {
                validate_heartbeat_time(t)?;
            }
            p.heartbeat = true;
        }
        "subscriptions" => p.subscriptions = parse_subscriptions(payload)?,
        _ => p.unknown = true,
    }
    Ok(p)
}
