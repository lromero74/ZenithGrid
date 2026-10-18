//! Phase-based conditions: port of `backend/app/indicators/phase_conditions.py`
//! (`PhaseConditionEvaluator`).
//!
//! Python is authoritative (CLAUDE.md rule 13); `tests/golden_conditions.rs`
//! pins every function against `parity/golden/conditions.json`. The Rust port
//! mirrors the dict-based Python API and its quirks exactly:
//!
//! * `evaluate_expression` dispatches on `{groups: [...]}` vs a flat list, and
//!   treats any other shape (including an empty dict) as `false`.
//! * Direction tags filter conditions/groups before evaluation; a condition
//!   whose tag mismatches the position direction is skipped (or, at the single
//!   condition layer, returns `false` with a direction-mismatch detail).
//! * `crossing_above`/`crossing_below` accept *either* candle-based `prev_*`
//!   keys or the check-cycle previous dict, require the `1e-7` meaningfulness
//!   filter, and only annotate `crossing_source: "cycle"` when the cycle source
//!   fired alone.
//! * `increasing`/`decreasing` use the check-cycle previous first, then the
//!   candle `prev_*` key.
//! * `equal` uses exact `==` (unlike `conditions.py`, which uses a `1e-9`
//!   epsilon), and the group/list logic builds every result before `all`/`any`
//!   (no short-circuit), so `capture_details` lists stay complete.
//!
//! Indicator values are read from a raw JSON map so non-numeric entries such as
//! `{timeframe}_missing_reason` remain available; numeric lookups that resolve
//! to a non-number yield `None` (Python would surface a `TypeError` there, which
//! is out of scope). `_substitute_crossing_operators`'s addition of an explicit
//! `operator: null` to conditions that lacked one is preserved.

use crate::engine::indicators::py_str;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet};

/// Raw indicator dict for the phase evaluator (values may be non-numeric, e.g.
/// `*_missing_reason`). Numeric lookups coerce to `f64`.
pub type IndicatorValues = BTreeMap<String, Value>;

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

fn num_of(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        _ => None,
    }
}

fn get_num(m: &IndicatorValues, key: &str) -> Option<f64> {
    m.get(key).and_then(num_of)
}

/// Python `not expression` for the shapes the evaluator accepts.
fn is_empty_expr(v: &Value) -> bool {
    match v {
        Value::Null => true,
        Value::Array(a) => a.is_empty(),
        Value::Object(o) => o.is_empty(),
        Value::String(s) => s.is_empty(),
        Value::Bool(b) => !*b,
        Value::Number(n) => n.as_f64() == Some(0.0),
    }
}

/// Python f-string coercion of a condition field with an integer default.
fn p(condition: &Value, key: &str, default: i64) -> String {
    condition
        .get(key)
        .map_or_else(|| default.to_string(), py_str)
}

/// Python f-string coercion of `condition.get("timeframe", "FIVE_MINUTE")`.
fn tf_str(condition: &Value) -> String {
    condition
        .get("timeframe")
        .map_or_else(|| "FIVE_MINUTE".to_string(), py_str)
}

/// Python `round(x, 8)` for the finite floats the evaluator produces.
fn py_round8(x: f64) -> f64 {
    if x.is_finite() {
        format!("{x:.8}").parse().unwrap_or(x)
    } else {
        x
    }
}

fn op_str<'a>(condition: &'a Value, key: &str) -> Option<&'a str> {
    condition.get(key).and_then(Value::as_str)
}

/// Evaluates phase-based conditions with grouping, direction and capture.
#[derive(Debug, Default)]
pub struct PhaseConditionEvaluator {
    pub position_direction: Option<String>,
}

impl PhaseConditionEvaluator {
    pub fn new(position_direction: Option<String>) -> Self {
        PhaseConditionEvaluator { position_direction }
    }

