//! Port of the PURE execution-path helpers: sell-close clamping, the
//! stable-order identity gate, exchange-response parsing, and the maker-side
//! ticker reads. Python is authoritative (CLAUDE.md rule 13);
//! `tests/golden_exec_helpers.rs` pins every function bit-for-bit against
//! `parity/golden/exec_helpers.json`.
//!
//! Ported from:
//!   * `trading_engine/sell_executor.py` — `clamp_sell_base_amount`,
//!     `sell_fill_is_complete`
//!   * `trading_engine/buy_executor.py` — `_validate_stable_order_account`,
//!     `_resolve_buy_order_identity`
//!   * `trading_engine/order_submit.py` — `propguard_block_reason`,
//!     `extract_order_id`, `build_pending_order`
//!   * `trading_engine/execution_mode.py` — `strategy_needs_live_spread`,
//!     `passive_limit_price`, `ticker_spread_pct` (+ `resolve_execution_type`,
//!     `mid_price` and `side_price`, MOVED here from
//!     [`crate::engine::signal::sell_decision`] — this is their natural home
//!     and there must be exactly one copy, rule 13)
//!
//! `signal/sell_decision.rs` imports the three moved helpers back, so
//! `golden_signal_sell.rs` keeps reaching them and stays bit-exact.
//!
//! Reused, never re-derived (rule 13):
//!   * the base-amount flooring is [`crate::precision::floor_to_precision`],
//!     the single port of `product_precision.floor_to_precision`.
//!
//! The async/DB/exchange halves stay at the Python boundary: the `Bot`,
//! `Position` and exchange-response objects arrive here as plain data.
//!
//! Faithfulness notes:
//!   * `build_pending_order` builds the `PendingOrder` row with `utcnow()`;
//!     here the timestamp is injected (`created_at`) and the row is a plain
//!     data struct — no ORM.
//!   * `clamp_sell_base_amount` reproduces `math.floor`'s ValueError (NaN) /
//!     OverflowError (infinity) domain errors, which the shared
//!     `precision::floor_to_precision` does not; only the domain guard lives
//!     here, the flooring formula is still the shared helper.
//!   * `resolve_execution_type` with a NON-HASHABLE `execution_override`
//!     raises `TypeError` in Python (`override in _VALID_OVERRIDES`,
//!     execution_mode.py:57); the reused port treats it as "not a valid
//!     override". `positions.execution_override` is a text column the route
//!     constrains to {market, post_only_limit, null} (routes/positions.rs).
//!   * `propguard_block_reason` with a dict/list `error` would print Python's
//!     repr; the shared `pyfmt::py_str` renders serde JSON. `error` is always
//!     the string from `prop_guard._preflight_check`.
//!   * `passive_limit_price` / `ticker_spread_pct` / `mid_price` take the
//!     already-extracted ticker mapping (Python only ever passes
//!     `await exchange.get_ticker(...)`); the shared [`side_price`] is the
//!     `ticker.get(primary) or ticker.get(secondary) or 0` reader for all three.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::engine::book_depth::{GuardError, GuardResult};
use crate::engine::pyconfig::{PyResult, TypeError, py_float, truthy};
use crate::pyfmt::py_str;

/// Port of `sell_executor.SELL_BALANCE_HAIRCUT`.
pub const SELL_BALANCE_HAIRCUT: f64 = 0.999;

/// Port of `sell_executor.SELL_COMPLETE_FILL_RATIO`.
pub const SELL_COMPLETE_FILL_RATIO: f64 = 0.99;

// =========================================================================
// sell_executor.py
// =========================================================================

