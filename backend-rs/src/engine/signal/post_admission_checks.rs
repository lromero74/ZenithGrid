//! Port of `app/trading_engine/signal_processor/post_admission_checks.py`.
//!
//! Two things live here, both fund-safety relevant:
//!
//! 1. The **sellable minimum** (`min_sellable_quote` / `apply_sellable_floor`):
//!    the exchange applies the same `quote_min_size` to sells as to buys, so a
//!    buy that merely clears the buy minimum can leave a position worth less than
//!    the sell minimum after fee + base-increment flooring (take-profit could
//!    then never sell the dust). The Python implementation uses `decimal.Decimal`
//!    with `ROUND_CEILING`; this port uses `rust_decimal` over the same
//!    `Decimal(str(x))` values (via [`crate::pyfmt::py_repr_float`] and
//!    [`crate::stream::pydecimal`]) so the rounding is bit-exact.
//!
//! 2. The **post-admission checks** (`_run_post_admission_checks`): the deal
//!    cooldown and the account-level speculative bucket cap, in order.
//!
//! The product-minimums read, the cooldown DB read and the speculative-bucket
//! validation all stay at the Python boundary and arrive here as data. Python is
//! authoritative; `tests/golden_signal_sell.rs` pins this against
//! `parity/golden/signal_sell.json`.

use rust_decimal::Decimal;
use rust_decimal::RoundingStrategy;
use rust_decimal::prelude::ToPrimitive;
use serde_json::{Map, Value, json};

use crate::engine::indicators::py_str;
use crate::engine::pyconfig::{PyResult, TypeError, as_num, py_float, truthy};
use crate::pyfmt::py_repr_float;
use crate::stream::pydecimal::parse_py_decimal;

/// `SELLABLE_SAFETY_BUFFER` — spare headroom so price drift cannot push the
/// resulting position back under the sell minimum.
pub const SELLABLE_SAFETY_BUFFER: f64 = 0.15;
/// `SELLABLE_ASSUMED_FEE_RATE` — assumed taker fee for the floor (set above the
/// observed Coinbase low-volume taker so a rounding/tier difference never makes
/// the floor too low).
pub const SELLABLE_ASSUMED_FEE_RATE: f64 = 0.012;

/// The product minimums the floor needs (`get_product_minimums`).
#[derive(Debug, Clone, Copy)]
pub struct ProductMinimums {
    pub quote_min_size: f64,
    pub base_min_size: f64,
    pub base_increment: f64,
    pub quote_increment: f64,
}

impl ProductMinimums {
    /// `float(mins[key])` for the four keys; a missing/bad key raises (Python
    /// `KeyError`/`TypeError`), which the caller turns into a fail-open.
    pub fn from_json(v: &Value) -> PyResult<ProductMinimums> {
        let field = |key: &str| -> PyResult<f64> {
            let raw = v
                .get(key)
                .ok_or_else(|| TypeError(format!("minimums missing {key}")))?;
            py_float(raw)
        };
        Ok(ProductMinimums {
            quote_min_size: field("quote_min_size")?,
            base_min_size: field("base_min_size")?,
            base_increment: field("base_increment")?,
            quote_increment: field("quote_increment")?,
        })
    }
}

/// `Decimal(str(x))` — the exact decimal the float's Python `repr` denotes.
fn dec(x: f64) -> PyResult<Decimal> {
    parse_py_decimal(&Value::String(py_repr_float(x)))
        .map_err(|e| TypeError(format!("Decimal(str({x})): {e}")))
}

/// CPython's default `decimal` context precision
/// (`decimal.DefaultContext.prec`).
const PY_DECIMAL_PREC: u32 = 28;

/// Round a Decimal to [`PY_DECIMAL_PREC`] significant digits with
/// `ROUND_HALF_EVEN`, the CPython default context the Python arithmetic runs in.
/// `rust_decimal` carries up to 28 decimal *places*, while Python keeps 28
/// significant *digits*; without this extra step a division chain is off by an
/// ULP after the final `float()` conversion.
fn ctx_round(d: Decimal) -> Decimal {
    let digits = d.mantissa().unsigned_abs().to_string().len() as i64;
    if digits <= PY_DECIMAL_PREC as i64 {
        return d;
    }
    let target = d.scale() as i64 - (digits - PY_DECIMAL_PREC as i64);
    if target < 0 {
        // Beyond the fixed-point range at this precision; unreachable for the
        // magnitudes exchange minimums and prices take.
        return d;
    }
    d.round_dp_with_strategy(target as u32, RoundingStrategy::MidpointNearestEven)
}

fn py_mul(a: Decimal, b: Decimal) -> Decimal {
    ctx_round(a * b)
}

fn py_sub(a: Decimal, b: Decimal) -> Decimal {
    ctx_round(a - b)
}