    /// Port of `evaluate_expression`.
    pub fn evaluate_expression(
        &self,
        expression: &Value,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        legacy_logic: &str,
        capture_details: bool,
    ) -> (bool, Vec<Value>) {
        if is_empty_expr(expression) {
            return (false, vec![]);
        }
        if let Value::Object(o) = expression
            && o.contains_key("groups")
        {
            return self.evaluate_grouped_expression(
                expression,
                current_indicators,
                previous_indicators,
                capture_details,
            );
        }
        if let Value::Array(conditions) = expression {
            return self.evaluate_phase_conditions(
                conditions,
                legacy_logic,
                current_indicators,
                previous_indicators,
                capture_details,
            );
        }
        (false, vec![])
    }

    /// Port of `evaluate_expression_as_state`: replace crossing operators with
    /// their stateful equivalents, then evaluate with no previous dict.
    pub fn evaluate_expression_as_state(
        &self,
        expression: &Value,
        current_indicators: &IndicatorValues,
        capture_details: bool,
        legacy_logic: &str,
    ) -> (bool, Vec<Value>) {
        let stateful = substitute_crossing_operators(expression);
        self.evaluate_expression(
            &stateful,
            current_indicators,
            None,
            legacy_logic,
            capture_details,
        )
    }

    /// Port of `_evaluate_grouped_expression`.
    fn evaluate_grouped_expression(
        &self,
        expression: &Value,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        capture_details: bool,
    ) -> (bool, Vec<Value>) {
        let empty: Vec<Value> = vec![];
        let groups = expression
            .get("groups")
            .and_then(Value::as_array)
            .unwrap_or(&empty);
        let group_logic = op_str(expression, "groupLogic").unwrap_or("and");

        let filtered: Vec<&Value> = if self.position_direction.is_some() {
            groups
                .iter()
                .filter(|g| self.group_direction_ok(g))
                .collect()
        } else {
            groups.iter().collect()
        };
        if filtered.is_empty() {
            return (false, vec![]);
        }

        let mut group_results = Vec::with_capacity(filtered.len());
        let mut all_details = Vec::new();
        for group in filtered {
            let (result, details) = self.evaluate_group(
                group,
                current_indicators,
                previous_indicators,
                capture_details,
            );
            group_results.push(result);
            all_details.extend(details);
        }

        let final_result = if group_logic == "and" {
            group_results.iter().all(|&r| r)
        } else {
            group_results.iter().any(|&r| r)
        };
        (final_result, all_details)
    }

    /// Port of `_evaluate_group`.
    pub fn evaluate_group(
        &self,
        group: &Value,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        capture_details: bool,
    ) -> (bool, Vec<Value>) {
        let empty: Vec<Value> = vec![];
        let conditions = group
            .get("conditions")
            .and_then(Value::as_array)
            .unwrap_or(&empty);
        let logic = op_str(group, "logic").unwrap_or("and");
        self.eval_condition_list(
            conditions,
            logic,
            current_indicators,
            previous_indicators,
            capture_details,
        )
    }

    /// Port of `evaluate_phase_conditions` (legacy flat list).
    pub fn evaluate_phase_conditions(
        &self,
        conditions: &[Value],
        logic: &str,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        capture_details: bool,
    ) -> (bool, Vec<Value>) {
        self.eval_condition_list(
            conditions,
            logic,
            current_indicators,
            previous_indicators,
            capture_details,
        )
    }

    /// Shared tail of `_evaluate_group` / `evaluate_phase_conditions`: apply the
    /// direction filter, evaluate every condition, apply `negate`, combine.
    fn eval_condition_list(
        &self,
        conditions: &[Value],
        logic: &str,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        capture_details: bool,
    ) -> (bool, Vec<Value>) {
        let filtered: Vec<&Value> = if self.position_direction.is_some() {
            conditions
                .iter()
                .filter(|c| self.condition_direction_ok(c))
                .collect()
        } else {
            conditions.iter().collect()
        };
        if filtered.is_empty() {
            return (false, vec![]);
        }

        let mut results = Vec::with_capacity(filtered.len());
        let mut details = Vec::new();
        for condition in filtered {
            let (mut result, mut detail) =
                self.evaluate_single_condition(condition, current_indicators, previous_indicators);
            if condition.get("negate").is_some_and(truthy) {
                result = !result;
                if let Value::Object(map) = &mut detail {
                    map.insert("negated".into(), Value::Bool(true));
                    map.insert("result".into(), Value::Bool(result));
                }
            }
            results.push(result);
            if capture_details {
                details.push(detail);
            }
        }

        let final_result = if logic == "and" {
            results.iter().all(|&r| r)
        } else {
            results.iter().any(|&r| r)
        };
        (final_result, details)
    }

