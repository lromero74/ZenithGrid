//! plain data structs (`Trade`, `Position`) and the resolved `DecisionConfig`
//! the decision functions read.

use serde_json::{Map, Value, json};

use crate::engine::condition_mirror::mirror_condition_group;
use crate::engine::phase_conditions::IndicatorValues;
use crate::engine::pyconfig::{PyResult, TypeError, truthy};
use crate::engine::strategy_helpers::{
    AggregateNeeds, flatten_conditions, needs_aggregate_indicators,
};
use crate::engine::strategy_params::indicator_params;

#[derive(Debug, Clone, Default)]
pub struct Trade {
    /// `t.side` — read directly by `entry_trades_for_position`.
    pub side: Option<String>,
    /// `t.timestamp` — used as the sort key (`t.timestamp if t.timestamp else 0`).
    pub timestamp: Option<f64>,
    /// `t.price` — the entry reference price.
    pub price: Option<f64>,
    /// `t.quote_amount` — via `float(...)`, so a numeric string parses too.
    pub quote_amount: Option<Value>,
    /// `t.dca_levels` — via `int(getattr(t, "dca_levels", 1) or 1)`.
    pub dca_levels: Option<Value>,
}

impl Trade {
    fn from_json(v: &Value) -> PyResult<Trade> {
        let obj = v
            .as_object()
            .ok_or_else(|| TypeError("trade is not a mapping".into()))?;
        Ok(Trade {
            side: obj.get("side").and_then(Value::as_str).map(str::to_string),
            timestamp: opt_f64(obj, "timestamp")?,
            price: opt_f64(obj, "price")?,
            quote_amount: obj.get("quote_amount").cloned(),
            dca_levels: obj.get("dca_levels").cloned(),
        })
    }
}

/// A position, as the decision methods read it. Attribute *presence* is only
/// tracked for the two Python `hasattr` writes (`previous_indicators`,
/// `trailing_tp_active`); for everything else absent and present-`null`
/// collapse, exactly as the Python checks do.
#[derive(Debug, Clone, Default)]
pub struct Position {
    pub id: Option<Value>,
    pub product_id: Option<Value>,
    pub direction: Option<String>,
    pub average_buy_price: Option<f64>,
    pub short_average_sell_price: Option<f64>,
    pub total_quote_spent: Option<f64>,
    pub total_base_acquired: Option<f64>,
    pub short_total_sold_quote: Option<f64>,
    pub short_total_sold_base: Option<f64>,
    pub entry_fees_quote: Option<f64>,
    /// Lifetime close-side fields read by `sell_bookkeeping._accumulate_close_totals`.
    pub exit_fees_quote: Option<f64>,
    pub total_quote_received: Option<f64>,
    pub profit_quote: Option<f64>,
    pub max_quote_allowed: Option<f64>,
    pub entry_stop_loss: Option<f64>,
    pub entry_take_profit_target: Option<f64>,
    pub trailing_stop_loss_price: Option<f64>,
    pub trailing_tp_active: Option<bool>,
    pub has_trailing_tp_active: bool,
    pub highest_price_since_tp: Option<f64>,
    pub highest_price_since_entry: Option<f64>,
    pub tp_condition_armed: bool,
    pub previous_indicators: Option<Map<String, Value>>,
    pub has_previous_indicators: bool,
    /// epoch seconds; `None` = absent or `None`.
    pub opened_at: Option<f64>,
    pub safety_order_plan: Option<Value>,
    pub trades: Vec<Trade>,
}

fn opt_f64(obj: &Map<String, Value>, key: &str) -> PyResult<Option<f64>> {
    match obj.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(n)) => Ok(n.as_f64()),
        Some(other) => Err(TypeError(format!("{key} is not a number: {other}"))),
    }
}

impl Position {
    /// Decode the fixture's plain-data position spec. `absent` lists the
    /// attributes a stand-in object deliberately does not carry.
    pub fn from_json(v: &Value) -> PyResult<Position> {
        let obj = v
            .as_object()
            .ok_or_else(|| TypeError("position is not a mapping".into()))?;
        let absent: Vec<String> = obj
            .get("absent")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .filter_map(Value::as_str)
                    .map(str::to_string)
                    .collect()
            })
            .unwrap_or_default();
        let has = |key: &str| !absent.iter().any(|a| a == key);
        let trades = match obj.get("trades") {
            None | Some(Value::Null) => Vec::new(),
            Some(Value::Array(items)) => items
                .iter()
                .map(Trade::from_json)
                .collect::<PyResult<Vec<_>>>()?,
            Some(other) => return Err(TypeError(format!("trades is not a list: {other}"))),
        };
        let previous_indicators = match obj.get("previous_indicators") {
            Some(Value::Object(m)) => Some(m.clone()),
            _ => None,
        };
        Ok(Position {
            id: obj.get("id").cloned(),
            product_id: obj.get("product_id").cloned(),
            direction: obj
                .get("direction")
                .and_then(Value::as_str)
                .map(str::to_string),
            average_buy_price: opt_f64(obj, "average_buy_price")?,
            short_average_sell_price: opt_f64(obj, "short_average_sell_price")?,
            total_quote_spent: opt_f64(obj, "total_quote_spent")?,
            total_base_acquired: opt_f64(obj, "total_base_acquired")?,
            short_total_sold_quote: opt_f64(obj, "short_total_sold_quote")?,
            short_total_sold_base: opt_f64(obj, "short_total_sold_base")?,
            entry_fees_quote: opt_f64(obj, "entry_fees_quote")?,
            exit_fees_quote: opt_f64(obj, "exit_fees_quote")?,
            total_quote_received: opt_f64(obj, "total_quote_received")?,
            profit_quote: opt_f64(obj, "profit_quote")?,
            max_quote_allowed: opt_f64(obj, "max_quote_allowed")?,
            entry_stop_loss: opt_f64(obj, "entry_stop_loss")?,
            entry_take_profit_target: opt_f64(obj, "entry_take_profit_target")?,
            trailing_stop_loss_price: opt_f64(obj, "trailing_stop_loss_price")?,
            trailing_tp_active: obj.get("trailing_tp_active").and_then(Value::as_bool),
            has_trailing_tp_active: has("trailing_tp_active"),
            highest_price_since_tp: opt_f64(obj, "highest_price_since_tp")?,
            highest_price_since_entry: opt_f64(obj, "highest_price_since_entry")?,
            tp_condition_armed: obj
                .get("tp_condition_armed")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            previous_indicators,
            has_previous_indicators: has("previous_indicators"),
            opened_at: opt_f64(obj, "opened_at")?,
            safety_order_plan: obj
                .get("safety_order_plan")
                .cloned()
                .filter(|v| !v.is_null()),
            trades,
        })
    }
}

