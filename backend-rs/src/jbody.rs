//! Pydantic-v2-compatible JSON body validation for ported write routes.
//!
//! FastAPI validates request bodies with pydantic lax mode and returns 422
//! `{"detail": [{type, loc, msg, input, ctx?}]}`. The differential parity
//! suite compares these bodies byte-for-byte, so every message here is pinned
//! against probe output (see /tmp/probe_errors*.py) rather than written from
//! memory. Field order in the schema definition sets error order; path errors
//! come before query errors before body errors; auth-dependency failures (401)
//! take precedence over all of them (probe_order.py).

use axum::http::StatusCode;
use serde_json::{Map, Value, json};

use crate::error::ApiError;

fn err422(detail: Value) -> ApiError {
    ApiError {
        status: StatusCode::UNPROCESSABLE_ENTITY,
        detail,
        bearer_challenge: false,
        retry_after: None,
    }
}

/// Collected validation errors, returned as one FastAPI-style 422.
#[derive(Default)]
pub struct Errors {
    pub items: Vec<Value>,
}

impl Errors {
    pub fn push(&mut self, err: Value) {
        self.items.push(err);
    }

    pub fn body_missing(&mut self) {
        self.push(
            json!({"type": "missing", "loc": ["body"], "msg": "Field required", "input": null}),
        );
    }

    pub fn not_object(&mut self, value: &Value) {
        self.push(json!({
            "type": "model_attributes_type", "loc": ["body"],
            "msg": "Input should be a valid dictionary or object to extract fields from",
            "input": value,
        }));
    }

    pub fn finish(self) -> Result<(), ApiError> {
        if self.items.is_empty() {
            Ok(())
        } else {
            Err(err422(Value::Array(self.items)))
        }
    }
}

/// Parse a request body the way `await request.json()` + pydantic does:
/// empty body and JSON `null` both mean "no body" (`missing`, loc `["body"]`);
/// any non-object JSON means `model_attributes_type`.
pub fn parse_object(body: &[u8], errors: &mut Errors) -> Option<Map<String, Value>> {
    if body.is_empty() {
        errors.body_missing();
        return None;
    }
    let value: Value = match serde_json::from_slice(body) {
        Ok(v) => v,
        Err(e) => {
            // Uncovered edge (parity never sends malformed JSON): best-effort
            // json_invalid mirroring FastAPI's shape.
            errors.push(json!({
                "type": "json_invalid", "loc": ["body", e.line()],
                "msg": "JSON decode error", "input": {},
                "ctx": {"error": e.to_string()},
            }));
            return None;
        }
    };
    match value {
        Value::Null => {
            errors.body_missing();
            None
        }
        Value::Object(map) => Some(map),
        other => {
            errors.not_object(&other);
            None
        }
    }
}

/// Python `int(str)` syntax: trim, optional sign, digits with single
/// underscores between them. Returns the digits for range-independent use.
/// (Strict: no decimal point — `int("5.0")` raises, so path/query ints 422.)
fn int_digits(s: &str) -> Option<(bool, String)> {
    let t = s.trim();
    let (negative, body) = match t.as_bytes().first() {
        Some(b'-') => (true, &t[1..]),
        Some(b'+') => (false, &t[1..]),
        Some(_) => (false, t),
        None => return None,
    };
    if body.is_empty() || body.starts_with('_') || body.ends_with('_') || body.contains("__") {
        return None;
    }
    if !body.bytes().all(|b| b.is_ascii_digit() || b == b'_') {
        return None;
    }
    let digits: String = body.chars().filter(|c| *c != '_').collect();
    Some((negative, digits))
}

/// Strict integer for path/query params (FastAPI `int` annotation = `int()`).
/// Big values that overflow i64 stay valid: Python ints are unbounded and a
/// too-large id simply matches no row (404), it never 422s.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum StrictInt {
    Invalid,
    Big,
    Small(i64),
}

pub fn parse_strict_int(raw: &str) -> StrictInt {
    match int_digits(raw) {
        None => StrictInt::Invalid,
        Some((negative, digits)) => {
            let trimmed = digits.trim_start_matches('0');
            let digits = if trimmed.is_empty() { "0" } else { trimmed };
            match digits.parse::<i64>() {
                Ok(v) => StrictInt::Small(if negative { -v } else { v }),
                Err(_) => StrictInt::Big,
            }
        }
    }
}

