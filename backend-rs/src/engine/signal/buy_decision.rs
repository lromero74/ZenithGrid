//! Port of the PURE decision logic of
//! `app/trading_engine/signal_processor/buy_decision.py` (and the buy-path
//! helpers it uses from `cancel_safe.py`).
//!
//! This is the fund-safety-critical admission sequence: the stable-pair skip, the
//! ceiling admission + slot claim, the post-admission checks, the blacklist and
//! collapse gates, the strategy call, the quote-size override, and — crucially —
//! the rule that every path which does NOT reach `_execute_buy_trade` hands the
//! ceiling slot back. Python is authoritative; `tests/golden_signal_buy.rs` pins
//! these against `parity/golden/signal_buy.json`.
//!
//! Left at the Python boundary (documented at the call site):
//!   * `get_product_minimums` for the DCA rounding tolerance — both increments
//!     arrive as inputs ([`dca_rounding_tolerance`] is the pure formula).
//!   * `validate_order_size`, `exchange.get_balance` (TOCTOU), `check_buy_slippage`,
//!     `check_pair_tradable`/`venue_for_bot` — their outcomes/booleans arrive as
//!     data; the pure predicates ([`new_entry_slippage_guard_applies`],
//!     [`restricted_pair_guard_applies`], [`balance_toctou_hold_reason`]) are here.
//!   * `strategy.should_buy` — its result is injected
//!     ([`crate::engine::strategy::entry::should_buy`] is the port the real caller
//!     uses).
//!   * `_run_post_admission_checks` — already ported in
//!     [`crate::engine::signal::post_admission_checks`] and reused here.
//!   * the executors, DB writes, logging, and the `_fail_new_position` /
//!     `entry_authorization` / `OrderFinalizeFailedDuringCancellation` machinery.
//!
//! Reuse (never a duplicated formula): the admission/reservation machinery is
//! [`crate::engine::signal::buy_ceiling`], the stable-pair guard and blacklist
//! gates are [`crate::engine::signal::buy_preflight`], the post-admission checks
//! are [`crate::engine::signal::post_admission_checks`].

use serde_json::{Map, Value};

use crate::engine::pyconfig::PyResult;
use crate::engine::signal::buy_ceiling::CeilingReservations;
use crate::engine::signal::buy_preflight::{
    admit_or_block, is_stable_pair, skip_stable_pairs, stable_pair_reason,
};
use crate::engine::signal::post_admission_checks::run_post_admission_checks;

// ---------------------------------------------------------------------------
// small pure helpers
// ---------------------------------------------------------------------------

/// `max(base_increment * ctx.current_price, quote_increment)` — the DCA rounding
/// tolerance derived from the pair's product minimums.
pub fn dca_rounding_tolerance(
    base_increment: f64,
    current_price: f64,
    quote_increment: f64,
) -> f64 {
    (base_increment * current_price).max(quote_increment)
}

/// Port of `_apply_quote_amount_override`: cap a webhook/pre-analyzed quote size
/// override so it never oversizes the engine's amount or the available balance.
/// Cap order: `min(override, engine_quote_amount if set, quote_balance if > 0)`.
/// Any unusable override (missing, `None`, non-numeric, `<= 0`, NaN) leaves the
/// engine amount untouched.
pub fn apply_quote_amount_override(
    signal_data: Option<&Map<String, Value>>,
    quote_amount: Option<f64>,
    quote_balance: Option<f64>,
) -> Option<f64> {
    let raw = match signal_data {
        None => None,
        Some(sd) => sd.get("_quote_amount_override"),
    };
    let raw = match raw {
        None | Some(Value::Null) => return quote_amount,
        Some(v) => v,
    };
    // `float(raw)` inside a try/except: any failure returns the engine amount.
    // `float` (not `as_num`) so a numeric string parses, like Python.
    let override_ = match crate::engine::pyconfig::py_float(raw) {
        Ok(n) => n,
        Err(_) => return quote_amount,
    };
    if override_ <= 0.0 || override_.is_nan() {
        return quote_amount;
    }
    let mut capped = override_;
    if let Some(qa) = quote_amount.filter(|v| *v > 0.0) {
        capped = capped.min(qa);
    }
    if let Some(qb) = quote_balance.filter(|v| *v > 0.0) {
        capped = capped.min(qb);
    }
    if capped <= 0.0 {
        return quote_amount;
    }
    Some(capped)
}

/// Port of `_log_budget_blocker_if_applicable`'s predicate: whether a buy reason
/// names a budget/insufficient-funds blocker (case-insensitive substring).
pub fn is_budget_blocker_reason(buy_reason: Option<&str>) -> bool {
    let reason = buy_reason.unwrap_or("").to_lowercase();
    reason.contains("insufficient") || reason.contains("budget")
}

