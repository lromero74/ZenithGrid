//! Port of the new-position PREFLIGHT decisions from
//! `app/trading_engine/signal_processor/buy_decision.py`
//! (`_run_new_position_preflight`'s pure half and `_evaluate_blacklist_category`)
//! plus the stable-pair guard it imports
//! (`services/monitors/delisted_pair_monitor.is_stable_pair`).
//!
//! The admission check is fund-safety relevant: it is the fund-safety gate that
//! keeps concurrent deals at or below the budget-derived ceiling, and the claim
//! it takes is the slot the rest of the buy path must hand back. Python is
//! authoritative; `tests/golden_signal_buy.rs` pins these against
//! `parity/golden/signal_buy.json`.
//!
//! Left at the Python boundary:
//!   * `get_open_positions_count` (DB), the per-bot `asyncio.Lock`, the
//!     `_bot_ceiling_reservations` claim (ported in
//!     [`crate::engine::signal::buy_ceiling`]) and `db.commit()` for the persisted
//!     `soft_ceiling_effective_max`.
//!   * the `BlacklistedCoin` query — the selected entries arrive as data.
//!   * `logger.debug/info`.

use serde_json::{Map, Value};

use crate::engine::pyconfig::{PyResult, TypeError, truthy};
use crate::engine::signal::soft_ceiling::soft_ceiling_effective_deals;
use crate::pyfmt::py_str;

// ---------------------------------------------------------------------------
// stable / pegged pairs
// ---------------------------------------------------------------------------

/// `delisted_pair_monitor.STABLE_PAIRS` — stablecoins vs USD and wrapped/pegged
/// same-asset pairs (rarely move; not interesting for trading bots).
pub const STABLE_PAIRS: &[&str] = &[
    "USDC-USD",
    "USDT-USD",
    "DAI-USD",
    "GUSD-USD",
    "PAX-USD",
    "BUSD-USD",
    "USDP-USD",
    "PYUSD-USD",
    "EURC-USD",
    "EURT-USD",
    "USDS-USD",
    "USD1-USD",
    "WBTC-BTC",
    "CBBTC-BTC",
    "WETH-ETH",
    "CBETH-ETH",
    "LSETH-ETH",
    "MSOL-SOL",
    "JITOSOL-SOL",
];

/// `delisted_pair_monitor._STABLECOIN_TICKERS`.
pub const STABLECOIN_TICKERS: &[&str] = &[
    "USD", "USDC", "USDT", "DAI", "GUSD", "PAX", "BUSD", "USDP", "PYUSD", "EURC", "EURT", "USDS",
    "USD1",
];

/// Port of `delisted_pair_monitor.is_stable_pair`: an explicit STABLE_PAIRS entry,
/// or a stable-vs-stable cross pair (e.g. `DAI-USDC`) where both sides are known
/// stablecoins.
pub fn is_stable_pair(product_id: &str) -> bool {
    if STABLE_PAIRS.contains(&product_id) {
        return true;
    }
    if let Some((base, quote)) = product_id.split_once('-')
        && STABLECOIN_TICKERS.contains(&base)
        && STABLECOIN_TICKERS.contains(&quote)
    {
        return true;
    }
    false
}

/// `bot.strategy_config.get("skip_stable_pairs", True) if bot.strategy_config
/// else True` — an absent *or empty* config leaves the guard on (default True).
pub fn skip_stable_pairs(strategy_config: Option<&Map<String, Value>>) -> bool {
    match strategy_config {
        None => true,
        Some(cfg) if cfg.is_empty() => true,
        Some(cfg) => cfg.get("skip_stable_pairs").map(truthy).unwrap_or(true),
    }
}

/// The layer-2 stable-pair skip reason.
pub fn stable_pair_reason(product_id: &str) -> String {
    format!("{product_id} is a stable/pegged pair (skipped)")
}

// ---------------------------------------------------------------------------
// ceiling admission
// ---------------------------------------------------------------------------

/// Which cap the preflight names in its block reason.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CeilingType {
    SoftCeiling,
    MaxConcurrentDeals,
}

/// `"Soft ceiling" if is_soft_ceiling_enabled(bot) else "Max concurrent deals"`.
pub fn ceiling_type(soft_ceiling_enabled: bool) -> CeilingType {
    if soft_ceiling_enabled {
        CeilingType::SoftCeiling
    } else {
        CeilingType::MaxConcurrentDeals
    }
}

impl CeilingType {
    pub fn name(self) -> &'static str {
        match self {
            CeilingType::SoftCeiling => "Soft ceiling",
            CeilingType::MaxConcurrentDeals => "Max concurrent deals",
        }
    }
}

/// `f"{ceiling_type} reached ({projected_open}/{max_deals})"` — Python's f-string
/// renders `max_deals` with `str()`, so a raw float/`None`/string value is
/// rendered exactly as Python would (never coerced first).
pub fn ceiling_reached_reason(t: CeilingType, projected_open: i64, max_deals: &Value) -> String {
    format!(
        "{} reached ({projected_open}/{})",
        t.name(),
        py_str(max_deals)
    )
}

/// The outcome of the ceiling test: `projected_open = open + in_flight`, and when
/// `projected_open >= max_deals` the block reason.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Admission {
    pub projected_open: i64,
    pub blocked: bool,
    pub reason: String,
}

