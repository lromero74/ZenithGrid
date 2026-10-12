//! Port of market_stream/models.py contracts used by ingestion.

use chrono::{DateTime, Utc};
use regex::Regex;
use rust_decimal::Decimal;
use std::sync::LazyLock;

static PRODUCT_ID: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$").unwrap());

/// models.is_valid_product_id.
pub fn is_valid_product_id(product_id: &str) -> bool {
    PRODUCT_ID.is_match(product_id)
}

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
    /// ClosedCandle.__post_init__ invariants (Decimals are always finite here).
    pub fn validate(&self) -> Result<(), String> {
        if self.start < 0 {
            return Err("candle start must be a non-negative integer".into());
        }
        if self.product_id.is_empty() || self.timeframe.is_empty() {
            return Err("candle product_id and timeframe must be non-empty".into());
        }
        let prices = [self.open, self.high, self.low, self.close];
        if prices.iter().any(|p| *p <= Decimal::ZERO) {
            return Err("candle prices must be finite and positive".into());
        }
        if self.high < self.open.max(self.low).max(self.close)
            || self.low > self.open.min(self.high).min(self.close)
        {
            return Err("candle OHLC values are inconsistent".into());
        }
        if self.volume < Decimal::ZERO {
            return Err("candle volume must be finite and non-negative".into());
        }
        if self.trade_count < 0 {
            return Err("trade_count cannot be negative".into());
        }
        if self.synthetic_count < 0 || self.synthetic_total < 0 {
            return Err("candle synthetic counts must be non-negative integers".into());
        }
        if self.synthetic_count > self.synthetic_total {
            return Err("candle synthetic count cannot exceed its total".into());
        }
        Ok(())
    }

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

/// utils/candle_utils.NATIVE_TIMEFRAMES: every known timeframe that is not a
/// synthetic rollup (ONE_MINUTE included, exactly like Python).
pub fn is_native_timeframe(timeframe: &str) -> bool {
    super::timeframes::seconds(timeframe).is_some() && !super::timeframes::is_synthetic(timeframe)
}

/// `datetime.timestamp()` exactly as CPython computes it for aware values:
/// total microseconds / 10**6, one correctly rounded division.
pub fn ts(dt: &DateTime<Utc>) -> f64 {
    let micros = dt.timestamp() * 1_000_000 + i64::from(dt.timestamp_subsec_micros());
    micros as f64 / 1e6
}

/// models.contiguous_candle_suffix: the newest uninterrupted aligned window;
/// never invents missing candles.
pub fn contiguous_candle_suffix(candles: &[ClosedCandle]) -> &[ClosedCandle] {
    let Some(last) = candles.last() else {
        return candles;
    };
    let interval = super::timeframes::seconds(&last.timeframe).unwrap_or(0);
    let mut start = candles.len() - 1;
    while start > 0 && candles[start].start - candles[start - 1].start == interval {
        start -= 1;
    }
    &candles[start..]
}
