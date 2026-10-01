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
        match self {
            Num::Int(b) => b
                .checked_pow(exp)
                .map(|v| v as f64)
                .unwrap_or_else(|| (b as f64).powf(exp as f64)),
            Num::Float(b) => b.powf(exp as f64),
        }
    }
}

pub struct PyConfig<'a>(pub &'a Map<String, Value>);

fn as_num(v: &Value, key: &str) -> PyResult<Num> {
    match v {
        Value::Bool(b) => Ok(Num::Int(*b as i64)),
        Value::Number(n) => Ok(match n.as_i64() {
            Some(i) => Num::Int(i),
            None => Num::Float(n.as_f64().unwrap_or(f64::NAN)),
        }),
        other => Err(TypeError(format!("{key}: unsupported operand {other}"))),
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
