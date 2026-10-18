//! Python dict semantics over a JSON strategy config.
//!
//! `config.get(key, default)` returns the default only when the key is
//! absent; a present `null` is `None`. Arithmetic or ordering on a
//! non-number raises TypeError in Python; here that is `Err(TypeError)`,
//! which handlers turn into the same 500.

use serde_json::{Map, Value};

#[derive(Debug, Clone, PartialEq)]
pub struct TypeError(pub String);

pub type PyResult<T> = Result<T, TypeError>;

/// A numeric Python value: int (exact) or float.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Num {
    Int(i64),
    Float(f64),
}

impl Num {
    pub fn f(self) -> f64 {
        match self {
            Num::Int(i) => i as f64,
            Num::Float(f) => f,
        }
    }
    /// Python `**` for a non-negative integer exponent.
    pub fn pow_int(self, exp: u32) -> f64 {
        pow_num(self, Num::Int(exp as i64))
    }
}

/// Python `base ** exp`. Python ints are exact, so `int ** int` (non-negative
/// exponent) is computed as an integer before the float conversion; everything
/// else goes through `pow()` on doubles, like `float ** float` / `float ** int`.
/// An integer power too large for the machine falls back to `pow()` too — the
/// golden pins that the two agree for the sizes real configs reach.
pub fn pow_num(base: Num, exp: Num) -> f64 {
    match (base, exp) {
        (Num::Int(b), Num::Int(e)) if (0..=u32::MAX as i64).contains(&e) => b
            .checked_pow(e as u32)
            .map(|v| v as f64)
            .unwrap_or_else(|| (b as f64).powf(e as f64)),
        (b, e) => b.f().powf(e.f()),
    }
}

pub struct PyConfig<'a>(pub &'a Map<String, Value>);

/// Python `float(v)`: numbers pass through, bools are 0/1, and numeric strings
/// parse (whitespace stripped, `inf`/`nan` accepted).
pub fn py_float(v: &Value) -> PyResult<f64> {
    match v {
        Value::Number(n) => n
            .as_f64()
            .ok_or_else(|| TypeError("float(): not a number".into())),
        Value::Bool(b) => Ok(*b as i64 as f64),
        Value::String(s) => s
            .trim()
            .parse()
            .map_err(|_| TypeError(format!("float({s:?})"))),
        other => Err(TypeError(format!("float({other})"))),
    }
}

/// Python `int(v)`: bools are 0/1, floats truncate toward zero, integer strings
/// parse. (Python's underscore-separated digit strings and its arbitrary-
/// precision results for huge floats are not reproduced — a plan's
/// `order_number` is written by `build_safety_order_plan` as a plain int.)
pub fn py_int(v: &Value) -> PyResult<i64> {
    match v {
        Value::Number(n) => match n.as_i64() {
            Some(i) => Ok(i),
            None => Ok(n.as_f64().unwrap_or(f64::NAN) as i64),
        },
        Value::Bool(b) => Ok(*b as i64),
        Value::String(s) => s
            .trim()
            .parse()
            .map_err(|_| TypeError(format!("int({s:?})"))),
        other => Err(TypeError(format!("int({other})"))),
    }
}

pub fn as_num(v: &Value, key: &str) -> PyResult<Num> {
    match v {
        Value::Bool(b) => Ok(Num::Int(*b as i64)),
        Value::Number(n) => Ok(match n.as_i64() {
            Some(i) => Num::Int(i),
            None => Num::Float(n.as_f64().unwrap_or(f64::NAN)),
        }),
        other => Err(TypeError(format!("{key}: unsupported operand {other}"))),
    }
}

/// Reject a non-finite number, as Python's `math.isfinite` check does.
fn require_finite(n: Num, key: &str) -> PyResult<Num> {
    if !n.f().is_finite() {
        return Err(TypeError(format!("{key}: must be a finite number")));
    }
    Ok(n)
}

/// Port of `safety_order_calculator.numeric_config_value`: the *strict* numeric
/// read for the fixed-amount sizing keys (`base_order_btc`, `base_order_fixed`,
/// `safety_order_btc`). A present bool, null, string, array/object, or non-finite
/// number raises, like the Python `ValueError`.
///
/// Deliberately separate from `as_num`: other callers keep Python's arithmetic
/// truthiness / bool->0/1 coercion, which this read must not apply.
pub fn numeric_config_value(v: &Value, key: &str) -> PyResult<Num> {
    match v {
        Value::Number(n) => require_finite(
            match n.as_i64() {
                Some(i) => Num::Int(i),
                None => Num::Float(n.as_f64().unwrap_or(f64::NAN)),
            },
            key,
        ),
        other => Err(TypeError(format!("{key}: must be a number, got {other}"))),
    }
}