pub fn path_int_param(errors: &mut Errors, name: &str, raw: &str) -> Option<i64> {
    match parse_strict_int(raw) {
        StrictInt::Small(v) => Some(v),
        // No real row can have such an id; callers treat it as "not found".
        StrictInt::Big => Some(i64::MAX),
        StrictInt::Invalid => {
            errors.push(json!({
                "type": "int_parsing", "loc": ["path", name],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": raw,
            }));
            None
        }
    }
}

/// Query `?name=` strict int (absent -> None, no error).
pub fn query_int_param(
    query: &std::collections::HashMap<String, String>,
    errors: &mut Errors,
    name: &str,
) -> Option<i64> {
    let raw = query.get(name)?;
    match parse_strict_int(raw) {
        StrictInt::Small(v) => Some(v),
        StrictInt::Big => Some(i64::MAX),
        StrictInt::Invalid => {
            errors.push(json!({
                "type": "int_parsing", "loc": ["query", name],
                "msg": "Input should be a valid integer, unable to parse string as an integer",
                "input": raw,
            }));
            None
        }
    }
}

/// Pydantic lax int from a JSON value. Bool -> 1/0; integral floats ok
/// (huge ones saturate, like big ints); fractional floats ->
/// `int_from_float`; numeric strings strict; null and arrays/objects ->
/// `int_type`.
pub fn parse_lax_int(v: &Value) -> Result<i64, &'static str> {
    match v {
        Value::Bool(b) => Ok(i64::from(*b)),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(i)
            } else if let Some(u) = n.as_u64() {
                // Python ints are unbounded: a too-large id stays valid and
                // simply matches no row downstream. Saturate, like the
                // string path below.
                Ok(i64::try_from(u).unwrap_or(i64::MAX))
            } else if let Some(f) = n.as_f64() {
                if f.fract() != 0.0 {
                    Err("int_from_float")
                } else if f >= i64::MIN as f64 && f <= i64::MAX as f64 {
                    Ok(f as i64)
                } else {
                    // Integral but beyond i64 (serde_json parses 20-digit
                    // JSON ints as f64): a valid huge int in Python.
                    Ok(i64::MAX)
                }
            } else {
                Err("int_from_float")
            }
        }
        // Pydantic lax int-from-str also accepts a zero-only fractional part
        // ("5.0" -> 5, probed 2026-09-28); anything else dotted is int_parsing.
        Value::String(s) => match lax_int_digits(s) {
            None => Err("int_parsing"),
            Some((negative, digits)) => {
                let trimmed = digits.trim_start_matches('0');
                let digits = if trimmed.is_empty() { "0" } else { trimmed };
                match digits.parse::<i64>() {
                    Ok(n) => Ok(if negative { -n } else { n }),
                    // Unbounded in Python; saturate (callers 403/404 either way).
                    Err(_) => Ok(i64::MAX),
                }
            }
        },
        Value::Null | Value::Array(_) | Value::Object(_) => Err("int_type"),
    }
}

/// Lax int-from-str digits: [`int_digits`] plus a zero-only fractional part.
fn lax_int_digits(s: &str) -> Option<(bool, String)> {
    let t = s.trim();
    let unsigned = match t.as_bytes().first() {
        Some(b'-') | Some(b'+') => &t[1..],
        Some(_) => t,
        None => return None,
    };
    let stripped = match unsigned.split_once('.') {
        Some((int_part, frac)) if !frac.is_empty() && frac.bytes().all(|b| b == b'0') => {
            if t.starts_with('-') {
                format!("-{int_part}")
            } else if t.starts_with('+') {
                format!("+{int_part}")
            } else {
                int_part.to_string()
            }
        }
        Some(_) => return None,
        None => t.to_string(),
    };
    int_digits(&stripped)
}

const INT_PARSING_MSG: &str =
    "Input should be a valid integer, unable to parse string as an integer";
const INT_FROM_FLOAT_MSG: &str =
    "Input should be a valid integer, got a number with a fractional part";