    fn condition_direction_ok(&self, condition: &Value) -> bool {
        match condition.get("direction") {
            None => true,
            Some(d) => {
                let ds = d.as_str().unwrap_or("");
                ds.is_empty() || self.position_direction.as_deref() == Some(ds)
            }
        }
    }

    fn group_direction_ok(&self, group: &Value) -> bool {
        match group.get("conditions").and_then(Value::as_array) {
            None => true,
            Some(c) => c.is_empty() || c.iter().any(|cond| self.condition_direction_ok(cond)),
        }
    }

    /// Port of `_evaluate_single_condition`.
    pub fn evaluate_single_condition(
        &self,
        condition: &Value,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
    ) -> (bool, Value) {
        // BIDIRECTIONAL: a condition whose tag mismatches the position direction
        // does not apply to this position.
        let condition_direction = op_str(condition, "direction").filter(|s| !s.is_empty());
        if let (Some(cd), Some(pd)) = (condition_direction, self.position_direction.as_deref())
            && cd != pd
        {
            let detail = json!({
                "type": condition.get("type").cloned().unwrap_or(Value::Null),
                "result": false,
                "error": format!("Direction mismatch (condition={cd}, position={pd})"),
            });
            return (false, detail);
        }

        let mut detail = Map::new();
        detail.insert(
            "type".into(),
            condition.get("type").cloned().unwrap_or(Value::Null),
        );
        detail.insert(
            "timeframe".into(),
            condition
                .get("timeframe")
                .cloned()
                .unwrap_or_else(|| json!("FIVE_MINUTE")),
        );
        detail.insert(
            "operator".into(),
            condition.get("operator").cloned().unwrap_or(Value::Null),
        );
        let value_value = condition.get("value").cloned().unwrap_or_else(|| json!(0));
        detail.insert("threshold".into(), value_value.clone());
        detail.insert("actual_value".into(), Value::Null);
        detail.insert("result".into(), Value::Bool(false));

        let condition_type = op_str(condition, "type").unwrap_or("");
        let Some(current_val) =
            self.get_indicator_value(condition_type, condition, current_indicators)
        else {
            let key = format!("{}_missing_reason", tf_str(condition));
            let error = current_indicators
                .get(&key)
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .map_or_else(|| "indicator value is None".to_string(), str::to_string);
            detail.insert("error".into(), Value::String(error));
            return (false, Value::Object(detail));
        };
        detail.insert("actual_value".into(), json!(py_round8(current_val)));

        let operator = op_str(condition, "operator").unwrap_or("");
        let value = num_of(&value_value).unwrap_or(0.0);

        if matches!(operator, "crossing_above" | "crossing_below") {
            let result = self.evaluate_crossing(
                condition,
                current_val,
                value,
                current_indicators,
                previous_indicators,
                &mut detail,
            );
            return (result, Value::Object(detail));
        }
        if matches!(operator, "increasing" | "decreasing") {
            let result = self.evaluate_direction_change(
                condition,
                current_val,
                value,
                current_indicators,
                previous_indicators,
                &mut detail,
            );
            return (result, Value::Object(detail));
        }

        let result = match operator {
            "greater_than" => current_val > value,
            "less_than" => current_val < value,
            "greater_equal" => current_val >= value,
            "less_equal" => current_val <= value,
            "equal" => current_val == value,
            "not_equal" => current_val != value,
            _ => false,
        };
        detail.insert("result".into(), Value::Bool(result));
        (result, Value::Object(detail))
    }

