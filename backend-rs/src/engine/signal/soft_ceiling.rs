//! Port of the PURE logic of `app/trading_engine/soft_ceiling_config.py` plus the
//! budget-derived core of `signal_processor._shared.calculate_soft_ceiling`.
//!
//! The soft ceiling decides how many concurrent deals a bot's budget can afford
//! while still letting every deal meet the exchange's minimum order size — a
//! fund-safety gate, so the math and its clamp are ported bit-for-bit.
//!
//! Python is authoritative; `tests/golden_signal_buy.rs` pins these against
//! `parity/golden/signal_buy.json`.
//!
//! Left at the Python boundary (documented at the call site):
//!   * `exchange.calculate_market_budget` (the aggregate) — arrives as
//!     `total_budget` / `reserved_balance`.
//!   * `get_product_minimums` per representative quote — arrives through the
//!     `lookup` closure of [`largest_quote_minimum`]; the DB/network call stays
//!     in Python (or in the caller).
//!   * `apply_dynamic_ceiling` (DB read/write + throttle) — arrives as the
//!     `dynamic` result; an `Err` means the Python `except` kept the budget cap.
//!   * `logger.info` and the `math` import.
//!
//! Reuse (never a duplicated formula): none of the config reads are re-derived —
//! [`get_total_multiplier`] lives in [`crate::engine::sizing`], where the rest of
//! the sizing series lives (CLAUDE.md rule 13).

use serde_json::{Map, Value, json};

use crate::engine::pyconfig::{Num, PyResult, as_num, py_int, truthy};

/// Port of `soft_ceiling_config.is_soft_ceiling_enabled`. `column` is the bot's
/// `enable_soft_ceiling` attribute (`None` when absent); a *bool* column wins,
/// otherwise the strategy config's flag decides (default off).
pub fn is_soft_ceiling_enabled(
    column: Option<&Value>,
    strategy_config: Option<&Map<String, Value>>,
) -> bool {
    if let Some(Value::Bool(b)) = column {
        return *b;
    }
    match strategy_config {
        Some(cfg) => cfg.get("enable_soft_ceiling").is_some_and(truthy),
        None => false,
    }
}

/// Port of `soft_ceiling_config.get_configured_max_concurrent_deals`:
/// `int(max_concurrent_deals or max_concurrent_positions or 1)` (prefer the new
/// key; a falsy value falls back to the legacy key, then to 1).
pub fn get_configured_max_concurrent_deals(strategy_config: &Map<String, Value>) -> PyResult<i64> {
    let pick = ["max_concurrent_deals", "max_concurrent_positions"]
        .iter()
        .find_map(|k| strategy_config.get(*k).filter(|v| truthy(v)))
        .cloned()
        .unwrap_or_else(|| json!(1));
    py_int(&pick)
}

/// `product_id.split("-")[1] if "-" in product_id else "BTC"`.
fn quote_of(product_id: &str) -> &str {
    match product_id.split_once('-') {
        Some((_, q)) => q,
        None => "BTC",
    }
}

/// The representative product per quote currency (first pair of a quote wins),
/// in first-seen order — the half of `largest_quote_minimum` that is pure (one
/// minimum lookup per quote, not per pair).
pub fn quote_representatives(product_ids: &[String]) -> Vec<(String, String)> {
    let mut seen: Vec<(String, String)> = Vec::new();
    for pid in product_ids {
        let quote = quote_of(pid).to_string();
        if !seen.iter().any(|(q, _)| *q == quote) {
            seen.push((quote, pid.clone()));
        }
    }
    seen
}

/// Port of `soft_ceiling_config.largest_quote_minimum` with the product-minimums
/// read injected: `lookup(representative_pid)` returns the already-`float`ed
/// `quote_min_size` (`min_info.get("quote_min_size", 0.0001)`); an `Err` mirrors
/// the Python `except` and the pair is skipped. Returns 0.0 when nothing is known.
pub fn largest_quote_minimum<F>(representatives: &[(String, String)], mut lookup: F) -> f64
where
    F: FnMut(&str) -> PyResult<f64>,
{
    let mut max_min_quote = 0.0f64;
    for (_quote, pid) in representatives {
        if let Ok(min_quote) = lookup(pid)
            && min_quote > max_min_quote
        {
            max_min_quote = min_quote;
        }
    }
    max_min_quote
}

/// Port of `process_signal`'s gate for computing the aggregate BEFORE the soft
/// ceiling: only percentage-budget bots with the ceiling enabled need a real
/// aggregate value (passing 0 incorrectly clamps the ceiling to 1 while the UI
/// can show 2+). The `exchange.calculate_market_budget` call it guards stays at
/// the Python boundary (`__init__.py`).
///
/// ```python
/// aggregate_value_for_ceiling = None
/// if bot.budget_percentage > 0 and is_soft_ceiling_enabled(bot):
///     aggregate_value_for_ceiling = await exchange.calculate_market_budget(
///         quote_currency, bypass_cache=True)
/// ```
pub fn needs_aggregate_for_ceiling(budget_percentage: f64, soft_ceiling_enabled: bool) -> bool {
    budget_percentage > 0.0 && soft_ceiling_enabled
}

