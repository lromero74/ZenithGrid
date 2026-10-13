//! Port of `app/trading_engine/signal_processor/collapse_gate.py`.
//!
//! The gate is ADVISORY: any error means no block, so a collapse-check outage can
//! never stop a bot from trading. The DB read (`get_new_deal_block`) stays at the
//! Python boundary and arrives here as [`PyResult`]; the fail-open decision and
//! the throttled warning are pure. Python is authoritative;
//! `tests/golden_signal_sell.rs` pins this against
//! `parity/golden/signal_sell.json`.

use serde_json::Value;

use crate::engine::pyconfig::PyResult;

/// `_COLLAPSE_WARN_INTERVAL` (seconds).
pub const COLLAPSE_WARN_INTERVAL: f64 = 600.0;

/// The base currency looked up: `ctx.product_id.split("-")[0]`.
pub fn collapse_product_base(product_id: &str) -> &str {
    product_id.split('-').next().unwrap_or("")
}

/// The outcome of one advisory collapse-risk read.
#[derive(Debug, Clone)]
pub struct CollapseGateOutcome {
    /// The lookup's value on success, `None` on error (`no block`).
    pub result: Option<Value>,
    /// The updated `_collapse_warn_last`.
    pub last_warn: Option<f64>,
    /// Whether the fail-open warning was emitted this call.
    pub warn: bool,
}

/// Port of `_safe_new_deal_block` with the DB read injected: `lookup` is the
/// `get_new_deal_block` result, `now` is `time.monotonic()`, and `last_warn` is
/// the module's `_collapse_warn_last`. Any error yields `result: None` (no block)
/// and, at most once per [`COLLAPSE_WARN_INTERVAL`], a warning.
pub fn safe_new_deal_block(
    lookup: PyResult<Option<Value>>,
    now: f64,
    last_warn: Option<f64>,
) -> CollapseGateOutcome {
    match lookup {
        Ok(result) => CollapseGateOutcome {
            result,
            last_warn,
            warn: false,
        },
        Err(_) => {
            let due = last_warn.is_none_or(|last| now - last >= COLLAPSE_WARN_INTERVAL);
            CollapseGateOutcome {
                result: None,
                last_warn: if due { Some(now) } else { last_warn },
                warn: due,
            }
        }
    }
}
