//! Port of the PURE decision logic of
//! `app/trading_engine/signal_processor/sell_decision.py` (+
//! `app/trading_engine/execution_mode.py`'s resolver/mark price, which it
//! imports). Python is authoritative; `tests/golden_signal_sell.rs` pins these
//! against `parity/golden/signal_sell.json`.
//!
//! Formulas are reused, never re-derived: the strategy's exit gate is
//! [`crate::engine::strategy::should_sell`] (itself pinned by
//! `golden_strategy_decisions.rs`), the fee math is
//! [`crate::engine::pnl`], the indicators are [`crate::engine::indicators`].
//!
//! Documented divergences (none reachable from the golden):
//!   * The Python mark-profit gate wraps its body in `try/except` and returns the
//!     *exception text* in the reason. The text is language-specific; the Rust
//!     port returns the same `"Mark price profit verification failed: ..."`
//!     prefix and blocks, so the fail-closed outcome matches.
//!   * `str(kind)` of a non-scalar `exit_kind` uses serde's rendering, not
//!     Python's `repr` (only scalars are classified by the Python code).
//!   * `_build_market_context`'s "signal_data present but without indicators"
//!     collapses to `None` at the API boundary; the caller passes the parsed
//!     `signal_data["indicators"]` pairs (order preserved) or `None`.
//!   * Market context is assembled but never read by `should_sell`, so
//!     [`decide_sell`] does not build it (see
//!     [`crate::engine::signal::market_context::build_market_context`] for the
//!     standalone port).

use serde_json::{Map, Value, json};

use crate::engine::indicators::py_str;
use crate::engine::pnl::resolve_take_profit_mode;
use crate::engine::pyconfig::{PyResult, as_num, truthy};
use crate::engine::strategy::exits::{should_sell, should_sell_protective, strategy_tp_floor};
use crate::engine::strategy::types::{DecisionConfig, Position};
use crate::pyfmt::py_repr_float;

// `execution_mode.py` (the resolver, the modes and the ticker/mark-price reads)
// lives in [`crate::engine::execution`]; re-exported here so this module's
// importers (incl. `golden_signal_sell.rs`) are unchanged. One copy, rule 13.
pub use crate::engine::execution::{
    LIMIT, MARKET, POST_ONLY_LIMIT, mid_price, resolve_execution_type,
};

use crate::engine::book_depth::DEPTH_BLOCK_PREFIX;

// =========================================================================
// protective-exit classification
// =========================================================================

/// Port of `sell_decision._is_protective_exit`.
pub fn is_protective_exit(sell_reason: &str, signal_data: Option<&Map<String, Value>>) -> bool {
    let kind = signal_data.and_then(|sd| {
        sd.get("exit_kind")
            .filter(|v| truthy(v))
            .or_else(|| sd.get("exit_type").filter(|v| truthy(v)))
            .cloned()
    });
    if let Some(kind) = kind {
        let k = py_str(&kind).to_lowercase();
        if matches!(
            k.as_str(),
            "stop_loss"
                | "trailing_stop"
                | "trailing_stop_loss"
                | "tsl"
                | "trailing_tp"
                | "trailing_take_profit"
                | "ttp"
                // Explicit external sells (TradingView webhook) must market-fill
                | "webhook"
                | "force_market"
                | "force"
        ) {
            return true;
        }
        if matches!(k.as_str(), "take_profit" | "tp" | "signal" | "conditions") {
            return false;
        }
    }
    let r = sell_reason.to_lowercase();
    [
        "stop loss",
        "tsl triggered",
        "trailing stop",
        "trailing tp",
        "trailing take profit",
    ]
    .iter()
    .any(|token| r.contains(token))
}

/// `signal_data.get("_webhook_force_sell") or signal_data.get("_force_sell")`.
pub fn force_webhook(signal_data: &Map<String, Value>) -> bool {
    signal_data.get("_webhook_force_sell").is_some_and(truthy)
        || signal_data.get("_force_sell").is_some_and(truthy)
}

/// The pure sequence `_decide_and_execute_sell` runs once the sell reason is
/// known: classify `is_protective`, record `exit_trigger_reason`, and default
/// `exit_kind`. Returns `is_protective`.
pub fn classify_protective_exit(
    sell_reason: &str,
    signal_data: &mut Map<String, Value>,
    force_webhook: bool,
) -> bool {
    let is_protective = is_protective_exit(sell_reason, Some(signal_data)) || force_webhook;
    signal_data.insert(
        "exit_trigger_reason".to_string(),
        Value::String(sell_reason.to_string()),
    );
    if is_protective && !signal_data.get("exit_kind").is_some_and(truthy) {
        signal_data.insert(
            "exit_kind".to_string(),
            Value::String(
                if force_webhook {
                    "webhook"
                } else {
                    "protective"
                }
                .to_string(),
            ),
        );
    }
    is_protective
}

