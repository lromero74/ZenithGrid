//! Port of the PURE budget-allocation logic of
//! `app/trading_engine/signal_processor/_shared._calculate_budget`, plus
//! `trading_engine/position_quote.deployed_quote` and
//! `position_manager.compute_grace_expanded_budget` (which the allocation calls).
//!
//! This is the SPLIT-vs-FULL deal-budget math that was a live production bug
//! (`prod bot 50: -14.938 USD` — a sibling deal's deployment was subtracted from
//! a new deal's own share). Python is authoritative and the branches are ported
//! verbatim; `tests/golden_signal_buy.rs` pins them against
//! `parity/golden/signal_buy.json`.
//!
//! Left at the Python boundary:
//!   * `exchange.calculate_market_budget` (the aggregate) and
//!     `bot.get_reserved_balance(aggregate)` — `reserved_balance` arrives as data.
//!   * the SQL `SUM(...)` over the pair's open positions — `total_in_positions`
//!     arrives as data (the direction-aware CASE is `deployed_quote`, ported here
//!     for the single-position read).
//!   * `trading_client.get_quote_balance` (the no-reserved-balance fallback).
//!   * `logger.info` / `ctx.budget_note` mutation (the note is returned).
//!
//! Reuse (never a duplicated formula): [`crate::engine::sizing`]'s
//! `calculate_expected_position_budget` / `calculate_max_deal_cost` are the
//! authoritative budget formulas — grace expands the *count*, not the formula —
//! and [`crate::engine::strategy::dca`]'s `entry_trades_for_position` /
//! `count_deployed_safety_orders` are the authoritative SO count.

use serde_json::{Map, Value, json};

use crate::engine::pyconfig::{
    Num, PyConfig, PyResult, TypeError, as_num, or_zero, py_float, py_int, truthy,
};
use crate::engine::sizing::{calculate_expected_position_budget, calculate_max_deal_cost};
use crate::engine::strategy::dca::{count_deployed_safety_orders, entry_trades_for_position};
use crate::engine::strategy::types::Position;

/// Port of `position_quote.deployed_quote`: quote actually deployed into a
/// position, direction-aware (shorts use `short_total_sold_quote`, longs use
/// `total_quote_spent`). Each read is Python's `float(v or 0.0)`, so a `-0.0`
/// column comes back as `+0.0` and NaN survives ([`or_zero`]).
pub fn deployed_quote(
    direction: Option<&str>,
    total_quote_spent: Option<f64>,
    short_total_sold_quote: Option<f64>,
) -> f64 {
    if direction == Some("short") {
        or_zero(short_total_sold_quote)
    } else {
        or_zero(total_quote_spent)
    }
}

/// [`deployed_quote`] for a position struct.
pub fn deployed_quote_of(position: &Position) -> f64 {
    deployed_quote(
        position.direction.as_deref(),
        position.total_quote_spent,
        position.short_total_sold_quote,
    )
}

/// `effective_max_deals if effective_max_deals is not None else
/// max(strategy_config.get("max_concurrent_deals", 1), 1)`.
pub fn deals_for_split(
    config: &Map<String, Value>,
    effective_max_deals: Option<i64>,
) -> PyResult<f64> {
    match effective_max_deals {
        Some(n) => Ok(n as f64),
        None => Ok(PyConfig(config)
            .num("max_concurrent_deals", Num::Int(1))?
            .f()
            .max(1.0)),
    }
}

/// `reserved_balance / deals_for_split` in SPLIT mode, else the whole
/// `reserved_balance`. A zero divisor raises, like Python's `ZeroDivisionError`
/// (CLAUDE.md rule 13: never let `x/0 -> Infinity` quietly clamp a budget).
pub fn per_position_budget(
    reserved_balance: f64,
    split_budget_across_pairs: bool,
    deals_for_split: f64,
) -> PyResult<f64> {
    if !split_budget_across_pairs {
        return Ok(reserved_balance);
    }
    if deals_for_split == 0.0 {
        return Err(TypeError("deals_for_split is zero".into()));
    }
    Ok(reserved_balance / deals_for_split)
}