/// `getattr(position, "direction", "long")`.
pub(super) fn direction_of(position: &Position) -> String {
    position
        .direction
        .clone()
        .unwrap_or_else(|| "long".to_string())
}

/// The strategy's resolved config + condition expressions (port of
/// `validate_config`), the state `analyze_signal`/`should_*` read.
#[derive(Debug, Clone)]
pub struct DecisionConfig {
    pub config: Map<String, Value>,
    pub base_order_conditions: Value,
    /// The raw config value (`None` stays `Null`, like Python's `get`).
    pub base_order_logic: Value,
    pub safety_order_conditions: Value,
    pub safety_order_logic: Value,
    pub take_profit_conditions: Value,
    pub take_profit_logic: Value,
    pub previous_indicators: Option<IndicatorValues>,
}

fn logic_of(config: &Map<String, Value>, key: &str) -> Value {
    config.get(key).cloned().unwrap_or_else(|| json!("and"))
}

/// The `logic` argument the evaluator takes: Python compares `logic == "and"`,
/// so any non-string (or non-"and") value combines with `any` (or).
pub(super) fn logic_arg(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}

impl DecisionConfig {
    /// Port of `IndicatorBasedStrategy.validate_config` (minus the evaluator
    /// constructions, which hold no state this port reads).
    pub fn from_config(raw: &Map<String, Value>) -> PyResult<DecisionConfig> {
        let mut config = raw.clone();
        for param in indicator_params() {
            if !config.contains_key(param.name) {
                config.insert(param.name.to_string(), param.default);
            }
        }
        let pick = |key: &str| config.get(key).cloned().unwrap_or_else(|| json!([]));
        let cfg = DecisionConfig {
            base_order_conditions: pick("base_order_conditions"),
            base_order_logic: logic_of(&config, "base_order_logic"),
            safety_order_conditions: pick("safety_order_conditions"),
            safety_order_logic: logic_of(&config, "safety_order_logic"),
            take_profit_conditions: pick("take_profit_conditions"),
            take_profit_logic: logic_of(&config, "take_profit_logic"),
            previous_indicators: None,
            config,
        };
        // `_needs_cache`, exercised through validate_config's golden section.
        let base_short = cfg.conditions_for_direction("base_order", "short")?;
        let tp_short = cfg.conditions_for_direction("take_profit", "short")?;
        let mut base = flatten_conditions(&cfg.base_order_conditions)?;
        base.extend(flatten_conditions(&base_short)?);
        let tp = {
            let mut v = flatten_conditions(&cfg.take_profit_conditions)?;
            v.extend(flatten_conditions(&tp_short)?);
            v
        };
        let _ = needs_aggregate_indicators(
            &Value::Array(base),
            &cfg.safety_order_conditions,
            &Value::Array(tp),
        )?;
        Ok(cfg)
    }

    pub fn needs(&self) -> PyResult<AggregateNeeds> {
        let base_short = self.conditions_for_direction("base_order", "short")?;
        let tp_short = self.conditions_for_direction("take_profit", "short")?;
        let mut base = flatten_conditions(&self.base_order_conditions)?;
        base.extend(flatten_conditions(&base_short)?);
        let mut tp = flatten_conditions(&self.take_profit_conditions)?;
        tp.extend(flatten_conditions(&tp_short)?);
        needs_aggregate_indicators(
            &Value::Array(base),
            &self.safety_order_conditions,
            &Value::Array(tp),
        )
    }

    pub(super) fn truthy_cfg(&self, key: &str, default: bool) -> bool {
        self.config.get(key).map(truthy).unwrap_or(default)
    }

    /// Port of `_conditions_for_direction`.
    pub fn conditions_for_direction(&self, phase: &str, direction: &str) -> PyResult<Value> {
        let expression = match phase {
            "base_order" => &self.base_order_conditions,
            "safety_order" => &self.safety_order_conditions,
            "take_profit" => &self.take_profit_conditions,
            other => return Err(TypeError(format!("unknown phase {other}"))),
        };
        if direction != "short" || !self.truthy_cfg("enable_bidirectional", false) {
            return Ok(expression.clone());
        }
        if flatten_conditions(expression)?
            .iter()
            .any(|c| c.get("direction").is_some_and(truthy))
        {
            return Ok(expression.clone());
        }
        if phase == "safety_order" {
            return Ok(expression.clone());
        }
        if self.truthy_cfg("auto_mirror_conditions", true) {
            return mirror_condition_group(expression);
        }
        Ok(self
            .config
            .get(&format!("short_{phase}_conditions"))
            .cloned()
            .unwrap_or_else(|| json!([])))
    }
}