/// CPython `Decimal.__truediv__` under the default context: the exact quotient
/// rounded to [`PY_DECIMAL_PREC`] significant digits with `ROUND_HALF_EVEN`.
///
/// `rust_decimal`'s own `/` keeps up to 28 decimal *places* and is not always
/// correctly rounded in the last place, which can leave a division chain one ULP
/// off after `float()`. This long-divides the (96-bit) mantissas exactly and
/// keeps one guard digit, so the result matches Python bit-for-bit.
fn py_div(a: Decimal, b: Decimal) -> Decimal {
    let fallback = || {
        let mut d = ctx_round(a / b);
        if d.is_zero() {
            d = Decimal::ZERO;
        }
        d
    };
    if b.is_zero() || a.is_zero() {
        return fallback();
    }
    let neg = a.is_sign_negative() != b.is_sign_negative();
    let num = a.mantissa().unsigned_abs();
    let den = b.mantissa().unsigned_abs();
    // value = (num / den) * 10^shift
    let shift: i64 = b.scale() as i64 - a.scale() as i64;

    let mut int_part = num / den;
    let mut rem = num % den;
    let mut all: Vec<u8> = Vec::new();
    if int_part == 0 {
        all.push(0);
    } else {
        let mut tmp = Vec::new();
        while int_part > 0 {
            tmp.push((int_part % 10) as u8);
            int_part /= 10;
        }
        all.extend(tmp.iter().rev());
    }
    let point = all.len() as i64;

    // Fractional digits: stop after PY_DECIMAL_PREC significant digits plus one
    // guard digit, or as soon as the division is exact.
    let mut sig: i64 = all.iter().skip_while(|&&d| d == 0).count() as i64;
    while sig <= PY_DECIMAL_PREC as i64 && rem != 0 {
        rem *= 10;
        let digit = (rem / den) as u8;
        rem %= den;
        all.push(digit);
        if digit != 0 || sig > 0 {
            sig += 1;
        }
    }

    let start = all.iter().position(|&d| d != 0).unwrap_or(all.len());
    let significant = (all.len() - start) as i64;
    let mut point = point;
    let mut kept = all.clone();
    if significant > PY_DECIMAL_PREC as i64 {
        let cut = all.len() - (significant - PY_DECIMAL_PREC as i64) as usize;
        let guard = all[cut];
        let round_up = if guard > 5 {
            true
        } else if guard < 5 {
            false
        } else if all[cut + 1..].iter().any(|&d| d != 0) {
            true
        } else {
            kept[cut - 1] % 2 == 1
        };
        kept.truncate(cut);
        if round_up {
            let mut i = kept.len();
            loop {
                if i == 0 {
                    kept.insert(0, 1);
                    point += 1;
                    break;
                }
                i -= 1;
                if kept[i] == 9 {
                    kept[i] = 0;
                } else {
                    kept[i] += 1;
                    break;
                }
            }
        }
    }

    let mantissa: i128 = kept.iter().fold(0i128, |acc, &d| acc * 10 + d as i128);
    let exp10 = point - kept.len() as i64 + shift;
    let built: Option<Decimal> = if exp10 >= 0 {
        u32::try_from(exp10)
            .ok()
            .and_then(|e| 10i128.checked_pow(e))
            .and_then(|f| mantissa.checked_mul(f))
            .and_then(|v| Decimal::try_from_i128_with_scale(v, 0).ok())
    } else {
        u32::try_from(-exp10)
            .ok()
            .and_then(|scale| Decimal::try_from_i128_with_scale(mantissa, scale).ok())
    };
    match built {
        Some(mut d) => {
            if neg {
                d = -d;
            }
            d
        }
        None => fallback(),
    }
}

/// `float(Decimal)`: the nearest `f64` (`ROUND_HALF_EVEN`).
/// `rust_decimal::to_f64` is not correctly rounded in the last place for every
/// value, while Rust's `f64::from_str` is; parsing the exact decimal string keeps
/// the final conversion bit-identical to CPython.
fn decimal_to_f64(d: Decimal) -> f64 {
    d.to_string()
        .parse::<f64>()
        .unwrap_or_else(|_| d.to_f64().unwrap_or(0.0))
}

/// Port of `min_sellable_quote`: the smallest quote buy whose resulting position
/// is still sellable. Returns `0.0` when the inputs are unusable.
pub fn min_sellable_quote(
    quote_min_size: f64,
    base_min_size: f64,
    base_increment: f64,
    quote_increment: f64,
    price: f64,
    fee_rate: f64,
    safety_buffer: f64,
) -> f64 {
    if price <= 0.0 || !(0.0..1.0).contains(&fee_rate) || !(0.0..1.0).contains(&safety_buffer) {
        return 0.0;
    }
    let compute = || -> PyResult<Decimal> {
        let p = dec(price)?;
        let fee = dec(fee_rate)?;
        let buf = dec(safety_buffer)?;
        let needed = dec(quote_min_size)?.max(py_mul(dec(base_min_size)?, p));
        if needed <= Decimal::ZERO {
            return Ok(Decimal::ZERO);
        }
        let mut base_needed = py_div(py_div(needed, py_sub(Decimal::ONE, buf)), p);
        let inc = dec(base_increment)?;
        if inc > Decimal::ZERO {
            base_needed = py_mul(py_div(base_needed, inc).ceil(), inc);
        }
        let mut quote = py_div(py_mul(base_needed, p), py_sub(Decimal::ONE, fee));
        let q_inc = dec(quote_increment)?;
        if q_inc > Decimal::ZERO {
            quote = py_mul(py_div(quote, q_inc).ceil(), q_inc);
        }
        Ok(quote)
    };
    match compute() {
        Ok(q) => decimal_to_f64(q),
        // Python would raise; the caller treats it as "no floor".
        Err(_) => 0.0,
    }
}

