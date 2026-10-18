//! Indicators and condition resolution for the indicator-based strategy's
//! per-cycle snapshot: port of `strategies/indicator_based_indicators.py`.
//!
//! Ported here (all pure): the timeframe→indicator grouping, the traditional
//! indicator snapshot, the 14-day ATR attach, and the condition scans that
//! resolve the VWAP-bounce timeframe and the QFL parameters.
//!
//! Not ported from that file (see `docs/HANDOFF.md` for the task note):
//! `_load_previous_indicators` (position attribute + monitor cache + logging),
//! `_prev_cache_key` (exists only to key the prior-candle LRU cache, which
//! `indicators.rs` deliberately does not port), `_calculate_ai_indicators`
//! (async LLM + DB), `_calculate_bull_flag_indicators` and the VWAP/QFL
//! *evaluator* calls (indicator evaluators, not yet ported),
//! `_calculate_fear_greed_indicators` (async HTTP), and the QFL base-timeframe
//! fallback warning (its module-level "already warned" set is a logging side
//! effect).
//!
//! Python's `_conditions_for_direction` (which mirrors long conditions into
//! short ones via `condition_mirror`) is the caller's job here: the aggregate
//! helpers take the resolved short-side expressions as arguments.

use serde_json::{Map, Value};
use std::collections::{BTreeMap, BTreeSet};

use super::indicator_params::QflParams;
use super::indicators::{Candle, IndicatorError, calculate_all_indicators};
use super::phase_conditions::PhaseConditionEvaluator;
use super::pyconfig::{PyResult, TypeError};
use super::strategy_helpers::flatten_conditions;

/// Timeframe prefixes that split an indicator key (`FIVE_MINUTE_RSI`).
pub const TF_PREFIXES: [&str; 9] = [
    "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "TEN", "FIFTEEN", "THIRTY",
];

/// Candles per timeframe. A key present with a `null` value stays `None`, which
/// is what makes `candles_by_timeframe.get(tf, candles)` return None in Python
/// (and `len(None)` raise) rather than falling back.
pub type CandlesByTimeframe = BTreeMap<String, Option<Vec<Candle>>>;

/// Port of the single-pass grouping in `_calculate_traditional_indicators`:
/// `key.split("_", 2)`, prefix check, then the indicator name is the key minus
/// `len(timeframe) + 1` *characters*.
pub fn timeframe_indicator_map(
    required_indicators: &BTreeSet<String>,
) -> BTreeMap<String, BTreeSet<String>> {
    let mut out: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    for key in required_indicators {
        let mut parts = key.splitn(3, '_');
        let (Some(head), Some(second)) = (parts.next(), parts.next()) else {
            continue;
        };
        if !TF_PREFIXES.contains(&head) {
            continue;
        }
        let timeframe = format!("{head}_{second}");
        let skip = head.chars().count() + 1 + second.chars().count() + 1;
        let name: String = key.chars().skip(skip).collect();
        out.entry(timeframe).or_default().insert(name);
    }
    out
}

/// The phase expressions the snapshot derives its required indicators from.
/// `enable_bidirectional` mirrors `config["enable_bidirectional"]`; the short-side
/// fields are the caller's already-resolved `_conditions_for_direction(phase,
/// "short")` results (null when the case has none).
pub struct PhaseExpressions<'a> {
    pub base_order: &'a Value,
    pub safety_order: &'a Value,
    pub take_profit: &'a Value,
    pub short_base_order: &'a Value,
    pub short_take_profit: &'a Value,
    pub enable_bidirectional: bool,
}

/// Port of `_calculate_traditional_indicators`: indicator values keyed
/// `{timeframe}_{indicator}`, with `prev_` values keyed
/// `prev_{timeframe}_{indicator}`, plus a `{timeframe}_missing_reason` string for
/// timeframes with too few candles.
///
/// The prior-candle cache key is not part of the signature: the values are always
/// recomputed (see `indicators.rs`).
pub fn traditional_indicators(
    candles_by_timeframe: &CandlesByTimeframe,
    candles: &[Candle],
    min_candles_needed: i64,
    expressions: &PhaseExpressions<'_>,
) -> Result<Map<String, Value>, IndicatorError> {
    let evaluator = PhaseConditionEvaluator::new(None);
    let mut required: BTreeSet<String> = BTreeSet::new();
    for expression in [
        expressions.base_order,
        expressions.safety_order,
        expressions.take_profit,
    ] {
        required.extend(evaluator.get_required_indicators_from_expression(expression));
    }
    if expressions.enable_bidirectional {
        for expression in [expressions.short_base_order, expressions.short_take_profit] {
            required.extend(evaluator.get_required_indicators_from_expression(expression));
        }
    }

    let mut current: Map<String, Value> = Map::new();
    for (timeframe, tf_required) in timeframe_indicator_map(&required) {
        let tf_candles: &[Candle] = match candles_by_timeframe.get(&timeframe) {
            Some(Some(list)) => list,
            // Python: len(None) -> TypeError.
            Some(None) => {
                return Err(IndicatorError::Invalid(format!(
                    "candles_by_timeframe[{timeframe}] is None"
                )));
            }
            None => candles,
        };
        if (tf_candles.len() as i64) < min_candles_needed {
            current.insert(
                format!("{timeframe}_missing_reason"),
                Value::String(format!(
                    "not enough {timeframe} candles: {}/{min_candles_needed}",
                    tf_candles.len()
                )),
            );
            continue;
        }
        for (key, value) in calculate_all_indicators(tf_candles, &tf_required, true)? {
            let value = match value {
                Some(f) => Value::from(f),
                None => Value::Null,
            };
            match key.strip_prefix("prev_") {
                Some(rest) => {
                    current.insert(format!("prev_{timeframe}_{rest}"), value);
                }
                None => {
                    current.insert(format!("{timeframe}_{key}"), value);
                }
            }
        }
    }
    Ok(current)
}

