//! Safety-order spacing and trigger prices: port of
//! `strategies/safety_order_spacing.py` (the pure price helpers) plus
//! `strategies/indicator_order_sizing.py::calculate_safety_order_price`, which
//! imports `target_price_from_plan`.
//!
//! ONE closed-form series lives here ([`cumulative_so_deviation_pct`]). Python
//! has two copies of it — that helper and the inline series inside
//! `calculate_safety_order_price` — so the golden generator asserts the two agree
//! for every generated case, and the Rust strategy entry point routes through the
//! single implementation.
//!
//! The direction test deliberately differs between the two entry points exactly
//! as it does in Python: [`safety_order_price_from_deviation`] special-cases
//! `"short"` (anything else is long), while [`calculate_safety_order_price`]
//! special-cases `"long"` (anything else is short). Both are preserved.

use serde_json::{Map, Value};

use super::pyconfig::{Num, PyConfig, PyResult, TypeError, pow_num, py_float, py_int, truthy};

/// Port of `safety_order_spacing.cumulative_so_deviation_pct`.
pub fn cumulative_so_deviation_pct(base_dev: f64, step_scale: Num, order_number: i64) -> f64 {
    if order_number <= 0 {
        return 0.0;
    }
    if step_scale.f() == 1.0 {
        return base_dev * order_number as f64;
    }
    base_dev * (pow_num(step_scale, Num::Int(order_number)) - 1.0) / (step_scale.f() - 1.0)
}

/// Port of `safety_order_spacing.safety_order_price_from_deviation`.
pub fn safety_order_price_from_deviation(
    entry_price: f64,
    total_deviation_pct: f64,
    direction: &str,
) -> f64 {
    if direction == "short" {
        return entry_price * (1.0 + total_deviation_pct / 100.0);
    }
    entry_price * (1.0 - total_deviation_pct / 100.0)
}

/// Port of `safety_order_spacing.target_price_from_plan`. `plan` is the
/// position's locked `safety_order_plan` (JSON); non-mapping values behave like
/// Python's `isinstance(plan, Mapping)` check.
pub fn target_price_from_plan(
    plan: Option<&Value>,
    order_number: i64,
    entry_price: Option<f64>,
    direction: Option<&str>,
) -> PyResult<Option<f64>> {
    let Some(plan) = plan.and_then(Value::as_object) else {
        return Ok(None);
    };
    if order_number <= 0 {
        return Ok(None);
    }
    if let Some(targets) = plan.get("targets").filter(|v| truthy(v)) {
        let Some(items) = targets.as_array() else {
            return Err(TypeError("safety_order_plan targets is not a list".into()));
        };
        for target in items {
            let Some(target) = target.as_object() else {
                return Err(TypeError(
                    "safety_order_plan target is not a mapping".into(),
                ));
            };
            let number = match target.get("order_number").filter(|v| truthy(v)) {
                None => 0,
                Some(v) => py_int(v)?,
            };
            if number == order_number
                && let Some(price) = target.get("price")
                && !price.is_null()
            {
                return Ok(Some(py_float(price)?));
            }
        }
    }
    let Some(base_dev) = plan.get("base_deviation_pct") else {
        return Ok(None);
    };
    if base_dev.is_null() {
        return Ok(None);
    }
    let Ok(base_dev_f) = py_float(base_dev) else {
        return Ok(None);
    };
    let scale = match plan.get("step_scale").filter(|v| truthy(v)) {
        None => 1.0,
        Some(v) => match py_float(v) {
            Ok(f) => f,
            Err(_) => return Ok(None),
        },
    };
    // `ref = entry_price if entry_price and entry_price > 0 else plan["entry_price"]`
    let reference = match entry_price.filter(|p| *p > 0.0) {
        Some(p) => Some(Value::from(p)),
        None => plan.get("entry_price").cloned(),
    };
    let ref_f = match reference.filter(truthy) {
        None => 0.0,
        Some(v) => match py_float(&v) {
            Ok(f) => f,
            Err(_) => return Ok(None),
        },
    };
    if ref_f <= 0.0 {
        return Ok(None);
    }
    let side = direction
        .filter(|d| !d.is_empty())
        .or_else(|| {
            plan.get("direction")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
        })
        .unwrap_or("long");
    let total_dev = cumulative_so_deviation_pct(base_dev_f, Num::Float(scale), order_number);
    Ok(Some(safety_order_price_from_deviation(
        ref_f, total_dev, side,
    )))
}

/// Port of `IndicatorOrderSizingMixin.calculate_safety_order_price`. A locked ATR
/// plan on the position wins; otherwise the static `price_deviation` series is
/// used. `plan` stands in for `getattr(position, "safety_order_plan", None)`.
pub fn calculate_safety_order_price(
    config: &Map<String, Value>,
    entry_price: f64,
    order_number: i64,
    direction: &str,
    plan: Option<&Value>,
) -> PyResult<f64> {
    if let Some(locked) =
        target_price_from_plan(plan, order_number, Some(entry_price), Some(direction))?
    {
        return Ok(locked);
    }
    // Python reads both config values up front but only touches them past the
    // `order_number <= 0` guard, so a non-numeric config cannot raise for it.
    let total_deviation = if order_number <= 0 {
        0.0
    } else {
        let c = PyConfig(config);
        let deviation = c.num("price_deviation", Num::Float(2.0))?.f();
        let step_scale = c.num("safety_order_step_scale", Num::Float(1.0))?;
        cumulative_so_deviation_pct(deviation, step_scale, order_number)
    };
    if direction == "long" {
        return Ok(entry_price * (1.0 - total_deviation / 100.0));
    }
    Ok(entry_price * (1.0 + total_deviation / 100.0))
}