// =========================================================================
// the fee-calibrated mark-profit gate
// =========================================================================

/// Port of `_verify_mark_profit_allows_sell`. For a limit/post-only TP order the
/// sell is gated on the mark-price profit meeting `take_profit_percentage` net of
/// round-trip fees; the ticker is injected (the exchange call stays at the Python
/// boundary). Fails CLOSED on any computation error, exactly like Python.
pub fn verify_mark_profit_allows_sell(
    execution_type: &Value,
    position: &Position,
    config: &Map<String, Value>,
    ticker: Option<&Map<String, Value>>,
    current_price: f64,
) -> (bool, String) {
    match mark_profit_inner(execution_type, position, config, ticker, current_price) {
        Ok(both) => both,
        Err(e) => (
            false,
            format!("Mark price profit verification failed: {}", e.0),
        ),
    }
}

fn mark_profit_inner(
    execution_type: &Value,
    position: &Position,
    config: &Map<String, Value>,
    ticker: Option<&Map<String, Value>>,
    current_price: f64,
) -> PyResult<(bool, String)> {
    let et = execution_type.as_str();
    if et != Some(LIMIT) && et != Some(POST_ONLY_LIMIT) {
        return Ok((true, String::new()));
    }
    let mark_price = mid_price(ticker)?
        .filter(|v| *v != 0.0)
        .unwrap_or(current_price);
    let tp_pct = config
        .get("take_profit_percentage")
        .cloned()
        .unwrap_or_else(|| json!(3.0));

    // Direction-aware mark profit: a short's basis is the quote it sold and its
    // cost is buying the base back at mark — the long formula yields 0 for shorts.
    let direction = position.direction.as_deref().unwrap_or("long");
    let basis = if direction == "short" {
        position.short_total_sold_quote.unwrap_or(0.0)
    } else {
        position.total_quote_spent.unwrap_or(0.0)
    };
    let mark_profit = if direction == "short" {
        basis - position.short_total_sold_base.unwrap_or(0.0) * mark_price
    } else {
        position.total_base_acquired.unwrap_or(0.0) * mark_price - basis
    };
    let mark_profit_pct = if basis > 0.0 {
        mark_profit / basis * 100.0
    } else {
        0.0
    };
    // Raise the floor so the configured target is met NET of round-trip fees.
    let tp_floor = strategy_tp_floor(position, as_num(&tp_pct, "take_profit_percentage")?.f());

    if mark_profit_pct < tp_floor {
        return Ok((
            false,
            format!(
                "Conditions met but mark profit {mark_profit_pct:.2}% < {tp_floor:.2}% (net {}%)",
                py_str(&tp_pct)
            ),
        ));
    }
    Ok((true, String::new()))
}

// =========================================================================
// gate ordering
// =========================================================================

/// Injected inputs for [`check_sell_gates`]. The IO each gate reads (mark
/// profit, order-book slippage, the pending limit-close flags) arrives as data.
#[derive(Debug, Clone, Copy)]
pub struct SellGateInputs<'a> {
    pub is_protective: bool,
    /// `_verify_mark_profit_allows_sell`'s outcome (only read when non-protective).
    pub mark_profit_allowed: bool,
    pub mark_profit_reason: &'a str,
    /// `resolve_execution_type(position, config, "take_profit_order_type")`.
    pub execution_type: &'a Value,
    pub slippage_guard: bool,
    /// `check_sell_slippage`'s outcome (only read when the guard applies).
    pub slippage_proceed: bool,
    pub slippage_reason: Option<&'a str>,
    pub closing_via_limit: bool,
    /// Chunked-exit inputs, caller-computed (same pattern as slippage: the book
    /// fetch + `plan_chunked_exit` stay at the Python boundary).
    /// `Some(chunk)` when `plan_chunked_exit` returns chunk > 0 for a
    /// depth-blocked sell; `None` when the chunk path was not taken or paused.
    pub chunk_override: Option<f64>,
    /// Pause message when the chunk path was taken but no chunk clears the
    /// floor (`plan_chunked_exit` chunk == 0). `None` when the chunk path was
    /// not taken or succeeded. The book/minimums fetch failure arrives here
    /// as data (Rust has no book fetch).
    pub chunk_hold_reason: Option<&'a str>,
}