/// Port of `position_manager.compute_grace_expanded_budget`: the just-in-time deal
/// budget once a deal has crossed into its GRACE safety orders. Returns 0.0 when
/// grace doesn't apply (the caller then leaves `max_quote_allowed` untouched).
pub fn grace_expanded_budget(
    config: &Map<String, Value>,
    deployed_safety_orders: i64,
    base_order_size: f64,
    aggregate_value: f64,
) -> PyResult<f64> {
    let int_or_zero = |key: &str| -> PyResult<i64> {
        match config.get(key).filter(|v| truthy(v)) {
            None => Ok(0),
            Some(v) => py_int(v),
        }
    };
    let configured = int_or_zero("max_safety_orders")?;
    let grace = int_or_zero("grace_safety_orders")?;
    if configured <= 0 || grace <= 0 || deployed_safety_orders < configured {
        return Ok(0.0);
    }
    let mut eff_config = config.clone();
    eff_config.insert("max_safety_orders".into(), json!(configured + grace));
    let expanded = calculate_expected_position_budget(&eff_config, aggregate_value)?;
    if expanded <= 0.0 {
        return calculate_max_deal_cost(&eff_config, base_order_size);
    }
    Ok(expanded)
}

/// `int(config.get("grace_safety_orders", 0) or 0) > 0`.
fn grace_configured(config: &Map<String, Value>) -> PyResult<bool> {
    match config.get("grace_safety_orders").filter(|v| truthy(v)) {
        None => Ok(false),
        Some(v) => Ok(py_int(v)? > 0),
    }
}

/// `(entries[0].quote_amount if entries else 0.0) or 0.0` via `float(...)`.
fn first_entry_base_size(entries: &[&crate::engine::strategy::types::Trade]) -> f64 {
    match entries.first() {
        None => 0.0,
        Some(t) => t
            .quote_amount
            .as_ref()
            .and_then(|v| py_float(v).ok())
            .unwrap_or(0.0),
    }
}

/// Plain-data inputs for [`allocate_budget`].
pub struct BudgetAllocationInputs<'a> {
    /// `bot.get_reserved_balance(aggregate_value)`.
    pub reserved_balance: f64,
    /// `bot.split_budget_across_pairs`.
    pub split_budget_across_pairs: bool,
    /// [`deals_for_split`]'s value.
    pub deals_for_split: f64,
    /// The existing deal when this is a safety order (DCA), else `None`.
    pub position: Option<&'a Position>,
    /// The SQL `SUM(deployed)` over the pair's open positions.
    pub total_in_positions: f64,
    pub product_id: &'a str,
    pub quote_currency: &'a str,
    /// `position.strategy_config_snapshot or {}` (only read for a position).
    pub strategy_config_snapshot: Option<&'a Map<String, Value>>,
    pub aggregate_value: f64,
}

/// The pure result of the allocation.
#[derive(Debug, Clone, PartialEq)]
pub struct BudgetAllocation {
    pub quote_balance: f64,
    /// `ctx.budget_note` (only set by the FULL-mode pool-exhausted branch).
    pub budget_note: Option<String>,
    /// The expanded `position.max_quote_allowed` when grace applied (Python
    /// mutates the position); `None` means unchanged.
    pub expanded_max_quote_allowed: Option<f64>,
}

