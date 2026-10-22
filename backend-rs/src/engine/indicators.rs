//! Technical indicators: port of indicators/indicator_calculator.py (and the
//! shared Wilder ATR in strategies/safety_order_spacing.py).
//!
//! Python is authoritative (CLAUDE.md rule 13); `tests/golden_indicators.rs`
//! pins every function bit-for-bit against `parity/golden/indicators.json`.
//! Operation order is mirrored exactly, including Python 3.12's compensated
//! `sum()` ([`py_sum`]).
//!
//! Not ported: the per-process prior-candle LRU cache (`_prev_cache`). It only
//! memoizes `calculate_all_indicators(candles[:-1])`, so it never changes
//! outputs for a correctly keyed caller; Rust recomputes. The unused
//! `previous_indicators_cache` argument is dropped. Periods <= 0 and negative
//! numbers in indicator keys are rejected with [`IndicatorError`] where Python
//! raises (ZeroDivisionError/ValueError); Python's odd negative-period slicing
//! behaviour is not reproduced.

use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, PartialEq)]
pub enum IndicatorError {
    /// Python ZeroDivisionError (e.g. a zero period).
    ZeroDivision,
    /// Python ValueError/TypeError/AttributeError (bad key, bad config shape).
    Invalid(String),
}

/// One OHLCV candle (Python reads `float(c[...])`).
#[derive(Debug, Clone, Default)]
pub struct Candle {
    pub high: f64,
    pub low: f64,
    pub close: f64,
    pub volume: f64,
    pub synthetic: bool,
    pub synthetic_count: i64,
    pub synthetic_total: i64,
}

fn num(v: &Value, key: &str) -> Result<f64, IndicatorError> {
    match v.get(key) {
        Some(Value::Number(n)) => n
            .as_f64()
            .ok_or_else(|| IndicatorError::Invalid(key.into())),
        Some(Value::String(s)) => s
            .trim()
            .parse()
            .map_err(|_| IndicatorError::Invalid(key.into())),
        _ => Err(IndicatorError::Invalid(format!("candle field {key}"))),
    }
}

impl Candle {
    pub fn from_json(v: &Value) -> Result<Candle, IndicatorError> {
        let int = |k: &str| v.get(k).and_then(Value::as_i64).unwrap_or(0);
        Ok(Candle {
            high: num(v, "high")?,
            low: num(v, "low")?,
            close: num(v, "close")?,
            volume: num(v, "volume")?,
            synthetic: v.get("_synthetic").is_some_and(truthy),
            synthetic_count: int("_synthetic_count"),
            synthetic_total: int("_synthetic_total"),
        })
    }
}

fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Indicator values by key; `None` mirrors a Python `None` value stored in the
/// dict (e.g. `stoch_d_*` when there are too few %K values).
pub type Indicators = BTreeMap<String, Option<f64>>;

