//! safety-order counting helpers (`safety_order_calculator.py`), the
//! `IndicatorOrderSizingMixin` sizing math and `_check_dca_conditions`.

use std::cmp::Ordering;

use serde_json::{Map, Value, json};

use super::types::{DecisionConfig, Position, Trade, direction_of};
use crate::engine::pyconfig::{
    Num, PyConfig, PyResult, TypeError, as_num, py_float, py_int, truthy,
};
use crate::engine::sizing::{
    calculate_base_order_size, calculate_safety_order_size, effective_max_safety_orders,
};
use crate::engine::spacing::calculate_safety_order_price;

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
