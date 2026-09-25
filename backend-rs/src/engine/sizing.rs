//! Deal sizing: port of trading_engine/position_manager.py
//! (calculate_expected_position_budget, calculate_max_deal_cost),
//! strategies/safety_order_calculator.py (resolve_fixed_base_order_size,
//! calculate_safety_order_size) and position_routers/helpers.py
//! (compute_resize_budget, list-view form: trades never loaded).

use serde_json::{Map, Value};

use super::pyconfig::{Num, PyConfig, PyResult, TypeError, truthy};

fn lt(a: Num, b: Num) -> bool {
    a.f() < b.f()
}

pub fn resolve_fixed_base_order_size(c: &PyConfig) -> PyResult<Num> {
    let btc = c.num("base_order_btc", Num::Float(0.0001))?;
    let fixed = c.num("base_order_fixed", Num::Float(0.001))?;
    let is_fixed_btc = c.str_or("base_order_type", "percentage").as_deref() == Some("fixed_btc");
    if is_fixed_btc || (btc.f() != 0.0001 && lt(btc, fixed)) {
        Ok(btc)
    } else {
        Ok(fixed)
    }
}

pub fn calculate_safety_order_size(c: &PyConfig, base: f64, order_number: u32) -> PyResult<f64> {
    let order_type = c.str_or("safety_order_type", "percentage_of_base");
    let base_safety = match order_type.as_deref() {
        Some("percentage_of_base") => {
            base * (c.num("safety_order_percentage", Num::Float(50.0))?.f() / 100.0)
        }
        Some("fixed") | Some("fixed_btc") => {
            if c.truthy_or("auto_calculate_order_sizes", false) {
                base
            } else {
                c.num("safety_order_btc", Num::Float(0.0001))?.f()
            }
        }
        _ => c.num("safety_order_fixed", Num::Float(0.0005))?.f(),
    };
    let scale = c.num("safety_order_volume_scale", Num::Float(1.0))?;
    Ok(base_safety * scale.pow_int(order_number - 1))
}

fn manual_dca_total(c: &PyConfig, max_dca: Num, scale_base: f64, pct_of: f64) -> PyResult<f64> {
    let dca_is_pct = c.str_or("dca_order_type", "percentage").as_deref() == Some("percentage");
    let value = c.num("dca_order_value", Num::Float(0.0))?.f();
    let mult = c.num("dca_order_multiplier", Num::Float(1.0))?;
    let n = PyConfig::range_arg(max_dca, "manual_max_dca_orders")?;
    let mut total = scale_base;
    for i in 0..n {
        let order_size = value * mult.pow_int(i);
        total += if dca_is_pct {
            pct_of * (order_size / 100.0)
        } else {
            order_size
        };
    }
    Ok(total)
}

pub fn calculate_expected_position_budget(
    config: &Map<String, Value>,
    aggregate_value: f64,
) -> PyResult<f64> {
    let c = PyConfig(config);
    if c.truthy_or("auto_calculate_order_sizes", false) {
        return Ok(0.0);
    }
    if c.truthy_or("use_manual_sizing", false) && aggregate_value > 0.0 {
        let base_is_pct =
            c.str_or("base_order_type", "percentage").as_deref() == Some("percentage");
        let base_value = c.num("base_order_value", Num::Float(0.0))?.f();
        let max_dca = match c.raw("manual_max_dca_orders") {
            Some(_) => c.num("manual_max_dca_orders", Num::Int(3))?,
            None => c.num("max_safety_orders", Num::Int(3))?,
        };
        let base = if base_is_pct {
            aggregate_value * (base_value / 100.0)
        } else {
            base_value
        };
        return manual_dca_total(&c, max_dca, base, aggregate_value);
    }
    let order_type = c.str_or("base_order_type", "percentage");
    let is_fixed = matches!(
        order_type.as_deref(),
        Some("fixed" | "fixed_btc" | "fixed_usd")
    );
    if !is_fixed {
        return Ok(0.0);
    }
    let max_so = c.num("max_safety_orders", Num::Int(0))?;
    if max_so.f() <= 0.0 {
        return Ok(0.0);
    }
    let base = resolve_fixed_base_order_size(&c)?.f();
    let mut total = 0.0 + base;
    for n in 1..=PyConfig::range_arg(max_so, "max_safety_orders")? {
        total += calculate_safety_order_size(&c, base, n)?;
    }
    Ok(total)
}

pub fn calculate_max_deal_cost(config: &Map<String, Value>, base_order_size: f64) -> PyResult<f64> {
    if base_order_size <= 0.0 {
        return Ok(0.0);
    }
    let c = PyConfig(config);
    let max_so = c.num("max_safety_orders", Num::Int(0))?;
    if max_so.f() <= 0.0 {
        return Ok(base_order_size);
    }
    if c.truthy_or("use_manual_sizing", false) {
        let max_dca = match c.raw("manual_max_dca_orders") {
            Some(_) => c.num("manual_max_dca_orders", max_so)?,
            None => max_so,
        };
        return manual_dca_total(&c, max_dca, base_order_size, base_order_size);
    }
    let mut total = base_order_size;
    for n in 1..=PyConfig::range_arg(max_so, "max_safety_orders")? {
        total += calculate_safety_order_size(&c, base_order_size, n)?;
    }
    Ok(total)
}

/// compute_resize_budget for list views (the first-buy quote amount is passed
/// in; trades are never loaded). `snapshot`/`bot_config` follow Python's
/// `snapshot or (bot.strategy_config if bot else {}) or {}`.
pub fn compute_resize_budget(
    snapshot: Option<&Value>,
    bot_config: Option<&Value>,
    first_buy_quote_amount: Option<f64>,
) -> PyResult<f64> {
    let empty = Map::new();
    fn pick(v: Option<&Value>) -> Option<&Map<String, Value>> {
        v.filter(|v| truthy(v)).and_then(Value::as_object)
    }
    let config = pick(snapshot)
        .or_else(|| pick(bot_config))
        .unwrap_or(&empty);
    let expected = calculate_expected_position_budget(config, 0.0)?;
    if expected > 0.0 {
        return Ok(expected);
    }
    let mut base = first_buy_quote_amount.unwrap_or(0.0);
    if base <= 0.0 {
        let c = PyConfig(config);
        // `config.get("base_order_btc", 0.0) or config.get("base_order_fixed", 0.0)`
        let pick_or = |key: &str| -> Option<&Value> { c.raw(key).filter(|v| truthy(v)) };
        base = match pick_or("base_order_btc").or_else(|| pick_or("base_order_fixed")) {
            Some(v) => match v {
                Value::Number(n) => n.as_f64().unwrap_or(0.0),
                Value::Bool(b) => *b as i64 as f64,
                _ => return Err(TypeError("base order size is not a number".into())),
            },
            // Both falsy: Python yields the second operand (0.0, None, 0 ...).
            None => match c.raw("base_order_fixed") {
                None | Some(Value::Number(_)) | Some(Value::Bool(_)) => 0.0,
                Some(_) => return Err(TypeError("base order size is not a number".into())),
            },
        };
    }
    if base <= 0.0 {
        return Ok(0.0);
    }
    calculate_max_deal_cost(config, base)
}