/// Python 3.12+ `sum()` of floats: plain add for the first item (onto int 0),
/// then Neumaier-compensated, compensation added at the end if finite.
pub fn py_sum(xs: &[f64]) -> f64 {
    let Some((&first, rest)) = xs.split_first() else {
        return 0.0;
    };
    let mut f = 0.0 + first;
    let mut c = 0.0_f64;
    for &x in rest {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

fn div(a: f64, period: usize) -> Result<f64, IndicatorError> {
    if period == 0 {
        Err(IndicatorError::ZeroDivision)
    } else {
        Ok(a / period as f64)
    }
}

/// Port of `IndicatorCalculator._require_valid_period`: a period must be a
/// positive integer. Rust signatures already enforce integer-ness (`usize`
/// callers cannot pass negatives, floats, or bools), so this checks the lower
/// bound. Runs FIRST in every period-taking calculator, like Python.
/// Raises [`IndicatorError::Invalid`] where Python raises `ValueError`.
fn require_valid_period(period: i64, indicator: &str) -> Result<usize, IndicatorError> {
    if period < 1 {
        return Err(IndicatorError::Invalid(format!(
            "{indicator}: invalid period {period} (must be a positive integer)"
        )));
    }
    Ok(period as usize)
}

/// Python `xs[a:b]` for non-negative bounds (empty when a >= b, clamped to len).
fn slice(xs: &[f64], a: usize, b: usize) -> &[f64] {
    let b = b.min(xs.len());
    if a >= b { &[] } else { &xs[a..b] }
}

/// Wilder ATR (strategies/safety_order_spacing.py `calculate_atr`).
pub fn calculate_atr(
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    period: i64,
) -> Result<Option<f64>, IndicatorError> {
    let period = require_valid_period(period, "atr")?;
    let n = highs.len().min(lows.len()).min(closes.len());
    if (n as i64) < period as i64 + 1 {
        return Ok(None);
    }
    let true_ranges: Vec<f64> = (1..n)
        .map(|i| {
            let (h, l, pc) = (highs[i], lows[i], closes[i - 1]);
            (h - l).max((h - pc).abs()).max((l - pc).abs())
        })
        .collect();
    if true_ranges.len() < period {
        return Ok(None);
    }
    let mut atr = py_sum(&true_ranges[..period]) / period as f64;
    for tr in &true_ranges[period..] {
        atr = (atr * (period - 1) as f64 + tr) / period as f64;
    }
    if !atr.is_finite() || atr < 0.0 {
        return Ok(None);
    }
    Ok(Some(atr))
}

/// Kaufman Efficiency Ratio from closes only (port of
/// `IndicatorCalculator.calculate_efficiency_ratio`): net change over path
/// length. 1.0 is a straight trend, 0.0 is chop; a flat series (zero path
/// length) is 0.0, never NaN. `None` when fewer than `period + 1` closes.
pub fn calculate_efficiency_ratio(
    closes: &[f64],
    period: usize,
) -> Result<Option<f64>, IndicatorError> {
    let period = require_valid_period(period as i64, "efficiency_ratio")?;
    if closes.len() < period + 1 {
        return Ok(None);
    }
    let window = &closes[closes.len() - period - 1..];
    let net_change = (window[window.len() - 1] - window[0]).abs();
    let diffs: Vec<f64> = window.windows(2).map(|w| (w[1] - w[0]).abs()).collect();
    let path_length = py_sum(&diffs);
    if path_length == 0.0 {
        return Ok(Some(0.0));
    }
    Ok(Some(net_change / path_length))
}

pub fn calculate_rsi(prices: &[f64], period: usize) -> Result<Option<f64>, IndicatorError> {
    let period = require_valid_period(period as i64, "rsi")?;
    if prices.len() < period + 1 {
        return Ok(None);
    }
    let changes: Vec<f64> = prices.windows(2).map(|w| w[1] - w[0]).collect();
    let gains: Vec<f64> = changes
        .iter()
        .map(|&c| if c > 0.0 { c } else { 0.0 })
        .collect();
    let losses: Vec<f64> = changes
        .iter()
        .map(|&c| if c < 0.0 { -c } else { 0.0 })
        .collect();
    let mut avg_gain = div(py_sum(slice(&gains, 0, period)), period)?;
    let mut avg_loss = div(py_sum(slice(&losses, 0, period)), period)?;
    let p = period as f64;
    for i in period..gains.len() {
        avg_gain = (avg_gain * (p - 1.0) + gains[i]) / p;
        avg_loss = (avg_loss * (p - 1.0) + losses[i]) / p;
    }
    if avg_loss == 0.0 {
        return Ok(Some(100.0));
    }
    let rs = avg_gain / avg_loss;
    Ok(Some(100.0 - (100.0 / (1.0 + rs))))
}

pub fn calculate_sma(prices: &[f64], period: usize) -> Result<Option<f64>, IndicatorError> {
    let period = require_valid_period(period as i64, "sma")?;
    if prices.len() < period {
        return Ok(None);
    }
    // Python: sum(prices[-period:]) / period.
    let window = &prices[prices.len() - period..];
    div(py_sum(window), period).map(Some)
}

pub fn calculate_ema(prices: &[f64], period: usize) -> Result<Option<f64>, IndicatorError> {
    let period = require_valid_period(period as i64, "ema")?;
    if prices.len() < period {
        return Ok(None);
    }
    let multiplier = 2.0 / (period as f64 + 1.0);
    let mut ema = div(py_sum(slice(prices, 0, period)), period)?;
    for &price in &prices[period..] {
        ema = (price - ema) * multiplier + ema;
    }
    Ok(Some(ema))
}

/// (macd_line, signal_line, histogram); None when too few prices.
pub type Macd = (f64, Option<f64>, Option<f64>);

pub fn calculate_macd(
    prices: &[f64],
    fast_period: usize,
    slow_period: usize,
    signal_period: usize,
) -> Result<Option<Macd>, IndicatorError> {
    let fast_period = require_valid_period(fast_period as i64, "macd")?;
    let slow_period = require_valid_period(slow_period as i64, "macd")?;
    let signal_period = require_valid_period(signal_period as i64, "macd")?;
    if prices.len() < slow_period + signal_period {
        return Ok(None);
    }
    let (Some(fast_ema), Some(slow_ema)) = (
        calculate_ema(prices, fast_period)?,
        calculate_ema(prices, slow_period)?,
    ) else {
        return Ok(None);
    };
    let macd_line = fast_ema - slow_ema;

    let fast_mult = 2.0 / (fast_period as f64 + 1.0);
    let slow_mult = 2.0 / (slow_period as f64 + 1.0);
    let mut inc_fast = div(py_sum(slice(prices, 0, fast_period)), fast_period)?;
    let mut inc_slow = div(py_sum(slice(prices, 0, slow_period)), slow_period)?;
    for &price in slice(prices, fast_period, slow_period) {
        inc_fast = (price - inc_fast) * fast_mult + inc_fast;
    }
    let mut macd_values = vec![inc_fast - inc_slow];
    for &price in slice(prices, slow_period, prices.len()) {
        inc_fast = (price - inc_fast) * fast_mult + inc_fast;
        inc_slow = (price - inc_slow) * slow_mult + inc_slow;
        macd_values.push(inc_fast - inc_slow);
    }
    if macd_values.len() < signal_period {
        return Ok(Some((macd_line, None, None)));
    }
    let Some(signal) = calculate_ema(&macd_values, signal_period)? else {
        return Ok(Some((macd_line, None, None)));
    };
    Ok(Some((macd_line, Some(signal), Some(macd_line - signal))))
}

/// (upper, middle, lower); None when too few prices.
pub fn calculate_bollinger_bands(
    prices: &[f64],
    period: usize,
    std_dev: f64,
) -> Result<Option<(f64, f64, f64)>, IndicatorError> {
    let period = require_valid_period(period as i64, "bollinger_bands")?;
    let Some(middle) = calculate_sma(prices, period)? else {
        return Ok(None);
    };
    let recent = &prices[prices.len() - period..];
    let squares: Vec<f64> = recent.iter().map(|p| (p - middle) * (p - middle)).collect();
    let std = (py_sum(&squares) / period as f64).sqrt();
    Ok(Some((
        middle + std_dev * std,
        middle,
        middle - std_dev * std,
    )))
}

fn stoch_k(window_high: &[f64], window_low: &[f64], close: f64) -> f64 {
    let hh = window_high
        .iter()
        .copied()
        .fold(f64::NEG_INFINITY, f64::max);
    let ll = window_low.iter().copied().fold(f64::INFINITY, f64::min);
    if hh == ll {
        50.0
    } else {
        ((close - ll) / (hh - ll)) * 100.0
    }
}

/// (%K, %D); %D is None when fewer than `d_period` %K values exist.
pub fn calculate_stochastic(
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    k_period: usize,
    d_period: usize,
) -> Result<Option<(f64, Option<f64>)>, IndicatorError> {
    let k_period = require_valid_period(k_period as i64, "stochastic")?;
    let d_period = require_valid_period(d_period as i64, "stochastic")?;
    if closes.len() < k_period {
        return Ok(None);
    }
    let n = closes.len();
    let k_value = stoch_k(&highs[n - k_period..], &lows[n - k_period..], closes[n - 1]);
    let mut k_values = Vec::new();
    for i in k_period.max(n.saturating_sub(d_period))..n - 1 {
        k_values.push(stoch_k(
            &highs[i - k_period..i],
            &lows[i - k_period..i],
            closes[i],
        ));
    }
    k_values.push(k_value);
    if k_values.len() < d_period {
        return Ok(Some((k_value, None)));
    }
    let tail = &k_values[k_values.len() - d_period..];
    Ok(Some((k_value, Some(div(py_sum(tail), d_period)?))))
}

pub fn calculate_vwap(highs: &[f64], lows: &[f64], closes: &[f64], volumes: &[f64]) -> Option<f64> {
    if highs.is_empty() || highs.len() != volumes.len() || !volumes.iter().any(|&v| v > 0.0) {
        return None;
    }
    let (mut tp_vol, mut vol) = (0.0_f64, 0.0_f64);
    for (((h, l), c), v) in highs.iter().zip(lows).zip(closes).zip(volumes) {
        tp_vol += ((h + l + c) / 3.0) * v;
        vol += v;
    }
    (vol > 0.0).then(|| tp_vol / vol)
}

fn parse_int(s: &str) -> Result<i64, IndicatorError> {
    s.trim()
        .parse()
        .map_err(|_| IndicatorError::Invalid(format!("int({s:?})")))
}

fn parse_period(s: &str) -> Result<usize, IndicatorError> {
    let p = parse_int(s)?;
    usize::try_from(p).map_err(|_| IndicatorError::Invalid(format!("negative period {p}")))
}

fn put(out: &mut Indicators, key: String, v: Option<f64>) {
    out.insert(key, v);
}

/// Port of `IndicatorCalculator.calculate_all_indicators`. The last candle is
/// the live (incomplete) one: `price`/`volume` come from it, everything else
/// from the closed candles before it; `prev_*` keys use `candles[:-1]`.
pub fn calculate_all_indicators(
    candles: &[Candle],
    required: &BTreeSet<String>,
    calculate_previous: bool,
) -> Result<Indicators, IndicatorError> {
    let Some(last) = candles.last() else {
        return Ok(Indicators::new());
    };
    let mut out = Indicators::new();
    out.insert("price".into(), Some(last.close));
    out.insert("volume".into(), Some(last.volume));
    let closed = if candles.len() > 1 {
        &candles[..candles.len() - 1]
    } else {
        candles
    };
    if closed.len() < 2 {
        return Ok(out);
    }
    let closes: Vec<f64> = closed.iter().map(|c| c.close).collect();
    let highs: Vec<f64> = closed.iter().map(|c| c.high).collect();
    let lows: Vec<f64> = closed.iter().map(|c| c.low).collect();
    let volumes: Vec<f64> = closed.iter().map(|c| c.volume).collect();

    for key in required {
        let parts: Vec<&str> = key.split('_').collect();
        if key.starts_with("rsi_") {
            if let Some(v) = calculate_rsi(&closes, parse_period(parts[1])?)? {
                put(&mut out, key.clone(), Some(v));
            }
        } else if key.starts_with("macd_") {
            if parts.len() >= 4 {
                let (fast, slow, sig) = (
                    parse_period(parts[1])?,
                    parse_period(parts[2])?,
                    parse_period(parts[3])?,
                );
                if let Some((m, s, h)) = calculate_macd(&closes, fast, slow, sig)? {
                    put(&mut out, format!("macd_{fast}_{slow}_{sig}"), Some(m));
                    put(&mut out, format!("macd_signal_{fast}_{slow}_{sig}"), s);
                    put(&mut out, format!("macd_histogram_{fast}_{slow}_{sig}"), h);
                }
            }
        } else if key.starts_with("sma_") {
            if let Some(v) = calculate_sma(&closes, parse_period(parts[1])?)? {
                put(&mut out, key.clone(), Some(v));
            }
        } else if key.starts_with("ema_") {
            if let Some(v) = calculate_ema(&closes, parse_period(parts[1])?)? {
                put(&mut out, key.clone(), Some(v));
            }
        } else if key.starts_with("bb_") {
            if parts.len() >= 4 {
                let period = parse_period(parts[2])?;
                let std_str = parts[3];
                let std_dev: f64 = std_str
                    .trim()
                    .parse()
                    .map_err(|_| IndicatorError::Invalid(format!("float({std_str:?})")))?;
                if let Some((u, m, l)) = calculate_bollinger_bands(&closes, period, std_dev)? {
                    put(&mut out, format!("bb_upper_{period}_{std_str}"), Some(u));
                    put(&mut out, format!("bb_middle_{period}_{std_str}"), Some(m));
                    put(&mut out, format!("bb_lower_{period}_{std_str}"), Some(l));
                }
            }
        } else if key.starts_with("stoch_") {
            if parts.len() >= 4 {
                let (k, d) = (parse_period(parts[2])?, parse_period(parts[3])?);
                if let Some((kv, dv)) = calculate_stochastic(&highs, &lows, &closes, k, d)? {
                    put(&mut out, format!("stoch_k_{k}_{d}"), Some(kv));
                    put(&mut out, format!("stoch_d_{k}_{d}"), dv);
                }
            }
        } else if key.starts_with("volume_rsi_") {
            if let Some(v) = calculate_rsi(&volumes, parse_period(parts[2])?)? {
                put(&mut out, key.clone(), Some(v));
            }
        } else if key.starts_with("atr_") {
            if let Some(v) = calculate_atr(&highs, &lows, &closes, parse_int(parts[1])?)? {
                put(&mut out, key.clone(), Some(v));
            }
        } else if key.starts_with("efficiency_ratio_") {
            if let Some(v) = calculate_efficiency_ratio(&closes, parse_period(parts[2])?)? {
                put(&mut out, key.clone(), Some(v));
            }
        } else if key == "vwap" {
            if let Some(v) = calculate_vwap(&highs, &lows, &closes, &volumes) {
                put(&mut out, "vwap".into(), Some(v));
            }
        } else if key == "gap_fill_pct" {
            let (mut syn, mut total) = (0_i64, 0_i64);
            for c in closed {
                if c.synthetic_count > 0 && c.synthetic_total > 0 {
                    syn += c.synthetic_count;
                    total += c.synthetic_total;
                } else {
                    total += 1;
                    syn += i64::from(c.synthetic);
                }
            }
            let pct = if total > 0 {
                (syn as f64 / total as f64) * 100.0
            } else {
                0.0
            };
            put(&mut out, "gap_fill_pct".into(), Some(pct));
        }
    }

    if calculate_previous && candles.len() > 3 {
        let prev = calculate_all_indicators(&candles[..candles.len() - 1], required, false)?;
        for (k, v) in prev {
            out.insert(format!("prev_{k}"), v);
        }
    }
    Ok(out)
}

/// Python `str()` of a JSON value as used in f-strings (`f"rsi_{period}"`).
pub(crate) fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::String(s) => s.clone(),
        Value::Number(n) if n.is_f64() => py_float_repr(n.as_f64().unwrap()),
        Value::Number(n) => n.to_string(),
        other => other.to_string(),
    }
}