const INT_TYPE_MSG: &str = "Input should be a valid integer";

fn int_err(loc: Value, input: &Value, kind: &str) -> Value {
    let msg = match kind {
        "int_parsing" => INT_PARSING_MSG,
        "int_from_float" => INT_FROM_FLOAT_MSG,
        _ => INT_TYPE_MSG,
    };
    json!({"type": kind, "loc": loc, "msg": msg, "input": input})
}

/// Required int field with optional bounds (bounds render as ints in ctx).
pub fn req_int(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<i64> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_int(v) {
                Err(kind) => {
                    errors.push(int_err(loc, v, kind));
                    None
                }
                Ok(n) => {
                    if let Some(ge) = ge
                        && n < ge
                    {
                        errors.push(json!({"type": "greater_than_equal", "loc": loc,
                            "msg": format!("Input should be greater than or equal to {ge}"),
                            "input": v, "ctx": {"ge": ge}}));
                        return None;
                    }
                    if let Some(le) = le
                        && n > le
                    {
                        errors.push(json!({"type": "less_than_equal", "loc": loc,
                            "msg": format!("Input should be less than or equal to {le}"),
                            "input": v, "ctx": {"le": le}}));
                        return None;
                    }
                    Some(n)
                }
            }
        }
    }
}

/// Optional int field with a default (absent -> default; explicit null is a
/// type error, matching non-Optional pydantic fields with defaults).
pub fn opt_int_default(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: i64,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<i64> {
    match obj.get(name) {
        None => Some(default),
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_int(v) {
                Err(kind) => {
                    errors.push(int_err(loc, v, kind));
                    None
                }
                Ok(n) => {
                    if let Some(ge) = ge
                        && n < ge
                    {
                        errors.push(json!({"type": "greater_than_equal", "loc": loc,
                            "msg": format!("Input should be greater than or equal to {ge}"),
                            "input": v, "ctx": {"ge": ge}}));
                        return None;
                    }
                    if let Some(le) = le
                        && n > le
                    {
                        errors.push(json!({"type": "less_than_equal", "loc": loc,
                            "msg": format!("Input should be less than or equal to {le}"),
                            "input": v, "ctx": {"le": le}}));
                        return None;
                    }
                    Some(n)
                }
            }
        }
    }
}

/// Pydantic lax float: bool -> 1.0/0.0; numbers; numeric strings (trimmed);
/// null -> `float_type`; anything else -> `float_parsing`.
pub fn parse_lax_float(v: &Value) -> Result<f64, &'static str> {
    match v {
        Value::Bool(b) => Ok(if *b { 1.0 } else { 0.0 }),
        Value::Number(n) => n.as_f64().ok_or("float_parsing"),
        Value::String(s) => s.trim().parse::<f64>().map_err(|_| "float_parsing"),
        Value::Null => Err("float_type"),
        Value::Array(_) | Value::Object(_) => Err("float_type"),
    }
}

/// Required float field with optional bounds (bounds render as floats in ctx).
pub fn req_float(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    ge: Option<f64>,
    le: Option<f64>,
) -> Option<f64> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_float(v) {
                Err("float_type") => {
                    errors.push(json!({"type": "float_type", "loc": loc,
                        "msg": "Input should be a valid number", "input": v}));
                    None
                }
                Err(_) => {
                    errors.push(json!({"type": "float_parsing", "loc": loc,
                        "msg": "Input should be a valid number, unable to parse string as a number",
                        "input": v}));
                    None
                }
                Ok(f) => {
                    if let Some(ge) = ge
                        && f < ge
                    {
                        errors.push(json!({"type": "greater_than_equal", "loc": loc,
                            "msg": format!("Input should be greater than or equal to {ge}"),
                            "input": v, "ctx": {"ge": ge}}));
                        return None;
                    }
                    if let Some(le) = le
                        && f > le
                    {
                        errors.push(json!({"type": "less_than_equal", "loc": loc,
                            "msg": format!("Input should be less than or equal to {le}"),
                            "input": v, "ctx": {"le": le}}));
                        return None;
                    }
                    Some(f)
                }
            }
        }
    }
}

