//! Typed condition framework: port of `backend/app/indicators/conditions.py`
//! (`Condition`, `ConditionGroup`, `ConditionEvaluator`).
//!
//! Python is authoritative (CLAUDE.md rule 13); `tests/golden_conditions.rs`
//! pins every function against `parity/golden/conditions.json`. Operation order
//! and edge cases are mirrored exactly: missing indicators/compare values yield
//! `false`, `EQUAL` uses an absolute `1e-9` epsilon, crossing uses a `1e-7`
//! noise filter plus `previous <= prev_compare` / `previous >= prev_compare`
//! semantics, and `INCREASING`/`DECREASING` treat a zero previous value
//! specially. `evaluate_group` evaluates *every* condition (Python builds the
//! full `results` list, then `all()`/`any()`), so no short-circuit is applied.
//!
//! Indicator values are `f64` (`indicators::Indicators`); Python can store ints
//! in the same dict, but every numeric comparison here is value-equivalent.

use crate::engine::indicators::{Indicators, param};
use serde::Deserialize;
use serde::de::{self, Deserializer};
use serde_json::{Map, Value};

/// Comparison operators for conditions (Python `ComparisonOperator`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComparisonOperator {
    GreaterThan,
    LessThan,
    GreaterEqual,
    LessEqual,
    Equal,
    CrossingAbove,
    CrossingBelow,
    Increasing,
    Decreasing,
}

/// Available indicators for conditions (Python `IndicatorType`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IndicatorType {
    Rsi,
    Macd,
    MacdSignal,
    MacdHistogram,
    Ema,
    Sma,
    Price,
    BollingerUpper,
    BollingerMiddle,
    BollingerLower,
    StochasticK,
    StochasticD,
    Volume,
    VolumeRsi,
    AiBuy,
    AiSell,
    BullFlag,
}

/// Logic operators for combining conditions (Python `LogicOperator`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum LogicOperator {
    #[default]
    And,
    Or,
}

fn default_value_type() -> String {
    "static".into()
}

fn empty_object() -> Value {
    Value::Object(Map::new())
}

/// Reject non-dict params at parse time, matching pydantic's `Dict[str, Any]`.
fn de_object<'de, D>(deserializer: D) -> Result<Value, D::Error>
where
    D: Deserializer<'de>,
{
    let v = Value::deserialize(deserializer)?;
    match v {
        Value::Object(_) => Ok(v),
        _ => Err(de::Error::custom("expected a dict")),
    }
}

/// A single condition to evaluate (Python `Condition`).
#[derive(Debug, Clone, Deserialize)]
pub struct Condition {
    pub indicator: IndicatorType,
    pub operator: ComparisonOperator,
    #[serde(default = "default_value_type")]
    pub value_type: String,
    #[serde(default)]
    pub static_value: Option<f64>,
    #[serde(default)]
    pub compare_indicator: Option<IndicatorType>,
    #[serde(default = "empty_object", deserialize_with = "de_object")]
    pub indicator_params: Value,
    #[serde(default = "empty_object", deserialize_with = "de_object")]
    pub compare_indicator_params: Value,
}

/// A group of conditions with AND/OR logic (Python `ConditionGroup`).
#[derive(Debug, Clone, Deserialize)]
pub struct ConditionGroup {
    #[serde(default)]
    pub logic: LogicOperator,
    #[serde(default)]
    pub conditions: Vec<Condition>,
    #[serde(default)]
    pub sub_groups: Vec<ConditionGroup>,
}

/// Evaluates conditions against market data (Python `ConditionEvaluator`).
///
/// Python's constructor takes an `indicator_calculator` it never calls; the
/// Rust port keeps the stateless surface instead.
#[derive(Debug, Default)]
pub struct ConditionEvaluator;

impl ConditionEvaluator {
    pub fn new() -> Self {
        ConditionEvaluator
    }

    /// Extract indicator value from an indicator dict (port of `_get_indicator_value`).
    pub fn get_indicator_value(
        &self,
        indicator_type: IndicatorType,
        params: &Value,
        indicators: &Indicators,
    ) -> Option<f64> {
        use IndicatorType::*;
        let get = |key: &str| indicators.get(key).copied().flatten();
        match indicator_type {
            Price => get("price"),
            Rsi => get(&format!("rsi_{}", param(params, "period", 14))),
            Macd => get(&format!(
                "macd_{}_{}_{}",
                param(params, "fast_period", 12),
                param(params, "slow_period", 26),
                param(params, "signal_period", 9)
            )),
            MacdSignal => get(&format!(
                "macd_signal_{}_{}_{}",
                param(params, "fast_period", 12),
                param(params, "slow_period", 26),
                param(params, "signal_period", 9)
            )),
            MacdHistogram => get(&format!(
                "macd_histogram_{}_{}_{}",
                param(params, "fast_period", 12),
                param(params, "slow_period", 26),
                param(params, "signal_period", 9)
            )),
            Sma => get(&format!("sma_{}", param(params, "period", 20))),
            Ema => get(&format!("ema_{}", param(params, "period", 20))),
            BollingerUpper => get(&format!(
                "bb_upper_{}_{}",
                param(params, "period", 20),
                param(params, "std_dev", 2)
            )),
            BollingerMiddle => get(&format!(
                "bb_middle_{}_{}",
                param(params, "period", 20),
                param(params, "std_dev", 2)
            )),
            BollingerLower => get(&format!(
                "bb_lower_{}_{}",
                param(params, "period", 20),
                param(params, "std_dev", 2)
            )),
            StochasticK => get(&format!(
                "stoch_k_{}_{}",
                param(params, "k_period", 14),
                param(params, "d_period", 3)
            )),
            StochasticD => get(&format!(
                "stoch_d_{}_{}",
                param(params, "k_period", 14),
                param(params, "d_period", 3)
            )),
            Volume => get("volume"),
            VolumeRsi => get(&format!("volume_rsi_{}", param(params, "period", 14))),
            AiBuy => get("ai_buy"),
            AiSell => get("ai_sell"),
            BullFlag => get("bull_flag"),
        }
    }

