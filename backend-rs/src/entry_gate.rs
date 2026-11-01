//! Pure entry-volume gate parity with Python's `app.utils.entry_gates`.
//!
//! This module only evaluates supplied market/configuration facts. It performs
//! no I/O and is intentionally not wired into live or shadow trading.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

const DAY_SECONDS: i64 = 86_400;
const MIN_DAILY_HISTORY_DAYS: usize = 5;

#[derive(Debug, Clone, Deserialize)]
pub struct EntryGateInput {
    pub name: String,
    pub product_id: String,
    pub config: Value,
    pub is_paper: Option<bool>,
    pub stats: Option<Value>,
    pub daily_candles: Option<Value>,
    pub book: Option<Value>,
    pub now_epoch: i64,
    pub evaluated_at_utc: String,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EntryGateDecision {
    pub blocked: bool,
    pub reason: String,
    pub audit: Value,
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum NumericSetting {
    Unset,
    Invalid,
    Enabled(f64),
}

struct GateSettings {
    threshold: f64,
    threshold_enabled: bool,
    max_spread: f64,
}

fn py_float(value: &Value) -> Option<f64> {
    match value {
        Value::Number(number) => number.as_f64(),
        Value::String(text) => python_float_string(text),
        Value::Bool(value) => Some(if *value { 1.0 } else { 0.0 }),
        _ => None,
    }
}

fn unicode_decimal_digit(character: char) -> Option<u8> {
    const ZEROES: &[u32] = &[
        0x0030, 0x0660, 0x06f0, 0x07c0, 0x0966, 0x09e6, 0x0a66, 0x0ae6, 0x0b66, 0x0be6, 0x0c66,
        0x0ce6, 0x0d66, 0x0de6, 0x0e50, 0x0ed0, 0x0f20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946,
        0x19d0, 0x1a80, 0x1a90, 0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0,
        0xa9f0, 0xaa50, 0xabf0, 0xff10, 0x104a0, 0x10d30, 0x10d40, 0x11066, 0x110f0, 0x11136,
        0x111d0, 0x112f0, 0x11450, 0x114d0, 0x11650, 0x116c0, 0x116d0, 0x116da, 0x11730, 0x118e0,
        0x11950, 0x11bf0, 0x11c50, 0x11d50, 0x11da0, 0x11de0, 0x11f50, 0x16130, 0x16a60, 0x16ac0,
        0x16b50, 0x16d70, 0x1ccf0, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e5f1, 0x1e950, 0x1fbf0,
    ];
    let point = character as u32;
    ZEROES
        .iter()
        .find_map(|zero| {
            let offset = point.checked_sub(*zero)?;
            (offset < 10).then_some(offset as u8)
        })
        .or_else(|| {
            [0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6]
                .iter()
                .find_map(|zero| {
                    let offset = point.checked_sub(*zero)?;
                    (offset < 10).then_some(offset as u8)
                })
        })
}

fn python_whitespace(character: char) -> bool {
    character.is_whitespace() || matches!(character, '\u{001c}'..='\u{001f}')
}

fn python_float_string(raw: &str) -> Option<f64> {
    let text = raw.trim_matches(python_whitespace);
    let (sign, unsigned) = match text.as_bytes().first() {
        Some(b'+') => (1.0, &text[1..]),
        Some(b'-') => (-1.0, &text[1..]),
        _ => (1.0, text),
    };
    match unsigned.to_ascii_lowercase().as_str() {
        "inf" | "infinity" => return Some(sign * f64::INFINITY),
        "nan" => return Some(f64::NAN),
        _ => {}
    }
    let characters = text.chars().collect::<Vec<_>>();
    let mut normalized = String::with_capacity(text.len());
    for (index, character) in characters.iter().copied().enumerate() {
        if character == '_' {
            let previous_is_digit = index
                .checked_sub(1)
                .and_then(|previous| characters.get(previous))
                .and_then(|previous| unicode_decimal_digit(*previous))
                .is_some();
            let next_is_digit = characters
                .get(index + 1)
                .and_then(|next| unicode_decimal_digit(*next))
                .is_some();
            if !previous_is_digit || !next_is_digit {
                return None;
            }
            continue;
        }
        if let Some(digit) = unicode_decimal_digit(character) {
            normalized.push(char::from(b'0' + digit));
        } else if matches!(character, '+' | '-' | '.' | 'e' | 'E') {
            normalized.push(character);
        } else {
            return None;
        }
    }
    if !valid_float_grammar(&normalized) {
        return None;
    }
    normalized.parse::<f64>().ok()
}

fn valid_float_grammar(text: &str) -> bool {
    let bytes = text.as_bytes();
    let mut index = usize::from(matches!(bytes.first(), Some(b'+') | Some(b'-')));
    let mut mantissa_digits = 0;
    while bytes.get(index).is_some_and(u8::is_ascii_digit) {
        mantissa_digits += 1;
        index += 1;
    }
    if bytes.get(index) == Some(&b'.') {
        index += 1;
        while bytes.get(index).is_some_and(u8::is_ascii_digit) {
            mantissa_digits += 1;
            index += 1;
        }
    }
    if mantissa_digits == 0 {
        return false;
    }
    if matches!(bytes.get(index), Some(b'e') | Some(b'E')) {
        index += 1;
        if matches!(bytes.get(index), Some(b'+') | Some(b'-')) {
            index += 1;
        }
        let exponent_start = index;
        while bytes.get(index).is_some_and(u8::is_ascii_digit) {
            index += 1;
        }
        if exponent_start == index {
            return false;
        }
    }
    index == bytes.len()
}

fn finite_nonnegative(value: &Value) -> Option<f64> {
    let number = py_float(value)?;
    (number.is_finite() && number >= 0.0).then_some(number)
}

fn setting(config: &Value, key: &str) -> NumericSetting {
    let Some(raw) = config.get(key) else {
        return NumericSetting::Unset;
    };
    if raw.is_null() {
        return NumericSetting::Unset;
    }
    let Some(number) = py_float(raw) else {
        return NumericSetting::Invalid;
    };
    if !number.is_finite() {
        return NumericSetting::Invalid;
    }
    if number <= 0.0 {
        NumericSetting::Unset
    } else {
        NumericSetting::Enabled(number)
    }
}

fn python_float_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_string();
    }
    if value == f64::INFINITY {
        return "inf".to_string();
    }
    if value == f64::NEG_INFINITY {
        return "-inf".to_string();
    }
    let repr = format!("{value:?}");
    let Some((mantissa, exponent)) = repr.split_once('e') else {
        return repr;
    };
    let exponent: i32 = exponent.parse().unwrap_or_default();
    let magnitude = exponent.abs();
    format!(
        "{mantissa}e{}{magnitude:02}",
        if exponent < 0 { "-" } else { "+" },
    )
}