/// Optional float field (absent -> None; explicit null is skipped by callers
/// for Optional response-model parity — see each route).
pub fn opt_float_present(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    ge: Option<f64>,
    le: Option<f64>,
) -> Option<Option<f64>> {
    match obj.get(name) {
        None => Some(None),
        Some(Value::Null) => Some(None),
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_float(v) {
                Err("float_type") => {
                    errors.push(json!({"type": "float_type", "loc": loc,
                        "msg": "Input should be a valid number", "input": v}));
                    None
                }
                Err(_) => {
                    errors.push(json!({"type": "float_parsing", "loc": loc,
                        "msg": "Input should be a valid number, unable to parse string as a number",
                        "input": v}));
                    None
                }
                Ok(f) => {
                    if let Some(ge) = ge
                        && f < ge
                    {
                        errors.push(json!({"type": "greater_than_equal", "loc": loc,
                            "msg": format!("Input should be greater than or equal to {ge}"),
                            "input": v, "ctx": {"ge": ge}}));
                        return None;
                    }
                    if let Some(le) = le
                        && f > le
                    {
                        errors.push(json!({"type": "less_than_equal", "loc": loc,
                            "msg": format!("Input should be less than or equal to {le}"),
                            "input": v, "ctx": {"le": le}}));
                        return None;
                    }
                    Some(Some(f))
                }
            }
        }
    }
}

/// Optional float with default and optional bounds (pydantic
/// `x: float = Field(default, ge=..)`): absent is the default, but an
/// explicit null is a `float_type` error.
pub fn opt_float_default(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: f64,
    ge: Option<f64>,
    le: Option<f64>,
) -> Option<f64> {
    match obj.get(name) {
        None => Some(default),
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_float(v) {
                Err("float_type") => {
                    errors.push(json!({"type": "float_type", "loc": loc,
                        "msg": "Input should be a valid number", "input": v}));
                    None
                }
                Err(_) => {
                    errors.push(json!({"type": "float_parsing", "loc": loc,
                        "msg": "Input should be a valid number, unable to parse string as a number",
                        "input": v}));
                    None
                }
                Ok(f) => {
                    if let Some(ge) = ge
                        && f < ge
                    {
                        errors.push(json!({"type": "greater_than_equal", "loc": loc,
                            "msg": format!("Input should be greater than or equal to {ge}"),
                            "input": v, "ctx": {"ge": ge}}));
                        return None;
                    }
                    if let Some(le) = le
                        && f > le
                    {
                        errors.push(json!({"type": "less_than_equal", "loc": loc,
                            "msg": format!("Input should be less than or equal to {le}"),
                            "input": v, "ctx": {"le": le}}));
                        return None;
                    }
                    Some(f)
                }
            }
        }
    }
}

/// Pydantic lax bool: 0/1 and "true/1/yes/y/on" style strings; anything else
/// scalar -> `bool_parsing`; null/array/object -> `bool_type`.
pub fn parse_lax_bool(v: &Value) -> Result<bool, &'static str> {
    match v {
        Value::Bool(b) => Ok(*b),
        Value::Number(n) => match n.as_f64() {
            Some(1.0) => Ok(true),
            Some(0.0) => Ok(false),
            _ => Err("bool_parsing"),
        },
        Value::String(s) => match s.trim().to_lowercase().as_str() {
            "true" | "1" | "yes" | "y" | "on" => Ok(true),
            "false" | "0" | "no" | "n" | "off" => Ok(false),
            _ => Err("bool_parsing"),
        },
        Value::Null | Value::Array(_) | Value::Object(_) => Err("bool_type"),
    }
}

/// Optional bool with default (absent -> default; explicit null is a type error).
pub fn opt_bool_default(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: bool,
) -> Option<bool> {
    match obj.get(name) {
        None => Some(default),
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_bool(v) {
                Ok(b) => Some(b),
                Err("bool_type") => {
                    errors.push(json!({"type": "bool_type", "loc": loc,
                        "msg": "Input should be a valid boolean", "input": v}));
                    None
                }
                Err(_) => {
                    errors.push(json!({"type": "bool_parsing", "loc": loc,
                        "msg": "Input should be a valid boolean, unable to interpret input", "input": v}));
                    None
                }
            }
        }
    }
}

