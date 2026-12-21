//! should_sell (+ the speculative max-hold, pattern and percentage exits).

use serde_json::{Map, Value};

use super::types::{DecisionConfig, Position, direction_of};
use crate::engine::indicators::py_str;
use crate::engine::pnl::{
    DEFAULT_TAKER_FEE_RATE, fee_adjusted_tp_floor, position_exit_fee_rate, resolve_take_profit_mode,
};
use crate::engine::pyconfig::{Num, PyConfig, PyResult, TypeError, as_num, py_float, truthy};

/// `pnl_service.fee_adjusted_tp_floor(position, target_pct)`. Shared with
/// `engine::signal::sell_decision`'s mark-profit gate (one fee formula,
/// CLAUDE.md rule 13).
pub(crate) fn strategy_tp_floor(position: &Position, target_pct: f64) -> f64 {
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

/// Port of `_profit_and_track`: direction-aware profit % at `current_price`,
/// advancing the position's trailing extreme (highest price for longs,
/// lowest for shorts). Shared by `should_sell` and `should_sell_protective`.
pub fn profit_and_track(position: &mut Position, current_price: f64) -> PyResult<(f64, String)> {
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

    Ok((profit_pct, direction))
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

    let (profit_pct, direction) = profit_and_track(position, current_price)?;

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

/// Port of `should_sell_protective`: price-based exits only, for cycles where
/// an indicator calculation faulted. The speculative max-hold, pattern
/// TSL/TTP and percentage trailing/fixed stops read only price, position and
/// time fields; indicator-driven exits stay skipped (`take_profit_signal`
/// forced off, so minimum-mode TP cannot fire on untrusted inputs).
/// `now_epoch` replaces `utcnow()`.
pub fn should_sell_protective(
    cfg: &DecisionConfig,
    position: &mut Position,
    current_price: f64,
    now_epoch: f64,
) -> PyResult<(bool, String)> {
    if let Some(spec) = check_speculative_max_hold(cfg, position, now_epoch)? {
        return Ok(spec);
    }

    let (profit_pct, direction) = profit_and_track(position, current_price)?;
    let avg_price = position
        .average_buy_price
        .ok_or_else(|| TypeError("average_buy_price is not a number".into()))?;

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
        false,
    )
}