    /// Port of `_evaluate_crossing`.
    fn evaluate_crossing(
        &self,
        condition: &Value,
        current_val: f64,
        value: f64,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        detail: &mut Map<String, Value>,
    ) -> bool {
        let condition_type = op_str(condition, "type").unwrap_or("");
        let operator = op_str(condition, "operator").unwrap_or("");
        let candle_prev =
            self.get_previous_indicator_value(condition_type, condition, current_indicators);
        let cycle_prev = previous_indicators
            .and_then(|p| self.get_indicator_value(condition_type, condition, p));

        let Some(previous_val) = candle_prev.or(cycle_prev) else {
            detail.insert(
                "error".into(),
                Value::String("no previous indicator for crossing".into()),
            );
            return false;
        };
        detail.insert("previous_value".into(), json!(py_round8(previous_val)));

        let check = |prev: f64, curr: f64, thresh: f64, op: &str| -> bool {
            let prev_meaningful = (prev - thresh).abs() > 1e-7;
            let curr_meaningful = (curr - thresh).abs() > 1e-7;
            if !prev_meaningful && !curr_meaningful {
                return false;
            }
            if op == "crossing_above" {
                prev <= thresh && curr > thresh
            } else {
                prev >= thresh && curr < thresh
            }
        };

        let candle_crossed = candle_prev.is_some_and(|p| check(p, current_val, value, operator));
        let cycle_crossed = cycle_prev.is_some_and(|p| check(p, current_val, value, operator));
        let result = candle_crossed || cycle_crossed;
        detail.insert("result".into(), Value::Bool(result));
        if cycle_crossed && !candle_crossed {
            detail.insert("crossing_source".into(), Value::String("cycle".into()));
        }
        result
    }

    /// Port of `_evaluate_direction_change`.
    fn evaluate_direction_change(
        &self,
        condition: &Value,
        current_val: f64,
        value: f64,
        current_indicators: &IndicatorValues,
        previous_indicators: Option<&IndicatorValues>,
        detail: &mut Map<String, Value>,
    ) -> bool {
        let condition_type = op_str(condition, "type").unwrap_or("");
        let operator = op_str(condition, "operator").unwrap_or("");

        let previous_val = previous_indicators
            .and_then(|p| self.get_indicator_value(condition_type, condition, p))
            .or_else(|| {
                self.get_previous_indicator_value(condition_type, condition, current_indicators)
            });
        let Some(previous_val) = previous_val else {
            detail.insert(
                "error".into(),
                Value::String("no previous indicator for direction check".into()),
            );
            return false;
        };
        detail.insert("previous_value".into(), json!(py_round8(previous_val)));

        // value field stores optional minimum % change threshold (0 = any change).
        let min_pct_change = value;
        let result = if previous_val == 0.0 {
            if operator == "increasing" {
                current_val > 0.0
            } else {
                current_val < 0.0
            }
        } else if min_pct_change > 0.0 {
            let pct_change = ((current_val - previous_val) / previous_val.abs()) * 100.0;
            if operator == "increasing" {
                pct_change >= min_pct_change
            } else {
                pct_change <= -min_pct_change
            }
        } else if operator == "increasing" {
            current_val > previous_val
        } else {
            current_val < previous_val
        };
        detail.insert("result".into(), Value::Bool(result));
        result
    }

