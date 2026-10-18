//! Port of `app/strategies/condition_mirror.py` (`ConditionMirror`): the pure
//! mirroring of long entry/exit conditions into short ones, used by
//! `IndicatorBasedStrategy._conditions_for_direction`.
//!
//! Python is authoritative (CLAUDE.md rule 13); the strategy golden
//! (`parity/golden/strategy_decisions.json`) pins this through both
//! `mirror_condition_group` directly and `_conditions_for_direction`.
//!
//! Fidelity notes: `100 - value` / `-value` preserve Python's int-vs-float kind;
//! an *absent* `value` key defaults to `0` (Python's `dict.get("value", 0)`),
//! while a present `null` raises where Python's subtraction raises.

use serde_json::{Map, Value, json};

use super::pyconfig::{Num, PyResult, TypeError};

fn op_mirror(operator: &str) -> Option<&'static str> {
    Some(match operator {
        "greater_equal" => "less_equal",
        "less_equal" => "greater_equal",
        "increasing" => "decreasing",
        "decreasing" => "increasing",
        "crossing_above" => "crossing_below",
        "crossing_below" => "crossing_above",
        "greater_than" => "less_than",
        "less_than" => "greater_than",
        "greater_than_or_equal" => "less_than_or_equal",
        "less_than_or_equal" => "greater_than_or_equal",
        _ => return None,
    })
}

fn num_to_value(n: Num) -> Value {
    match n {
        Num::Int(i) => Value::from(i),
        Num::Float(f) => Value::from(f),
    }
}

/// Python `100 - value` (int stays int, float stays float).
fn hundred_minus(v: &Value) -> PyResult<Num> {
    match v {
        Value::Bool(b) => Ok(Num::Int(100 - (*b as i64))),
        Value::Number(n) => match n.as_i64() {
            Some(i) => Ok(Num::Int(100 - i)),
            None => Ok(Num::Float(100.0 - n.as_f64().unwrap_or(f64::NAN))),
        },
        other => Err(TypeError(format!("100 - {other}"))),
    }
}

/// Python `-value`.
fn negate(v: &Value) -> PyResult<Num> {
    match v {
        Value::Bool(b) => Ok(Num::Int(-(*b as i64))),
        Value::Number(n) => match n.as_i64() {
            Some(i) => Ok(Num::Int(-i)),
            None => Ok(Num::Float(-n.as_f64().unwrap_or(f64::NAN))),
        },
        other => Err(TypeError(format!("-{other}"))),
    }
}

/// Port of `ConditionMirror.mirror_condition`.
pub fn mirror_condition(long_condition: &Value) -> PyResult<Value> {
    let Some(obj) = long_condition.as_object() else {
        return Err(TypeError("condition is not a mapping".into()));
    };
    let mut short: Map<String, Value> = obj.clone();

    // Spread limits protect execution quality equally in either direction.
    if obj.get("type").and_then(Value::as_str) == Some("spread_pct") {
        short.insert("direction".into(), Value::String("short".into()));
        return Ok(Value::Object(short));
    }

    let operator = obj.get("operator").and_then(Value::as_str).unwrap_or("");
    if let Some(mirrored) = op_mirror(operator) {
        short.insert("operator".into(), Value::String(mirrored.into()));
    }

    let indicator_type = obj.get("type").and_then(Value::as_str).unwrap_or("");
    // `long_condition.get("value", 0)`: absent -> 0, present null flows in.
    let original = match obj.get("value") {
        None => json!(0),
        Some(v) => v.clone(),
    };
    let mirrored = match indicator_type {
        "rsi" | "stochastic" | "bb_percent" => Some(hundred_minus(&original)?),
        "macd" | "macd_signal" | "macd_histogram" => Some(negate(&original)?),
        _ => None,
    };
    if let Some(m) = mirrored {
        short.insert("value".into(), num_to_value(m));
    }

    short.insert("direction".into(), Value::String("short".into()));
    Ok(Value::Object(short))
}

/// Port of `ConditionMirror.mirror_condition_group`: preserves the input shape
/// (grouped dict vs flat list) and the AND/OR/NOT grouping.
pub fn mirror_condition_group(long_group: &Value) -> PyResult<Value> {
    match long_group {
        Value::Object(obj) => {
            let mut out = obj.clone();
            let empty: Vec<Value> = Vec::new();
            let groups = match obj.get("groups") {
                None => &empty,
                Some(v) => v
                    .as_array()
                    .ok_or_else(|| TypeError("groups is not a list".into()))?,
            };
            let mut new_groups = Vec::with_capacity(groups.len());
            for group in groups {
                let Some(g) = group.as_object() else {
                    return Err(TypeError("condition group is not a mapping".into()));
                };
                let mut new_group = g.clone();
                let conditions = g
                    .get("conditions")
                    .cloned()
                    .unwrap_or_else(|| Value::Array(Vec::new()));
                new_group.insert("conditions".into(), mirror_condition_group(&conditions)?);
                new_groups.push(Value::Object(new_group));
            }
            out.insert("groups".into(), Value::Array(new_groups));
            Ok(Value::Object(out))
        }
        Value::Array(items) => {
            let mut mirrored = Vec::with_capacity(items.len());
            for condition in items {
                mirrored.push(mirror_condition(condition)?);
            }
            Ok(Value::Array(mirrored))
        }
        other => Err(TypeError(format!(
            "condition group is not iterable: {other}"
        ))),
    }
}