/// Python `repr(float)`: shortest round-trip digits; exponent form outside [1e-4, 1e16).
fn py_float_repr(x: f64) -> String {
    if x.is_nan() {
        return "nan".into();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let a = x.abs();
    if a == 0.0 || (1e-4..1e16).contains(&a) {
        let s = format!("{x}");
        return if s.contains('.') { s } else { format!("{s}.0") };
    }
    let s = format!("{x:e}");
    let (mant, exp) = s.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    let sign = if exp < 0 { '-' } else { '+' };
    format!("{mant}e{sign}{:02}", exp.abs())
}

pub(crate) fn param(params: &Value, key: &str, default: i64) -> String {
    params.get(key).map_or_else(|| default.to_string(), py_str)
}

fn param_f(params: &Value, key: &str, default: &str) -> String {
    params.get(key).map_or_else(|| default.to_string(), py_str)
}

/// Port of `_get_indicator_key`.
fn get_indicator_key(
    condition: &Value,
    params_key: &str,
    ind_key: &str,
) -> Result<String, IndicatorError> {
    let empty = Value::Object(Default::default());
    let params = match condition.get(params_key) {
        None => &empty,
        Some(p) if p.is_object() => p,
        Some(_) => {
            return Err(IndicatorError::Invalid(
                "indicator_params is not a dict".into(),
            ));
        }
    };
    let indicator = condition.get(ind_key).and_then(Value::as_str).unwrap_or("");
    Ok(match indicator {
        "price" => "price".into(),
        "volume" => "volume".into(),
        "volume_rsi" => format!("volume_rsi_{}", param(params, "period", 14)),
        "rsi" => format!("rsi_{}", param(params, "period", 14)),
        "macd" | "macd_signal" | "macd_histogram" => format!(
            "macd_{}_{}_{}",
            param(params, "fast_period", 12),
            param(params, "slow_period", 26),
            param(params, "signal_period", 9)
        ),
        "sma" => format!("sma_{}", param(params, "period", 20)),
        "ema" => format!("ema_{}", param(params, "period", 20)),
        "bollinger_upper" | "bollinger_middle" | "bollinger_lower" => {
            format!(
                "bb_upper_{}_{}",
                param(params, "period", 20),
                param_f(params, "std_dev", "2")
            )
        }
        "stochastic_k" | "stochastic_d" => {
            format!(
                "stoch_k_{}_{}",
                param(params, "k_period", 14),
                param(params, "d_period", 3)
            )
        }
        _ => "unknown".into(),
    })
}

fn process_group(group: &Value, required: &mut BTreeSet<String>) -> Result<(), IndicatorError> {
    let list = |key: &str| -> Result<Vec<&Value>, IndicatorError> {
        match group.get(key) {
            None => Ok(vec![]),
            Some(Value::Array(a)) => Ok(a.iter().collect()),
            Some(_) => Err(IndicatorError::Invalid(format!("{key} is not a list"))),
        }
    };
    for condition in list("conditions")? {
        required.insert(get_indicator_key(
            condition,
            "indicator_params",
            "indicator",
        )?);
        if condition.get("value_type").and_then(Value::as_str) == Some("indicator") {
            let compare = serde_json::json!({
                "indicator": condition.get("compare_indicator").cloned().unwrap_or(Value::Null),
            });
            let mut compare = compare;
            if let Some(p) = condition.get("compare_indicator_params") {
                compare["indicator_params"] = p.clone();
            }
            required.insert(get_indicator_key(
                &compare,
                "indicator_params",
                "indicator",
            )?);
        }
    }
    for sub in list("sub_groups")? {
        process_group(sub, required)?;
    }
    Ok(())
}

/// Port of `extract_required_indicators` over the JSON conditions config.
pub fn extract_required_indicators(
    conditions_config: &Value,
) -> Result<BTreeSet<String>, IndicatorError> {
    let mut required = BTreeSet::new();
    for key in ["buy_conditions", "sell_conditions"] {
        if let Some(group) = conditions_config.get(key) {
            process_group(group, &mut required)?;
        }
    }
    Ok(required)
}
