//! Port of the market-context assembly in
//! `app/trading_engine/signal_processor/sell_decision.py` (`_build_market_context`)
//! and its previous-context cache (`_prepare_market_context_with_previous` +
//! `_shared._calculate_market_context_with_indicators`).
//!
//! Pure: the candles and the already-parsed `signal_data["indicators"]` pairs
//! arrive as data, and the cache is an explicit [`MarketContextCache`]. The
//! indicator math is reused from [`crate::engine::indicators`] (CLAUDE.md rule
//! 13), never re-derived. Python is authoritative; `tests/golden_signal_sell.rs`
//! pins this against `parity/golden/signal_sell.json`.
//!
//! Faithfulness note: the per-timeframe assembly catches every indicator failure
//! and marks that timeframe `{tf}_indicators_valid = false` WITHOUT fabricating
//! neutral defaults for it (M2 fail-fast); a timeframe that calculates cleanly
//! is marked `true`. Too-few-candles timeframes get neutral defaults and no
//! validity marker at all, exactly like Python.

use serde_json::{Map, Value, json};

use crate::engine::indicators::{
    IndicatorError, calculate_bollinger_bands, calculate_macd, calculate_rsi, py_str,
};
use crate::engine::pyconfig::{PyResult, TypeError, py_float};

/// Bound on the previous-context cache (`_MARKET_CONTEXT_MAX`).
pub const MARKET_CONTEXT_MAX: usize = 1000;

// =========================================================================
// market context (assembled for the caller; `should_sell` does not read it)
// =========================================================================

/// A candle as the market-context assembly reads it:
/// `float(c.get("close", c.get("price", 0)))`.
#[derive(Debug, Clone, Default)]
pub struct MarketCandle {
    pub close: f64,
}

impl MarketCandle {
    pub fn from_json(v: &Value) -> PyResult<MarketCandle> {
        let raw = match v.get("close") {
            Some(c) => c.clone(),
            None => v.get("price").cloned().unwrap_or_else(|| json!(0)),
        };
        Ok(MarketCandle {
            close: py_float(&raw)?,
        })
    }
}

fn set_frame_defaults(result: &mut Map<String, Value>, tf: &str, current_price: f64) {
    result.insert(format!("{tf}_bb_percent"), json!(50.0));
    result.insert(format!("{tf}_bb_upper_20_2"), json!(current_price));
    result.insert(format!("{tf}_bb_lower_20_2"), json!(current_price));
    result.insert(format!("{tf}_bb_middle_20_2"), json!(current_price));
    result.insert(format!("{tf}_price"), json!(current_price));
}