/// Port of `_attach_daily_atr`: add the 14-day ATR (and ATR% of the current
/// price) when the pipeline fetched daily candles, else a missing reason.
pub fn attach_daily_atr(
    candles_by_timeframe: &CandlesByTimeframe,
    current_indicators: &mut Map<String, Value>,
    current_price: Option<f64>,
) -> Result<(), IndicatorError> {
    let daily: &[Candle] = candles_by_timeframe
        .get("ONE_DAY")
        .and_then(|day| day.as_deref())
        .unwrap_or(&[]);
    if daily.is_empty() {
        return Ok(());
    }
    if daily.len() < 16 {
        current_indicators.insert(
            "ONE_DAY_atr_missing_reason".into(),
            Value::String(format!(
                "not enough ONE_DAY candles for ATR: {}/16",
                daily.len()
            )),
        );
        return Ok(());
    }
    let required: BTreeSet<String> = ["atr_14".to_string()].into_iter().collect();
    let atr_values = calculate_all_indicators(daily, &required, false)?;
    let Some(atr) = atr_values.get("atr_14").copied().flatten() else {
        current_indicators.insert(
            "ONE_DAY_atr_missing_reason".into(),
            Value::String("ATR not computable from daily candles".into()),
        );
        return Ok(());
    };
    current_indicators.insert("ONE_DAY_atr_14".into(), Value::from(atr));
    if let Some(price) = current_price.filter(|p| *p > 0.0) {
        current_indicators.insert("ONE_DAY_atr_pct".into(), Value::from((atr / price) * 100.0));
    }
    Ok(())
}

/// A condition's `type`, which the aggregate scans match on.
fn condition_type(condition: &Value) -> PyResult<Option<String>> {
    let Some(condition) = condition.as_object() else {
        return Err(TypeError("condition is not a mapping".into()));
    };
    Ok(condition
        .get("type")
        .and_then(Value::as_str)
        .map(str::to_string))
}

/// Port of the timeframe scan in `_calculate_vwap_bounce_indicators`.
///
/// The scan walks the five condition lists in order (`lists` is exactly that
/// order) and a later list overwrites an earlier match, while inside a list the
/// first match wins — the `break` in Python only exits the inner loop.
pub fn vwap_bounce_timeframe(lists: &[&Value]) -> PyResult<Value> {
    let mut timeframe = Value::from("FIVE_MINUTE");
    for conditions in lists {
        for condition in flatten_conditions(conditions)? {
            if matches!(
                condition_type(&condition)?.as_deref(),
                Some("vwap_bounce_up" | "vwap_bounce_down")
            ) {
                timeframe = condition
                    .get("timeframe")
                    .cloned()
                    .unwrap_or_else(|| Value::from("FIVE_MINUTE"));
                break;
            }
        }
    }
    Ok(timeframe)
}

/// Port of the condition scan in `_calculate_qfl_indicators`, including
/// `QFLParams.from_config({**config, **overrides})`.
pub fn qfl_params_for_conditions(
    config: &Map<String, Value>,
    lists: &[&Value],
) -> PyResult<QflParams> {
    let mut overrides: Map<String, Value> = Map::new();
    for conditions in lists {
        for condition in flatten_conditions(conditions)? {
            if condition_type(&condition)?.as_deref() != Some("qfl_crack") {
                continue;
            }
            let crack_timeframe = condition
                .get("timeframe")
                .cloned()
                .unwrap_or_else(|| Value::from("FIFTEEN_MINUTE"));
            let base_timeframe = condition.get("base_timeframe").cloned().unwrap_or_else(|| {
                condition
                    .get("timeframe")
                    .cloned()
                    .unwrap_or_else(|| Value::from("ONE_HOUR"))
            });
            overrides = [
                ("qfl_base_timeframe", base_timeframe),
                ("qfl_crack_timeframe", crack_timeframe),
                (
                    "qfl_lookback_candles",
                    condition
                        .get("lookback_candles")
                        .cloned()
                        .unwrap_or_else(|| Value::from(100)),
                ),
                (
                    "qfl_bounce_pct",
                    condition
                        .get("bounce_pct")
                        .cloned()
                        .unwrap_or_else(|| Value::from(3.0)),
                ),
                (
                    "qfl_crack_pct",
                    condition
                        .get("crack_pct")
                        .cloned()
                        .unwrap_or_else(|| Value::from(2.0)),
                ),
                (
                    "qfl_pivot_window",
                    condition
                        .get("pivot_window")
                        .cloned()
                        .unwrap_or_else(|| Value::from(3)),
                ),
            ]
            .into_iter()
            .map(|(k, v)| (k.to_string(), v))
            .collect();
            break;
        }
    }
    let mut merged = config.clone();
    for (key, value) in overrides {
        merged.insert(key, value);
    }
    QflParams::from_config(&merged)
}
