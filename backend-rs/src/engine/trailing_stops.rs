//! Port of the PURE decision helpers of `app/trading_engine/trailing_stops.py`
//! (the bull-flag TSL/TTP exits). Python is authoritative (CLAUDE.md rule 13);
//! `tests/golden_exit_guards.rs` pins every function bit-for-bit against
//! `parity/golden/exit_guards.json`.
//!
//! The Python helpers mutate the position object and return
//! `(should_sell, reason, changed)`. Here the position is plain data
//! ([`BullFlagStops`]) and each step returns the *new field values* explicitly
//! ([`StepResult::state`]) alongside the `changed` flag the async wrappers use
//! to decide whether to persist. The async wrappers and the `logger.*` calls
//! stay at the Python boundary (the reason strings are deliberately log-free).
//!
//! Faithfulness notes:
//!   * Direct attribute reads collapse absent and present-`null` to `None`
//!     (a present `null` is falsy, exactly as Python treats it); a truly absent
//!     attribute would raise `AttributeError` in Python but cannot occur on the
//!     real `Position` model.
//!   * `changed` is `true` in the two sell branches (Python returns a literal
//!     `True` there) and otherwise tracks whether a field was written.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::engine::pyconfig::{Num, PyResult, as_num};
use crate::pyfmt::{py_fixed, py_repr_float};

/// The position fields the TSL/TTP steps read and write.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct BullFlagStops {
    pub average_buy_price: Option<f64>,
    pub entry_stop_loss: Option<f64>,
    pub entry_take_profit_target: Option<f64>,
    pub trailing_stop_loss_price: Option<f64>,
    pub trailing_stop_loss_active: Option<bool>,
    pub trailing_tp_active: Option<bool>,
    pub highest_price_since_tp: Option<f64>,
    pub highest_price_since_entry: Option<f64>,
    pub exit_reason: Option<String>,
}

/// One pure step's outcome: the decision plus the resulting field values.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StepResult {
    pub should_sell: bool,
    pub reason: String,
    /// `changed` == a persisted field was written (Python drives `db.commit`
    /// off this; the boundary uses it here too).
    pub changed: bool,
    pub state: BullFlagStops,
}

impl StepResult {
    fn quiet(should_sell: bool, reason: impl Into<String>, state: BullFlagStops) -> StepResult {
        StepResult {
            should_sell,
            reason: reason.into(),
            changed: false,
            state,
        }
    }
}

/// The field values `setup_bull_flag_position_stops` writes. The numeric
/// fields keep the Python int/float kind (`Num`) so the golden sees the same
/// JSON kind.
#[derive(Debug, Clone, PartialEq)]
pub struct StopSetup {
    pub entry_stop_loss: Num,
    pub entry_take_profit_target: Num,
    pub trailing_stop_loss_price: Num,
    pub trailing_stop_loss_active: bool,
    pub trailing_tp_active: bool,
    pub highest_price_since_tp: Option<Num>,
    pub highest_price_since_entry: Num,
    pub pattern_data: String,
}

/// Python truthiness of an optional float: `None` and `0.0` are falsy.
fn truthy_num(v: Option<f64>) -> bool {
    matches!(v, Some(x) if x != 0.0)
}

/// Port of `step_update_trailing_stop_loss`.
///
/// TSL triggers at `current_price <= TSL` (inclusive), ratchets up to
/// `current_price - risk_distance` while `new_tsl > current_tsl` (strict, never
/// down), and falls back to `entry_stop_loss` when `trailing_stop_loss_price`
/// is unset/zero.
pub fn step_update_trailing_stop_loss(state: &BullFlagStops, current_price: f64) -> StepResult {
    let mut out = state.clone();
    if state.trailing_tp_active.unwrap_or(false) {
        return StepResult::quiet(false, "TSL disabled - TTP active", out);
    }
    if !state.trailing_stop_loss_active.unwrap_or(false) {
        return StepResult::quiet(false, "TSL not active for this position", out);
    }
    // `if not entry_stop_loss` — only None / 0.0 are falsy (no `<= 0` here).
    let entry_stop_loss = match state.entry_stop_loss {
        Some(v) if v != 0.0 => v,
        _ => return StepResult::quiet(false, "No entry stop loss defined", out),
    };
    let Some(entry_price) = state.average_buy_price else {
        return StepResult::quiet(false, "Invalid entry price", out);
    };
    // `if not entry_price or entry_price <= 0` — 0 / negative return early,
    // while a NaN is truthy AND not `<= 0`, so Python proceeds with it (NaN
    // must not be swallowed here).
    if entry_price <= 0.0 {
        return StepResult::quiet(false, "Invalid entry price", out);
    }
    let risk_distance = entry_price - entry_stop_loss;
    if risk_distance <= 0.0 {
        return StepResult::quiet(false, "Invalid risk distance", out);
    }
    let current_tsl = match state.trailing_stop_loss_price {
        Some(v) if v != 0.0 => v,
        _ => entry_stop_loss,
    };
    if current_price <= current_tsl {
        out.exit_reason = Some("trailing_stop_loss".to_string());
        return StepResult {
            should_sell: true,
            reason: format!(
                "Trailing stop loss triggered: ${} <= TSL ${}",
                py_fixed(current_price, 4),
                py_fixed(current_tsl, 4)
            ),
            changed: true,
            state: out,
        };
    }
    let new_tsl = current_price - risk_distance;
    if new_tsl > current_tsl {
        out.trailing_stop_loss_price = Some(new_tsl);
        let highest = match state.highest_price_since_entry {
            Some(v) if v != 0.0 => v,
            _ => entry_price,
        };
        // `max(highest, current_price)`: Python's two-arg max keeps the first
        // on a tie (and a NaN first argument wins) — hence the explicit `if`.
        out.highest_price_since_entry = Some(if current_price > highest {
            current_price
        } else {
            highest
        });
        return StepResult {
            should_sell: false,
            reason: format!(
                "TSL at ${}, current price ${}",
                py_fixed(current_tsl, 4),
                py_fixed(current_price, 4)
            ),
            changed: true,
            state: out,
        };
    }
    StepResult::quiet(
        false,
        format!(
            "TSL at ${}, current price ${}",
            py_fixed(current_tsl, 4),
            py_fixed(current_price, 4)
        ),
        out,
    )
}