/// The stopped-bot, no-position reason.
pub const BOT_STOPPED_NO_POSITION_REASON: &str = "Bot is stopped - not opening new positions";

/// `f"Bot stopped, DCA check: {buy_reason}"`.
pub fn bot_stopped_dca_reason(buy_reason: &str) -> String {
    format!("Bot stopped, DCA check: {buy_reason}")
}

/// `f"Order size below exchange minimum: {validation_error}"`.
pub fn order_below_minimum_reason(validation_error: &str) -> String {
    format!("Order size below exchange minimum: {validation_error}")
}

/// `f"Insufficient {quote_currency} balance at execution time ({fresh:.8} < {amount:.8})"`.
pub fn balance_toctou_hold_reason(
    quote_currency: &str,
    fresh_available: f64,
    quote_amount: f64,
) -> String {
    format!(
        "Insufficient {quote_currency} balance at execution time ({fresh_available:.8} < {quote_amount:.8})"
    )
}

/// `f"Balance verification failed for {quote_currency}: {error}"`.
pub fn balance_verification_failed_reason(quote_currency: &str, error: &str) -> String {
    format!("Balance verification failed for {quote_currency}: {error}")
}

/// The TOCTOU guard's decision: a hold reason when the fresh balance is short.
pub fn balance_toctou_hold(
    quote_currency: &str,
    fresh_available: f64,
    quote_amount: f64,
) -> Option<String> {
    if fresh_available < quote_amount {
        Some(balance_toctou_hold_reason(
            quote_currency,
            fresh_available,
            quote_amount,
        ))
    } else {
        None
    }
}

/// `(bot.strategy_config or {}).get(exec_key, "market")` where `exec_key` is
/// `base_execution_type` for a base order and `dca_execution_type` for a safety
/// order. An absent config reads as an empty dict (the Python `or {}`), so a
/// missing key is `"market"`. `None` = the raw value is not a string (never
/// equals `"market"`).
pub fn execution_type_str(config: Option<&Map<String, Value>>, trade_type: &str) -> Option<String> {
    let key = if trade_type == "initial" {
        "base_execution_type"
    } else {
        "dca_execution_type"
    };
    let empty = Map::new();
    let config = config.unwrap_or(&empty);
    match config.get(key) {
        None => Some("market".to_string()),
        Some(Value::String(s)) => Some(s.clone()),
        Some(_) => None,
    }
}

/// `_prevalidate_new_entry_slippage`'s applicability: `base_execution_type` is
/// `market` (i.e. not explicitly a limit type) and `slippage_guard` is truthy.
pub fn new_entry_slippage_guard_applies(config: Option<&Map<String, Value>>) -> bool {
    let empty = Map::new();
    let config = config.unwrap_or(&empty);
    let base_market = match config.get("base_execution_type") {
        None => true,
        Some(Value::String(s)) => s == "market",
        Some(_) => false,
    };
    let guard = config
        .get("slippage_guard")
        .is_some_and(crate::engine::pyconfig::truthy);
    base_market && guard
}

/// The restricted-pair guard for a new entry:
/// `is_new_position and not is_short and market_type != "perps" and
/// base_execution_type == "market"`.
pub fn restricted_pair_guard_applies(
    is_new_position: bool,
    is_short: bool,
    market_type: &str,
    config: Option<&Map<String, Value>>,
) -> bool {
    is_new_position
        && !is_short
        && market_type != "perps"
        && execution_type_str(config, "initial").as_deref() == Some("market")
}

/// The restricted-pair guard for a DCA (existing-position) buy: the upstream
/// new-position check never runs for an existing position, so the guard is
/// replicated for a market safety order.
pub fn dca_restricted_pair_guard_applies(
    is_new_position: bool,
    market_type: &str,
    config: Option<&Map<String, Value>>,
) -> bool {
    if is_new_position || market_type == "perps" {
        return false;
    }
    execution_type_str(config, "dca").as_deref() == Some("market")
}

/// The DCA slippage guard:
/// `not is_new_position and dca_execution_type == "market" and slippage_guard`.
pub fn dca_slippage_guard_applies(
    is_new_position: bool,
    config: Option<&Map<String, Value>>,
) -> bool {
    if is_new_position {
        return false;
    }
    execution_type_str(config, "dca").as_deref() == Some("market")
        && config.is_some_and(|c| {
            c.get("slippage_guard")
                .is_some_and(crate::engine::pyconfig::truthy)
        })
}