    /// Port of `_get_indicator_value`.
    pub fn get_indicator_value(
        &self,
        condition_type: &str,
        condition: &Value,
        indicators: &IndicatorValues,
    ) -> Option<f64> {
        let tf = tf_str(condition);
        match condition_type {
            "rsi" => get_num(
                indicators,
                &format!("{tf}_rsi_{}", p(condition, "period", 14)),
            ),
            "macd" => get_num(
                indicators,
                &format!(
                    "{tf}_macd_histogram_{}_{}_{}",
                    p(condition, "fast_period", 12),
                    p(condition, "slow_period", 26),
                    p(condition, "signal_period", 9)
                ),
            ),
            "bb_percent" => {
                let period = p(condition, "period", 20);
                let std_dev = p(condition, "std_dev", 2);
                let price = get_num(indicators, &format!("{tf}_price"))?;
                let upper = get_num(indicators, &format!("{tf}_bb_upper_{period}_{std_dev}"))?;
                let lower = get_num(indicators, &format!("{tf}_bb_lower_{period}_{std_dev}"))?;
                if upper == lower {
                    return Some(50.0);
                }
                Some(((price - lower) / (upper - lower)) * 100.0)
            }
            "ema_cross" => {
                let period = p(condition, "period", 50);
                let op = op_str(condition, "operator");
                if matches!(op, Some("increasing") | Some("decreasing")) {
                    return get_num(indicators, &format!("{tf}_ema_{period}"));
                }
                let price = get_num(indicators, &format!("{tf}_price"))?;
                let ema = get_num(indicators, &format!("{tf}_ema_{period}"))?;
                Some(price - ema)
            }
            "sma_cross" => {
                let period = p(condition, "period", 50);
                let op = op_str(condition, "operator");
                if matches!(op, Some("increasing") | Some("decreasing")) {
                    return get_num(indicators, &format!("{tf}_sma_{period}"));
                }
                let price = get_num(indicators, &format!("{tf}_price"))?;
                let sma = get_num(indicators, &format!("{tf}_sma_{period}"))?;
                Some(price - sma)
            }
            "stochastic" => get_num(
                indicators,
                &format!("{tf}_stoch_k_{}_3", p(condition, "period", 14)),
            ),
            "price_change" => {
                let price = get_num(indicators, &format!("{tf}_price"))?;
                let prev_price = get_num(indicators, &format!("prev_{tf}_price"))?;
                if prev_price == 0.0 {
                    return None;
                }
                Some(((price - prev_price) / prev_price) * 100.0)
            }
            "volume" => get_num(indicators, &format!("{tf}_volume")),
            "volume_rsi" => get_num(
                indicators,
                &format!("{tf}_volume_rsi_{}", p(condition, "period", 14)),
            ),
            "atr" => get_num(
                indicators,
                &format!("{tf}_atr_{}", p(condition, "period", 14)),
            ),
            "efficiency_ratio" => get_num(
                indicators,
                &format!("{tf}_efficiency_ratio_{}", p(condition, "period", 14)),
            ),
            "gap_fill_pct" => get_num(indicators, &format!("{tf}_gap_fill_pct")),
            "vwap" => {
                let op = op_str(condition, "operator");
                if matches!(op, Some("increasing") | Some("decreasing")) {
                    return get_num(indicators, &format!("{tf}_vwap"));
                }
                let price = get_num(indicators, &format!("{tf}_price"))?;
                let vwap = get_num(indicators, &format!("{tf}_vwap"))?;
                Some(price - vwap)
            }
            "ai_buy" | "ai_sell" | "bull_flag" | "vwap_bounce_up" | "vwap_bounce_down"
            | "qfl_crack" | "spread_pct" => get_num(indicators, condition_type),
            _ => None,
        }
    }

