//! Port of `strategies/indicator_based_helpers.py`: the pure condition-shape and
//! config-to-params helpers used by the indicator-based strategy.

use serde::Serialize;
use serde_json::{Map, Value};

use super::indicator_params::{AiSpotOpinionParams, BullFlagParams};
use super::pyconfig::{PyResult, TypeError, truthy};

/// Port of `flatten_conditions`: accepts the grouped `{groups:[{conditions:[]}]}`
/// shape and the flat list shape, and returns the condition entries in order.
///
/// Python `list.extend`s the `conditions` value, so any iterable works: a dict
/// contributes its keys and a string its characters. Non-iterables (and a
/// non-mapping group) raise, as Python's `extend`/attribute access would.
pub fn flatten_conditions(expression: &Value) -> PyResult<Vec<Value>> {
    if !truthy(expression) {
        return Ok(Vec::new());
    }
    match expression {
        Value::Object(obj) => {
            let Some(groups) = obj.get("groups") else {
                return Ok(Vec::new());
            };
            let Value::Array(groups) = groups else {
                return Err(TypeError("groups is not iterable".into()));
            };
            let mut out = Vec::new();
            for group in groups {
                let Some(group) = group.as_object() else {
                    return Err(TypeError("condition group is not a mapping".into()));
                };
                match group.get("conditions") {
                    None => {}
                    Some(conditions) => out.extend(extend(conditions)?),
                }
            }
            Ok(out)
        }
        Value::Array(items) => Ok(items.clone()),
        _ => Ok(Vec::new()),
    }
}

/// Python `list.extend(value)` over the JSON shapes a `conditions` entry can hold.
fn extend(value: &Value) -> PyResult<Vec<Value>> {
    match value {
        Value::Array(items) => Ok(items.clone()),
        Value::Object(obj) => Ok(obj.keys().map(|k| Value::String(k.clone())).collect()),
        Value::String(s) => Ok(s.chars().map(|c| Value::String(c.to_string())).collect()),
        other => Err(TypeError(format!("conditions is not iterable: {other}"))),
    }
}

/// `(condition.get("type") or condition.get("indicator") or "").lower()`.
fn indicator_name(condition: &Value) -> PyResult<String> {
    let Some(condition) = condition.as_object() else {
        return Err(TypeError("condition is not a mapping".into()));
    };
    let raw = condition
        .get("type")
        .filter(|v| truthy(v))
        .or_else(|| condition.get("indicator").filter(|v| truthy(v)));
    match raw {
        None => Ok(String::new()),
        Some(Value::String(s)) => Ok(s.to_lowercase()),
        Some(other) => Err(TypeError(format!(
            "indicator name is not a string: {other}"
        ))),
    }
}

/// Aggregate-indicator needs from `needs_aggregate_indicators`.
#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct AggregateNeeds {
    pub ai_buy: bool,
    pub ai_sell: bool,
    pub bull_flag: bool,
    pub vwap_bounce_up: bool,
    pub vwap_bounce_down: bool,
    pub qfl_crack: bool,
    pub fear_greed: bool,
    /// Always null: the function reports it but never fills it in Python either.
    pub ai_params: Option<Value>,
}

/// Port of `needs_aggregate_indicators`.
///
/// Python decides "is this a take-profit condition" with object identity
/// (`{id(c) for c in tp}`). Over a decoded config the three expressions hold
/// distinct dict objects, so identity reduces to positional membership: the
/// take-profit entries are the tail of base + safety + take-profit. The golden
/// generator asserts the three expressions are disjoint for every emitted case,
/// which makes that reduction exact.
pub fn needs_aggregate_indicators(
    base_order_conditions: &Value,
    safety_order_conditions: &Value,
    take_profit_conditions: &Value,
) -> PyResult<AggregateNeeds> {
    let base = flatten_conditions(base_order_conditions)?;
    let safety = flatten_conditions(safety_order_conditions)?;
    let take_profit = flatten_conditions(take_profit_conditions)?;
    let non_take_profit = base.len() + safety.len();
    let mut needs = AggregateNeeds::default();
    for (i, condition) in base
        .into_iter()
        .chain(safety)
        .chain(take_profit)
        .enumerate()
    {
        let indicator = indicator_name(&condition)?;
        match indicator.as_str() {
            "ai_opinion" | "ai_confidence" | "ai_reasoning" => {
                if i >= non_take_profit {
                    needs.ai_sell = true;
                } else {
                    needs.ai_buy = true;
                }
            }
            "ai_buy" => needs.ai_buy = true,
            "ai_sell" => needs.ai_sell = true,
            "bull_flag" => needs.bull_flag = true,
            "vwap_bounce_up" => needs.vwap_bounce_up = true,
            "vwap_bounce_down" => needs.vwap_bounce_down = true,
            "qfl_crack" => needs.qfl_crack = true,
            "fear_greed" => needs.fear_greed = true,
            _ => {}
        }
    }
    Ok(needs)
}

/// Port of `build_ai_params` (only these four keys are read; the rest keep the
/// `AISpotOpinionParams` dataclass defaults).
pub fn build_ai_params(config: &Map<String, Value>) -> AiSpotOpinionParams {
    let defaults = AiSpotOpinionParams::default();
    AiSpotOpinionParams {
        ai_model: config.get("ai_model").cloned().unwrap_or(defaults.ai_model),
        ai_timeframe: config
            .get("ai_timeframe")
            .cloned()
            .unwrap_or(defaults.ai_timeframe),
        ai_min_confidence: config
            .get("ai_min_confidence")
            .cloned()
            .unwrap_or(defaults.ai_min_confidence),
        enable_buy_prefilter: config
            .get("enable_buy_prefilter")
            .cloned()
            .unwrap_or(defaults.enable_buy_prefilter),
        ..defaults
    }
}

/// Port of `build_bull_flag_params`: explicit config wins over the migrated
/// `_migrated_*` keys, which win over the defaults.
pub fn build_bull_flag_params(config: &Map<String, Value>) -> BullFlagParams {
    let defaults = BullFlagParams::default();
    let pick = |key: &str, migrated: &str, default: Value| -> Value {
        match config.get(key) {
            Some(v) => v.clone(),
            None => config.get(migrated).cloned().unwrap_or(default),
        }
    };
    BullFlagParams {
        timeframe: config
            .get("bull_flag_timeframe")
            .cloned()
            .unwrap_or(defaults.timeframe),
        min_pole_gain_pct: pick(
            "bull_flag_min_pole_gain",
            "_migrated_min_pole_gain_pct",
            Value::from(3.0),
        ),
        min_pole_candles: pick(
            "bull_flag_min_pole_candles",
            "_migrated_min_pole_candles",
            Value::from(3),
        ),
        min_pullback_candles: pick(
            "bull_flag_min_pullback_candles",
            "_migrated_min_pullback_candles",
            Value::from(2),
        ),
        max_pullback_candles: pick(
            "bull_flag_max_pullback_candles",
            "_migrated_max_pullback_candles",
            Value::from(8),
        ),
        pullback_retracement_max: pick(
            "bull_flag_pullback_retracement_max",
            "_migrated_pullback_retracement_max",
            Value::from(50.0),
        ),
        reward_risk_ratio: pick(
            "bull_flag_reward_risk_ratio",
            "_migrated_reward_risk_ratio",
            Value::from(2.0),
        ),
        ..defaults
    }
}