/// `floor_to_precision` with `math.floor`'s domain errors: a NaN scaled value
/// is a `ValueError` and an infinite one an `OverflowError` (product_precision
/// .py:143 raises from `math.floor`). The flooring formula itself is the shared
/// [`crate::precision::floor_to_precision`].
fn floor_to_precision_checked(amount: f64, precision: u8) -> GuardResult<f64> {
    let scaled = amount * 10f64.powi(i32::from(precision)) + 1e-6;
    if scaled.is_nan() {
        return Err(GuardError::value("cannot convert float NaN to integer"));
    }
    if scaled.is_infinite() {
        return Err(GuardError::overflow(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(crate::precision::floor_to_precision(amount, precision))
}

/// Port of `sell_executor.clamp_sell_base_amount`: sell the recorded base, or,
/// when the wallet is short, the available balance minus `SELL_BALANCE_HAIRCUT`
/// — both floored to the exchange's base precision. Returns
/// `(base_amount, clamped)`.
pub fn clamp_sell_base_amount(
    recorded: f64,
    available: f64,
    precision: u8,
) -> GuardResult<(f64, bool)> {
    let clamped = available < recorded; // strict: exactly at balance is NOT clamped
    let mut target = if clamped {
        available * SELL_BALANCE_HAIRCUT
    } else {
        recorded
    };
    if target < 0.0 {
        target = 0.0;
    }
    Ok((floor_to_precision_checked(target, precision)?, clamped))
}

/// Port of `sell_executor.sell_fill_is_complete`: True ONLY for a confirmed
/// fill covering at least `SELL_COMPLETE_FILL_RATIO` of the submitted amount
/// that received quote. NaN never passes (`NaN >= x` and `NaN <= 0` are both
/// false, exactly as in Python).
pub fn sell_fill_is_complete(
    reconciled: bool,
    actual_base_sold: f64,
    quote_received: f64,
    requested_base: f64,
) -> bool {
    if !reconciled || actual_base_sold <= 0.0 || quote_received <= 0.0 {
        return false;
    }
    if requested_base <= 0.0 {
        return false;
    }
    actual_base_sold >= requested_base * SELL_COMPLETE_FILL_RATIO
}

// =========================================================================
// buy_executor.py
// =========================================================================

/// `getattr(bot, "account_id", None)` / `getattr(bot, "id", None)` as data.
/// Absent and present-`null` both read as `Value::Null`, matching `getattr`'s
/// default vs. an explicit `None`.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct OrderIdentity {
    pub account_id: Value,
    pub bot_id: Value,
}

impl OrderIdentity {
    pub fn from_json(v: &Value) -> OrderIdentity {
        match v.as_object() {
            Some(obj) => OrderIdentity {
                account_id: obj.get("account_id").cloned().unwrap_or(Value::Null),
                bot_id: obj.get("bot_id").cloned().unwrap_or(Value::Null),
            },
            None => OrderIdentity::default(),
        }
    }
}

/// Python `isinstance(v, int) and not isinstance(v, bool)`.
fn py_is_int(v: &Value) -> Option<i64> {
    match v {
        Value::Bool(_) => None, // Python bools ARE ints, but the gate rejects them
        Value::Number(n) => n.as_i64(),
        _ => None,
    }
}

/// Python `v == expected_int` (numbers by value, bools as 0/1, everything else
/// unequal — never an error).
fn py_eq_int(v: &Value, expected: i64) -> bool {
    match v {
        Value::Number(n) => n.as_f64().is_some_and(|f| f == expected as f64),
        Value::Bool(b) => (*b as i64) == expected,
        _ => false,
    }
}

/// Port of `buy_executor._validate_stable_order_account`: the position's exact
/// account and bot must match the bot's, both positive ints, else ValueError.
pub fn validate_stable_order_account(
    bot: &OrderIdentity,
    position: &OrderIdentity,
) -> GuardResult<i64> {
    const REASON: &str = "stable order identity requires the position's exact account and bot";
    let Some(account_id) = py_is_int(&bot.account_id).filter(|a| *a > 0) else {
        return Err(GuardError::value(REASON));
    };
    let Some(bot_id) = py_is_int(&bot.bot_id).filter(|b| *b > 0) else {
        return Err(GuardError::value(REASON));
    };
    if !py_eq_int(&position.account_id, account_id) || !py_eq_int(&position.bot_id, bot_id) {
        return Err(GuardError::value(REASON));
    }
    Ok(account_id)
}

/// `entry_authorization`. `None` (the argument itself) is "no authorization";
/// `MissingAttribute` mirrors an object without `.stable_order_identity`, which
/// Python raises `AttributeError` for.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EntryAuthorization {
    /// `entry_authorization.stable_order_identity is None`
    IdentityNone,
    /// `entry_authorization.stable_order_identity`
    Identity(String),
    /// the attribute is absent entirely
    MissingAttribute,
}

impl EntryAuthorization {
    /// `null` -> `None`; `{"stable_order_identity": x}` -> `Identity*`;
    /// `{}` -> `MissingAttribute`.
    pub fn from_json(v: &Value) -> Option<EntryAuthorization> {
        let obj = v.as_object()?;
        Some(match obj.get("stable_order_identity") {
            None => EntryAuthorization::MissingAttribute,
            Some(Value::Null) => EntryAuthorization::IdentityNone,
            Some(Value::String(s)) => EntryAuthorization::Identity(s.clone()),
            Some(other) => EntryAuthorization::Identity(py_str(other)),
        })
    }
}

/// Port of `buy_executor._resolve_buy_order_identity`: an entry authorization
/// and an explicit client order id are mutually exclusive; a per-deal override
/// wins over the snapshot. Whenever the resolved id is present the stable-order
/// account gate runs.
pub fn resolve_buy_order_identity(
    bot: &OrderIdentity,
    position: &OrderIdentity,
    client_order_id: Option<&str>,
    entry_authorization: Option<&EntryAuthorization>,
) -> GuardResult<Option<String>> {
    let mut client_order_id = client_order_id.map(str::to_string);
    if let Some(auth) = entry_authorization {
        if client_order_id.is_some() {
            return Err(GuardError::value(
                "entry authorization and client order identity cannot both be supplied",
            ));
        }
        client_order_id = match auth {
            EntryAuthorization::IdentityNone => None,
            EntryAuthorization::Identity(s) => Some(s.clone()),
            EntryAuthorization::MissingAttribute => {
                return Err(GuardError::attribute(
                    "entry_authorization has no attribute 'stable_order_identity'",
                ));
            }
        };
    }
    if client_order_id.is_some() {
        validate_stable_order_account(bot, position)?;
    }
    Ok(client_order_id)
}

// =========================================================================
// order_submit.py
// =========================================================================

/// Port of `order_submit.propguard_block_reason`: the single
/// `blocked_by == "propguard"` gate. `error` defaults to
/// "Safety check failed" only when the key is ABSENT (a present `null` renders
/// "None", as Python's f-string does).
pub fn propguard_block_reason(order_response: &Map<String, Value>) -> Option<String> {
    if order_response.get("blocked_by").and_then(Value::as_str) != Some("propguard") {
        return None;
    }
    let error = order_response
        .get("error")
        .cloned()
        .unwrap_or_else(|| json!("Safety check failed"));
    Some(format!("PropGuard blocked: {}", py_str(&error)))
}

/// Port of `order_submit.extract_order_id` (:30-39). Returns the raw Python
/// value: a non-dict response is `""`, `success_response.order_id` wins over
/// the top-level `order_id`, and Python's `or` chain means a falsy
/// `null`/`0`/`""`/`false` falls through (so the result can be `None`, never
/// coerced to `""`).
pub fn extract_order_id(order_response: &Value) -> Value {
    let Some(obj) = order_response.as_object() else {
        return Value::String(String::new());
    };
    let empty = Value::Object(Map::new());
    let success_response = match obj.get("success_response") {
        Some(v) if truthy(v) => v.clone(),
        _ => empty,
    };
    let nested = success_response
        .as_object()
        .and_then(|m| m.get("order_id"))
        .cloned()
        .unwrap_or(Value::String(String::new()));
    if truthy(&nested) {
        return nested;
    }
    obj.get("order_id")
        .cloned()
        .unwrap_or(Value::String(String::new()))
}

/// The plain-data `PendingOrder` row `order_submit.build_pending_order` builds
/// (order_type=LIMIT, status=pending, `created_at` injected).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PendingOrder {
    pub position_id: Value,
    pub bot_id: Value,
    pub order_id: String,
    pub product_id: String,
    pub side: String,
    pub order_type: String,
    pub limit_price: f64,
    pub quote_amount: f64,
    pub base_amount: f64,
    pub trade_type: String,
    pub status: String,
    pub created_at: String,
    pub is_post_only: bool,
}