/// Optional bool where explicit null means "leave unchanged" (PATCH/PUT
/// semantics: `if x is not None`). Returns Some(None) when absent-or-null.
pub fn opt_bool_present(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<bool>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_bool(v) {
                Ok(b) => Some(Some(b)),
                Err("bool_type") => {
                    errors.push(json!({"type": "bool_type", "loc": loc,
                        "msg": "Input should be a valid boolean", "input": v}));
                    None
                }
                Err(_) => {
                    errors.push(json!({"type": "bool_parsing", "loc": loc,
                        "msg": "Input should be a valid boolean, unable to interpret input", "input": v}));
                    None
                }
            }
        }
    }
}

/// Optional int where explicit null means "leave unchanged".
pub fn opt_int_present(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    ge: Option<i64>,
    le: Option<i64>,
) -> Option<Option<i64>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_int(v) {
                Err(kind) => {
                    errors.push(int_err(loc, v, kind));
                    None
                }
                Ok(n) => {
                    if let Some(ge) = ge
                        && n < ge
                    {
                        errors.push(json!({"type": "greater_than_equal", "loc": loc,
                            "msg": format!("Input should be greater than or equal to {ge}"),
                            "input": v, "ctx": {"ge": ge}}));
                        return None;
                    }
                    if let Some(le) = le
                        && n > le
                    {
                        errors.push(json!({"type": "less_than_equal", "loc": loc,
                            "msg": format!("Input should be less than or equal to {le}"),
                            "input": v, "ctx": {"le": le}}));
                        return None;
                    }
                    Some(Some(n))
                }
            }
        }
    }
}

/// Required string (any non-string, including null, is `string_type`).
pub fn req_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<String> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::String(s)) => Some(s.clone()),
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Optional string with default None (absent-or-null -> None).
pub fn opt_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<String>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => Some(Some(s.clone())),
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Optional dict with default None (absent-or-null -> None).
pub fn opt_dict(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<Map<String, Value>>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Object(m)) => Some(Some(m.clone())),
        Some(v) => {
            errors.push(json!({"type": "dict_type", "loc": ["body", name],
                "msg": "Input should be a valid dictionary", "input": v}));
            None
        }
    }
}

/// Required dict.
pub fn req_dict(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<Map<String, Value>> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::Object(m)) => Some(m.clone()),
        Some(v) => {
            errors.push(json!({"type": "dict_type", "loc": ["body", name],
                "msg": "Input should be a valid dictionary", "input": v}));
            None
        }
    }
}

/// Required list of strings (item errors carry the index in loc).
pub fn req_list_of_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<Vec<String>> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            let mut ok = true;
            for (i, item) in items.iter().enumerate() {
                match item {
                    Value::String(s) => out.push(s.clone()),
                    _ => {
                        errors.push(json!({"type": "string_type", "loc": ["body", name, i],
                            "msg": "Input should be a valid string", "input": item}));
                        ok = false;
                    }
                }
            }
            if ok { Some(out) } else { None }
        }
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

/// Required list of strings with a `min_length` (pydantic `Field(min_length=1)`
/// renders `too_short`, not `string_too_short`).
pub fn req_list_of_str_min(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    min_length: usize,
) -> Option<Vec<String>> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            let mut ok = true;
            for (i, item) in items.iter().enumerate() {
                match item {
                    Value::String(s) => out.push(s.clone()),
                    _ => {
                        errors.push(json!({"type": "string_type", "loc": ["body", name, i],
                            "msg": "Input should be a valid string", "input": item}));
                        ok = false;
                    }
                }
            }
            if !ok {
                return None;
            }
            if out.len() < min_length {
                let noun = if min_length == 1 { "item" } else { "items" };
                errors.push(json!({"type": "too_short", "loc": ["body", name],
                    "msg": format!(
                        "List should have at least {min_length} {noun} after validation, not {}",
                        out.len()),
                    "input": obj.get(name),
                    "ctx": {"field_type": "List", "min_length": min_length,
                        "actual_length": out.len()}}));
                return None;
            }
            Some(out)
        }
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

