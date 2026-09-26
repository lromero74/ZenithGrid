//! Port of market_stream/models.py contracts used by ingestion.

use chrono::{DateTime, Utc};
use rust_decimal::Decimal;

#[derive(Debug, Clone, PartialEq)]
pub struct TradeEvent {
    pub product_id: String,
    pub trade_id: String,
    pub price: Decimal,
    pub size: Decimal,
    pub side: String,
    pub event_time: DateTime<Utc>,
    pub sequence_num: Option<i64>,
    pub snapshot: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ClosedCandle {
    pub product_id: String,
    pub timeframe: String,
    pub start: i64,
    pub open: Decimal,
    pub high: Decimal,
    pub low: Decimal,
    pub close: Decimal,
    pub volume: Decimal,
    pub trade_count: i64,
    pub synthetic: bool,
    pub synthetic_count: i64,
    pub synthetic_total: i64,
}

impl ClosedCandle {
    /// checkpoint._encode_candle: the Valkey candle encoding (v2).
    pub fn encode(&self) -> String {
        use super::pydecimal::py_str;
        format!(
            "{{\"v\":2,\"s\":{},\"o\":{},\"h\":{},\"l\":{},\"c\":{},\"q\":{},\"n\":{},\"x\":{},\"xn\":{},\"xt\":{}}}",
            self.start,
            serde_json::Value::String(py_str(&self.open)),
            serde_json::Value::String(py_str(&self.high)),
            serde_json::Value::String(py_str(&self.low)),
            serde_json::Value::String(py_str(&self.close)),
            serde_json::Value::String(py_str(&self.volume)),
            self.trade_count,
            self.synthetic,
            self.synthetic_count,
            self.synthetic_total,
        )
    }
}

/// `datetime.timestamp()` exactly as CPython computes it for aware values:
/// total microseconds / 10**6, one correctly rounded division.
pub fn ts(dt: &DateTime<Utc>) -> f64 {
    let micros = dt.timestamp() * 1_000_000 + i64::from(dt.timestamp_subsec_micros());
    micros as f64 / 1e6
}
