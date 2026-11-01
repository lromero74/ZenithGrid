//! Port of the PURE position-state helpers that the execution paths read:
//! deal cooldown math, safety-order exhaustion and the lifetime close totals.
//! Python is authoritative (CLAUDE.md rule 13); `tests/golden_exec_helpers.rs`
//! pins these against `parity/golden/exec_helpers.json`.
//!
//! Ported from:
//!   * `trading_engine/position_manager.py` — `all_positions_exhausted_safety_orders`,
//!     and the pure time math of `get_deal_cooldown_remaining` (the DB read and
//!     `utcnow()` are injected)
//!   * `trading_engine/sell_bookkeeping.py` — `_accumulate_close_totals`
//!
//! Reused, never re-derived (rule 13):
//!   * the safety-order count is [`crate::engine::strategy::dca`]'s
//!     `entry_trades_for_position` + `count_deployed_safety_orders`.
//!   * `position_quote.deployed_quote` is
//!     [`crate::engine::signal::buy_budget::deployed_quote_of`] (already ported
//!     on main, pinned by `golden_signal_buy.rs`) — not a second copy.
//!
//! Faithfulness notes:
//!   * Python's `float(getattr(position, "x", None) or 0.0)` also parses a
//!     numeric *string*; the shared [`Position`] model decodes its float columns
//!     to `Option<f64>` at the boundary, where a string is not reachable. NaN /
//!     infinity (a real `float8` value) are covered by the unit tests below,
//!     since the golden JSON cannot carry a non-finite number.
//!   * `get_deal_cooldown_remaining` raises `ValueError`/`OverflowError` for a
//!     NaN/infinite cooldown — from `timedelta(seconds=...)` while building the
//!     query filter (position_manager.py:337) — which is reproduced here before
//!     the injected time math runs.

use serde::{Deserialize, Serialize};

use crate::engine::book_depth::{GuardError, GuardResult};
use crate::engine::pyconfig::{Num, or_zero};
use crate::engine::strategy::dca::{count_deployed_safety_orders, entry_trades_for_position};
use crate::engine::strategy::types::Position;