/// Port of `_shared._calculate_market_context_with_indicators`.
fn calculate_market_context_with_indicators(
    candles: &[MarketCandle],
    current_price: f64,
    candles_by_timeframe: Option<&[(String, Vec<MarketCandle>)]>,
) -> PyResult<Map<String, Value>> {
    let mut result = Map::new();
    for (k, v) in [
        ("price", current_price),
        ("rsi", 50.0),
        ("rsi_14", 50.0),
        ("macd", 0.0),
        ("macd_signal", 0.0),
        ("macd_histogram", 0.0),
        ("macd_12_26_9", 0.0),
        ("macd_signal_12_26_9", 0.0),
        ("macd_histogram_12_26_9", 0.0),
        ("bb_percent", 50.0),
    ] {
        result.insert(k.to_string(), json!(v));
    }

    let single: Vec<(String, Vec<MarketCandle>)>;
    let frames: &[(String, Vec<MarketCandle>)] = match candles_by_timeframe {
        Some(f) => f,
        None => {
            single = if candles.is_empty() {
                Vec::new()
            } else {
                vec![("FIVE_MINUTE".to_string(), candles.to_vec())]
            };
            &single
        }
    };

    for (tf, tf_candles) in frames {
        if tf_candles.len() < 20 {
            set_frame_defaults(&mut result, tf, current_price);
            continue;
        }
        // Mirror Python's sequential try block: keys assigned before a fault
        // stay in `result`; a fault only adds the invalid marker (no
        // fabricated BB/price values for that timeframe).
        let prices: Vec<f64> = tf_candles.iter().map(|c| c.close).collect();
        let mut valid = true;
        match ind(calculate_bollinger_bands(&prices, 20, 2.0)) {
            Err(_) => valid = false,
            Ok(bb) => {
                let (mut upper, mut middle, mut lower) =
                    bb.unwrap_or((f64::NAN, f64::NAN, f64::NAN));
                let mut bb_percent = if truthy_num(upper) && truthy_num(lower) && upper != lower {
                    ((current_price - lower) / (upper - lower)) * 100.0
                } else {
                    50.0
                };
                if bb.is_none() {
                    upper = current_price;
                    middle = current_price;
                    lower = current_price;
                    bb_percent = 50.0;
                }
                result.insert(format!("{tf}_bb_percent"), json!(bb_percent));
                result.insert(format!("{tf}_bb_upper_20_2"), json!(upper));
                result.insert(format!("{tf}_bb_lower_20_2"), json!(lower));
                result.insert(format!("{tf}_bb_middle_20_2"), json!(middle));
                result.insert(format!("{tf}_price"), json!(current_price));
                if result.get("bb_percent").and_then(Value::as_f64) == Some(50.0) {
                    result.insert("bb_percent".to_string(), json!(bb_percent));
                    result.insert("bb_upper_20_2".to_string(), json!(upper));
                    result.insert("bb_lower_20_2".to_string(), json!(lower));
                    result.insert("bb_middle_20_2".to_string(), json!(middle));
                }
                if result.get("rsi").and_then(Value::as_f64) == Some(50.0) && prices.len() >= 15 {
                    match ind(calculate_rsi(&prices, 14)) {
                        Err(_) => valid = false,
                        Ok(Some(rsi)) => {
                            result.insert("rsi".to_string(), json!(rsi));
                            result.insert("rsi_14".to_string(), json!(rsi));
                        }
                        Ok(None) => {}
                    }
                }
                if valid && result.get("macd").and_then(Value::as_f64) == Some(0.0) {
                    match ind(calculate_macd(&prices, 12, 26, 9)) {
                        Err(_) => valid = false,
                        Ok(Some((macd_line, signal_line, histogram))) => {
                            result.insert("macd".to_string(), json!(macd_line));
                            result.insert("macd_signal".to_string(), json!(signal_line));
                            result.insert("macd_histogram".to_string(), json!(histogram));
                            result.insert("macd_12_26_9".to_string(), json!(macd_line));
                            result.insert("macd_signal_12_26_9".to_string(), json!(signal_line));
                            result.insert("macd_histogram_12_26_9".to_string(), json!(histogram));
                        }
                        Ok(None) => {}
                    }
                }
            }
        }
        result.insert(format!("{tf}_indicators_valid"), json!(valid));
    }
    Ok(result)
}

/// Python truthiness of a float (`bool(x)`), i.e. `x != 0.0` (NaN is truthy).
fn truthy_num(x: f64) -> bool {
    x != 0.0
}

/// The market-context assembly catches every indicator failure per timeframe
/// (marking it invalid), so an indicator error is just a `PyResult`.
fn ind<T>(r: Result<T, IndicatorError>) -> PyResult<T> {
    r.map_err(|e| TypeError(format!("{e:?}")))
}