/// Optional list of strings (`Optional[List[str]] = None`): absent-or-null ->
/// None; otherwise strict string items (numbers are `string_type`, unlike lax
/// int coercion — probed against pydantic 2.13).
pub fn opt_list_of_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<Vec<String>>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            let mut ok = true;
            for (i, item) in items.iter().enumerate() {
                match item {
                    Value::String(s) => out.push(s.clone()),
                    _ => {
                        errors.push(json!({"type": "string_type", "loc": ["body", name, i],
                            "msg": "Input should be a valid string", "input": item}));
                        ok = false;
                    }
                }
            }
            ok.then_some(Some(out))
        }
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

/// Python `repr(list_of_str)`: single quotes, e.g. `['a', 'b']`.
pub fn py_str_list_repr(items: &[impl AsRef<str>]) -> String {
    let inner: Vec<String> = items.iter().map(|s| format!("'{}'", s.as_ref())).collect();
    format!("[{}]", inner.join(", "))
}

/// Narrow a validated integer to i32. Out-of-range values become i32::MAX,
/// which no real row can match — the same "not found" convention the path
/// and query helpers use for huge ints.
pub fn narrow_i32(n: i64) -> i32 {
    i32::try_from(n).unwrap_or(i32::MAX)
}

/// Shared `min_length` / `max_length` / `pattern` checks for a validated
/// string (pydantic measures characters, not bytes). Pushes at most one
/// error; returns false when an error was pushed.
fn check_str_constraints(
    errors: &mut Errors,
    name: &str,
    s: &str,
    input: &Value,
    min_length: Option<usize>,
    max_length: Option<usize>,
    pattern: Option<(&str, &regex::Regex)>,
) -> bool {
    // pydantic measures characters, not bytes.
    let char_len = s.chars().count();
    if let Some(min) = min_length
        && char_len < min
    {
        let noun = if min == 1 { "character" } else { "characters" };
        errors.push(json!({"type": "string_too_short", "loc": ["body", name],
            "msg": format!("String should have at least {min} {noun}"),
            "input": input, "ctx": {"min_length": min}}));
        return false;
    }
    if let Some(max) = max_length
        && char_len > max
    {
        errors.push(json!({"type": "string_too_long", "loc": ["body", name],
            "msg": format!("String should have at most {max} characters"),
            "input": input, "ctx": {"max_length": max}}));
        return false;
    }
    if let Some((source, re)) = pattern
        && !re.is_match(s)
    {
        errors.push(
            json!({"type": "string_pattern_mismatch", "loc": ["body", name],
            "msg": format!("String should match pattern '{source}'"),
            "input": input, "ctx": {"pattern": source}}),
        );
        return false;
    }
    true
}