/// Port of `order_submit.build_pending_order` — the single construction site
/// for a freshly placed resting limit order. `created_at` is `utcnow()` in
/// Python and is injected here; the caller persists the struct.
#[allow(clippy::too_many_arguments)]
pub fn build_pending_order(
    position_id: Value,
    bot_id: Value,
    order_id: &str,
    product_id: &str,
    side: &str,
    limit_price: f64,
    quote_amount: f64,
    base_amount: f64,
    trade_type: &str,
    is_post_only: bool,
    created_at: &str,
) -> PendingOrder {
    PendingOrder {
        position_id,
        bot_id,
        order_id: order_id.to_string(),
        product_id: product_id.to_string(),
        side: side.to_string(),
        order_type: "LIMIT".to_string(),
        limit_price,
        quote_amount,
        base_amount,
        trade_type: trade_type.to_string(),
        status: "pending".to_string(),
        created_at: created_at.to_string(),
        is_post_only,
    }
}

// =========================================================================
// execution_mode.py
// =========================================================================

/// Port of `execution_mode.MARKET`.
pub const MARKET: &str = "market";
/// Port of `execution_mode.LIMIT`.
pub const LIMIT: &str = "limit";
/// Port of `execution_mode.POST_ONLY_LIMIT`.
pub const POST_ONLY_LIMIT: &str = "post_only_limit";

