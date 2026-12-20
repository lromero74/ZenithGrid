//! should_buy helpers (base-order and bidirectional entry).

use serde_json::{Map, Value, json};

use super::dca::check_dca_conditions;
use super::types::{DecisionConfig, Position};
use crate::engine::indicators::py_str;
use crate::engine::pyconfig::{Num, PyConfig, PyResult, as_num, truthy};
use crate::engine::sizing::calculate_base_order_size;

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
    // Finding M1 mirror: the budget TOTAL is the Bot row's, resolved by the
    // caller via Bot.get_reserved_balance and passed in as bot_total_budget.
    // The strategy config's budget_percentage is a stale copy and is never
    // consulted here; with no positive resolved budget there is no sizing —
    // fail closed rather than deriving one from config or an invented
    // default (Python _calculate_bidirectional_order_amount).
    let bot_total_budget = match get("bot_total_budget") {
        Some(v) if !v.is_null() => as_num(v, "bot_total_budget")?.f(),
        _ => return Ok(0.0),
    };
    if bot_total_budget <= 0.0 {
        return Ok(0.0);
    }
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
