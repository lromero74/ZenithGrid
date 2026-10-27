//! Port of the pure validation core of
//! `backend/app/services/order_validation.py::validate_order_size`.
//!
//! Python's function is `async` only because it fetches/injects the product
//! minimums (`get_product_minimums`: cache read + exchange call). The
//! validation itself is pure and fund-safety relevant: the execution-time
//! backstop that refuses an order below the exchange `quote_min_size` /
//! `base_min_size`, in `Decimal(str(x))` arithmetic with exact error strings.
//!
//! Minimums arrive as data here, exactly like
//! [`crate::engine::signal::post_admission_checks::ProductMinimums`] — the
//! exchange read stays at the Python boundary. Unwired (no Rust caller; Python
//! owns every live order path): this is the pre-wiring gate, like
//! [`crate::precision`].
//!
//! Parity details pinned by `tests/order_validation.rs`:
//! * both minimum strings are parsed BEFORE any amount check, so a malformed
//!   `base_min_size` raises even when only a quote amount is supplied (Python
//!   `ConversionSyntax`);
//! * amounts render in messages with `str(float)` ([`crate::pyfmt::py_repr_float`]),
//!   so small sizes use exponent form (`1e-05`);
//! * minimums render with `str(Decimal(...))` ([`crate::stream::pydecimal::py_str`]),
//!   keeping trailing zeros (`1.00`);
//! * `+inf` passes (Python compares `Decimal('Infinity')` fine), `-inf` fails
//!   with an `-inf` message, and `nan` raises like `decimal.InvalidOperation`.
//!
//! **The one intentional divergence from Python** (orchestrator decision
//! #7812, on Sonnet's P2 parity finding #7811): Python builds
//! `Decimal(str(amount))`, which succeeds for every finite float, while
//! rust_decimal cannot represent a finite amount outside its 28-digit range —
//! so amounts such as `1e-30`, `1e-300`, `5e-324`, `1e29`, `1e30` and `1e300`
//! get an explicit **fail-closed `Err`** here instead of Python's verdict.
//! This is deliberate and on the refuse side: those are not realistic order
//! sizes, and a magnitude fallback would be new untested logic in a financial
//! path. It is pinned byte-for-byte by
//! `tests/order_validation.rs::amounts_outside_decimal_scale_fail_closed_and_differ_from_python`,
//! together with the in-range values (`-0.0`, `1.5e28`) that must keep exact
//! parity, so the divergence can neither widen nor change shape unnoticed.
//! `NaN` / `±inf` behaviour is unchanged and still matches Python. Revisit if
//! a real order size can ever reach this range.
//!
//! Two more pure helpers live here, both ported with their own oracle
//! vectors in `tests/order_validation.rs`:
//! * [`calculate_minimum_budget_percentage`] — the percentage core of
//!   `order_validation.py:188`, with the exchange read passed in as data;
//! * [`default_minimums`] — the `DEFAULT_MINIMUMS` fallback table
//!   (`:54`) that `get_product_minimums` returns when the exchange read fails.

use rust_decimal::Decimal;
use serde_json::Value;

use crate::pyfmt::py_repr_float;
use crate::stream::pydecimal::{parse_py_decimal, py_str};

/// The `get_product_minimums` fields the validator consumes (all four keys are
/// always present in Python's result).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OrderMinimums {
    pub quote_min_size: String,
    pub base_min_size: String,
    pub quote_currency: String,
    pub base_currency: String,
}

/// Python's `(bool, Optional[str])`: `(true, None)` when the order clears the
/// minimums, `(false, Some(msg))` with the exact Python message otherwise.
/// `Err` mirrors the exceptions Python raises (malformed minimum string,
/// `NaN` amount).
pub type ValidationResult = (bool, Option<String>);

/// `Decimal(str(text))`; `Err` mirrors `decimal.InvalidOperation`
/// (`ConversionSyntax`) for a malformed minimum string.
fn dec_min(text: &str) -> Result<Decimal, String> {
    parse_py_decimal(&Value::String(text.to_string()))
        .map_err(|e| format!("decimal.InvalidOperation (ConversionSyntax) on {text:?}: {e}"))
}

/// The amount side of the comparison. Python builds `Decimal(str(amount))`,
/// which represents infinities exactly; `NaN` then raises at comparison time.
enum Amount {
    Finite(Decimal),
    PosInf,
    NegInf,
}