/// Port of `execution_mode.resolve_execution_type`. The raw config value is
/// returned (Python compares it directly, so a non-`"market"`/`"limit"` value
/// never equals a known mode). A junk per-deal override is ignored.
pub fn resolve_execution_type(
    execution_override: Option<&Value>,
    config: Option<&Map<String, Value>>,
    leg: &str,
) -> Value {
    if let Some(Value::String(s)) = execution_override
        && (s == MARKET || s == POST_ONLY_LIMIT)
    {
        return execution_override.unwrap().clone();
    }
    match config {
        Some(c) => c
            .get(leg)
            .cloned()
            .unwrap_or_else(|| Value::String(MARKET.to_string())),
        None => Value::String(MARKET.to_string()),
    }
}

/// `ticker.get(primary) or ticker.get(secondary) or 0` then `float(...)`.
/// The single reader shared by [`mid_price`], [`passive_limit_price`] and
/// [`ticker_spread_pct`].
fn side_price(ticker: &Map<String, Value>, primary: &str, secondary: &str) -> PyResult<f64> {
    let zero = json!(0);
    let v = match ticker.get(primary) {
        Some(v) if truthy(v) => v,
        _ => match ticker.get(secondary) {
            Some(v) if truthy(v) => v,
            _ => &zero,
        },
    };
    py_float(v)
}

/// Port of `execution_mode.mid_price`: mark price = midpoint of best bid/ask,
/// or `None` when either side is missing. `None` (a missing ticker) maps to a
/// Python `AttributeError`.
pub fn mid_price(ticker: Option<&Map<String, Value>>) -> PyResult<Option<f64>> {
    let t = ticker.ok_or_else(|| TypeError("ticker is not a mapping".into()))?;
    let best_bid = side_price(t, "best_bid", "bid")?;
    let best_ask = side_price(t, "best_ask", "ask")?;
    if best_bid > 0.0 && best_ask > 0.0 {
        Ok(Some((best_bid + best_ask) / 2.0))
    } else {
        Ok(None)
    }
}

/// Port of `execution_mode.strategy_needs_live_spread`: keeps a live spread
/// quote only for strategies (or nested condition configs) that can consume
/// `spread_pct`. The walk is over every nested dict value / list item.
pub fn strategy_needs_live_spread(
    strategy_type: Option<&str>,
    config: Option<&Map<String, Value>>,
) -> bool {
    if matches!(
        strategy_type,
        Some("market_making") | Some("spatial_arbitrage")
    ) {
        return true;
    }
    let Some(cfg) = config else {
        return false;
    };
    if cfg.is_empty() {
        return false;
    }
    let root = Value::Object(cfg.clone());
    let mut stack: Vec<&Value> = vec![&root];
    while let Some(item) = stack.pop() {
        match item {
            Value::Object(m) => {
                if m.contains_key("spread_pct") {
                    return true;
                }
                if m.get("type").and_then(Value::as_str) == Some("spread_pct") {
                    return true;
                }
                stack.extend(m.values());
            }
            Value::Array(a) => stack.extend(a.iter()),
            _ => {}
        }
    }
    false
}

/// Port of `execution_mode.passive_limit_price`: the maker-side "join the
/// touch" price (BUY → best bid, SELL → best ask). `None` when that side is
/// unavailable; a present-but-zero price is also `None`, while a NaN bid (from
/// an exchange `"nan"` string) is returned as-is, like Python's `price or None`.
pub fn passive_limit_price(
    side: &str,
    ticker: Option<&Map<String, Value>>,
) -> PyResult<Option<f64>> {
    let empty = Map::new();
    let ticker = ticker.unwrap_or(&empty); // `ticker = ticker or {}`
    let price = if side.to_uppercase() == "BUY" {
        side_price(ticker, "best_bid", "bid")?
    } else {
        side_price(ticker, "best_ask", "ask")?
    };
    if price == 0.0 {
        Ok(None)
    } else {
        Ok(Some(price))
    }
}