/// Port of `_build_market_context`. `signal_indicators` is
/// `signal_data["indicators"]` as ordered pairs (Python dict insertion order), or
/// `None` when `signal_data` has no indicators (the recalculate-from-candles path).
pub fn build_market_context(
    signal_indicators: Option<&[(String, Value)]>,
    candles: &[MarketCandle],
    candles_by_timeframe: Option<&[(String, Vec<MarketCandle>)]>,
    current_price: f64,
) -> PyResult<Map<String, Value>> {
    let Some(ind) = signal_indicators else {
        return calculate_market_context_with_indicators(
            candles,
            current_price,
            candles_by_timeframe,
        );
    };

    let mut market_context = Map::new();
    for (k, v) in [
        ("price", current_price),
        ("rsi", 50.0),
        ("rsi_14", 50.0),
        ("macd", 0.0),
        ("macd_signal", 0.0),
        ("macd_histogram", 0.0),
        ("macd_12_26_9", 0.0),
        ("macd_signal_12_26_9", 0.0),
        ("macd_histogram_12_26_9", 0.0),
        ("bb_percent", 50.0),
    ] {
        market_context.insert(k.to_string(), json!(v));
    }
    let get = |key: &str| ind.iter().find(|(k, _)| k == key).map(|(_, v)| v.clone());
    for key in [
        "rsi_14",
        "macd_12_26_9",
        "macd_signal_12_26_9",
        "macd_histogram_12_26_9",
    ] {
        if let Some(v) = get(key) {
            market_context.insert(key.to_string(), v);
        }
    }
    if let Some(v) = get("rsi_14") {
        market_context.insert("rsi".to_string(), v);
    }
    for mk in ["macd", "macd_signal", "macd_histogram"] {
        let k = if mk == "macd" {
            "macd_12_26_9".to_string()
        } else {
            format!("{mk}_12_26_9")
        };
        if let Some(v) = get(&k) {
            market_context.insert(mk.to_string(), v);
        }
    }
    for (key, val) in ind {
        if key.contains("_bb_") || key.ends_with("_price") {
            market_context.insert(key.clone(), val.clone());
        }
    }
    for (key, val) in ind {
        if key.ends_with("_bb_percent")
            && market_context.get("bb_percent").and_then(Value::as_f64) == Some(50.0)
        {
            market_context.insert("bb_percent".to_string(), val.clone());
        }
        if key.ends_with("_bb_upper_20_2") && !market_context.contains_key("bb_upper_20_2") {
            market_context.insert("bb_upper_20_2".to_string(), val.clone());
        }
        if key.ends_with("_bb_lower_20_2") && !market_context.contains_key("bb_lower_20_2") {
            market_context.insert("bb_lower_20_2".to_string(), val.clone());
        }
        if key.ends_with("_bb_middle_20_2") && !market_context.contains_key("bb_middle_20_2") {
            market_context.insert("bb_middle_20_2".to_string(), val.clone());
        }
    }
    Ok(market_context)
}

/// The previous-cycle market-context cache (`_previous_market_context`), an
/// insertion-ordered map so the oldest entry can be evicted at the cap.
#[derive(Debug, Clone, Default)]
pub struct MarketContextCache {
    entries: Vec<(String, Map<String, Value>)>,
}

impl MarketContextCache {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn insert_raw(&mut self, key: String, value: Map<String, Value>) {
        self.entries.push((key, value));
    }

    /// `pop(key, None)`.
    fn pop(&mut self, key: &str) -> Option<Map<String, Value>> {
        let idx = self.entries.iter().position(|(k, _)| k == key)?;
        Some(self.entries.remove(idx).1)
    }

    fn pop_first(&mut self) {
        if !self.entries.is_empty() {
            self.entries.remove(0);
        }
    }

    pub fn keys(&self) -> Vec<&str> {
        self.entries.iter().map(|(k, _)| k.as_str()).collect()
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
}

/// Port of `_prepare_market_context_with_previous`: attach the previous cycle's
/// context for crossing detection, keep the active key most-recent, and evict the
/// oldest beyond [`MARKET_CONTEXT_MAX`] so stale entries cannot grow unbounded.
#[allow(clippy::too_many_arguments)]
pub fn prepare_market_context_with_previous(
    cache: &mut MarketContextCache,
    bot_id: &Value,
    product_id: &str,
    signal_indicators: Option<&[(String, Value)]>,
    candles: &[MarketCandle],
    candles_by_timeframe: Option<&[(String, Vec<MarketCandle>)]>,
    current_price: f64,
) -> PyResult<Map<String, Value>> {
    let mut market_context = build_market_context(
        signal_indicators,
        candles,
        candles_by_timeframe,
        current_price,
    )?;
    let cache_key = format!("{}_{}", py_str(bot_id), product_id);
    let previous = cache.pop(&cache_key);
    market_context.insert(
        "_previous".to_string(),
        previous.map(Value::Object).unwrap_or(Value::Null),
    );
    let snapshot: Map<String, Value> = market_context
        .iter()
        .filter(|(k, _)| k.as_str() != "_previous")
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    cache.insert_raw(cache_key, snapshot);
    while cache.len() > MARKET_CONTEXT_MAX {
        cache.pop_first();
    }
    Ok(market_context)
}