/// Port of `_check_sell_gates`: the pre-sell gate ordering. Returns the hold
/// reason of the FIRST failing gate, or `None` when the sell may proceed.
/// Mark-profit is skipped for protective exits; the slippage guard only runs for
/// a non-protective MARKET sell with `slippage_guard` on; the pending
/// limit-close dedupe only blocks non-protective sells.
pub fn check_sell_gates(inputs: &SellGateInputs) -> Option<String> {
    if !inputs.is_protective && !inputs.mark_profit_allowed {
        return Some(format!("Sell blocked: {}", inputs.mark_profit_reason));
    }
    if !inputs.is_protective
        && inputs.execution_type.as_str() == Some(MARKET)
        && inputs.slippage_guard
        && !inputs.slippage_proceed
    {
        let reason = inputs.slippage_reason.unwrap_or("None");
        // Depth-block only: the book cannot absorb the full size, so the
        // chunked exit (`chunked_exit.plan_chunked_exit`) gets a chance before
        // the slippage hold. Any other slippage reason is a hard hold.
        // Mirrors `sell_decision._check_sell_gates` (ladder mode is
        // Python-side; the golden has no ladder config, so chunk directly).
        if reason.starts_with(DEPTH_BLOCK_PREFIX) {
            if inputs.chunk_override.is_some_and(|c| c > 0.0) {
                // Chunk clears the floor: proceed to the pending-limit dedupe
                // (the caller records `_base_amount_override`/`chunked_exit`
                // on `signal_data`, as Python does before this step).
            } else if let Some(msg) = inputs.chunk_hold_reason {
                return Some(format!("Slippage guard: {msg}"));
            } else {
                // No chunk data (legacy callers): preserve the old hold.
                return Some(format!("Slippage guard: {reason}"));
            }
        } else {
            return Some(format!("Slippage guard: {reason}"));
        }
    }
    if inputs.closing_via_limit && !inputs.is_protective {
        return Some("Limit close order already pending".to_string());
    }
    None
}

// =========================================================================
// decide -> classify -> gate
// =========================================================================

/// Port of `_resolve_sell_decision`. `strategy_result` is the already-computed
/// `strategy.should_sell` output (ignored when the signal forces a sell).
/// Mutates `signal_data` (`exit_kind` default + `exit_trigger_reason`) exactly
/// like Python. Returns `(should_sell, sell_reason, force_webhook)`.
pub fn resolve_sell_decision(
    signal_data: &mut Map<String, Value>,
    strategy_result: (bool, String),
) -> (bool, String, bool) {
    if force_webhook(signal_data) {
        let sell_reason = match signal_data.get("exit_trigger_reason").filter(|v| truthy(v)) {
            Some(v) => py_str(v),
            None => "TradingView webhook sell".to_string(),
        };
        // `setdefault`: only a *missing* key is filled (present-null stays null).
        if !signal_data.contains_key("exit_kind") {
            signal_data.insert("exit_kind".to_string(), json!("webhook"));
        }
        signal_data.insert(
            "exit_trigger_reason".to_string(),
            Value::String(sell_reason.clone()),
        );
        (true, sell_reason, true)
    } else {
        let (should_sell, sell_reason) = strategy_result;
        (should_sell, sell_reason, false)
    }
}

/// Timeframes whose indicator calculation faulted, per Python's
/// `_resolve_sell_decision`: keys ending `_indicators_valid` whose value is
/// exactly `False` (`value is False`), suffix stripped, sorted.
pub fn invalid_timeframes(market_context: &Map<String, Value>) -> Vec<String> {
    let mut invalid: Vec<String> = market_context
        .iter()
        .filter(|(k, v)| k.ends_with("_indicators_valid") && matches!(v, Value::Bool(false)))
        .map(|(k, _)| k[..k.len() - "_indicators_valid".len()].to_string())
        .collect();
    invalid.sort();
    invalid
}

/// Port of `_resolve_sell_decision` WITH a market context (the plain
/// [`resolve_sell_decision`] is the empty-context case the golden
/// `resolve_sell_decision` section pins). `strategy_result` is the
/// already-computed full `should_sell` output; `protective_result` is the
/// already-computed `should_sell_protective` output, or `None` when the
/// strategy class provides no protective-only evaluation (Python looks the
/// method up on the class, so test doubles do not auto-vivify one).
/// Force sells are exempt from the guard. On an invalid-indicator cycle the
/// full evaluation is skipped: a protective result is honored, otherwise
/// the sell is skipped with Python's exact reason.
pub fn resolve_sell_decision_with_market_context(
    signal_data: &mut Map<String, Value>,
    strategy_result: (bool, String),
    protective_result: Option<(bool, String)>,
    market_context: Option<&Map<String, Value>>,
) -> (bool, String, bool) {
    if force_webhook(signal_data) {
        return resolve_sell_decision(signal_data, strategy_result);
    }
    let invalid = market_context.map(invalid_timeframes).unwrap_or_default();
    if invalid.is_empty() {
        return resolve_sell_decision(signal_data, strategy_result);
    }
    match protective_result {
        Some((should_sell, sell_reason)) => (should_sell, sell_reason, false),
        None => (
            false,
            format!(
                "Indicator calculation failed for {} — sell evaluation skipped this cycle",
                invalid.join(", ")
            ),
            false,
        ),
    }
}