/// Port of `execution_mode.ticker_spread_pct`: the live bid/ask spread as a
/// percentage of the mid price, or `None` when either side is non-positive.
pub fn ticker_spread_pct(ticker: &Map<String, Value>) -> PyResult<Option<f64>> {
    let best_bid = side_price(ticker, "best_bid", "bid")?;
    let best_ask = side_price(ticker, "best_ask", "ask")?;
    if best_bid > 0.0 && best_ask > 0.0 {
        let mid = (best_bid + best_ask) / 2.0;
        if mid > 0.0 {
            return Ok(Some((best_ask - best_bid) / mid * 100.0));
        }
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn goldens() -> Map<String, Value> {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../parity/golden/exec_helpers.json"
        );
        let text = std::fs::read_to_string(path).unwrap();
        serde_json::from_str::<Value>(&text)
            .unwrap()
            .as_object()
            .unwrap()
            .clone()
    }

    /// The non-finite paths a real `float8` column can carry. These also ride
    /// in the golden through its `"nan"`/`"inf"` encoding; pinned here too so
    /// the surprising half of the semantics is explicit and red-first.
    ///
    /// Python oracle (`backend/venv/bin/python3`):
    ///
    ///   clamp(float("nan"), 1.0, 8)  -> ValueError            (math.floor)
    ///   clamp(float("nan"), nan, 8)  -> ValueError
    ///   clamp(1.0, float("nan"), 8)  -> (1.0, False)   <- NOT clamped: `nan < 1.0` is False
    ///   clamp(float("inf"), inf, 8)  -> OverflowError         (math.floor)
    ///   clamp(float("inf"), 1.0, 8)  -> (0.999, True)  <- clamped away from inf
    ///   clamp(1.0, float("inf"), 8)  -> (1.0, False)
    ///   clamp(-inf, -inf, 8)         -> (0.0, False)   (negative target clamps to 0)
    ///   clamp(inf, -inf, 8)          -> (0.0, True)
    #[test]
    fn clamp_non_finite_matches_python() {
        assert_eq!(
            clamp_sell_base_amount(f64::NAN, 1.0, 8)
                .unwrap_err()
                .kind
                .name(),
            "ValueError"
        );
        assert_eq!(
            clamp_sell_base_amount(f64::NAN, f64::NAN, 8)
                .unwrap_err()
                .kind
                .name(),
            "ValueError"
        );
        assert_eq!(
            clamp_sell_base_amount(f64::INFINITY, f64::INFINITY, 8)
                .unwrap_err()
                .kind
                .name(),
            "OverflowError"
        );
        assert_eq!(
            clamp_sell_base_amount(1.0, f64::NAN, 8).unwrap(),
            (1.0, false)
        );
        assert_eq!(
            clamp_sell_base_amount(f64::INFINITY, 1.0, 8).unwrap(),
            (0.999, true)
        );
        assert_eq!(
            clamp_sell_base_amount(1.0, f64::INFINITY, 8).unwrap(),
            (1.0, false)
        );
        assert_eq!(
            clamp_sell_base_amount(f64::NEG_INFINITY, f64::NEG_INFINITY, 8).unwrap(),
            (0.0, false)
        );
        assert_eq!(
            clamp_sell_base_amount(f64::INFINITY, f64::NEG_INFINITY, 8).unwrap(),
            (0.0, true)
        );
    }

    /// `sell_fill_is_complete` with a NaN size/request: the `<= 0` guards are
    /// false for NaN and the final `>=` is false too, so a NaN size or request
    /// never books. A NaN QUOTE, however, slips past `quote_received <= 0` and
    /// the fill is booked — the Python oracle returns True, and matching it is
    /// the point (bug-compatible, not "fixed").
    #[test]
    fn fill_complete_nan_semantics_match_python() {
        assert!(!sell_fill_is_complete(true, f64::NAN, 1.0, 1.0));
        assert!(!sell_fill_is_complete(true, 1.0, 1.0, f64::NAN));
        assert!(sell_fill_is_complete(true, 1.0, f64::NAN, 1.0));
        assert!(sell_fill_is_complete(true, f64::INFINITY, 1.0, 1.0));
    }

    /// A close exactly at the tolerance is complete; one ULP below is not.
    #[test]
    fn fill_complete_tolerance_is_inclusive() {
        let requested = 0.321_f64;
        assert!(sell_fill_is_complete(
            true,
            requested * SELL_COMPLETE_FILL_RATIO,
            1.0,
            requested
        ));
        assert!(!sell_fill_is_complete(
            true,
            requested * SELL_COMPLETE_FILL_RATIO * (1.0 - f64::EPSILON),
            1.0,
            requested
        ));
    }

    #[test]
    fn fixture_is_present() {
        assert!(goldens().contains_key("clamp_sell"));
    }
}
