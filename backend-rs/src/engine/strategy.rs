//! Port of the DECISION logic of `app/strategies/indicator_based.py`
//! (`IndicatorBasedStrategy`), as pure functions over plain data.
//!
//! Python is authoritative (CLAUDE.md rule 13); every function here is pinned
//! bit-for-bit by `tests/golden_strategy_decisions.rs` against
//! `parity/golden/strategy_decisions.json` (generated from the real Python
//! methods). Formulas are reused from the other engine modules — sizing
//! (`calculate_base_order_size`, `calculate_safety_order_size`,
//! `effective_max_safety_orders`), spacing (`calculate_safety_order_price`),
//! the phase evaluator, condition mirroring and the pnl fee math — never
//! re-derived here.
//!
//! Positions/trades/balances/indicator values are passed in as data structs: no
//! DB, no exchange, no async, no logging side effects. The IO the Python code
//! needs becomes an explicit input:
//!   * `utcnow()` (speculative max-hold) -> `now_epoch` seconds; the Python call
//!     site is `IndicatorBasedStrategy._check_speculative_max_hold`, which does
//!     `(utcnow() - position.opened_at).total_seconds()`.
//!   * AI opinions / Fear&Greed / DB lookups never reach these methods: they are
//!     already folded into `current_indicators` (or `signal_data`) by
//!     `analyze_signal`, so they arrive as plain indicator values.
//!
//! Faithfulness notes (documented divergences, none reachable from the golden):
//!   * `hasattr` on `previous_indicators` / `trailing_tp_active` is modelled with
//!     explicit `has_*` flags; a *present* `null` is treated as absent for the
//!     `highest_price_since_tp` direct read (Python would raise AttributeError).
//!   * `signal_data["entry_signals"]` being a non-mapping returns `false` rather
//!     than raising.

use std::cmp::Ordering;

use serde_json::{Map, Value, json};

use super::condition_mirror::mirror_condition_group;
use super::indicators::py_str;
use super::phase_conditions::{IndicatorValues, PhaseConditionEvaluator};
use super::pnl::{
    DEFAULT_TAKER_FEE_RATE, fee_adjusted_tp_floor, position_exit_fee_rate, resolve_take_profit_mode,
};
use super::pyconfig::{Num, PyConfig, PyResult, TypeError, as_num, py_float, py_int, truthy};
use super::sizing::{
    calculate_base_order_size, calculate_safety_order_size, effective_max_safety_orders,
};
use super::spacing::calculate_safety_order_price;
use super::strategy_helpers::{AggregateNeeds, flatten_conditions, needs_aggregate_indicators};
use super::strategy_params::indicator_params;

// =========================================================================
// plain data structs
// =========================================================================