/// Plain-data inputs for the composed sell decision (`_decide_and_execute_sell`'s
/// decision portion: resolve -> classify -> gates).
pub struct SellInputs<'a> {
    /// The strategy config (`should_sell` reads it).
    pub cfg: &'a DecisionConfig,
    /// `position.strategy_config_snapshot or {}` — the gates read this, not `cfg`.
    pub config: &'a Map<String, Value>,
    pub execution_override: Option<&'a Value>,
    pub signal_data: Map<String, Value>,
    pub position: Position,
    pub current_price: f64,
    pub now_epoch: f64,
    pub ticker: Option<&'a Map<String, Value>>,
    pub slippage_proceed: bool,
    pub slippage_reason: Option<&'a str>,
    pub closing_via_limit: bool,
    /// Caller-computed chunked-exit outcome for a depth-blocked sell (same
    /// pattern as slippage). `Some(chunk)` proceeds; `Some(msg)` pauses.
    pub chunk_override: Option<f64>,
    pub chunk_hold_reason: Option<&'a str>,
}

#[derive(Debug, Clone)]
pub struct SellDecision {
    pub should_sell: bool,
    pub sell_reason: String,
    pub force_webhook: bool,
    pub is_protective: bool,
    /// `Some(reason)` when a gate blocks (the caller records a hold).
    pub gate_hold: Option<String>,
    pub signal_data: Map<String, Value>,
    pub position: Position,
}

/// The composed sell decision: `resolve_sell_decision` ->
/// `classify_protective_exit` -> `check_sell_gates`, in that order (first
/// failing gate wins). Market context is deliberately not assembled here:
/// the Python code builds it but `should_sell` never reads it. Use
/// [`decide_sell_with_market_context`] when the assembled context is
/// available so the indicators_valid guard (M2) applies.
pub fn decide_sell(inputs: &mut SellInputs) -> PyResult<SellDecision> {
    decide_sell_inner(inputs, None)
}

/// [`decide_sell`] with the assembled market context, mirroring
/// `_decide_and_execute_sell` -> `_resolve_sell_decision`: when any
/// timeframe's indicators are invalid, the full `should_sell` evaluation is
/// NOT run at all — only the price-based protective evaluation
/// (`should_sell_protective`) runs, so a breached stop is still honored
/// while indicator-driven exits stay skipped. Force sells are exempt.
pub fn decide_sell_with_market_context(
    inputs: &mut SellInputs,
    market_context: &Map<String, Value>,
) -> PyResult<SellDecision> {
    decide_sell_inner(inputs, Some(market_context))
}