/// Classify a float amount the way `Decimal(str(amount))` behaves in the
/// comparison. `Err` mirrors Python raising `decimal.InvalidOperation` for
/// `NaN`.
fn amount_of(value: f64) -> Result<Amount, String> {
    if value.is_nan() {
        return Err("decimal.InvalidOperation: comparison with NaN".to_string());
    }
    if value.is_infinite() {
        return Ok(if value > 0.0 {
            Amount::PosInf
        } else {
            Amount::NegInf
        });
    }
    let text = py_repr_float(value);
    parse_py_decimal(&Value::String(text.clone()))
        .map(Amount::Finite)
        .map_err(|e| format!("decimal.InvalidOperation on Decimal(str({text})): {e}"))
}

/// `Decimal(str(amount)) < min`; `+inf` never below, `-inf` always below.
fn below_minimum(value: f64, min: Decimal) -> Result<bool, String> {
    Ok(match amount_of(value)? {
        Amount::Finite(amount) => amount < min,
        Amount::PosInf => false,
        Amount::NegInf => true,
    })
}

/// `f"Order size {amount} {currency} is below minimum {minimum} {currency} for {product_id}"`
///
/// The ONE message builder: `amount` is already rendered (`str(float)` for
/// the float entry point below, `str(Decimal)` for the exact entry point),
/// so both paths share this exact format string and can never drift.
fn below_message(amount: &str, currency: &str, min: &Decimal, product_id: &str) -> String {
    format!(
        "Order size {amount} {currency} is below minimum {} {currency} for {product_id}",
        py_str(min)
    )
}

/// Port of `validate_order_size`: check the quote amount (if any) against
/// `quote_min_size`, then the base amount (if any) against `base_min_size`.
/// Quote wins when both are below; no amounts at all is valid.
pub fn validate_order_size(
    minimums: &OrderMinimums,
    product_id: &str,
    quote_amount: Option<f64>,
    base_amount: Option<f64>,
) -> Result<ValidationResult, String> {
    // Python parses both minimums up front, before touching any amount.
    let quote_min = dec_min(&minimums.quote_min_size)?;
    let base_min = dec_min(&minimums.base_min_size)?;

    if let Some(quote) = quote_amount
        && below_minimum(quote, quote_min)?
    {
        return Ok((
            false,
            Some(below_message(
                &py_repr_float(quote),
                &minimums.quote_currency,
                &quote_min,
                product_id,
            )),
        ));
    }

    if let Some(base) = base_amount
        && below_minimum(base, base_min)?
    {
        return Ok((
            false,
            Some(below_message(
                &py_repr_float(base),
                &minimums.base_currency,
                &base_min,
                product_id,
            )),
        ));
    }

    Ok((true, None))
}

/// Exact-decimal twin of [`validate_order_size`], for the pre-trade gate's
/// AUTHORITATIVE amounts (Codex HOLD #5686 / brief #5883):
/// `validate_order_size` takes the noisy `f64` the caller computed, while
/// this one takes the exact intent and the exact as-submitted `Decimal`s,
/// so a value that sits exactly on the minimum is judged as the decimal it
/// really is instead of through `str(float)` rounding.
///
/// Parity contract (all pinned by `tests/order_validation.rs` and
/// `tests/pretrade_gate.rs`):
/// * both minimum strings are parsed BEFORE any amount check, exactly like
///   the float path (a malformed `base_min_size` raises even when only a
///   quote amount is supplied);
/// * quote wins when both sides are below; no amounts is valid;
/// * the message text comes from the same [`below_message`] builder — the
///   amount renders as `str(Decimal)` (`py_str`, keeping trailing zeros,
///   e.g. `0.00` for a sub-minimum cent), the minimum as `str(Decimal)`.
///
/// The float entry point above is unchanged (same inputs, same bytes out);
/// nothing here converts an exact bound back to `f64`.
pub fn validate_order_size_decimal(
    minimums: &OrderMinimums,
    product_id: &str,
    quote_amount: Option<Decimal>,
    base_amount: Option<Decimal>,
) -> Result<ValidationResult, String> {
    // Python parses both minimums up front, before touching any amount.
    let quote_min = dec_min(&minimums.quote_min_size)?;
    let base_min = dec_min(&minimums.base_min_size)?;

    if let Some(quote) = quote_amount
        && quote < quote_min
    {
        return Ok((
            false,
            Some(below_message(
                &py_str(&quote),
                &minimums.quote_currency,
                &quote_min,
                product_id,
            )),
        ));
    }

    if let Some(base) = base_amount
        && base < base_min
    {
        return Ok((
            false,
            Some(below_message(
                &py_str(&base),
                &minimums.base_currency,
                &base_min,
                product_id,
            )),
        ));
    }

    Ok((true, None))
}