    /// Port of `_get_previous_indicator_value` (candle-based `prev_*` keys).
    pub fn get_previous_indicator_value(
        &self,
        condition_type: &str,
        condition: &Value,
        indicators: &IndicatorValues,
    ) -> Option<f64> {
        let tf = tf_str(condition);
        match condition_type {
            "rsi" => get_num(
                indicators,
                &format!("prev_{tf}_rsi_{}", p(condition, "period", 14)),
            ),
            "macd" => get_num(
                indicators,
                &format!(
                    "prev_{tf}_macd_histogram_{}_{}_{}",
                    p(condition, "fast_period", 12),
                    p(condition, "slow_period", 26),
                    p(condition, "signal_period", 9)
                ),
            ),
            "bb_percent" => {
                let period = p(condition, "period", 20);
                let std_dev = p(condition, "std_dev", 2);
                let price = get_num(indicators, &format!("prev_{tf}_price"))?;
                let upper = get_num(
                    indicators,
                    &format!("prev_{tf}_bb_upper_{period}_{std_dev}"),
                )?;
                let lower = get_num(
                    indicators,
                    &format!("prev_{tf}_bb_lower_{period}_{std_dev}"),
                )?;
                if upper == lower {
                    return Some(50.0);
                }
                Some(((price - lower) / (upper - lower)) * 100.0)
            }
            "ema_cross" => {
                let period = p(condition, "period", 50);
                let op = op_str(condition, "operator");
                if matches!(op, Some("increasing") | Some("decreasing")) {
                    return get_num(indicators, &format!("prev_{tf}_ema_{period}"));
                }
                let price = get_num(indicators, &format!("prev_{tf}_price"))?;
                let ema = get_num(indicators, &format!("prev_{tf}_ema_{period}"))?;
                Some(price - ema)
            }
            "sma_cross" => {
                let period = p(condition, "period", 50);
                let op = op_str(condition, "operator");
                if matches!(op, Some("increasing") | Some("decreasing")) {
                    return get_num(indicators, &format!("prev_{tf}_sma_{period}"));
                }
                let price = get_num(indicators, &format!("prev_{tf}_price"))?;
                let sma = get_num(indicators, &format!("prev_{tf}_sma_{period}"))?;
                Some(price - sma)
            }
            "stochastic" => get_num(
                indicators,
                &format!("prev_{tf}_stoch_k_{}_3", p(condition, "period", 14)),
            ),
            "volume" => get_num(indicators, &format!("prev_{tf}_volume")),
            "volume_rsi" => get_num(
                indicators,
                &format!("prev_{tf}_volume_rsi_{}", p(condition, "period", 14)),
            ),
            "atr" => get_num(
                indicators,
                &format!("prev_{tf}_atr_{}", p(condition, "period", 14)),
            ),
            "efficiency_ratio" => get_num(
                indicators,
                &format!("prev_{tf}_efficiency_ratio_{}", p(condition, "period", 14)),
            ),
            "gap_fill_pct" => get_num(indicators, &format!("prev_{tf}_gap_fill_pct")),
            "vwap" => {
                let op = op_str(condition, "operator");
                if matches!(op, Some("increasing") | Some("decreasing")) {
                    return get_num(indicators, &format!("prev_{tf}_vwap"));
                }
                let price = get_num(indicators, &format!("prev_{tf}_price"))?;
                let vwap = get_num(indicators, &format!("prev_{tf}_vwap"))?;
                Some(price - vwap)
            }
            "ai_buy" | "ai_sell" | "bull_flag" | "vwap_bounce_up" | "vwap_bounce_down"
            | "qfl_crack" | "spread_pct" => get_num(indicators, &format!("prev_{condition_type}")),
            _ => None,
        }
    }

    /// Port of `get_required_indicators_from_expression`.
    pub fn get_required_indicators_from_expression(&self, expression: &Value) -> BTreeSet<String> {
        let mut required = BTreeSet::new();
        if is_empty_expr(expression) {
            return required;
        }
        if let Value::Object(o) = expression
            && o.contains_key("groups")
        {
            if let Some(groups) = o.get("groups").and_then(Value::as_array) {
                for group in groups {
                    if let Some(conditions) = group.get("conditions").and_then(Value::as_array) {
                        required.extend(self.get_required_indicators(conditions));
                    }
                }
            }
            return required;
        }
        if let Value::Array(conditions) = expression {
            return self.get_required_indicators(conditions);
        }
        required
    }