/// Port of `soft_ceiling_config.soft_ceiling_max`: deals a budget affords —
/// `floor(budget / deal cost)`, clamped to `1..user_max`. A non-positive budget or
/// deal cost means "one deal" (never a divide-by-zero / Infinity).
pub fn soft_ceiling_max(total_budget: f64, required_per_deal: f64, user_max: i64) -> i64 {
    if total_budget <= 0.0 || required_per_deal <= 0.0 {
        return 1;
    }
    let soft_max = (total_budget / required_per_deal).floor() as i64;
    (1).max(soft_max.min(user_max))
}

/// Plain-data inputs for [`calculate_soft_ceiling`].
pub struct SoftCeilingInputs<'a> {
    /// `is_soft_ceiling_enabled(bot)`.
    pub enabled: bool,
    /// `strategy.config` (the raw `max_concurrent_deals` read + the multiplier).
    pub config: &'a Map<String, Value>,
    /// `bot.get_reserved_balance(aggregate_value)`.
    pub total_budget: f64,
    /// `largest_quote_minimum(exchange, product_ids)` (0.0 when unknown).
    pub max_min_quote: f64,
    /// `apply_dynamic_ceiling`'s outcome: `Err` = the Python `except` (keep),
    /// `Ok(None)` = the toggle/history skipped it (keep), `Ok(Some(d))` = lower.
    pub dynamic: PyResult<Option<i64>>,
}

/// Port of `_shared.calculate_soft_ceiling` with the IO injected.
///
/// `multiplier` is computed lazily ([`crate::engine::sizing::get_total_multiplier`]
/// in the caller): Python only reaches step 2 after the budget and enabled
/// checks, so a config that would raise there never raises when it short-circuits.
///
/// Returns the Python value. Python's disabled branch is `_shared.py`
/// (deal-exchange Step 1c — before 1c it returned the raw config value;
/// the port now matches the current code):
///     if not is_soft_ceiling_enabled(bot):
///         configured = int(strategy.config.get("max_concurrent_deals", 1) or 1)
///         return configured  # + net borrowed slots via the resolver when
///                            # a DB is present; this pure port has no DB,
///                            # so it returns the configured int, exactly
///                            # Python's no-DB result.
/// The enabled branch returns the int `effective_max`.
pub fn calculate_soft_ceiling(
    inputs: &SoftCeilingInputs,
    multiplier: impl FnOnce() -> PyResult<f64>,
) -> PyResult<Value> {
    if !inputs.enabled {
        // `int(config.get("max_concurrent_deals", 1) or 1)`: a missing key
        // takes the `1` default and any falsy value (null/false/0/"")
        // falls back to 1 before the int conversion.
        let raw = inputs
            .config
            .get("max_concurrent_deals")
            .filter(|v| truthy(v))
            .cloned()
            .unwrap_or_else(|| json!(1));
        return Ok(json!(py_int(&raw)?));
    }
    if inputs.total_budget <= 0.0 {
        return Ok(json!(1));
    }
    let multiplier = multiplier()?;
    let mut max_min_quote = inputs.max_min_quote;
    if max_min_quote <= 0.0 {
        // Fallback for USD pairs.
        max_min_quote = 1.0;
    }
    let required_per_deal = max_min_quote * multiplier;
    let user_max = get_configured_max_concurrent_deals(inputs.config)?;
    let effective_max = soft_ceiling_max(inputs.total_budget, required_per_deal, user_max);

    // Dynamic decay (single choke point; default off, grid skips). A failure
    // keeps the budget-derived cap (the looser, never-surprising direction).
    match &inputs.dynamic {
        Err(_) | Ok(None) => Ok(json!(effective_max)),
        Ok(Some(d)) => Ok(json!(effective_max.min((*d).max(1)))),
    }
}

/// The first numeric use of a soft-ceiling result, mirroring
/// `_run_new_position_preflight`'s ceiling test:
///     projected_open = open_positions_count + in_flight
///     if projected_open >= max_deals:
/// A non-numeric raw value raises TypeError exactly there in Python
/// (`'>=' not supported between instances of 'int' and 'str'`); `int`/`float`/
/// `bool` convert as Python compares them, and a numeric string does NOT parse
/// (Python never coerces it at the comparison).
pub fn soft_ceiling_effective_deals(v: &Value) -> PyResult<f64> {
    as_num(v, "max_deals").map(Num::f)
}