// --- RED stubs: the parity tests in `tests/order_validation.rs` are written
// first and fail against these; the implementation step replaces them.

/// Port of `calculate_minimum_budget_percentage` (order_validation.py:188) —
/// the pure core behind the exchange read.
///
/// Python:
/// ```text
/// if quote_balance <= 0: return 100.0
/// quote_min = Decimal(minimums["quote_min_size"])
/// min_percentage = (float(quote_min) / quote_balance) * 100
/// min_percentage = round(min_percentage * 10) / 10
/// ```
/// Parity points pinned by `tests/order_validation.rs`:
/// * the balance check runs FIRST, so `<= 0` returns `100.0` without ever
///   parsing the minimum (a malformed minimum is therefore not raised);
/// * `NaN` does NOT satisfy `<= 0`, so it falls through and Python's
///   `round()` raises `ValueError`, reported here as `Err`;
/// * infinity in the balance gives `0.0`, but an infinite percentage
///   (`round()` of `inf`) raises `OverflowError`;
/// * `round()` is ties-to-even (`12.5 -> 12`), then `/ 10`.
///
/// The minimum arrives as data — no exchange read, still unwired.
pub fn calculate_minimum_budget_percentage(
    quote_min_size: &str,
    quote_balance: f64,
) -> Result<f64, String> {
    if quote_balance <= 0.0 {
        return Ok(100.0);
    }

    // `Decimal(minimums["quote_min_size"])`: raises like Python for garbage.
    let quote_min = dec_min(quote_min_size)?;
    // `float(quote_min)`: correctly rounded decimal -> binary64.
    let quote_min = quote_min.to_string().parse::<f64>().map_err(|e| {
        format!("OverflowError: cannot convert Decimal({quote_min_size}) to float: {e}")
    })?;

    let scaled = (quote_min / quote_balance) * 100.0 * 10.0;

    // Python's `round()` raises before it can return.
    if scaled.is_nan() {
        return Err("ValueError: cannot convert float NaN to integer".to_string());
    }
    if scaled.is_infinite() {
        return Err("OverflowError: cannot convert float infinity to integer".to_string());
    }

    Ok(scaled.round_ties_even() / 10.0)
}

/// `DEFAULT_MINIMUMS` (order_validation.py:54): `(quote_currency,
/// quote_min_size, base_min_size)`, the documented fallback when the exchange
/// read fails. `"BTC"` is both a key and Python's default choice.
const DEFAULT_MINIMUMS: [(&str, &str, &str); 5] = [
    ("BTC", "0.0001", "0.00000001"),
    ("USD", "1.00", "0.00000001"),
    ("USDT", "10.00", "0.001"),
    ("USDC", "10.00", "0.001"),
    ("ETH", "0.001", "0.00000001"),
];

/// The fallback `get_product_minimums` returns when the exchange read raises
/// (order_validation.py:131-137), as data:
///
/// ```text
/// quote_currency = product_id.split("-")[1] if "-" in product_id else "BTC"
/// base_currency  = product_id.split("-")[0] if "-" in product_id else ""
/// defaults = DEFAULT_MINIMUMS.get(quote_currency, DEFAULT_MINIMUMS["BTC"]).copy()
/// ```
///
/// So an unknown quote currency gets BTC's numbers but keeps its own name,
/// `"A-B-C"` reads index 1 (not the last part), and a product without a dash
/// reports `quote_currency="BTC"`, `base_currency=""`. Unwired: Python's
/// exchange/cache path still owns every live minimums read.
pub fn default_minimums(product_id: &str) -> OrderMinimums {
    let parts: Vec<&str> = product_id.split('-').collect();
    let (quote_currency, base_currency) = if parts.len() >= 2 {
        (parts[1], parts[0])
    } else {
        ("BTC", "")
    };

    let (quote_min_size, base_min_size) = DEFAULT_MINIMUMS
        .iter()
        .find(|(currency, _, _)| *currency == quote_currency)
        .map(|(_, quote, base)| (*quote, *base))
        .unwrap_or(("0.0001", "0.00000001"));

    OrderMinimums {
        quote_min_size: quote_min_size.to_string(),
        base_min_size: base_min_size.to_string(),
        quote_currency: quote_currency.to_string(),
        base_currency: base_currency.to_string(),
    }
}