/// Where `_dispatch_buy_order` routes an order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchRoute {
    Perps,
    Short,
    Long,
}

/// Port of the routing branch: perps bots → the perps executor; else a short
/// (sell-to-open) order; else the long buy.
pub fn dispatch_route(market_type: &str, is_short: bool) -> DispatchRoute {
    if market_type == "perps" {
        DispatchRoute::Perps
    } else if is_short {
        DispatchRoute::Short
    } else {
        DispatchRoute::Long
    }
}

/// `buy_budget_exhausted()`: too little pair time budget remains to safely
/// finalize a new buy (`remaining < ORDER_FINALIZE_RESERVE_SECONDS`); no deadline
/// (`None`) never defers.
pub const ORDER_FINALIZE_RESERVE_SECONDS: f64 = 45.0;

pub fn buy_budget_exhausted(remaining_pair_budget: Option<f64>) -> bool {
    remaining_pair_budget.is_some_and(|r| r < ORDER_FINALIZE_RESERVE_SECONDS)
}

// ---------------------------------------------------------------------------
// composed new-position decision
// ---------------------------------------------------------------------------

/// Plain-data inputs for [`decide_new_position`]. Everything the Python preflight
/// reads through IO arrives here as data.
pub struct NewPositionInputs<'a> {
    pub bot_id: i64,
    pub product_id: &'a str,
    /// `bot.strategy_config`.
    pub bot_strategy_config: Option<&'a Map<String, Value>>,
    /// `strategy.config`.
    pub strategy_config: &'a Map<String, Value>,
    /// `get_open_positions_count(db, bot)` (the locked re-fetch).
    pub open_positions_count: i64,
    /// The pre-computed soft-ceiling-clamped max deals — the RAW
    /// `calculate_soft_ceiling` value (Python returns
    /// `strategy.config.get("max_concurrent_deals", 1)` unconverted when the
    /// ceiling is disabled, and the ceiling comparison is its first numeric use).
    pub max_deals: &'a Value,
    /// `is_soft_ceiling_enabled(bot)` (names the cap in the block reason).
    pub soft_ceiling_enabled: bool,
    /// The injected `get_deal_cooldown_remaining` result.
    pub cooldown_remaining: Option<f64>,
    /// The injected `validate_speculative_entry` result (only read when the bot
    /// is speculative).
    pub spec_validation: Option<(bool, String)>,
    /// The injected blacklist gate: `(allowed, block_reason)` from
    /// `_evaluate_blacklist_category` (see
    /// [`crate::engine::signal::buy_preflight::evaluate_blacklist_category`] for
    /// the pure decision); an `Err` means Python raised.
    pub blacklist: PyResult<(bool, String)>,
    /// The collapse gate's `describe()` string when it blocks, else `None`.
    pub collapse_block: Option<String>,
    /// The injected `strategy.should_buy` result `(should_buy, quote_amount,
    /// buy_reason)`, or an `Err` where Python raised.
    pub strategy_result: PyResult<(bool, Option<f64>, String)>,
    pub signal_data: Map<String, Value>,
    /// `quote_balance` passed to `_apply_quote_amount_override`.
    pub quote_balance: Option<f64>,
}

/// The decision + the slot bookkeeping the caller can observe.
#[derive(Debug, Clone, PartialEq)]
pub struct BuyDecision {
    /// The preflight (stable/ceiling/post-admission) blocked before the gates.
    pub preflight_blocked: bool,
    pub should_buy: bool,
    /// The raw amount from Python's decision tuple (`_decide_buy` returns the int
    /// `0` on every blocked path, and the strategy's own float on a strategy
    /// block; only a strategy that returns `None` yields `None` here).
    pub quote_amount: Option<f64>,
    pub buy_reason: String,
    /// Whether a ceiling slot was claimed and (if claimed) handed back.
    pub admitted: bool,
    pub released: bool,
    pub projected_open: i64,
}

impl BuyDecision {
    fn blocked(
        reason: String,
        preflight_blocked: bool,
        admitted: bool,
        released: bool,
        projected_open: i64,
    ) -> Self {
        // Python (`buy_decision._decide_buy`): `return False, 0, reason` on every
        // blocked path — the int `0`, NOT `None`.
        BuyDecision {
            preflight_blocked,
            should_buy: false,
            quote_amount: Some(0.0),
            buy_reason: reason,
            admitted,
            released,
            projected_open,
        }
    }
}

