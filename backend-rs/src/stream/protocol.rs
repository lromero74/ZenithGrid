//! Port of market_stream/coinbase_protocol.py: strict parsing of Coinbase
//! Advanced Trade (and Exchange feed) market-data frames.

use std::sync::LazyLock;

use chrono::{DateTime, NaiveDateTime, Timelike, Utc};
use regex::Regex;
use serde_json::{Map, Value};

use super::models::TradeEvent;
use super::pydecimal::parse_py_decimal;

static GO_HEARTBEAT_TIME: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d{1,9})? \+0000 UTC(?: m=\+\d+(?:\.\d+)?)?$",
    )
    .unwrap()
});

#[derive(Debug, Clone, PartialEq)]
pub struct Ticker {
    pub product_id: String,
    pub price: rust_decimal::Decimal,
    pub best_bid: Option<rust_decimal::Decimal>,
    pub best_ask: Option<rust_decimal::Decimal>,
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Parsed {
    pub channel: String,
    pub sequence_num: Option<i64>,
    pub published_at: Option<DateTime<Utc>>,
    pub trades: Vec<TradeEvent>,
    pub tickers: Vec<Ticker>,
    pub heartbeat: bool,
    pub unknown: bool,
}

/// `datetime.fromisoformat(value.replace("Z", "+00:00"))`, tz required,
/// fractional seconds truncated to microseconds.
pub fn parse_timestamp(v: &Value) -> Result<DateTime<Utc>, String> {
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

fn validate_heartbeat_time(v: &Value) -> Result<(), String> {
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

fn str_field(o: &Map<String, Value>, k: &str) -> Result<String, String> {
    match o.get(k) {
        Some(Value::String(s)) => Ok(s.clone()),
        Some(other) => Ok(other.to_string()),
        None => Err(format!("missing {k}")),
    }
}

fn events(payload: &Map<String, Value>) -> Result<&Vec<Value>, String> {
    payload
        .get("events")
        .and_then(Value::as_array)
        .filter(|e| !e.is_empty())
        .ok_or_else(|| "message events must be a non-empty list".into())
}

fn parse_trades(payload: &Map<String, Value>, seq: Option<i64>) -> Result<Vec<TradeEvent>, String> {
    let mut out = Vec::new();
    for event in events(payload)? {
        let ev = event
            .as_object()
            .ok_or("market_trades event must contain a trade list")?;
        let trades = ev
            .get("trades")
            .and_then(Value::as_array)
            .ok_or("market_trades event must contain a trade list")?;
        let snapshot = match ev.get("type").and_then(Value::as_str) {
            Some("snapshot") => true,
            Some("update") => false,
            _ => return Err("market_trades event type must be snapshot or update".into()),
        };
        for t in trades {
            let t = t
                .as_object()
                .ok_or("market_trades records must be objects")?;
            out.push(TradeEvent {
                product_id: str_field(t, "product_id")?,
                trade_id: str_field(t, "trade_id")?,
                price: parse_py_decimal(t.get("price").ok_or("missing price")?)?,
                size: parse_py_decimal(t.get("size").ok_or("missing size")?)?,
                side: str_field(t, "side")?,
                event_time: parse_timestamp(t.get("time").ok_or("missing time")?)?,
                sequence_num: seq,
                snapshot,
            });
        }
    }
    Ok(out)
}

fn parse_tickers(payload: &Map<String, Value>) -> Result<Vec<Ticker>, String> {
    let mut out = Vec::new();
    for event in events(payload)? {
        let ev = event
            .as_object()
            .ok_or("ticker event must contain a ticker list")?;
        let tickers = ev
            .get("tickers")
            .and_then(Value::as_array)
            .ok_or("ticker event must contain a ticker list")?;
        for t in tickers {
            let t = t.as_object().ok_or("ticker records must be objects")?;
            let opt = |k: &str| t.get(k).map(parse_py_decimal).transpose();
            out.push(Ticker {
                product_id: str_field(t, "product_id")?,
                price: parse_py_decimal(t.get("price").ok_or("missing price")?)?,
                best_bid: opt("best_bid")?,
                best_ask: opt("best_ask")?,
            });
        }
    }
    Ok(out)
}

/// parse_coinbase_message for the Advanced Trade feed (the only feed the
/// stream subscribes to). Err mirrors ProtocolParseError.
pub fn parse_message(raw: &str) -> Result<Parsed, String> {
    let payload: Value = serde_json::from_str(raw).map_err(|e| e.to_string())?;
    let payload = payload
        .as_object()
        .ok_or("message envelope must be an object")?;
    if !payload.contains_key("channel") && payload.contains_key("type") {
        return Err("exchange-feed frames are not subscribed by the stream service".into());
    }
    let channel = payload
        .get("channel")
        .and_then(Value::as_str)
        .filter(|c| !c.is_empty())
        .ok_or("message channel must be a non-empty string")?
        .to_string();
    events(payload)?;
    let seq = match payload.get("sequence_num") {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) if n.as_i64().is_some_and(|v| v >= 0) => n.as_i64(),
        _ => return Err("sequence_num must be a non-negative integer".into()),
    };
    let published_at = parse_timestamp(payload.get("timestamp").ok_or("missing timestamp")?)?;
    let mut p = Parsed {
        channel: channel.clone(),
        sequence_num: seq,
        published_at: Some(published_at),
        ..Default::default()
    };
    match channel.as_str() {
        "market_trades" => p.trades = parse_trades(payload, seq)?,
        "ticker" => p.tickers = parse_tickers(payload)?,
        "heartbeats" => {
            for event in events(payload)? {
                let ct = event
                    .as_object()
                    .and_then(|e| e.get("current_time"))
                    .ok_or("heartbeat events must contain current_time")?;
                validate_heartbeat_time(ct)?;
            }
            p.heartbeat = true;
        }
        "subscriptions" | "status" => {}
        _ => p.unknown = true,
    }
    Ok(p)
}