fn python_string_repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut result = String::from(quote);
    for character in text.chars() {
        match character {
            '\\' => result.push_str("\\\\"),
            '\n' => result.push_str("\\n"),
            '\r' => result.push_str("\\r"),
            '\t' => result.push_str("\\t"),
            value if value == quote => {
                result.push('\\');
                result.push(value);
            }
            value if !python_printable(value) => push_python_escape(&mut result, value),
            value => result.push(value),
        }
    }
    result.push(quote);
    result
}

fn python_printable(character: char) -> bool {
    !character.is_control()
        && !(character != ' ' && character.is_whitespace())
        && !matches!(
            character as u32,
            0x00ad | 0x034f | 0x061c | 0x070f | 0x180e | 0x200b..=0x200f
                | 0x2028..=0x202e | 0x2060..=0x206f | 0xfeff | 0xfff9..=0xfffb
                | 0x1bca0..=0x1bca3 | 0xe0000..=0xe0fff
        )
}

fn push_python_escape(result: &mut String, character: char) {
    let point = character as u32;
    if point <= 0xff {
        result.push_str(&format!("\\x{point:02x}"));
    } else if point <= 0xffff {
        result.push_str(&format!("\\u{point:04x}"));
    } else {
        result.push_str(&format!("\\U{point:08x}"));
    }
}

