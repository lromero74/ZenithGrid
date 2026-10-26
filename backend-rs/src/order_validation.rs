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