/// Port of `_decide_buy`'s new-position branch: preflight (stable skip + ceiling
/// admission + post-admission checks) → blacklist → collapse → strategy →
/// override. Every path that does not reach `_execute_buy_trade` releases the
/// claimed slot; an injected `Err` (a Python exception) releases and propagates.
///
/// The reservation lives in `reservations`; on success the caller keeps the slot
/// until `_execute_buy_trade` releases it — [`BuyDecision`] reports `released`
/// so the composition is observable, and the caller must pair an unreleased
/// success with the eventual release.
pub fn decide_new_position(
    reservations: &mut CeilingReservations,
    inputs: &NewPositionInputs,
) -> PyResult<BuyDecision> {
    // Skip stable/pegged pairs (layer-2 safety check).
    if skip_stable_pairs(inputs.bot_strategy_config) && is_stable_pair(inputs.product_id) {
        return Ok(BuyDecision::blocked(
            stable_pair_reason(inputs.product_id),
            true,
            false,
            false,
            inputs.open_positions_count,
        ));
    }

    // Acquire the per-bot lock (the caller re-fetches the count under it); the
    // in-flight count is the reservation map's value.
    let in_flight = reservations.get(inputs.bot_id);
    let admission = admit_or_block(
        inputs.open_positions_count,
        in_flight,
        inputs.max_deals,
        crate::engine::signal::buy_preflight::ceiling_type(inputs.soft_ceiling_enabled),
    )?;
    if admission.blocked {
        return Ok(BuyDecision::blocked(
            admission.reason,
            true,
            false,
            false,
            admission.projected_open,
        ));
    }

    // Admitted: claim the slot before releasing the lock.
    let mut slot = reservations.claim(inputs.bot_id);

    // Everything below holds the slot; a failure must hand it back.
    let post = run_post_admission_checks(
        inputs.product_id,
        inputs.strategy_config,
        inputs.bot_strategy_config,
        inputs.cooldown_remaining,
        inputs.spec_validation.clone(),
    );
    let post = match post {
        Ok(p) => p,
        Err(e) => {
            reservations.release(&mut slot);
            return Err(e);
        }
    };
    if let Some(reason) = post {
        reservations.release(&mut slot);
        return Ok(BuyDecision::blocked(
            reason,
            true,
            true,
            true,
            admission.projected_open,
        ));
    }

    // Blacklist category gate.
    let (allowed, block_reason) = match &inputs.blacklist {
        Ok(v) => v.clone(),
        Err(e) => {
            reservations.release(&mut slot);
            return Err(e.clone());
        }
    };
    if !allowed {
        reservations.release(&mut slot);
        return Ok(BuyDecision::blocked(
            block_reason,
            true,
            true,
            true,
            admission.projected_open,
        ));
    }

    // Collapse gate (advisory: any error means no block, so `collapse_block` is
    // `None` on failure).
    if let Some(describe) = &inputs.collapse_block {
        let reason = format!("skipped: {describe}; no new deals (open deals unaffected)");
        reservations.release(&mut slot);
        return Ok(BuyDecision::blocked(
            reason,
            true,
            true,
            true,
            admission.projected_open,
        ));
    }

    let (should_buy, mut quote_amount, buy_reason) = match &inputs.strategy_result {
        Ok(v) => v.clone(),
        Err(e) => {
            reservations.release(&mut slot);
            return Err(e.clone());
        }
    };

    if should_buy {
        quote_amount = apply_quote_amount_override(
            Some(&inputs.signal_data),
            quote_amount,
            inputs.quote_balance,
        );
    } else {
        reservations.release(&mut slot);
    }

    Ok(BuyDecision {
        preflight_blocked: false,
        should_buy,
        quote_amount,
        buy_reason,
        admitted: true,
        released: !should_buy,
        projected_open: admission.projected_open,
    })
}

/// Port of `_decide_buy_bot_stopped`: a stopped bot never opens a new position;
/// an existing position still runs the DCA check (with the `"Bot stopped, DCA
/// check: "` prefix on a negative reason).
pub fn decide_bot_stopped(
    position_present: bool,
    strategy_result: PyResult<(bool, Option<f64>, String)>,
) -> PyResult<(bool, Option<f64>, String)> {
    if !position_present {
        // Python (`buy_decision._decide_buy_bot_stopped`):
        //     return False, 0, "Bot is stopped - not opening new positions"
        // — the int `0`, NOT `None`.
        return Ok((false, Some(0.0), BOT_STOPPED_NO_POSITION_REASON.to_string()));
    }
    let (should_buy, amount, reason) = strategy_result?;
    if should_buy {
        Ok((true, amount, reason))
    } else {
        Ok((false, amount, bot_stopped_dca_reason(&reason)))
    }
}