/// Port of `apply_sellable_floor`: raise a too-small buy to the sellable floor,
/// or refuse it. `minimums` is the injected `get_product_minimums` result —
/// on error this fails OPEN (amount unchanged), like Python.
pub fn apply_sellable_floor(
    quote_amount: Option<f64>,
    price: f64,
    budget_available: f64,
    minimums: PyResult<ProductMinimums>,
) -> (Option<f64>, Option<String>) {
    let Some(amount) = quote_amount else {
        return (None, None);
    };
    if amount <= 0.0 {
        return (Some(amount), None);
    }
    let Ok(mins) = minimums else {
        return (Some(amount), None);
    };
    let floor = min_sellable_quote(
        mins.quote_min_size,
        mins.base_min_size,
        mins.base_increment,
        mins.quote_increment,
        price,
        SELLABLE_ASSUMED_FEE_RATE,
        SELLABLE_SAFETY_BUFFER,
    );
    if floor <= 0.0 || amount >= floor {
        return (Some(amount), None);
    }
    if floor <= budget_available {
        return (Some(floor), None);
    }
    (
        None,
        Some(format!(
            "order below sellable minimum: needs ${floor:.2}, budget allows ${budget_available:.2}"
        )),
    )
}

/// Port of `_enforce_sellable_floor`: spot longs only. On a floor refusal the
/// ORIGINAL amount is kept and the caller records a hold with the capitalized
/// reason.
pub fn enforce_sellable_floor(
    direction: &str,
    market_type: &str,
    quote_amount: Option<f64>,
    price: f64,
    budget_available: f64,
    minimums: PyResult<ProductMinimums>,
) -> (Option<f64>, Option<String>) {
    if direction == "short" || market_type == "perps" {
        return (quote_amount, None);
    }
    let (amount, reason) = apply_sellable_floor(quote_amount, price, budget_available, minimums);
    match reason {
        None => (amount, None),
        Some(r) => {
            let mut chars = r.chars();
            let capitalized = match chars.next() {
                Some(first) => first.to_uppercase().collect::<String>() + chars.as_str(),
                None => r,
            };
            (quote_amount, Some(capitalized))
        }
    }
}

/// Port of `_run_post_admission_checks`: the deal cooldown and the speculative
/// bucket cap, in order. `cooldown_remaining` is the injected
/// `get_deal_cooldown_remaining` result and `spec_validation` the injected
/// `validate_speculative_entry` result. Returns `Some(reason)` when the entry is
/// blocked (the caller releases the ceiling slot), `None` when it may proceed.
pub fn run_post_admission_checks(
    product_id: &str,
    strategy_config: &Map<String, Value>,
    bot_strategy_config: Option<&Map<String, Value>>,
    cooldown_remaining: Option<f64>,
    spec_validation: Option<(bool, String)>,
) -> PyResult<Option<String>> {
    let deal_cooldown = strategy_config
        .get("deal_cooldown_seconds")
        .cloned()
        .unwrap_or_else(|| json!(0));
    let deal_cooldown = if truthy(&deal_cooldown) {
        deal_cooldown
    } else {
        json!(0)
    };
    let deal_cooldown = as_num(&deal_cooldown, "deal_cooldown_seconds")?.f();
    if deal_cooldown > 0.0 {
        let remaining = cooldown_remaining.unwrap_or(0.0);
        if remaining > 0.0 {
            return Ok(Some(format!(
                "Deal cooldown active for {product_id} ({}s remaining)",
                remaining.trunc() as i64
            )));
        }
    }

    // Speculative bucket hard cap (account-level).
    let is_speculative = bot_strategy_config
        .and_then(|c| c.get("is_speculative"))
        .map(py_str)
        .unwrap_or_default()
        .to_lowercase()
        == "true";
    if is_speculative {
        let (allowed, reason) = spec_validation.unwrap_or((true, String::new()));
        if !allowed {
            return Ok(Some(reason));
        }
    }
    Ok(None)
}

/// The intended cost basis the speculative check is called with:
/// `float(strategy.config.get("base_order_size", 0.0) or 0.0)`. Kept next to the
/// check so the caller reads the same key.
pub fn intended_cost_basis_usd(strategy_config: &Map<String, Value>) -> PyResult<f64> {
    let raw = strategy_config
        .get("base_order_size")
        .cloned()
        .unwrap_or_else(|| json!(0.0));
    let raw = if truthy(&raw) { raw } else { json!(0.0) };
    py_float(&raw)
}