/// Python truthiness of a JSON value.
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Python `float(v or 0.0)` for an already-decoded `Option<f64>`: `None` and
/// either zero become `0.0` (a `-0.0` is falsy, so it normalises to `+0.0`),
/// while NaN is truthy and survives. The shared truthiness read for the
/// close-total and deployed-quote fields.
pub fn or_zero(v: Option<f64>) -> f64 {
    match v {
        Some(x) if x != 0.0 => x,
        _ => 0.0,
    }
}

impl PyConfig<'_> {
    pub fn raw(&self, key: &str) -> Option<&Value> {
        self.0.get(key)
    }
    /// `bool(config.get(key, default))`
    pub fn truthy_or(&self, key: &str, default: bool) -> bool {
        self.0.get(key).map(truthy).unwrap_or(default)
    }
    /// Numeric `config.get(key, default)` used in arithmetic/ordering.
    pub fn num(&self, key: &str, default: Num) -> PyResult<Num> {
        match self.0.get(key) {
            None => Ok(default),
            Some(v) => as_num(v, key),
        }
    }
    /// Strict numeric `config.get(key, default)` for the keys Python guards with
    /// `numeric_config_value`: absent -> default, else a present value must be a
    /// finite number.
    pub fn strict_num(&self, key: &str, default: Num) -> PyResult<Num> {
        match self.0.get(key) {
            None => Ok(default),
            Some(v) => numeric_config_value(v, key),
        }
    }
    /// `config.get(key, default)` compared with string literals.
    pub fn str_or(&self, key: &str, default: &'static str) -> Option<String> {
        match self.0.get(key) {
            None => Some(default.to_string()),
            Some(Value::String(s)) => Some(s.clone()),
            Some(_) => None, // non-string never equals a string literal
        }
    }
    /// A value passed to `range()`: must be an int (bool counts).
    pub fn range_arg(v: Num, key: &str) -> PyResult<u32> {
        match v {
            Num::Int(i) => Ok(i.clamp(0, u32::MAX as i64) as u32),
            Num::Float(_) => Err(TypeError(format!(
                "{key}: 'float' object cannot be interpreted as an integer"
            ))),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn numeric_config_value_rejects_bools_and_non_numbers() {
        for bad in [
            json!(true),
            json!(false),
            json!(null),
            json!("10"),
            json!("NaN"),
        ] {
            assert!(
                numeric_config_value(&bad, "base_order_btc").is_err(),
                "expected {bad} to raise"
            );
        }
        assert_eq!(
            numeric_config_value(&json!(0.0001), "base_order_btc").unwrap(),
            Num::Float(0.0001)
        );
        assert_eq!(
            numeric_config_value(&json!(3), "base_order_btc").unwrap(),
            Num::Int(3)
        );
    }

    #[test]
    fn numeric_config_value_rejects_non_finite_numbers() {
        // A non-finite f64 cannot ride in a serde_json number (it rejects the
        // token), so exercise the finite guard at the Num level as `as_num`
        // would hand it over.
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert!(require_finite(Num::Float(bad), "base_order_btc").is_err());
        }
        assert!(require_finite(Num::Float(1.5), "base_order_btc").is_ok());
    }

    /// `value or 0.0` keeps NaN, drops either zero (so `-0.0` becomes `+0.0`)
    /// and defaults an absent/`None` value — Python's truthiness exactly.
    #[test]
    fn or_zero_matches_python_or() {
        assert_eq!(or_zero(None), 0.0);
        assert_eq!(or_zero(Some(0.0)), 0.0);
        assert_eq!(or_zero(Some(-0.0)).to_bits(), 0.0_f64.to_bits());
        assert_eq!(or_zero(Some(-4.5)), -4.5);
        assert!(or_zero(Some(f64::NAN)).is_nan());
    }

    #[test]
    fn strict_num_defaults_only_when_absent() {
        let empty = Map::new();
        let c = PyConfig(&empty);
        assert_eq!(
            c.strict_num("base_order_btc", Num::Float(0.0001)).unwrap(),
            Num::Float(0.0001)
        );
        let present: Map<String, Value> =
            serde_json::from_str("{\"base_order_btc\": true}").unwrap();
        assert!(
            PyConfig(&present)
                .strict_num("base_order_btc", Num::Float(0.0001))
                .is_err()
        );
    }
}