/// Required string with optional pydantic constraints.
pub fn req_str_constrained(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
    min_length: Option<usize>,
    max_length: Option<usize>,
    pattern: Option<(&str, &regex::Regex)>,
) -> Option<String> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name], "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::String(s)) => {
            let v = Value::String(s.clone());
            check_str_constraints(errors, name, s, &v, min_length, max_length, pattern)
                .then(|| s.clone())
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// Optional string with an optional `max_length` (absent-or-null -> None).
pub fn opt_str_max(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    max_length: Option<usize>,
) -> Option<Option<String>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::String(s)) => {
            let v = Value::String(s.clone());
            check_str_constraints(errors, name, s, &v, None, max_length, None)
                .then(|| Some(s.clone()))
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// String field with a default (pydantic `content: str = ""`): absent is the
/// default, but an explicit null is a `string_type` error.
pub fn default_str(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
    default: &str,
    max_length: Option<usize>,
) -> Option<String> {
    match obj.get(name) {
        None => Some(default.to_string()),
        Some(Value::String(s)) => {
            let v = Value::String(s.clone());
            check_str_constraints(errors, name, s, &v, None, max_length, None).then(|| s.clone())
        }
        Some(v) => {
            errors.push(json!({"type": "string_type", "loc": ["body", name],
                "msg": "Input should be a valid string", "input": v}));
            None
        }
    }
}

/// `list[int]` with a default: absent is `[]`, but an explicit null is a
/// `list_type` error (pydantic keeps the default only when absent). Item
/// errors carry the index in loc.
pub fn opt_int_list(errors: &mut Errors, obj: &Map<String, Value>, name: &str) -> Option<Vec<i64>> {
    let value = match obj.get(name) {
        None => return Some(Vec::new()),
        Some(v) => v,
    };
    let Value::Array(items) = value else {
        errors.push(json!({"type": "list_type", "loc": ["body", name],
            "msg": "Input should be a valid list", "input": value}));
        return None;
    };
    let mut out = Vec::with_capacity(items.len());
    let mut ok = true;
    for (i, item) in items.iter().enumerate() {
        match parse_lax_int(item) {
            Ok(n) => out.push(n),
            Err(kind) => {
                errors.push(int_err(json!(["body", name, i]), item, kind));
                ok = false;
            }
        }
    }
    ok.then_some(out)
}

/// Required bool (`is_active: bool`): absent is `missing` (input is the whole
/// body); null/array/object is `bool_type`; other scalars use lax parsing
/// with `bool_parsing` on failure (probed: 1/"yes" ok, 2/"x" fail).
pub fn req_bool(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<bool> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name],
                "msg": "Field required", "input": whole}));
            None
        }
        Some(v) => {
            let loc = json!(["body", name]);
            match parse_lax_bool(v) {
                Ok(b) => Some(b),
                Err("bool_type") => {
                    errors.push(json!({"type": "bool_type", "loc": loc,
                        "msg": "Input should be a valid boolean", "input": v}));
                    None
                }
                Err(_) => {
                    errors.push(json!({"type": "bool_parsing", "loc": loc,
                        "msg": "Input should be a valid boolean, unable to interpret input", "input": v}));
                    None
                }
            }
        }
    }
}

fn int_list_items(errors: &mut Errors, name: &str, items: &[Value]) -> Option<Vec<i64>> {
    let mut out = Vec::with_capacity(items.len());
    let mut ok = true;
    for (i, item) in items.iter().enumerate() {
        match parse_lax_int(item) {
            Ok(n) => out.push(n),
            Err(kind) => {
                errors.push(int_err(json!(["body", name, i]), item, kind));
                ok = false;
            }
        }
    }
    ok.then_some(out)
}