fn decide_sell_inner(
    inputs: &mut SellInputs,
    market_context: Option<&Map<String, Value>>,
) -> PyResult<SellDecision> {
    let cfg = inputs.cfg;
    let force = force_webhook(&inputs.signal_data);
    let invalid = market_context.map(invalid_timeframes).unwrap_or_default();
    let (strategy_result, protective_result) = if force {
        ((true, String::new()), None)
    } else if !invalid.is_empty() {
        // M2 fail-fast: never run the full evaluation on fabricated inputs.
        let protective = should_sell_protective(
            cfg,
            &mut inputs.position,
            inputs.current_price,
            inputs.now_epoch,
        )?;
        ((false, String::new()), Some(protective))
    } else {
        (
            should_sell(
                cfg,
                &inputs.signal_data,
                &mut inputs.position,
                inputs.current_price,
                inputs.now_epoch,
            )?,
            None,
        )
    };
    let (should_sell, sell_reason, force_out) = resolve_sell_decision_with_market_context(
        &mut inputs.signal_data,
        strategy_result,
        protective_result,
        market_context,
    );
    let is_protective = classify_protective_exit(&sell_reason, &mut inputs.signal_data, force_out);

    let execution_type = resolve_execution_type(
        inputs.execution_override,
        Some(inputs.config),
        "take_profit_order_type",
    );
    let (mark_allowed, mark_reason) = if is_protective {
        (true, String::new())
    } else {
        verify_mark_profit_allows_sell(
            &execution_type,
            &inputs.position,
            inputs.config,
            inputs.ticker,
            inputs.current_price,
        )
    };
    let slippage_guard = inputs.config.get("slippage_guard").is_some_and(truthy);
    // Chunked exit mutates `signal_data` before the pending-limit dedupe (even
    // when the dedupe later blocks): mirror `sell_decision._check_sell_gates`,
    // which sets `_base_amount_override`/`chunked_exit` once the chunk clears
    // the floor.
    let depth_blocked = !is_protective
        && execution_type.as_str() == Some(MARKET)
        && slippage_guard
        && !inputs.slippage_proceed
        && inputs
            .slippage_reason
            .unwrap_or("None")
            .starts_with(DEPTH_BLOCK_PREFIX);
    if depth_blocked && inputs.chunk_override.is_some_and(|c| c > 0.0) {
        inputs.signal_data.insert(
            "_base_amount_override".to_string(),
            json!(inputs.chunk_override.unwrap()),
        );
        inputs
            .signal_data
            .insert("chunked_exit".to_string(), json!(true));
    }
    let gate_hold = check_sell_gates(&SellGateInputs {
        is_protective,
        mark_profit_allowed: mark_allowed,
        mark_profit_reason: &mark_reason,
        execution_type: &execution_type,
        slippage_guard,
        slippage_proceed: inputs.slippage_proceed,
        slippage_reason: inputs.slippage_reason,
        closing_via_limit: inputs.closing_via_limit,
        chunk_override: inputs.chunk_override,
        chunk_hold_reason: inputs.chunk_hold_reason,
    });

    Ok(SellDecision {
        should_sell,
        sell_reason,
        force_webhook: force_out,
        is_protective,
        gate_hold,
        signal_data: std::mem::take(&mut inputs.signal_data),
        position: std::mem::take(&mut inputs.position),
    })
}

/// `resolve_take_profit_mode` is the one authoritative implementation in
/// [`crate::engine::pnl`]; `sell_decision._resolve_take_profit_mode` is a
/// duplicate, so this simply re-exports the shared one for callers of this module.
pub fn take_profit_mode(config: &Map<String, Value>) -> String {
    resolve_take_profit_mode(Some(config))
}

// =========================================================================
// chunked-exit phase 2: dust terminus + stall signal (caller-side data)
// =========================================================================

/// Dust-terminus predicate (mirror of `plan_chunked_exit`'s
/// `0 < remainder < min_base`): only a sub-minimum crumb remains, so chunking
/// is complete. The hold reason arrives as caller-side chunk data (same
/// pattern as the chunk path); the full-amount close lifecycle stays the sole
/// owner of dust closes.
pub fn is_dust_remainder(remainder: f64, min_base: f64) -> bool {
    remainder > 0.0 && remainder < min_base
}

/// Byte-mirror of the `chunked_exit.plan_chunked_exit` dust-terminus pause:
/// `f"Chunked exit paused: dust remainder {remainder} below minimum
/// {min_base} — chunking complete"`. `{remainder}`/`{min_base}` are Python
/// `str(float)`, hence `py_repr_float`.
pub fn chunk_dust_message(remainder: f64, min_base: f64) -> String {
    format!(
        "Chunked exit paused: dust remainder {} below minimum {} — chunking complete",
        py_repr_float(remainder),
        py_repr_float(min_base)
    )
}

/// Stall-signal predicate (mirror of `plan_chunked_exit`'s stall check): sold
/// chunks, an unchanged remainder, and a last fill older than the
/// `chunk_stall_minutes` window (default 30). Epoch seconds, like `now_epoch`.
/// Pure signal — the caller still holds.
pub fn is_stall_timed_out(
    chunks: u64,
    remainder_unchanged: bool,
    now_epoch: f64,
    last_chunk_epoch: f64,
    stall_minutes: f64,
) -> bool {
    chunks > 0 && remainder_unchanged && (now_epoch - last_chunk_epoch) / 60.0 > stall_minutes
}

/// Byte-mirror of the `chunked_exit.plan_chunked_exit` stall pause:
/// `f"Chunked exit paused: stalled — no fill progress since {ts} ({n} chunks
/// sold)"`. `{ts}` is caller-side data (`str(last_chunk_at)` in Python); the
/// Rust engine never formats timestamps.
pub fn chunk_stall_message(since_ts: &str, chunks: u64) -> String {
    format!(
        "Chunked exit paused: stalled — no fill progress since {since_ts} ({chunks} chunks sold)"
    )
}