/// One position entry trade (buy that adds to a long, sell that adds to a short).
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
fn direction_of(position: &Position) -> String {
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
fn logic_arg(v: &Value) -> &str {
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

    fn truthy_cfg(&self, key: &str, default: bool) -> bool {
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

// =========================================================================
// safety-order counting helpers (safety_order_calculator.py)
// =========================================================================

/// Port of `safety_order_calculator.entry_trades_for_position`: trades that ADD
/// to the position for its direction (buys for a long, sells for a short).
pub fn entry_trades_for_position(position: &Position) -> Vec<&Trade> {
    let entry_side = if position.direction.as_deref() == Some("short") {
        "sell"
    } else {
        "buy"
    };
    position
        .trades
        .iter()
        .filter(|t| t.side.as_deref() == Some(entry_side))
        .collect()
}

/// Port of `safety_order_calculator.count_deployed_safety_orders`: sums each
/// trade's `dca_levels` (a cascade fills several levels in one trade) and
/// subtracts the one base order.
pub fn count_deployed_safety_orders(entry_trades: &[&Trade]) -> PyResult<i64> {
    let mut total = 0i64;
    for trade in entry_trades {
        let levels = match trade.dca_levels.clone().filter(truthy) {
            None => 1,
            Some(v) => py_int(&v)?,
        };
        total += levels;
    }
    Ok((total - 1).max(0))
}

// =========================================================================
// analyze_signal helpers
// =========================================================================

/// Port of `_get_dca_reference_price`. `None` mirrors Python returning `None`
/// (which the caller then fails on); it is not itself an error.
pub fn dca_reference_price(
    cfg: &DecisionConfig,
    position: &Position,
    entry_trades: &[&Trade],
) -> PyResult<Option<f64>> {
    let dca_reference = match cfg.config.get("dca_target_reference") {
        None => "average_price".to_string(),
        Some(Value::String(s)) => s.clone(),
        Some(_) => String::new(),
    };
    let mut sorted: Vec<&Trade> = entry_trades.to_vec();
    sorted.sort_by(|a, b| {
        let ka = a.timestamp.unwrap_or(0.0);
        let kb = b.timestamp.unwrap_or(0.0);
        ka.partial_cmp(&kb).unwrap_or(Ordering::Equal)
    });

    let is_short = position.direction.as_deref() == Some("short");
    let avg_entry = if is_short {
        match position.short_average_sell_price.filter(|v| *v != 0.0) {
            Some(v) => Some(v),
            None => Some(sorted.first().and_then(|t| t.price).unwrap_or(0.0)),
        }
    } else {
        position.average_buy_price
    };

    let first_price = || sorted.first().and_then(|t| t.price).filter(|v| *v != 0.0);
    let last_price = || sorted.last().and_then(|t| t.price).filter(|v| *v != 0.0);
    Ok(if dca_reference == "base_order" && !sorted.is_empty() {
        first_price().or(avg_entry)
    } else if dca_reference == "last_buy" && !sorted.is_empty() {
        last_price().or(avg_entry)
    } else {
        avg_entry
    })
}

/// Port of `_evaluate_dca_price_condition`: appends the `price_drop` detail and
/// returns `indicator_signal AND price_drop_met`.
pub fn evaluate_dca_price_condition(
    cfg: &DecisionConfig,
    position: &Position,
    current_price: f64,
    indicator_signal: bool,
    safety_order_details: &mut Vec<Value>,
) -> PyResult<bool> {
    let entry_trades = entry_trades_for_position(position);
    let count = count_deployed_safety_orders(&entry_trades)?;
    let next_order = count + 1;
    let reference = dca_reference_price(cfg, position, &entry_trades)?
        .ok_or_else(|| TypeError("dca reference price is not a number".into()))?;
    let direction = direction_of(position);
    let trigger_price = calculate_safety_order_price(
        &cfg.config,
        reference,
        next_order,
        &direction,
        position.safety_order_plan.as_ref(),
    )?;
    let price_drop_met = if direction == "long" {
        current_price <= trigger_price
    } else {
        current_price >= trigger_price
    };
    safety_order_details.push(json!({
        "type": "price_drop",
        "timeframe": "required",
        "operator": "less_equal",
        "threshold": trigger_price,
        "actual_value": current_price,
        "result": price_drop_met,
    }));
    Ok(indicator_signal && price_drop_met)
}

/// The six phase signals + captured details.
#[derive(Debug, Clone, Default)]
pub struct PhaseSignals {
    pub base_order_signal: bool,
    pub base_order_details: Vec<Value>,
    pub safety_order_signal: bool,
    pub safety_order_details: Vec<Value>,
    pub take_profit_signal: bool,
    pub take_profit_details: Vec<Value>,
}

/// Port of `_evaluate_phase_conditions`.
pub fn evaluate_phase_conditions(
    cfg: &DecisionConfig,
    current_indicators: &IndicatorValues,
    current_price: f64,
    mut position: Option<&mut Position>,
    direction: Option<&str>,
) -> PyResult<PhaseSignals> {
    let direction = direction
        .filter(|d| !d.is_empty())
        .or_else(|| {
            position
                .as_ref()
                .and_then(|p| p.direction.as_deref())
                .filter(|d| !d.is_empty())
        })
        .unwrap_or("long")
        .to_string();
    let evaluator = PhaseConditionEvaluator::new(Some(direction.clone()));
    let base_conditions = cfg.conditions_for_direction("base_order", &direction)?;
    let safety_conditions = cfg.conditions_for_direction("safety_order", &direction)?;
    let tp_conditions = cfg.conditions_for_direction("take_profit", &direction)?;

    let short_base = cfg
        .config
        .get("short_base_order_conditions")
        .cloned()
        .unwrap_or_else(|| json!([]));
    let mut out = PhaseSignals {
        base_order_signal: cfg.truthy_cfg("enable_bidirectional", false)
            && !truthy(&cfg.base_order_conditions)
            && !truthy(&short_base),
        ..Default::default()
    };
    if truthy(&base_conditions) {
        let (signal, details) = evaluator.evaluate_expression(
            &base_conditions,
            current_indicators,
            cfg.previous_indicators.as_ref(),
            logic_arg(&cfg.base_order_logic),
            true,
        );
        out.base_order_signal = signal;
        out.base_order_details = details;
    }

    if truthy(&safety_conditions) {
        let (indicator_signal, indicator_details) = evaluator.evaluate_expression(
            &safety_conditions,
            current_indicators,
            cfg.previous_indicators.as_ref(),
            logic_arg(&cfg.safety_order_logic),
            true,
        );
        out.safety_order_details = indicator_details;
        out.safety_order_signal = match position.as_deref() {
            Some(p) => evaluate_dca_price_condition(
                cfg,
                p,
                current_price,
                indicator_signal,
                &mut out.safety_order_details,
            )?,
            // No position means DCA not applicable.
            None => indicator_signal,
        };
    }

    if truthy(&tp_conditions) {
        let (signal, details) = evaluator.evaluate_expression(
            &tp_conditions,
            current_indicators,
            cfg.previous_indicators.as_ref(),
            logic_arg(&cfg.take_profit_logic),
            true,
        );
        out.take_profit_signal = signal;
        out.take_profit_details = details;
    }

    // Armed TP: a prior crossing armed the position; drop the crossing
    // requirement and only require the indicator to stay on the same side.
    let armed = position.as_ref().is_some_and(|p| p.tp_condition_armed);
    if !out.take_profit_signal && armed && truthy(&tp_conditions) {
        let (armed_signal, armed_details) = evaluator.evaluate_expression_as_state(
            &tp_conditions,
            current_indicators,
            true,
            logic_arg(&cfg.take_profit_logic),
        );
        if armed_signal {
            out.take_profit_signal = true;
            out.take_profit_details = armed_details;
        } else if let Some(p) = position.as_mut() {
            p.tp_condition_armed = false;
        }
    }
    Ok(out)
}

fn indicators_to_value(m: &IndicatorValues) -> Value {
    let mut out = Map::new();
    for (k, v) in m {
        out.insert(k.clone(), v.clone());
    }
    Value::Object(out)
}

/// Port of `_build_signal_response`: stores the indicators as previous and
/// builds the response dict.
pub fn build_signal_response(
    cfg: &mut DecisionConfig,
    current_indicators: &IndicatorValues,
    current_price: f64,
    position: Option<&mut Position>,
    signals: &PhaseSignals,
) -> Value {
    cfg.previous_indicators = Some(current_indicators.clone());
    if let Some(p) = position
        && p.has_previous_indicators
    {
        let mut copy = Map::new();
        for (k, v) in current_indicators {
            copy.insert(k.clone(), v.clone());
        }
        p.previous_indicators = Some(copy);
    }
    json!({
        "signal_type": "indicator_based_check",
        "base_order_signal": signals.base_order_signal,
        "safety_order_signal": signals.safety_order_signal,
        "take_profit_signal": signals.take_profit_signal,
        "indicators": indicators_to_value(current_indicators),
        "price": current_price,
        "condition_details": {
            "base_order": signals.base_order_details,
            "safety_order": signals.safety_order_details,
            "take_profit": signals.take_profit_details,
        },
    })
}

// =========================================================================
// should_buy helpers
// =========================================================================

/// Port of `_check_entry_conditions`.
pub fn check_entry_conditions(
    cfg: &DecisionConfig,
    signal_data: &Map<String, Value>,
    direction: &str,
) -> bool {
    let short_base = cfg
        .config
        .get("short_base_order_conditions")
        .cloned()
        .unwrap_or_else(|| json!([]));
    if !truthy(&cfg.base_order_conditions) && !truthy(&short_base) {
        return true;
    }
    if cfg.truthy_cfg("enable_bidirectional", false) {
        return match signal_data.get("entry_signals") {
            Some(Value::Object(es)) => es.get(direction).is_some_and(truthy),
            _ => false,
        };
    }
    let base_order_signal = signal_data.get("base_order_signal").is_some_and(truthy);
    if !truthy(&cfg.base_order_conditions) {
        return true;
    }
    base_order_signal
}

/// Port of `_calculate_bidirectional_order_amount`.
pub fn calculate_bidirectional_order_amount(
    cfg: &DecisionConfig,
    direction: &str,
    balance: f64,
    inputs: &Map<String, Value>,
) -> PyResult<f64> {
    let get = |key: &str| inputs.get(key);
    let btc = get("aggregate_btc_value")
        .cloned()
        .unwrap_or_else(|| json!(0));
    let usd = get("aggregate_usd_value")
        .cloned()
        .unwrap_or_else(|| json!(0));
    let aggregate_value = if truthy(&btc) { btc } else { usd };
    let c = PyConfig(&cfg.config);
    let aggregate = as_num(&aggregate_value, "aggregate_value")?.f();
    if aggregate <= 0.0 {
        return calculate_base_order_size(&c, balance);
    }
    let bot_budget_pct = c.num("budget_percentage", Num::Float(10.0))?.f();
    let bot_total_budget = aggregate * (bot_budget_pct / 100.0);
    let long_pct = c.num("long_budget_percentage", Num::Float(50.0))?.f();
    let short_pct = c.num("short_budget_percentage", Num::Float(50.0))?.f();
    let mut per_position_budget = if direction == "long" {
        bot_total_budget * (long_pct / 100.0)
    } else {
        bot_total_budget * (short_pct / 100.0)
    };

    let soft_on = match get("soft_ceiling_enabled") {
        Some(v) => truthy(v),
        None => c.truthy_or("enable_soft_ceiling", false),
    };
    let max_concurrent = || -> PyResult<f64> {
        let n = c.num("max_concurrent_deals", Num::Int(1))?.f();
        Ok(n.max(1.0))
    };
    let deal_divisor = if soft_on {
        match get("effective_max_deals") {
            Some(v) if !v.is_null() && as_num(v, "effective_max_deals")?.f() > 0.0 => {
                as_num(v, "effective_max_deals")?.f()
            }
            _ => max_concurrent()?,
        }
    } else {
        max_concurrent()?
    };
    if deal_divisor > 1.0 {
        per_position_budget /= deal_divisor;
    }
    calculate_base_order_size(&c, per_position_budget)
}

/// Port of `_check_base_order_conditions`.
pub fn check_base_order_conditions(
    cfg: &DecisionConfig,
    signal_data: &mut Map<String, Value>,
    balance: f64,
    inputs: &Map<String, Value>,
) -> PyResult<(bool, f64, String)> {
    let quote_label = match inputs.get("quote_currency").filter(|v| truthy(v)) {
        Some(v) => py_str(v),
        None => match cfg.config.get("quote_currency").filter(|v| truthy(v)) {
            Some(v) => py_str(v),
            None => "BTC".to_string(),
        },
    };
    let budget_note = inputs.get("budget_note").cloned().unwrap_or(Value::Null);
    let budget_suffix = if truthy(&budget_note) {
        format!(" — {}", py_str(&budget_note))
    } else {
        String::new()
    };

    if cfg.truthy_cfg("enable_bidirectional", false) {
        let long_signal = check_entry_conditions(cfg, signal_data, "long");
        let short_signal = check_entry_conditions(cfg, signal_data, "short");
        if long_signal && short_signal && cfg.truthy_cfg("enable_neutral_zone", true) {
            return Ok((
                false,
                0.0,
                "Neutral zone - both signals active, waiting for clear direction".to_string(),
            ));
        }
        let direction = if long_signal {
            "long"
        } else if short_signal {
            "short"
        } else {
            return Ok((
                false,
                0.0,
                "No entry signal (bidirectional mode)".to_string(),
            ));
        };
        let amount = calculate_bidirectional_order_amount(cfg, direction, balance, inputs)?;
        if amount <= 0.0 {
            return Ok((
                false,
                0.0,
                format!(
                    "Calculated {direction} entry amount is invalid ({amount:.8} {quote_label})"
                ),
            ));
        }
        if amount > balance {
            return Ok((
                false,
                0.0,
                format!(
                    "Insufficient balance for {direction} entry \
(need {amount:.8} {quote_label}, have {balance:.8} {quote_label}){budget_suffix}"
                ),
            ));
        }
        signal_data.insert("direction".into(), Value::String(direction.to_string()));
        return Ok((
            true,
            amount,
            format!(
                "{} entry (conditions met): {amount:.8}",
                direction.to_uppercase()
            ),
        ));
    }

    let base_order_signal = signal_data.get("base_order_signal").is_some_and(truthy);
    if !base_order_signal && truthy(&cfg.base_order_conditions) {
        return Ok((false, 0.0, "Base order conditions not met".to_string()));
    }
    let amount = calculate_base_order_size(&PyConfig(&cfg.config), balance)?;
    if amount <= 0.0 {
        return Ok((
            false,
            0.0,
            format!("Calculated base order amount is invalid ({amount:.8} {quote_label})"),
        ));
    }
    if amount > balance {
        return Ok((
            false,
            0.0,
            format!(
                "Insufficient balance for base order \
(need {amount:.8} {quote_label}, have {balance:.8} {quote_label}){budget_suffix}"
            ),
        ));
    }
    Ok((
        true,
        amount,
        format!("Base order (conditions met): {amount:.8}"),
    ))
}

// =========================================================================
// should_buy helper: DCA
// =========================================================================

/// Port of `IndicatorOrderSizingMixin._recorded_base_order_size`.
fn recorded_base_order_size(position: &Position) -> f64 {
    let entry_trades = entry_trades_for_position(position);
    if entry_trades.is_empty() {
        return 0.0;
    }
    // `min(..., key=lambda t: t.timestamp)`: a None timestamp raises TypeError in
    // Python, which falls back to the first trade.
    let first = if entry_trades.iter().all(|t| t.timestamp.is_some()) {
        entry_trades
            .iter()
            .min_by(|a, b| {
                a.timestamp
                    .partial_cmp(&b.timestamp)
                    .unwrap_or(Ordering::Equal)
            })
            .copied()
            .unwrap()
    } else {
        entry_trades[0]
    };
    // `float(getattr(first, "quote_amount", None))` inside a try/except: any
    // failure falls back to 0.0.
    if let Some(q) = first.quote_amount.as_ref().and_then(|v| py_float(v).ok())
        && q > 0.0
    {
        return q;
    }
    0.0
}

/// Port of `IndicatorOrderSizingMixin._manual_base_order_size`.
fn manual_base_order_size(position: &Position, safety_orders_count: i64) -> PyResult<f64> {
    let recorded = recorded_base_order_size(position);
    if recorded > 0.0 {
        return Ok(recorded);
    }
    let spent = position
        .total_quote_spent
        .ok_or_else(|| TypeError("total_quote_spent is not a number".into()))?;
    Ok(spent / (1 + safety_orders_count) as f64)
}

/// Port of `IndicatorOrderSizingMixin._calculate_safety_order_amount`.
fn calculate_safety_order_amount(
    cfg: &DecisionConfig,
    position: &Position,
    safety_orders_count: i64,
    next_order_number: i64,
) -> PyResult<f64> {
    let mut base_order_size = recorded_base_order_size(position);
    if base_order_size <= 0.0 {
        if cfg.truthy_cfg("auto_calculate_order_sizes", false) {
            let max_quote = position
                .max_quote_allowed
                .ok_or_else(|| TypeError("max_quote_allowed is not a number".into()))?;
            base_order_size = calculate_base_order_size(&PyConfig(&cfg.config), max_quote)?;
        } else {
            base_order_size = manual_base_order_size(position, safety_orders_count)?;
        }
    }
    calculate_safety_order_size(
        &PyConfig(&cfg.config),
        base_order_size,
        next_order_number as u32,
    )
}

/// Port of `_check_dca_conditions`.
pub fn check_dca_conditions(
    cfg: &DecisionConfig,
    signal_data: &mut Map<String, Value>,
    position: &mut Position,
    balance: f64,
    dca_rounding_tolerance: f64,
    quote_increment: f64,
) -> PyResult<(bool, f64, String)> {
    let current_price = match signal_data.get("price") {
        None => 0.0,
        Some(v) => as_num(v, "price")?.f(),
    };
    let safety_order_signal = signal_data.get("safety_order_signal").is_some_and(truthy);

    if position.entry_stop_loss.is_some() {
        return Ok((
            false,
            0.0,
            "Pattern position - DCA disabled (using TSL/TTP)".to_string(),
        ));
    }
    let max_safety = PyConfig(&cfg.config)
        .num("max_safety_orders", Num::Int(5))?
        .f();
    let effective_max = effective_max_safety_orders(&cfg.config)?;
    if effective_max == 0 {
        return Ok((false, 0.0, "Safety orders disabled".to_string()));
    }
    let entry_trades = entry_trades_for_position(position);
    let count = count_deployed_safety_orders(&entry_trades)?;
    if count >= effective_max {
        return Ok((
            false,
            0.0,
            format!("Max safety orders reached ({count}/{effective_max})"),
        ));
    }
    let reference = dca_reference_price(cfg, position, &entry_trades)?
        .ok_or_else(|| TypeError("dca reference price is not a number".into()))?;
    let direction = direction_of(position);
    let first_so = count + 1;
    let first_trigger = calculate_safety_order_price(
        &cfg.config,
        reference,
        first_so,
        &direction,
        position.safety_order_plan.as_ref(),
    )?;
    let price_target_met = if direction == "long" {
        current_price <= first_trigger
    } else {
        current_price >= first_trigger
    };
    if !price_target_met {
        return Ok(if direction == "long" {
            (
                false,
                0.0,
                format!("Price not low enough for SO #{first_so} (need ≤{first_trigger:.8})"),
            )
        } else {
            (
                false,
                0.0,
                format!("Price not high enough for SO #{first_so} (need ≥{first_trigger:.8})"),
            )
        });
    }
    if truthy(&cfg.safety_order_conditions) && !safety_order_signal {
        return Ok((
            false,
            0.0,
            format!("SO #{first_so} price target met but conditions not met"),
        ));
    }

    let mut total_amount = 0.0f64;
    let mut orders_to_execute = 0i64;
    let mut remaining_balance = balance;
    let mut rounding_adjusted = false;
    let mut so_num = first_so;
    while so_num <= effective_max {
        let trigger = calculate_safety_order_price(
            &cfg.config,
            reference,
            so_num,
            &direction,
            position.safety_order_plan.as_ref(),
        )?;
        if (direction == "long" && current_price > trigger)
            || (direction == "short" && current_price < trigger)
        {
            break;
        }
        let so_size =
            calculate_safety_order_amount(cfg, position, count + orders_to_execute, so_num)?;

        // Grace safety orders are intentional just-in-time overallocation.
        if so_num as f64 > max_safety && so_size > remaining_balance {
            let overalloc = so_size - remaining_balance;
            let mqa = position
                .max_quote_allowed
                .filter(|v| *v != 0.0)
                .unwrap_or(0.0);
            position.max_quote_allowed = Some(mqa + overalloc);
            remaining_balance += overalloc;
        }

        if so_size > remaining_balance {
            let shortfall = so_size - remaining_balance;
            if orders_to_execute == 0
                && quote_increment > 0.0
                && shortfall > 0.0
                && shortfall <= dca_rounding_tolerance
            {
                let adjusted_size = (remaining_balance / quote_increment).floor() * quote_increment;
                if adjusted_size > 0.0 {
                    total_amount += adjusted_size;
                    // Python also decrements remaining_balance here, but the
                    // following `break` makes it unobservable.
                    orders_to_execute += 1;
                    rounding_adjusted = true;
                    break;
                }
            }
            if orders_to_execute == 0 {
                return Ok((
                    false,
                    0.0,
                    format!(
                        "Insufficient balance for safety order #{so_num} \
(need {so_size:.8}, have {balance:.8})"
                    ),
                ));
            }
            break;
        }
        total_amount += so_size;
        remaining_balance -= so_size;
        orders_to_execute += 1;
        so_num += 1;
    }

    let last_so = first_so + orders_to_execute - 1;
    let mut reason = if orders_to_execute == 1 {
        format!("Safety order #{first_so}")
    } else {
        format!("Safety order #{first_so}-#{last_so} (cascade: {orders_to_execute} orders)")
    };
    if rounding_adjusted {
        reason += " (rounding-adjusted to remaining position budget)";
    }
    signal_data.insert("dca_levels".into(), Value::from(orders_to_execute));
    Ok((true, total_amount, reason))
}

/// Port of `should_buy`.
pub fn should_buy(
    cfg: &DecisionConfig,
    signal_data: &mut Map<String, Value>,
    position: Option<&mut Position>,
    balance: f64,
    inputs: &Map<String, Value>,
) -> PyResult<(bool, f64, String)> {
    match position {
        None => check_base_order_conditions(cfg, signal_data, balance, inputs),
        Some(p) => {
            let tol = inputs
                .get("dca_rounding_tolerance")
                .map(|v| as_num(v, "dca_rounding_tolerance"))
                .transpose()?
                .map(Num::f)
                .unwrap_or(0.0);
            let inc = inputs
                .get("quote_increment")
                .map(|v| as_num(v, "quote_increment"))
                .transpose()?
                .map(Num::f)
                .unwrap_or(0.0);
            check_dca_conditions(cfg, signal_data, p, balance, tol, inc)
        }
    }
}

// =========================================================================
// should_sell
// =========================================================================

/// `pnl_service.fee_adjusted_tp_floor(position, target_pct)`.
fn strategy_tp_floor(position: &Position, target_pct: f64) -> f64 {
    let fee_rate = position_exit_fee_rate(
        position.total_quote_spent.unwrap_or(0.0),
        position.short_total_sold_quote.unwrap_or(0.0),
        position.entry_fees_quote.unwrap_or(0.0),
        DEFAULT_TAKER_FEE_RATE,
    );
    fee_adjusted_tp_floor(fee_rate, target_pct)
}

/// Port of `_check_speculative_max_hold`. `now_epoch` replaces `utcnow()`.
pub fn check_speculative_max_hold(
    cfg: &DecisionConfig,
    position: &Position,
    now_epoch: f64,
) -> PyResult<Option<(bool, String)>> {
    let max_hold_hours = cfg
        .config
        .get("speculative_max_hold_hours")
        .cloned()
        .unwrap_or(Value::Null);
    if truthy(&max_hold_hours)
        && let Some(opened_at) = position.opened_at
    {
        let age_seconds = now_epoch - opened_at;
        if age_seconds >= py_float(&max_hold_hours)? * 3600.0 {
            return Ok(Some((
                true,
                format!(
                    "Speculative max hold ({}h) reached — exiting to free the bucket slot",
                    py_str(&max_hold_hours)
                ),
            )));
        }
    }
    Ok(None)
}

/// Port of `_check_pattern_exit`. `None` = not a pattern position.
pub fn check_pattern_exit(
    cfg: &DecisionConfig,
    position: &mut Position,
    current_price: f64,
    avg_price: f64,
    profit_pct: f64,
) -> PyResult<Option<(bool, String)>> {
    let direction = direction_of(position);
    if direction == "short" || position.entry_stop_loss.is_none() {
        return Ok(None);
    }
    let entry_price = avg_price;
    let entry_sl = position.entry_stop_loss.unwrap();
    let entry_tp = position.entry_take_profit_target;

    let risk_distance = entry_price - entry_sl;
    let highest = position
        .highest_price_since_entry
        .filter(|v| *v != 0.0)
        .unwrap_or(entry_price);
    let mut current_tsl = position
        .trailing_stop_loss_price
        .filter(|v| *v != 0.0)
        .unwrap_or(entry_sl);
    if highest > entry_price {
        let new_tsl = highest - risk_distance;
        if new_tsl > current_tsl {
            position.trailing_stop_loss_price = Some(new_tsl);
            current_tsl = new_tsl;
        }
    }
    if current_price <= current_tsl {
        return Ok(Some((
            true,
            format!(
                "Pattern TSL triggered: ${current_price:.4} <= TSL ${current_tsl:.4} \
(profit: {profit_pct:.2}%)"
            ),
        )));
    }
    if let Some(entry_tp) = entry_tp {
        let mut tp_active = position.trailing_tp_active.unwrap_or(false);
        if current_price >= entry_tp && !tp_active {
            position.trailing_tp_active = Some(true);
            position.highest_price_since_tp = Some(current_price);
            tp_active = true;
        }
        if tp_active {
            let mut highest_since_tp = position
                .highest_price_since_tp
                .filter(|v| *v != 0.0)
                .unwrap_or(current_price);
            if current_price > highest_since_tp {
                position.highest_price_since_tp = Some(current_price);
                highest_since_tp = current_price;
            }
            let ttp_deviation = PyConfig(&cfg.config)
                .num("trailing_deviation", Num::Float(1.0))?
                .f();
            let ttp_trigger = highest_since_tp * (1.0 - ttp_deviation / 100.0);
            if current_price <= ttp_trigger {
                return Ok(Some((
                    true,
                    format!(
                        "Pattern TTP triggered: ${current_price:.4} (peak ${highest_since_tp:.4}, \
profit: {profit_pct:.2}%)"
                    ),
                )));
            }
            return Ok(Some((
                false,
                format!(
                    "Pattern TTP active: holding for more (profit: {profit_pct:.2}%, \
peak ${highest_since_tp:.4})"
                ),
            )));
        }
    }
    // Python formats `entry_tp` with `:.4f`; a None reaches here only for a
    // stop-loss-only pattern position, where Python raises TypeError.
    let entry_tp = entry_tp.ok_or_else(|| TypeError("entry_take_profit_target is None".into()))?;
    Ok(Some((
        false,
        format!(
            "Pattern position: TSL ${current_tsl:.4}, TP ${entry_tp:.4}, \
profit: {profit_pct:.2}%"
        ),
    )))
}

/// Port of `_check_percentage_exit`.
#[allow(clippy::too_many_arguments)]
pub fn check_percentage_exit(
    cfg: &DecisionConfig,
    position: &mut Position,
    current_price: f64,
    avg_price: f64,
    profit_pct: f64,
    direction: &str,
    take_profit_signal: bool,
) -> PyResult<(bool, String)> {
    if cfg.truthy_cfg("trailing_stop_loss", false) {
        let deviation = PyConfig(&cfg.config)
            .num("trailing_stop_deviation", Num::Float(5.0))?
            .f();
        let extreme = position
            .highest_price_since_entry
            .filter(|v| *v != 0.0)
            .or(if avg_price != 0.0 {
                Some(avg_price)
            } else {
                None
            })
            .unwrap_or(current_price);
        if direction == "short" {
            let tsl_price = extreme * (1.0 + deviation / 100.0);
            if current_price >= tsl_price {
                return Ok((
                    true,
                    format!("Trailing stop loss triggered at {current_price:.8}"),
                ));
            }
        } else {
            let tsl_price = extreme * (1.0 - deviation / 100.0);
            if current_price <= tsl_price {
                return Ok((
                    true,
                    format!("Trailing stop loss triggered at {current_price:.8}"),
                ));
            }
        }
    }

    if cfg.truthy_cfg("stop_loss_enabled", false) {
        let sl_pct = PyConfig(&cfg.config)
            .num("stop_loss_percentage", Num::Float(-10.0))?
            .f();
        if profit_pct <= sl_pct {
            return Ok((true, format!("Stop loss triggered at {profit_pct:.2}%")));
        }
    }

    let tp_pct = cfg
        .config
        .get("take_profit_percentage")
        .cloned()
        .unwrap_or(Value::Null);
    let tp_mode = resolve_take_profit_mode(Some(&cfg.config));

    if tp_mode == "fixed" {
        if !tp_pct.is_null() {
            let target = as_num(&tp_pct, "take_profit_percentage")?.f();
            if profit_pct >= strategy_tp_floor(position, target) {
                return Ok((
                    true,
                    format!("Take profit target reached (net of fees): {profit_pct:.2}%"),
                ));
            }
        }
    } else if tp_mode == "trailing" {
        if !tp_pct.is_null() {
            let target = as_num(&tp_pct, "take_profit_percentage")?.f();
            if profit_pct >= strategy_tp_floor(position, target) {
                let trailing_dev = PyConfig(&cfg.config)
                    .num("trailing_deviation", Num::Float(1.0))?
                    .f();
                if !position.has_trailing_tp_active {
                    position.trailing_tp_active = Some(true);
                    position.highest_price_since_tp = Some(current_price);
                }
                if position.highest_price_since_tp.is_none() {
                    position.highest_price_since_tp = Some(current_price);
                } else if direction == "short" {
                    if current_price < position.highest_price_since_tp.unwrap() {
                        position.highest_price_since_tp = Some(current_price);
                    }
                } else if current_price > position.highest_price_since_tp.unwrap() {
                    position.highest_price_since_tp = Some(current_price);
                }
                let extreme = position.highest_price_since_tp.unwrap();
                if direction == "short" {
                    let trigger = extreme * (1.0 + trailing_dev / 100.0);
                    if current_price >= trigger {
                        return Ok((
                            true,
                            format!("Trailing TP triggered (profit: {profit_pct:.2}%)"),
                        ));
                    }
                } else {
                    let trigger = extreme * (1.0 - trailing_dev / 100.0);
                    if current_price <= trigger {
                        return Ok((
                            true,
                            format!("Trailing TP triggered (profit: {profit_pct:.2}%)"),
                        ));
                    }
                }
                return Ok((
                    false,
                    format!("Trailing TP active (profit: {profit_pct:.2}%)"),
                ));
            }
        }
    } else if tp_mode == "minimum" {
        let tp_conditions = cfg.conditions_for_direction("take_profit", direction)?;
        if take_profit_signal && truthy(&tp_conditions) {
            let target = if tp_pct.is_null() {
                3.0
            } else {
                as_num(&tp_pct, "take_profit_percentage")?.f()
            };
            let min_profit = strategy_tp_floor(position, target);
            if profit_pct >= min_profit {
                return Ok((
                    true,
                    format!("Take profit conditions met (profit: {profit_pct:.2}%, net of fees)"),
                ));
            }
            position.tp_condition_armed = true;
            return Ok((
                false,
                format!(
                    "Conditions met but profit too low after fees \
({profit_pct:.2}% < {min_profit:.2}%)"
                ),
            ));
        }
    }

    let target_str = if tp_pct.is_null() {
        "conditions".to_string()
    } else {
        format!("{}%", py_str(&tp_pct))
    };
    Ok((
        false,
        format!("Holding (profit: {profit_pct:.2}%, target: {target_str})"),
    ))
}

/// Port of `should_sell`. `now_epoch` replaces `utcnow()`.
pub fn should_sell(
    cfg: &DecisionConfig,
    signal_data: &Map<String, Value>,
    position: &mut Position,
    current_price: f64,
    now_epoch: f64,
) -> PyResult<(bool, String)> {
    let take_profit_signal = signal_data.get("take_profit_signal").is_some_and(truthy);
    let avg_price = position
        .average_buy_price
        .ok_or_else(|| TypeError("average_buy_price is not a number".into()))?;

    if let Some(spec) = check_speculative_max_hold(cfg, position, now_epoch)? {
        return Ok(spec);
    }

    let direction = direction_of(position);
    let profit_pct = if direction == "short" {
        let sold_quote = position
            .short_total_sold_quote
            .filter(|v| *v != 0.0)
            .unwrap_or(0.0);
        let sold_base = position
            .short_total_sold_base
            .filter(|v| *v != 0.0)
            .unwrap_or(0.0);
        let buyback_value = sold_base * current_price;
        let profit_amount = sold_quote - buyback_value;
        if sold_quote > 0.0 {
            profit_amount / sold_quote * 100.0
        } else {
            0.0
        }
    } else {
        let spent = position
            .total_quote_spent
            .filter(|v| *v != 0.0)
            .unwrap_or(0.0);
        let base = position
            .total_base_acquired
            .ok_or_else(|| TypeError("total_base_acquired is not a number".into()))?;
        let current_value = base * current_price;
        let profit_amount = current_value - spent;
        if spent > 0.0 {
            profit_amount / spent * 100.0
        } else {
            0.0
        }
    };

    // Track the most-favorable price since entry for trailing.
    if position.highest_price_since_entry.is_none() {
        position.highest_price_since_entry = Some(current_price);
    } else if direction == "short" {
        if current_price < position.highest_price_since_entry.unwrap() {
            position.highest_price_since_entry = Some(current_price);
        }
    } else if current_price > position.highest_price_since_entry.unwrap() {
        position.highest_price_since_entry = Some(current_price);
    }

    if let Some(pattern) = check_pattern_exit(cfg, position, current_price, avg_price, profit_pct)?
    {
        return Ok(pattern);
    }
    check_percentage_exit(
        cfg,
        position,
        current_price,
        avg_price,
        profit_pct,
        &direction,
        take_profit_signal,
    )
}