/// Port of `_calculate_budget`'s `reserved_balance > 0` region, once the IO values
/// (`reserved_balance`, `total_in_positions`) are known.
pub fn allocate_budget(inputs: &BudgetAllocationInputs) -> PyResult<BudgetAllocation> {
    let per_position = per_position_budget(
        inputs.reserved_balance,
        inputs.split_budget_across_pairs,
        inputs.deals_for_split,
    )?;
    let mut note = None;
    let mut expanded = None;
    let mut quote_balance;

    match inputs.position {
        None => {
            if inputs.split_budget_across_pairs {
                // SPLIT mode: per_position is THIS deal's own share; siblings fund
                // their own share, so their deployment is NOT subtracted.
                quote_balance = per_position.min(inputs.reserved_balance);
            } else {
                // FULL mode: the whole pair draws from this pool, so siblings'
                // deployment IS subtracted; never negative.
                let pool_remaining = per_position - inputs.total_in_positions;
                if pool_remaining > 0.0 {
                    quote_balance = pool_remaining;
                } else {
                    quote_balance = 0.0;
                    if inputs.total_in_positions > 0.0 {
                        note = Some(format!(
                            "pair pool exhausted by sibling deal(s) on {} ({:.8} {} deployed ≥ this deal's {:.8} {} pool; incl. grace-SO over-allocation)",
                            inputs.product_id,
                            inputs.total_in_positions,
                            inputs.quote_currency,
                            per_position,
                            inputs.quote_currency,
                        ));
                    }
                }
            }
        }
        Some(position) => {
            // Pair-level remainder first, then (below) the deal's own allocated
            // budget when it has one.
            quote_balance = per_position - inputs.total_in_positions;
            if let Some(max_quote_allowed) = position.max_quote_allowed.filter(|v| *v != 0.0) {
                let deployed = deployed_quote_of(position);
                quote_balance = max_quote_allowed - deployed;
                let empty = Map::new();
                let cfg = inputs.strategy_config_snapshot.unwrap_or(&empty);
                if grace_configured(cfg)? {
                    // Python (`_shared._calculate_budget`):
                    //     entries = sorted(entry_trades_for_position(position),
                    //                      key=lambda t: t.timestamp)
                    // `sorted()` compares the key values pairwise, so with >= 2
                    // entries ANY None timestamp makes a comparison raise
                    // TypeError ("'<' not supported between instances of
                    // 'NoneType' and ..."); a single entry is never compared and
                    // so never raises. Mirrored exactly (no `unwrap_or` default).
                    let entries = entry_trades_for_position(position);
                    let mut sorted: Vec<&crate::engine::strategy::types::Trade> = entries.clone();
                    if sorted.len() >= 2 && sorted.iter().any(|t| t.timestamp.is_none()) {
                        return Err(TypeError(
                            "'<' not supported between instances of 'NoneType'".into(),
                        ));
                    }
                    // Stable order is preserved for equal/absent keys; the sort
                    // only runs over an all-present-timestamp list here.
                    sorted.sort_by(|a, b| {
                        a.timestamp
                            .partial_cmp(&b.timestamp)
                            .unwrap_or(std::cmp::Ordering::Equal)
                    });
                    let deployed_sos = count_deployed_safety_orders(&sorted)?;
                    let base_sz = first_entry_base_size(&sorted);
                    let eff_cost =
                        grace_expanded_budget(cfg, deployed_sos, base_sz, inputs.aggregate_value)?;
                    if eff_cost > max_quote_allowed {
                        expanded = Some(eff_cost);
                        quote_balance = eff_cost - deployed;
                    }
                }
            }
        }
    }

    Ok(BudgetAllocation {
        quote_balance,
        budget_note: note,
        expanded_max_quote_allowed: expanded,
    })
}

/// `strategy.config.get("base_order_size", 0.0) or 0.0` then `float(...)` — the
/// speculative bucket's intended cost basis.
pub fn base_order_size_or_zero(config: &Map<String, Value>) -> PyResult<f64> {
    let raw = config
        .get("base_order_size")
        .cloned()
        .unwrap_or_else(|| json!(0.0));
    let raw = if truthy(&raw) { raw } else { json!(0.0) };
    as_num(&raw, "base_order_size").map(Num::f)
}

/// Re-exported for callers that need the raw JSON shape of an allocation.
pub fn allocation_json(a: &BudgetAllocation) -> Value {
    let mut m = Map::new();
    m.insert("quote_balance".into(), json!(a.quote_balance));
    m.insert(
        "budget_note".into(),
        a.budget_note
            .clone()
            .map(Value::String)
            .unwrap_or(Value::Null),
    );
    m.insert(
        "expanded_max_quote_allowed".into(),
        a.expanded_max_quote_allowed
            .map(Value::from)
            .unwrap_or(Value::Null),
    );
    Value::Object(m)
}