/// Required `list[int]` (pydantic lax int items, index in loc): absent is
/// `missing`; null/non-list is `list_type`.
pub fn req_int_list(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    whole: &Map<String, Value>,
    name: &str,
) -> Option<Vec<i64>> {
    match obj.get(name) {
        None => {
            errors.push(json!({"type": "missing", "loc": ["body", name],
                "msg": "Field required", "input": whole}));
            None
        }
        Some(Value::Array(items)) => int_list_items(errors, name, items),
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

/// `Optional[list[int]]` (absent-or-null -> None; otherwise lax int items).
/// Unlike `opt_int_list` (absent -> `[]`), this preserves the None-vs-`[]`
/// distinction PUT role/group assignment needs (`[]` clears, None skips).
pub fn opt_int_list_present(
    errors: &mut Errors,
    obj: &Map<String, Value>,
    name: &str,
) -> Option<Option<Vec<i64>>> {
    match obj.get(name) {
        None | Some(Value::Null) => Some(None),
        Some(Value::Array(items)) => int_list_items(errors, name, items).map(Some),
        Some(v) => {
            errors.push(json!({"type": "list_type", "loc": ["body", name],
                "msg": "Input should be a valid list", "input": v}));
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn strict_int_matches_python_int_syntax() {
        assert_eq!(parse_strict_int("12"), StrictInt::Small(12));
        assert_eq!(parse_strict_int(" 1_0 "), StrictInt::Small(10));
        assert_eq!(parse_strict_int("+3"), StrictInt::Small(3));
        assert_eq!(parse_strict_int("abc"), StrictInt::Invalid);
        assert_eq!(parse_strict_int("1.5"), StrictInt::Invalid);
        assert_eq!(parse_strict_int("5.0"), StrictInt::Invalid);
        assert_eq!(parse_strict_int(""), StrictInt::Invalid);
        assert_eq!(parse_strict_int("99999999999999999999999"), StrictInt::Big);
    }

    #[test]
    fn lax_int_edges() {
        assert_eq!(parse_lax_int(&json!(true)), Ok(1));
        assert_eq!(parse_lax_int(&json!(5.0)), Ok(5));
        assert_eq!(parse_lax_int(&json!("5")), Ok(5));
        assert_eq!(parse_lax_int(&json!(5.5)), Err("int_from_float"));
        assert_eq!(parse_lax_int(&json!("5.5")), Err("int_parsing"));
        assert_eq!(parse_lax_int(&json!(null)), Err("int_type"));
        // Pydantic lax int-from-str accepts a zero-only fraction (probed).
        assert_eq!(parse_lax_int(&json!("5.0")), Ok(5));
        assert_eq!(parse_lax_int(&json!("-5.00")), Ok(-5));
        // u64-range JSON ints stay valid and saturate (Python ints unbounded).
        assert_eq!(parse_lax_int(&json!(18446744073709551615u64)), Ok(i64::MAX));
        // 20-digit JSON ints parse as f64 in serde_json; integral ones are
        // valid huge ints in Python, so they saturate rather than 422.
        assert_eq!(parse_lax_int(&json!(1e20)), Ok(i64::MAX));
        assert_eq!(parse_lax_int(&json!(-1e20)), Ok(i64::MAX));
    }

    #[test]
    fn lax_bool_edges() {
        assert_eq!(parse_lax_bool(&json!("yes")), Ok(true));
        assert_eq!(parse_lax_bool(&json!(0)), Ok(false));
        assert_eq!(parse_lax_bool(&json!(2)), Err("bool_parsing"));
        assert_eq!(parse_lax_bool(&json!(null)), Err("bool_type"));
    }

    #[test]
    fn py_repr_uses_single_quotes() {
        assert_eq!(py_str_list_repr(&["a", "b"]), "['a', 'b']");
    }

    #[test]
    fn admin_body_validators() {
        // Pinned against the admin_router.py probe (pydantic 2.13): required
        // bool, required int list, and optional int list (None-vs-[]).
        let whole: Map<String, Value> = serde_json::from_value(json!({"is_active": true})).unwrap();
        let mut e = Errors::default();
        assert_eq!(req_bool(&mut e, &whole, &whole, "is_active"), Some(true));
        assert!(e.items.is_empty());
        let mut e = Errors::default();
        assert_eq!(
            req_bool(&mut e, &Map::new(), &Map::new(), "is_active"),
            None
        );
        assert_eq!(e.items[0]["type"], json!("missing"));
        let mut e = Errors::default();
        let null: Map<String, Value> = serde_json::from_value(json!({"is_active": null})).unwrap();
        assert_eq!(req_bool(&mut e, &null, &null, "is_active"), None);
        assert_eq!(e.items[0]["type"], json!("bool_type"));

        let g: Map<String, Value> =
            serde_json::from_value(json!({"group_ids": [1, "3", true]})).unwrap();
        let mut e = Errors::default();
        assert_eq!(
            req_int_list(&mut e, &g, &g, "group_ids"),
            Some(vec![1, 3, 1])
        );
        assert!(e.items.is_empty());
        let mut e = Errors::default();
        assert_eq!(
            req_int_list(&mut e, &Map::new(), &Map::new(), "group_ids"),
            None
        );
        assert_eq!(e.items[0]["type"], json!("missing"));
        let bad: Map<String, Value> =
            serde_json::from_value(json!({"group_ids": [1, "x"]})).unwrap();
        let mut e = Errors::default();
        assert_eq!(req_int_list(&mut e, &bad, &bad, "group_ids"), None);
        assert_eq!(e.items[0]["loc"], json!(["body", "group_ids", 1]));

        let mut e = Errors::default();
        assert_eq!(
            opt_int_list_present(&mut e, &Map::new(), "role_ids"),
            Some(None)
        );
        let mut e = Errors::default();
        assert_eq!(opt_int_list_present(&mut e, &null, "is_active"), Some(None));
        let empty: Map<String, Value> = serde_json::from_value(json!({"role_ids": []})).unwrap();
        let mut e = Errors::default();
        assert_eq!(
            opt_int_list_present(&mut e, &empty, "role_ids"),
            Some(Some(vec![]))
        );
    }
}
