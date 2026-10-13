//! Port of `app/services/pnl_service.py` take-profit fee math: the single
//! authority shared by the position routes and the indicator-based strategy's
//! exit gate (CLAUDE.md rule 13 — one source of truth for financial formulas).
//!
//! Python is authoritative; `tests/golden_strategy_decisions.rs` pins these
//! against `parity/golden/strategy_decisions.json` (through the strategy's exit
//! gate, which is where the values are observed).

use serde_json::{Map, Value};

/// Port of `pnl_service.DEFAULT_TAKER_FEE_RATE` (Coinbase low-volume taker tier).
pub const DEFAULT_TAKER_FEE_RATE: f64 = 0.006;

/// Port of `pnl_service.position_exit_fee_rate`: the fee rate calibrated from the
/// position's own entry leg. Shorts never set `total_quote_spent`, so their
/// opening-sell notional is the fallback denominator.
pub fn position_exit_fee_rate(
    spent: f64,
    short_total_sold_quote: f64,
    entry_fee: f64,
    fallback: f64,
) -> f64 {
    let spent = if spent > 0.0 {
        spent
    } else {
        short_total_sold_quote
    };
    if spent > 0.0 && entry_fee > 0.0 {
        return entry_fee / spent;
    }
    fallback
}

/// Port of `pnl_service.fee_adjusted_tp_floor`: gross profit-% a position must
/// reach so the realized net profit is at least `target_pct`. A degenerate
/// (>= 100%) fee rate returns `target_pct` unchanged (never divides by <= 0).
pub fn fee_adjusted_tp_floor(fee_rate: f64, target_pct: f64) -> f64 {
    if !(0.0..1.0).contains(&fee_rate) {
        return target_pct;
    }
    let t = target_pct / 100.0;
    ((1.0 + fee_rate) * (1.0 + t) / (1.0 - fee_rate) - 1.0) * 100.0
}

/// Port of `pnl_service.resolve_take_profit_mode`: the mode the sell gate uses,
/// inferring it for legacy configs. An explicit `take_profit_mode` wins
/// (non-string non-null returns the empty sentinel, which compares unequal to
/// every known mode exactly as Python's raw value does); else
/// `trailing_take_profit` means trailing, then `min_profit_for_conditions`
/// minimum, else fixed.
pub fn resolve_take_profit_mode(config: Option<&Map<String, Value>>) -> String {
    let Some(obj) = config else {
        return "fixed".to_string();
    };
    if let Some(mode) = obj.get("take_profit_mode").and_then(Value::as_str) {
        return mode.to_string();
    }
    if obj.get("take_profit_mode").is_some_and(|v| !v.is_null()) {
        return String::new();
    }
    if obj
        .get("trailing_take_profit")
        .is_some_and(crate::engine::pyconfig::truthy)
    {
        return "trailing".to_string();
    }
    if obj
        .get("min_profit_for_conditions")
        .is_some_and(|v| !v.is_null())
    {
        return "minimum".to_string();
    }
    "fixed".to_string()
}