/// Port of `position_manager.all_positions_exhausted_safety_orders`: True when
/// every position has deployed `max_safety_orders` levels (or there are none,
/// which lets the first deal open). The count comes from the canonical
/// `count_deployed_safety_orders`/`entry_trades_for_position` helpers, so a
/// cascade fill (`dca_levels > 1`) and a short's sell-side entries are both
/// counted correctly.
pub fn all_positions_exhausted_safety_orders(
    positions: &[Position],
    max_safety_orders: i64,
) -> crate::engine::pyconfig::PyResult<bool> {
    if positions.is_empty() {
        return Ok(true);
    }
    for position in positions {
        let entry_trades = entry_trades_for_position(position);
        let safety_count = count_deployed_safety_orders(&entry_trades)?;
        if safety_count < max_safety_orders {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Port of the pure time math of `position_manager.get_deal_cooldown_remaining`.
///
/// The DB read and `utcnow()` stay at the Python boundary: `checked_at_micros`
/// is the resolved `now`, and `closed_at_micros` the last close the query
/// returned (`None` when none matched). Times are epoch microseconds so the
/// subtraction matches Python's `timedelta.total_seconds()` exactly.
///
/// Returns an int `0` on the early/absent paths (Python `return 0`) and on a
/// fully elapsed cooldown, a float otherwise — `max(x, 0)` keeps Python's type.
pub fn deal_cooldown_remaining(
    cooldown_seconds: f64,
    checked_at_micros: i64,
    closed_at_micros: Option<i64>,
) -> GuardResult<Num> {
    if cooldown_seconds <= 0.0 {
        return Ok(Num::Int(0));
    }
    // `timedelta(seconds=...)` raises before the row is ever read.
    if cooldown_seconds.is_nan() {
        return Err(GuardError::value("cannot convert float NaN to integer"));
    }
    if cooldown_seconds.is_infinite() {
        return Err(GuardError::overflow(
            "cannot convert float infinity to integer",
        ));
    }
    let Some(closed_at_micros) = closed_at_micros else {
        return Ok(Num::Int(0));
    };
    let delta_seconds = (checked_at_micros - closed_at_micros) as f64 / 1_000_000.0;
    let remaining = cooldown_seconds - delta_seconds;
    // `max(remaining, 0)`: NaN wins (the first argument), a negative becomes the
    // int `0`, and a zero/positive keeps the float.
    if remaining.is_nan() || remaining >= 0.0 {
        Ok(Num::Float(remaining))
    } else {
        Ok(Num::Int(0))
    }
}

/// The new lifetime totals `sell_bookkeeping._accumulate_close_totals` writes.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct CloseTotals {
    pub total_quote_received: f64,
    pub profit_quote: f64,
    pub profit_percentage: f64,
}

/// Port of `sell_bookkeeping._accumulate_close_totals`: folds one closing step
/// into the deal's lifetime totals (the single source of truth every close
/// path funnels through) and returns the new values explicitly.
///
/// The percentage is recomputed over the lifetime cost basis (lifetime
/// received minus lifetime exit fees minus lifetime profit, which reduces to
/// spent + entry fees); call it only after the step's exit fee is already on
/// `position.exit_fees_quote`. The returned `profit_quote` is Python's
/// `total_profit` return value.
///
/// The one exception mirrors Python: a no-prior plain full close stores the
/// caller-computed step percentage (`Some`, finite, no prior received or
/// profit) directly, because the reconstructed basis cancels
/// catastrophically at large magnitudes. Non-finite values and closes with
/// prior steps always reconstruct.
pub fn accumulate_close_totals(
    position: &Position,
    quote_received: f64,
    profit_quote: f64,
    profit_percentage: Option<f64>,
) -> CloseTotals {
    let prior_received = or_zero(position.total_quote_received);
    let prior_profit = or_zero(position.profit_quote);
    let total_received = prior_received + quote_received;
    let total_profit = prior_profit + profit_quote;
    let profit_percentage = match profit_percentage {
        Some(pct) if prior_received == 0.0 && prior_profit == 0.0 && pct.is_finite() => pct,
        _ => {
            let cost_basis = total_received - or_zero(position.exit_fees_quote) - total_profit;
            if cost_basis > 0.0 {
                total_profit / cost_basis * 100.0
            } else {
                0.0
            }
        }
    };
    CloseTotals {
        total_quote_received: total_received,
        profit_quote: total_profit,
        profit_percentage,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::strategy::types::{Position, Trade};

    fn pos() -> Position {
        Position::default()
    }

    /// A NaN lifetime field flows through `_accumulate_close_totals` exactly as
    /// Python's `float(getattr(...) or 0.0)` does: NaN is truthy, so it is kept
    /// (not replaced by 0.0), the total stays NaN, the cost basis is NaN and
    /// `cost_basis > 0` is False, so the percentage is 0.0.
    #[test]
    fn accumulate_nan_total_is_kept() {
        let position = Position {
            total_quote_received: Some(f64::NAN),
            profit_quote: Some(1.0),
            exit_fees_quote: Some(1.0),
            ..pos()
        };
        let out = accumulate_close_totals(&position, 20.0, 2.0, None);
        assert!(out.total_quote_received.is_nan());
        assert_eq!(out.profit_quote, 3.0);
        assert_eq!(out.profit_percentage, 0.0);
    }

    /// Canonical lifetime close: a no-prior plain full close stores the
    /// caller-computed step percentage instead of the cancelled
    /// reconstruction (spent 1, received 1e22 stores 1e24, not 0.0).
    #[test]
    fn accumulate_no_prior_close_stores_step_percentage() {
        let position = Position {
            total_quote_received: Some(0.0),
            profit_quote: Some(0.0),
            exit_fees_quote: Some(0.01),
            ..pos()
        };
        let out = accumulate_close_totals(&position, 1e22, 1e22, Some(1e24));
        assert_eq!(out.total_quote_received, 1e22);
        assert_eq!(out.profit_quote, 1e22);
        assert_eq!(out.profit_percentage, 1e24);
    }

    /// Non-finite step percentages never land on the position: they fall
    /// back to the reconstruction, exactly like Python.
    #[test]
    fn accumulate_non_finite_step_percentage_reconstructs() {
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let position = Position {
                total_quote_received: Some(0.0),
                profit_quote: Some(0.0),
                exit_fees_quote: Some(1.0),
                ..pos()
            };
            let out = accumulate_close_totals(&position, 230.0, 23.0, Some(bad));
            assert_eq!(out.profit_percentage, 23.0 / 206.0 * 100.0);
        }
    }

    /// A close with prior steps ignores the step percentage: the lifetime
    /// reconstruction rules, exactly like Python.
    #[test]
    fn accumulate_prior_steps_ignore_step_percentage() {
        let position = Position {
            total_quote_received: Some(110.0),
            profit_quote: Some(6.5),
            exit_fees_quote: Some(1.0),
            ..pos()
        };
        let out = accumulate_close_totals(&position, 115.0, 11.5, Some(11.165_048_543_689_322));
        assert_eq!(out.total_quote_received, 225.0);
        assert_eq!(out.profit_quote, 18.0);
        assert_eq!(out.profit_percentage, 18.0 / 206.0 * 100.0);
    }

    /// `max(x, 0)` keeps the int 0 on a fully elapsed cooldown but the float on
    /// an exact-in-time one; a NaN cooldown raises from `timedelta` first.
    #[test]
    fn cooldown_types_and_errors_match_python() {
        assert_eq!(
            deal_cooldown_remaining(60.0, 60_000_000, Some(0)).unwrap(),
            Num::Float(0.0)
        );
        assert_eq!(
            deal_cooldown_remaining(60.0, 61_000_000, Some(0)).unwrap(),
            Num::Int(0)
        );
        assert_eq!(
            deal_cooldown_remaining(60.0, 30_000_000, Some(0)).unwrap(),
            Num::Float(30.0)
        );
        assert_eq!(deal_cooldown_remaining(0.0, 0, None).unwrap(), Num::Int(0));
        assert_eq!(
            deal_cooldown_remaining(f64::NAN, 0, Some(0))
                .unwrap_err()
                .kind
                .name(),
            "ValueError"
        );
        assert_eq!(
            deal_cooldown_remaining(f64::INFINITY, 0, Some(0))
                .unwrap_err()
                .kind
                .name(),
            "OverflowError"
        );
        // -infinity takes the `<= 0` early return, like Python.
        assert_eq!(
            deal_cooldown_remaining(f64::NEG_INFINITY, 0, Some(0)).unwrap(),
            Num::Int(0)
        );
    }

    /// A cascade fill counts its `dca_levels`, and a short's entries are sells.
    #[test]
    fn so_exhaustion_counts_cascades_and_shorts() {
        let position = Position {
            direction: Some("short".to_string()),
            trades: vec![
                Trade {
                    side: Some("sell".into()),
                    dca_levels: Some(serde_json::json!(2)),
                    ..Trade::default()
                },
                Trade {
                    side: Some("buy".into()),
                    ..Trade::default()
                },
            ],
            ..pos()
        };
        assert!(all_positions_exhausted_safety_orders(std::slice::from_ref(&position), 1).unwrap());
        assert!(!all_positions_exhausted_safety_orders(&[position], 2).unwrap());
        assert!(all_positions_exhausted_safety_orders(&[], 5).unwrap());
    }
}