fn python_repr(value: Option<&Value>) -> String {
    match value {
        None => "None".to_string(),
        Some(Value::Null) => "None".to_string(),
        Some(Value::String(text)) => python_string_repr(text),
        Some(Value::Bool(value)) => if *value { "True" } else { "False" }.to_string(),
        Some(Value::Number(number)) => {
            if !number.is_f64() && (number.is_i64() || number.is_u64()) {
                number.to_string()
            } else {
                python_float_repr(number.as_f64().unwrap_or_default())
            }
        }
        Some(Value::Array(items)) => format!(
            "[{}]",
            items
                .iter()
                .map(|value| python_repr(Some(value)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Some(Value::Object(items)) => format!(
            "{{{}}}",
            items
                .iter()
                .map(|(key, value)| {
                    format!("{}: {}", python_string_repr(key), python_repr(Some(value)))
                })
                .collect::<Vec<_>>()
                .join(", ")
        ),
    }
}

fn audit(
    input: &EntryGateInput,
    threshold: Option<f64>,
    observed: Option<f64>,
    median: Option<f64>,
    spread: Option<f64>,
    enabled: bool,
) -> Value {
    if !enabled {
        return json!({"enabled": false, "note": "not evaluated"});
    }
    json!({
        "threshold": threshold,
        "observed_quote_volume_24h": observed,
        "median_7d_quote_volume": median,
        "spread_pct": spread,
        "enabled": true,
        "evaluated_at_utc": input.evaluated_at_utc,
    })
}

fn rejection(reason: String, audit: Value) -> EntryGateDecision {
    EntryGateDecision {
        blocked: true,
        reason,
        audit,
    }
}

fn daily_quote_volume(candle: &Value, wanted: &[i64]) -> Option<(i64, f64)> {
    let object = candle.as_object()?;
    let start_raw = object.get("start")?;
    let start = py_float(start_raw)?.trunc() as i64;
    if !wanted.contains(&start) {
        return None;
    }
    let volume = finite_nonnegative(object.get("volume")?)?;
    let high = finite_nonnegative(object.get("high")?)?;
    let low = finite_nonnegative(object.get("low")?)?;
    let close = finite_nonnegative(object.get("close")?)?;
    if high == 0.0 || low == 0.0 || close == 0.0 {
        return None;
    }
    Some((start, volume * (high + low + close) / 3.0))
}

fn median_7d(input: &EntryGateInput) -> Result<(f64, usize), String> {
    let candles = input
        .daily_candles
        .as_ref()
        .cloned()
        .unwrap_or_else(|| json!([]));
    if let Some(error) = candles.get("error").and_then(Value::as_str) {
        return Err(format!(
            "{} daily volume history unavailable ({error}); entry blocked",
            input.product_id
        ));
    }
    let today_midnight = input.now_epoch - input.now_epoch.rem_euclid(DAY_SECONDS);
    let wanted = (1..=7)
        .map(|day| today_midnight - day * DAY_SECONDS)
        .collect::<Vec<_>>();
    let mut by_day = BTreeMap::<i64, f64>::new();
    if let Some(rows) = candles.as_array() {
        for candle in rows {
            if let Some((start, quote_volume)) = daily_quote_volume(candle, &wanted) {
                by_day.entry(start).or_insert(quote_volume);
            }
        }
    }
    let usable = by_day.len();
    let mut window = wanted
        .iter()
        .map(|day| *by_day.get(day).unwrap_or(&0.0))
        .collect::<Vec<_>>();
    if usable < MIN_DAILY_HISTORY_DAYS {
        return Err(format!(
            "{} only {usable} usable daily candles (need {MIN_DAILY_HISTORY_DAYS}); entry blocked",
            input.product_id
        ));
    }
    window.sort_by(f64::total_cmp);
    Ok((window[3], usable))
}

fn spread_pct(input: &EntryGateInput) -> Result<f64, String> {
    let book = input
        .book
        .as_ref()
        .cloned()
        .unwrap_or_else(|| json!({"bids": [{"price": 99.5}], "asks": [{"price": 100.5}]}));
    if let Some(error) = book.get("error").and_then(Value::as_str) {
        return Err(format!(
            "{} order book unavailable ({error}); entry blocked",
            input.product_id
        ));
    }
    let pricebook = book.get("pricebook").unwrap_or(&book);
    let bid = first_book_price(pricebook.get("bids"));
    let ask = first_book_price(pricebook.get("asks"));
    let (Some(bid), Some(ask)) = (bid, ask) else {
        return Err(format!(
            "{} order book has no usable bid/ask; entry blocked",
            input.product_id
        ));
    };
    if ask < bid {
        return Err(format!(
            "{} order book has no usable bid/ask; entry blocked",
            input.product_id
        ));
    }
    Ok((ask - bid) / ((bid + ask) / 2.0) * 100.0)
}

fn first_book_price(levels: Option<&Value>) -> Option<f64> {
    let first = levels?.as_array()?.first()?;
    let raw = match first {
        Value::Object(level) => level.get("price")?,
        Value::Array(parts) => parts.first()?,
        _ => return None,
    };
    finite_nonnegative(raw).filter(|price| *price > 0.0)
}

fn volume_24h(input: &EntryGateInput) -> Result<f64, String> {
    let stats = input
        .stats
        .as_ref()
        .cloned()
        .unwrap_or_else(|| json!({"quote_volume_24h": 250.0}));
    if let Some(error) = stats.get("error").and_then(Value::as_str) {
        return Err(format!(
            "{} volume stats unavailable ({error}); entry blocked",
            input.product_id
        ));
    }
    let Some(raw) = stats.get("quote_volume_24h").filter(|raw| !raw.is_null()) else {
        return Err(format!(
            "{} volume stats unavailable (quote_volume_24h missing from product stats); entry blocked",
            input.product_id
        ));
    };
    finite_nonnegative(raw).ok_or_else(|| {
        format!(
            "{} volume stats unavailable (quote_volume_24h invalid ({})); entry blocked",
            input.product_id,
            python_repr(Some(raw))
        )
    })
}

fn resolve_settings(
    input: &EntryGateInput,
    config: &Value,
) -> Result<GateSettings, EntryGateDecision> {
    let threshold = setting(config, "min_daily_volume");
    let (threshold_value, threshold_enabled) = match threshold {
        NumericSetting::Unset => (0.0, false),
        NumericSetting::Enabled(value) => (value, true),
        NumericSetting::Invalid => {
            let raw = config.get("min_daily_volume");
            let reason = format!(
                "invalid min_daily_volume {}; entry blocked",
                python_repr(raw)
            );
            return Err(rejection(
                reason,
                audit(input, None, None, None, None, true),
            ));
        }
    };
    let max_spread_value = match setting(config, "max_entry_spread_pct") {
        NumericSetting::Unset => 0.0,
        NumericSetting::Enabled(value) => value,
        NumericSetting::Invalid => {
            let raw = config.get("max_entry_spread_pct");
            let reason = format!(
                "invalid max_entry_spread_pct {}; entry blocked",
                python_repr(raw)
            );
            return Err(rejection(
                reason,
                audit(input, Some(threshold_value), None, None, None, true),
            ));
        }
    };
    Ok(GateSettings {
        threshold: threshold_value,
        threshold_enabled,
        max_spread: max_spread_value,
    })
}

fn evaluate_volume_stage(
    input: &EntryGateInput,
    config: &Value,
    threshold: f64,
) -> Result<Value, EntryGateDecision> {
    let volume = match volume_24h(input) {
        Ok(volume) => volume,
        Err(reason) => {
            return Err(rejection(
                reason,
                audit(input, Some(threshold), None, None, None, true),
            ));
        }
    };
    let mut result = audit(input, Some(threshold), Some(volume), None, None, true);
    if volume < threshold {
        return Err(rejection(
            format!(
                "{} 24h volume {:.2} below minimum {:.2}; no new base order",
                input.product_id, volume, threshold
            ),
            result,
        ));
    }
    if config.get("volume_gate_use_7d_median").is_some_and(truthy) {
        let (median, _) = match median_7d(input) {
            Ok(median) => median,
            Err(reason) => return Err(rejection(reason, result)),
        };
        result["median_7d_quote_volume"] = json!(median);
        let effective = volume.min(median);
        if effective < threshold {
            return Err(rejection(
                format!(
                    "{} robust volume {:.2} (24h {:.2}, 7d median {:.2}) below minimum {:.2}; no new base order",
                    input.product_id, effective, volume, median, threshold
                ),
                result,
            ));
        }
    }
    Ok(result)
}

/// Evaluate the Python entry-volume gate from explicit, already-fetched facts.
/// This is a parity core only; no exchange call or runtime integration occurs.
pub fn evaluate_entry_volume_gate(input: &EntryGateInput) -> EntryGateDecision {
    let config = if input.config.is_object() {
        &input.config
    } else {
        &Value::Null
    };
    let settings = match resolve_settings(input, config) {
        Ok(settings) => settings,
        Err(decision) => return decision,
    };
    if input.is_paper == Some(false)
        && !settings.threshold_enabled
        && config.get("allow_unrestricted_volume") != Some(&Value::Bool(true))
    {
        return rejection(
            "real-account bot has no min_daily_volume; set one or allow_unrestricted_volume"
                .to_string(),
            audit(input, Some(0.0), None, None, None, true),
        );
    }

    let mut result_audit = if settings.threshold_enabled {
        match evaluate_volume_stage(input, config, settings.threshold) {
            Ok(audit) => audit,
            Err(decision) => return decision,
        }
    } else if settings.max_spread > 0.0 {
        audit(input, Some(0.0), None, None, None, true)
    } else {
        return EntryGateDecision {
            blocked: false,
            reason: String::new(),
            audit: audit(input, Some(0.0), None, None, None, false),
        };
    };

    if settings.max_spread > 0.0 {
        match spread_pct(input) {
            Ok(spread) => {
                result_audit["spread_pct"] = json!(spread);
                if spread > settings.max_spread {
                    let reason = format!(
                        "{} spread {:.2}% above maximum {:.2}%; no new base order",
                        input.product_id, spread, settings.max_spread
                    );
                    return rejection(reason, result_audit);
                }
            }
            Err(reason) => return rejection(reason, result_audit),
        }
    }
    EntryGateDecision {
        blocked: false,
        reason: String::new(),
        audit: result_audit,
    }
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(number) => number.as_f64().is_some_and(|value| value != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

#[cfg(test)]
mod tests {
    use super::{python_float_repr, python_float_string, python_repr};
    use serde_json::Value;

    #[test]
    fn python_repr_matches_golden_values() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../parity/golden/entry_gates.json"
        );
        let golden: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        for case in golden["repr_cases"].as_array().unwrap() {
            if let Some(value) = case.get("value") {
                assert_eq!(
                    python_repr(Some(value)),
                    case["expected"],
                    "repr of {value}"
                );
            }
            if let Some(text) = case.get("float_text").and_then(Value::as_str) {
                let value = python_float_string(text).unwrap();
                assert_eq!(
                    python_float_repr(value),
                    case["expected"],
                    "float repr of {text}"
                );
            }
        }
    }
}