/// Port of the ceiling test inside `_run_new_position_preflight`:
///     projected_open = open_positions_count + in_flight
///     if projected_open >= max_deals:
///         ...
///         reason = f"{ceiling_type} reached ({projected_open}/{max_deals})"
/// `max_deals` is the raw `calculate_soft_ceiling` value, so a non-numeric one
/// raises TypeError at the comparison — exactly where Python raises (never
/// admitting a buy Python would refuse). On admission the caller claims a slot
/// ([`crate::engine::signal::buy_ceiling::CeilingReservations::claim`]).
pub fn admit_or_block(
    open_positions_count: i64,
    in_flight: i64,
    max_deals: &Value,
    ceiling_type: CeilingType,
) -> PyResult<Admission> {
    let projected_open = open_positions_count + in_flight;
    let deals = soft_ceiling_effective_deals(max_deals)?;
    if (projected_open as f64) >= deals {
        Ok(Admission {
            projected_open,
            blocked: true,
            reason: ceiling_reached_reason(ceiling_type, projected_open, max_deals),
        })
    } else {
        Ok(Admission {
            projected_open,
            blocked: false,
            reason: String::new(),
        })
    }
}

// ---------------------------------------------------------------------------
// blacklist categories
// ---------------------------------------------------------------------------

/// Port of the category classification in `_evaluate_blacklist_category`: the
/// `[TAG]` prefix of the stored reason, else `BLACKLISTED`.
pub fn blacklist_category(reason: &str) -> &'static str {
    if reason.starts_with("[APPROVED]") {
        "APPROVED"
    } else if reason.starts_with("[BORDERLINE]") {
        "BORDERLINE"
    } else if reason.starts_with("[QUESTIONABLE]") {
        "QUESTIONABLE"
    } else if reason.starts_with("[MEME]") {
        "MEME"
    } else {
        "BLACKLISTED"
    }
}

/// One `BlacklistedCoin` row as the decision reads it (`user_id`, `reason`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BlacklistEntry {
    /// `entry.user_id` (`None` = the global entry).
    pub user_id: Option<i64>,
    pub reason: Option<String>,
}

/// The row `_evaluate_blacklist_category` selects: the first user-specific entry,
/// else the first entry overall (`None` when there are none).
pub fn select_blacklist_entry(entries: &[BlacklistEntry]) -> Option<&BlacklistEntry> {
    entries
        .iter()
        .find(|e| e.user_id.is_some())
        .or_else(|| entries.first())
}

/// `bot.strategy_config["allowed_categories"]` with Python's `in` semantics.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AllowedCategories {
    /// No config value: only `APPROVED` is allowed.
    Default,
    List(Vec<String>),
    /// A bare string: Python's `coin_category in "APPROVED,..."` is a substring test.
    Str(String),
    /// A number/object: `in` raises TypeError (faithfully reproduced by
    /// [`AllowedCategories::contains`] returning `Err`).
    Unsupported,
}

impl AllowedCategories {
    /// `coin_category in allowed_categories`.
    pub fn contains(&self, category: &str) -> PyResult<bool> {
        match self {
            AllowedCategories::Default => Ok(category == "APPROVED"),
            AllowedCategories::List(items) => Ok(items.iter().any(|i| i == category)),
            AllowedCategories::Str(s) => Ok(s.contains(category)),
            AllowedCategories::Unsupported => {
                Err(TypeError("argument of type 'int' is not iterable".into()))
            }
        }
    }
}

/// Port of the `allowed_categories` read: `["APPROVED"]` unless the bot's strategy
/// config carries a truthy `allowed_categories` (an empty config is falsy).
pub fn resolve_allowed_categories(
    strategy_config: Option<&Map<String, Value>>,
) -> AllowedCategories {
    let raw = match strategy_config {
        None => None,
        Some(cfg) if cfg.is_empty() => None,
        Some(cfg) => cfg.get("allowed_categories").filter(|v| truthy(v)),
    };
    match raw {
        None => AllowedCategories::Default,
        Some(Value::Array(items)) => AllowedCategories::List(
            items
                .iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect(),
        ),
        Some(Value::String(s)) => AllowedCategories::Str(s.clone()),
        Some(_) => AllowedCategories::Unsupported,
    }
}

/// Port of `_evaluate_blacklist_category`'s decision: `(allowed, category,
/// block_reason)`. `reason` is the selected entry's reason (`None` and
/// present-`null` both read as `""`); `base_symbol` is the caller's
/// `product_id.split("-")[0]`.
pub fn evaluate_blacklist_category(
    base_symbol: &str,
    reason: Option<&str>,
    allowed_categories: &AllowedCategories,
) -> PyResult<(bool, String, String)> {
    let reason = reason.unwrap_or("");
    let category = blacklist_category(reason);
    if allowed_categories.contains(category)? {
        return Ok((true, category.to_string(), String::new()));
    }
    let category_tag = format!("[{category}] ");
    let block_reason = format!(
        "{base_symbol} is {category}: {}",
        reason.replace(&category_tag, "")
    );
    Ok((false, category.to_string(), block_reason))
}

/// `product_id.split("-")[0]` (the base symbol the blacklist is keyed on).
pub fn product_base(product_id: &str) -> &str {
    product_id.split('-').next().unwrap_or("")
}

/// The composed gate for one selected entry: `(allowed, block_reason)` where an
/// absent entry allows with an empty reason (Python's early return).
pub fn blacklist_gate(
    base_symbol: &str,
    entry: Option<&BlacklistEntry>,
    allowed_categories: &AllowedCategories,
) -> PyResult<(bool, String)> {
    match entry {
        None => Ok((true, String::new())),
        Some(e) => {
            let (allowed, _cat, reason) =
                evaluate_blacklist_category(base_symbol, e.reason.as_deref(), allowed_categories)?;
            Ok((allowed, reason))
        }
    }
}