/// Port of `step_update_trailing_take_profit`.
///
/// TTP activates at `current_price >= take_profit_target` (inclusive, disabling
/// TSL), then tracks the peak and triggers a sell at
/// `current_price <= peak - risk_distance` (inclusive).
pub fn step_update_trailing_take_profit(state: &BullFlagStops, current_price: f64) -> StepResult {
    let mut out = state.clone();
    let entry_price = state.average_buy_price;
    let entry_stop_loss = state.entry_stop_loss;
    let take_profit_target = state.entry_take_profit_target;
    // `all([entry_price, entry_stop_loss, take_profit_target])`
    if !(truthy_num(entry_price) && truthy_num(entry_stop_loss) && truthy_num(take_profit_target)) {
        return StepResult::quiet(false, "Missing entry parameters for TTP", out);
    }
    let (entry_price, entry_stop_loss, take_profit_target) = (
        entry_price.unwrap(),
        entry_stop_loss.unwrap(),
        take_profit_target.unwrap(),
    );
    let risk_distance = entry_price - entry_stop_loss;
    if risk_distance <= 0.0 {
        return StepResult::quiet(false, "Invalid risk distance", out);
    }
    if !state.trailing_tp_active.unwrap_or(false) {
        if current_price >= take_profit_target {
            out.trailing_tp_active = Some(true);
            out.trailing_stop_loss_active = Some(false); // disable TSL
            out.highest_price_since_tp = Some(current_price);
            return StepResult {
                should_sell: false,
                reason: format!("TTP activated at ${}", py_fixed(current_price, 4)),
                changed: true,
                state: out,
            };
        }
        return StepResult::quiet(
            false,
            format!(
                "Price ${} below TTP target ${}",
                py_fixed(current_price, 4),
                py_fixed(take_profit_target, 4)
            ),
            out,
        );
    }
    let mut highest_since_tp = match state.highest_price_since_tp {
        Some(v) if v != 0.0 => v,
        _ => take_profit_target,
    };
    let mut changed = false;
    if current_price > highest_since_tp {
        out.highest_price_since_tp = Some(current_price);
        highest_since_tp = current_price;
        changed = true;
    }
    let ttp_trigger = highest_since_tp - risk_distance;
    if current_price <= ttp_trigger {
        out.exit_reason = Some("trailing_take_profit".to_string());
        let profit_pct = ((current_price - entry_price) / entry_price) * 100.0;
        return StepResult {
            should_sell: true,
            reason: format!(
                "Trailing take profit triggered: ${} <= trigger ${} (peak ${}, profit {}%)",
                py_fixed(current_price, 4),
                py_fixed(ttp_trigger, 4),
                py_fixed(highest_since_tp, 4),
                py_fixed(profit_pct, 2)
            ),
            changed: true,
            state: out,
        };
    }
    StepResult {
        should_sell: false,
        reason: format!(
            "TTP tracking: peak ${}, trigger ${}, current ${}",
            py_fixed(highest_since_tp, 4),
            py_fixed(ttp_trigger, 4),
            py_fixed(current_price, 4)
        ),
        changed,
        state: out,
    }
}