    /// Port of `get_required_indicators`.
    pub fn get_required_indicators(&self, conditions: &[Value]) -> BTreeSet<String> {
        let mut required = BTreeSet::new();
        for condition in conditions {
            let condition_type = condition
                .get("type")
                .filter(|v| truthy(v))
                .or_else(|| condition.get("indicator").filter(|v| truthy(v)))
                .and_then(Value::as_str)
                .unwrap_or("");
            let tf = tf_str(condition);
            match condition_type {
                "rsi" => {
                    required.insert(format!("{tf}_rsi_{}", p(condition, "period", 14)));
                }
                "macd" => {
                    required.insert(format!(
                        "{tf}_macd_{}_{}_{}",
                        p(condition, "fast_period", 12),
                        p(condition, "slow_period", 26),
                        p(condition, "signal_period", 9)
                    ));
                }
                "bb_percent" => {
                    let period = p(condition, "period", 20);
                    let std_dev = p(condition, "std_dev", 2);
                    required.insert(format!("{tf}_bb_upper_{period}_{std_dev}"));
                    required.insert(format!("{tf}_bb_lower_{period}_{std_dev}"));
                    required.insert(format!("{tf}_price"));
                }
                "ema_cross" | "ema" => {
                    required.insert(format!("{tf}_ema_{}", p(condition, "period", 50)));
                    required.insert(format!("{tf}_price"));
                }
                "sma_cross" | "sma" => {
                    required.insert(format!("{tf}_sma_{}", p(condition, "period", 50)));
                    required.insert(format!("{tf}_price"));
                }
                "stochastic" => {
                    required.insert(format!("{tf}_stoch_k_{}_3", p(condition, "period", 14)));
                }
                "volume" => {
                    required.insert(format!("{tf}_volume"));
                }
                "volume_rsi" => {
                    required.insert(format!("{tf}_volume_rsi_{}", p(condition, "period", 14)));
                }
                "atr" => {
                    required.insert(format!("{tf}_atr_{}", p(condition, "period", 14)));
                }
                "efficiency_ratio" => {
                    required.insert(format!(
                        "{tf}_efficiency_ratio_{}",
                        p(condition, "period", 14)
                    ));
                }
                "gap_fill_pct" => {
                    required.insert(format!("{tf}_gap_fill_pct"));
                }
                "price_change" => {
                    required.insert(format!("{tf}_price"));
                    required.insert(format!("prev_{tf}_price"));
                }
                "vwap" => {
                    required.insert(format!("{tf}_vwap"));
                    required.insert(format!("{tf}_price"));
                }
                "qfl_crack" => {
                    let base_timeframe = condition
                        .get("base_timeframe")
                        .map_or_else(|| tf.clone(), py_str);
                    required.insert(format!("{base_timeframe}_price"));
                    required.insert(format!("{tf}_price"));
                }
                _ => {}
            }
        }
        required
    }
}

/// Port of `_substitute_crossing_operators`: crossing_below -> less_than,
/// crossing_above -> greater_than, preserving the input shape.
pub fn substitute_crossing_operators(expression: &Value) -> Value {
    let mut expr = expression.clone();
    let substitute = |condition: &mut Value| {
        if let Value::Object(map) = condition {
            let mapped = match map.get("operator").and_then(Value::as_str) {
                Some("crossing_below") => Some(Value::String("less_than".into())),
                Some("crossing_above") => Some(Value::String("greater_than".into())),
                _ => None,
            };
            let new_op =
                mapped.unwrap_or_else(|| map.get("operator").cloned().unwrap_or(Value::Null));
            map.insert("operator".into(), new_op);
        }
    };

    match &mut expr {
        Value::Object(o) if o.contains_key("groups") => {
            if let Some(groups) = o.get_mut("groups").and_then(Value::as_array_mut) {
                for group in groups {
                    if let Some(conditions) =
                        group.get_mut("conditions").and_then(Value::as_array_mut)
                    {
                        for condition in conditions {
                            substitute(condition);
                        }
                    }
                }
            }
        }
        Value::Array(conditions) => {
            for condition in conditions {
                substitute(condition);
            }
        }
        _ => {}
    }
    expr
}