    /// Evaluate a single condition (port of `evaluate_condition`).
    pub fn evaluate_condition(
        &self,
        condition: &Condition,
        current_indicators: &Indicators,
        previous_indicators: Option<&Indicators>,
    ) -> bool {
        use ComparisonOperator::*;
        let Some(current_value) = self.get_indicator_value(
            condition.indicator,
            &condition.indicator_params,
            current_indicators,
        ) else {
            return false;
        };

        let compare_value = if condition.value_type == "static" {
            condition.static_value
        } else {
            condition.compare_indicator.and_then(|ci| {
                self.get_indicator_value(
                    ci,
                    &condition.compare_indicator_params,
                    current_indicators,
                )
            })
        };
        let Some(compare_value) = compare_value else {
            return false;
        };

        if matches!(condition.operator, Increasing | Decreasing) {
            let Some(previous) = previous_indicators else {
                return false;
            };
            let Some(previous_value) = self.get_indicator_value(
                condition.indicator,
                &condition.indicator_params,
                previous,
            ) else {
                return false;
            };

            // static_value stores minimum % change threshold (0 = any change).
            let min_pct_change = condition.static_value.unwrap_or(0.0);
            if previous_value == 0.0 {
                return if condition.operator == Increasing {
                    current_value > 0.0
                } else {
                    current_value < 0.0
                };
            }
            let pct_change = ((current_value - previous_value) / previous_value.abs()) * 100.0;
            return if condition.operator == Increasing {
                if min_pct_change > 0.0 {
                    pct_change >= min_pct_change
                } else {
                    current_value > previous_value
                }
            } else if min_pct_change > 0.0 {
                pct_change <= -min_pct_change
            } else {
                current_value < previous_value
            };
        }

        if matches!(condition.operator, CrossingAbove | CrossingBelow) {
            let Some(previous) = previous_indicators else {
                return false;
            };
            let Some(previous_value) = self.get_indicator_value(
                condition.indicator,
                &condition.indicator_params,
                previous,
            ) else {
                return false;
            };

            let previous_compare = if condition.value_type == "indicator" {
                match condition.compare_indicator.and_then(|ci| {
                    self.get_indicator_value(ci, &condition.compare_indicator_params, previous)
                }) {
                    Some(v) => v,
                    None => return false,
                }
            } else {
                compare_value
            };

            let crossing_epsilon = 1e-7;
            let prev_meaningful = (previous_value - previous_compare).abs() > crossing_epsilon;
            let curr_meaningful = (current_value - compare_value).abs() > crossing_epsilon;
            if !prev_meaningful && !curr_meaningful {
                return false;
            }

            if condition.operator == CrossingAbove {
                return previous_value <= previous_compare && current_value > compare_value;
            }
            if condition.operator == CrossingBelow {
                return previous_value >= previous_compare && current_value < compare_value;
            }
        }

        match condition.operator {
            GreaterThan => current_value > compare_value,
            LessThan => current_value < compare_value,
            GreaterEqual => current_value >= compare_value,
            LessEqual => current_value <= compare_value,
            Equal => (current_value - compare_value).abs() < 1e-9,
            _ => false,
        }
    }

    /// Evaluate a condition group with AND/OR logic (port of `evaluate_group`).
    ///
    /// Every condition and sub-group is evaluated (no short-circuit), exactly as
    /// Python builds the whole `results` list before combining it.
    pub fn evaluate_group(
        &self,
        group: &ConditionGroup,
        current_indicators: &Indicators,
        previous_indicators: Option<&Indicators>,
    ) -> bool {
        let mut results: Vec<bool> = Vec::new();
        for condition in &group.conditions {
            results.push(self.evaluate_condition(
                condition,
                current_indicators,
                previous_indicators,
            ));
        }
        for sub_group in &group.sub_groups {
            results.push(self.evaluate_group(sub_group, current_indicators, previous_indicators));
        }
        if results.is_empty() {
            return false;
        }
        if group.logic == LogicOperator::And {
            results.iter().all(|&r| r)
        } else {
            results.iter().any(|&r| r)
        }
    }
}