/// Port of `step_check_bull_flag_exit`: TTP first (priority), then TSL. The TSL
/// call sees the TTP step's mutations (an activation disables TSL).
pub fn step_check_bull_flag_exit(state: &BullFlagStops, current_price: f64) -> StepResult {
    let tp = step_update_trailing_take_profit(state, current_price);
    if tp.should_sell {
        return StepResult {
            should_sell: true,
            reason: tp.reason,
            changed: true,
            state: tp.state,
        };
    }
    let sl = step_update_trailing_stop_loss(&tp.state, current_price);
    if sl.should_sell {
        return StepResult {
            should_sell: true,
            reason: sl.reason,
            changed: true,
            state: sl.state,
        };
    }
    StepResult {
        should_sell: false,
        reason: sl.reason,
        changed: tp.changed || sl.changed,
        state: sl.state,
    }
}

/// Port of `setup_bull_flag_position_stops`.
///
/// Python assigns the raw `pattern_data.get(...)` values, then the trailing
/// `logger.info` f-string formats `average_buy_price` / `entry_stop_loss` /
/// `entry_take_profit_target` with `:.4f` — which raises `TypeError` for a
/// `None` / `str` / container. [`as_num`] reproduces that raise with the same
/// kind, in the f-string's own evaluation order (average price first).
pub fn setup_bull_flag_position_stops(
    average_buy_price: &Value,
    pattern_data: &Map<String, Value>,
) -> PyResult<StopSetup> {
    let entry_price = as_num(average_buy_price, "average_buy_price")?;
    let entry_stop_loss = as_num(
        pattern_data.get("stop_loss").unwrap_or(&Value::Null),
        "stop_loss",
    )?;
    let entry_take_profit_target = as_num(
        pattern_data
            .get("take_profit_target")
            .unwrap_or(&Value::Null),
        "entry_take_profit_target",
    )?;
    Ok(StopSetup {
        entry_stop_loss,
        entry_take_profit_target,
        trailing_stop_loss_price: entry_stop_loss,
        trailing_stop_loss_active: true,
        trailing_tp_active: false,
        highest_price_since_tp: None,
        highest_price_since_entry: entry_price,
        pattern_data: py_json_dumps(&Value::Object(pattern_data.clone())),
    })
}

/// `json.dumps(value)` with Python's defaults (`, `/`: ` separators, insertion-
/// ordered keys, `ensure_ascii=True`, float repr). Used for the
/// `position.pattern_data` TEXT `setup_bull_flag_position_stops` stores.
///
/// The repo has only special-purpose dumps helpers (a balances dict, an int
/// list); this is the general one, kept local to its single caller.
fn py_json_dumps(v: &Value) -> String {
    let mut out = String::new();
    write_json(&mut out, v);
    out
}

fn write_json(out: &mut String, v: &Value) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                out.push_str(&i.to_string());
            } else if let Some(u) = n.as_u64() {
                out.push_str(&u.to_string());
            } else {
                out.push_str(&py_repr_float(n.as_f64().unwrap_or(f64::NAN)));
            }
        }
        Value::String(s) => write_py_json_string(out, s),
        Value::Array(a) => {
            out.push('[');
            for (i, item) in a.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write_json(out, item);
            }
            out.push(']');
        }
        Value::Object(m) => {
            out.push('{');
            for (i, (k, val)) in m.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write_py_json_string(out, k);
                out.push_str(": ");
                write_json(out, val);
            }
            out.push('}');
        }
    }
}

/// A string literal as `json.dumps(ensure_ascii=True)` writes it.
fn write_py_json_string(out: &mut String, s: &str) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c if (c as u32) < 0x80 => out.push(c),
            c => {
                let n = c as u32;
                if n <= 0xFFFF {
                    out.push_str(&format!("\\u{n:04x}"));
                } else {
                    let v = n - 0x10000;
                    out.push_str(&format!(
                        "\\u{:04x}\\u{:04x}",
                        0xD800 + (v >> 10),
                        0xDC00 + (v & 0x3FF)
                    ));
                }
            }
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `if not entry_price or entry_price <= 0` does NOT catch NaN (`not nan`
    /// is False; `nan <= 0` is False), so a NaN average_buy_price proceeds past
    /// the "Invalid entry price" guard. Python (`step_update_trailing_stop_loss`,
    /// NaN average_buy_price, stop 95, TSL 95, highest 100, price 120) returns:
    ///
    ///   `(False, 'TSL at $95.0000, current price $120.0000', False)`
    #[test]
    fn nan_entry_price_is_not_swallowed_like_python() {
        let state = BullFlagStops {
            average_buy_price: Some(f64::NAN),
            entry_stop_loss: Some(95.0),
            entry_take_profit_target: Some(110.0),
            trailing_stop_loss_price: Some(95.0),
            trailing_stop_loss_active: Some(true),
            trailing_tp_active: Some(false),
            highest_price_since_tp: None,
            highest_price_since_entry: Some(100.0),
            exit_reason: None,
        };
        let got = step_update_trailing_stop_loss(&state, 120.0);
        assert!(!got.should_sell);
        assert!(!got.changed);
        assert_eq!(got.reason, "TSL at $95.0000, current price $120.0000");
    }
}
