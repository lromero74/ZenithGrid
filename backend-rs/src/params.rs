//! FastAPI/pydantic-compatible request parameter validation.
//!
//! Handlers declare their path/query parameters through [`Params`] in the same
//! order as the Python signature (path first, then query); every failure is
//! collected and returned as one 422 with pydantic v2's exact error objects:
//! `{"detail": [{"type", "loc", "msg", "input", "ctx"?}]}`.
//!
//! Semantics pinned against pydantic (see unit tests): integers accept
//! surrounding whitespace, a sign, single underscores between digits, and a
//! zero fractional part ("5.0"); arbitrarily large integers still compare
//! against bounds. Repeated query keys: the last value wins (Starlette).
//! Datetimes follow pydantic's parser and are normalized to naive UTC
//! (app.utils.timeutil.NaiveUtcDatetime).

use std::collections::HashMap;

use axum::http::StatusCode;
use chrono::{DateTime, NaiveDate, NaiveDateTime, NaiveTime};
use serde_json::{Value, json};

use crate::error::ApiError;

const INT_MSG: &str = "Input should be a valid integer, unable to parse string as an integer";

#[derive(Default)]
pub struct Params {
    query: HashMap<String, String>,
    errors: Vec<Value>,
}

/// A parsed integer: small ones as i64, anything else kept as its decimal
/// digits (with sign) so bounds still compare like Python's big ints.
#[derive(Debug, Clone, PartialEq)]
pub enum PyInt {
    Small(i64),
    Big { negative: bool, digits: String },
}

impl PyInt {
    fn cmp_i64(&self, other: i64) -> std::cmp::Ordering {
        match self {
            PyInt::Small(v) => v.cmp(&other),
            PyInt::Big { negative, .. } => {
                if *negative {
                    std::cmp::Ordering::Less
                } else {
                    std::cmp::Ordering::Greater
                }
            }
        }
    }
}

/// pydantic lax str -> int.
pub fn parse_py_int(raw: &str) -> Option<PyInt> {
    let s = raw.trim();
    let (negative, body) = match s.as_bytes().first()? {
        b'-' => (true, &s[1..]),
        b'+' => (false, &s[1..]),
        _ => (false, s),
    };
    // Zero fractional part is accepted ("5.0", "5.00").
    let body = match body.split_once('.') {
        Some((int_part, frac)) if !frac.is_empty() && frac.bytes().all(|b| b == b'0') => int_part,
        Some(_) => return None,
        None => body,
    };
    if body.is_empty() || body.starts_with('_') || body.ends_with('_') || body.contains("__") {
        return None;
    }
    if !body.bytes().all(|b| b.is_ascii_digit() || b == b'_') {
        return None;
    }
    let digits: String = body.chars().filter(|c| *c != '_').collect();
    let trimmed = digits.trim_start_matches('0');
    let digits = if trimmed.is_empty() {
        "0".to_string()
    } else {
        trimmed.to_string()
    };
    match digits.parse::<i64>() {
        Ok(v) => Some(PyInt::Small(if negative { -v } else { v })),
        Err(_) => Some(PyInt::Big { negative, digits }),
    }
}

/// pydantic v2 lax str -> bool (case-insensitive, no whitespace stripping).
pub fn parse_py_bool(raw: &str) -> Option<bool> {
    match raw.to_lowercase().as_str() {
        "1" | "true" | "t" | "yes" | "y" | "on" => Some(true),
        "0" | "false" | "f" | "no" | "n" | "off" => Some(false),
        _ => None,
    }
}

fn date_error(bytes: &[u8]) -> Result<NaiveDate, &'static str> {
    if bytes.len() < 10 {
        return Err("input is too short");
    }
    let digits = |r: std::ops::Range<usize>| bytes[r].iter().all(u8::is_ascii_digit);
    if !digits(0..4) {
        return Err("invalid character in year");
    }
    if bytes[4] != b'-' {
        return Err("invalid date separator, expected `-`");
    }
    if !digits(5..7) {
        return Err("invalid character in month");
    }
    if bytes[7] != b'-' {
        return Err("invalid date separator, expected `-`");
    }
    if !digits(8..10) {
        return Err("invalid character in day");
    }
    let num = |r: std::ops::Range<usize>| -> u32 {
        std::str::from_utf8(&bytes[r]).unwrap().parse().unwrap()
    };
    let (year, month, day) = (num(0..4) as i32, num(5..7), num(8..10));
    if !(1..=12).contains(&month) {
        return Err("month value is outside expected range of 1-12");
    }
    let date =
        NaiveDate::from_ymd_opt(year, month, day).ok_or("day value is outside expected range")?;
    if bytes.len() > 10 {
        return Err("unexpected extra characters at the end of the input");
    }
    Ok(date)
}

/// ISO datetime after a valid 10-byte date: `[Tt ]HH:MM[:SS[.frac]][tz]`.
/// Returns naive UTC.
fn iso_datetime(s: &str) -> Option<NaiveDateTime> {
    let b = s.as_bytes();
    if b.len() < 16 || !matches!(b[10], b'T' | b't' | b' ') {
        return None;
    }
    let date = date_error(&b[..10]).ok()?;
    let two = |i: usize| -> Option<u32> {
        let p = b.get(i..i + 2)?;
        p.iter()
            .all(u8::is_ascii_digit)
            .then(|| (p[0] - b'0') as u32 * 10 + (p[1] - b'0') as u32)
    };
    let hour = two(11)?;
    if b[13] != b':' {
        return None;
    }
    let minute = two(14)?;
    let mut i = 16;
    let mut second = 0;
    let mut micros = 0u32;
    if b.get(i) == Some(&b':') {
        second = two(i + 1)?;
        i += 3;
        if b.get(i) == Some(&b'.') {
            let frac_start = i + 1;
            let mut j = frac_start;
            while j < b.len() && b[j].is_ascii_digit() {
                j += 1;
            }
            if j == frac_start {
                return None;
            }
            let frac = &s[frac_start..j];
            let six: String = frac.chars().chain(std::iter::repeat('0')).take(6).collect();
            micros = six.parse().ok()?;
            i = j;
        }
    }
    if hour > 23 || minute > 59 || second > 59 {
        return None;
    }
    let naive = date.and_time(NaiveTime::from_hms_micro_opt(hour, minute, second, micros)?);
    let rest = &s[i..];
    let offset_secs: i64 = match rest {
        "" => return Some(naive),
        "Z" | "z" => 0,
        _ => {
            let rb = rest.as_bytes();
            let sign = match rb[0] {
                b'+' => 1,
                b'-' => -1,
                _ => return None,
            };
            let digits: String = rest[1..].chars().filter(|c| *c != ':').collect();
            let colon_ok = matches!(rest.len(), 6 if rb[3] == b':')
                || (rest.len() == 5 && !rest.contains(':'));
            if !colon_ok || digits.len() != 4 || !digits.bytes().all(|c| c.is_ascii_digit()) {
                return None;
            }
            let h: i64 = digits[..2].parse().ok()?;
            let m: i64 = digits[2..].parse().ok()?;
            if h > 23 || m > 59 {
                return None;
            }
            sign * (h * 3600 + m * 60)
        }
    };
    Some(naive - chrono::Duration::seconds(offset_secs))
}

/// Bare number -> Unix timestamp (seconds, or milliseconds above 2e10), UTC.
fn unix_datetime(s: &str) -> Option<NaiveDateTime> {
    let t = s.trim();
    let valid = !t.is_empty()
        && t.trim_start_matches('-').split('.').count() <= 2
        && t.trim_start_matches('-')
            .bytes()
            .all(|c| c.is_ascii_digit() || c == b'.')
        && t.trim_start_matches('-')
            .bytes()
            .next()
            .is_some_and(|c| c.is_ascii_digit());
    if !valid || t != s {
        return None;
    }
    let mut v: f64 = t.parse().ok()?;
    if v.abs() > 2e10 {
        v /= 1000.0;
    }
    let secs = v.floor();
    let micros = ((v - secs) * 1_000_000.0).round() as u32;
    DateTime::from_timestamp(secs as i64, micros * 1000).map(|d| d.naive_utc())
}

/// pydantic datetime parsing, normalized to naive UTC.
/// Err = the pydantic sub-message (always the date-parse error on failure).
pub fn parse_py_datetime(s: &str) -> Result<NaiveDateTime, &'static str> {
    if let Some(dt) = unix_datetime(s) {
        return Ok(dt);
    }
    if let Some(dt) = iso_datetime(s) {
        return Ok(dt);
    }
    date_error(s.as_bytes()).map(|d| d.and_hms_opt(0, 0, 0).expect("midnight"))
}

impl Params {
    pub fn new(raw_query: Option<&str>) -> Self {
        let mut query = HashMap::new();
        if let Some(q) = raw_query {
            for (k, v) in form_urlencoded_pairs(q) {
                query.insert(k, v); // last value wins
            }
        }
        Params {
            query,
            errors: Vec::new(),
        }
    }

    fn push(&mut self, err: Value) {
        self.errors.push(err);
    }

    fn int_error(&mut self, kind: &str, name: &str, raw: &str) {
        self.push(
            json!({"type": "int_parsing", "loc": [kind, name], "msg": INT_MSG, "input": raw}),
        );
    }

    fn bounded(
        &mut self,
        kind: &str,
        name: &str,
        raw: &str,
        ge: Option<i64>,
        le: Option<i64>,
    ) -> Option<i64> {
        let Some(v) = parse_py_int(raw) else {
            self.int_error(kind, name, raw);
            return None;
        };
        if let Some(ge) = ge
            && v.cmp_i64(ge).is_lt()
        {
            self.push(json!({
                "type": "greater_than_equal", "loc": [kind, name],
                "msg": format!("Input should be greater than or equal to {ge}"),
                "input": raw, "ctx": {"ge": ge},
            }));
            return None;
        }
        if let Some(le) = le
            && v.cmp_i64(le).is_gt()
        {
            self.push(json!({
                "type": "less_than_equal", "loc": [kind, name],
                "msg": format!("Input should be less than or equal to {le}"),
                "input": raw, "ctx": {"le": le},
            }));
            return None;
        }
        match v {
            PyInt::Small(n) => Some(n),
            // Out of i64 range with no bound that caught it: no real row can
            // match such an id; callers treat it as "not found".
            PyInt::Big { .. } => Some(i64::MAX),
        }
    }

    pub fn path_int(&mut self, name: &str, raw: &str) -> Option<i64> {
        self.bounded("path", name, raw, None, None)
    }

    pub fn query_int(&mut self, name: &str, default: i64, ge: Option<i64>, le: Option<i64>) -> i64 {
        match self.query.get(name).cloned() {
            None => default,
            Some(raw) => self.bounded("query", name, &raw, ge, le).unwrap_or(default),
        }
    }

    pub fn query_opt_int(&mut self, name: &str) -> Option<i64> {
        let raw = self.query.get(name).cloned()?;
        self.bounded("query", name, &raw, None, None)
    }

    /// Required query float (FastAPI `x: float = Query(...)`): a missing key
    /// is a `missing` 422 item; a present-but-unparseable value is
    /// `float_parsing`. Mirrors the body-float shapes in reports.rs with a
    /// `query` loc.
    pub fn query_req_float(&mut self, name: &str) -> Option<f64> {
        let raw = match self.query.get(name).cloned() {
            None => {
                self.push(json!({
                    "type": "missing", "loc": ["query", name],
                    "msg": "Field required", "input": null,
                }));
                return None;
            }
            Some(raw) => raw,
        };
        match raw.trim().parse::<f64>() {
            Ok(f) => Some(f),
            Err(_) => {
                self.push(json!({
                    "type": "float_parsing", "loc": ["query", name],
                    "msg": "Input should be a valid number, unable to parse string as a number",
                    "input": raw,
                }));
                None
            }
        }
    }

    /// Required query int (FastAPI `x: int = Query(...)`): a missing key is
    /// a `missing` 422 item; a present-but-unparseable value is `int_parsing`.
    pub fn query_req_int(&mut self, name: &str) -> Option<i64> {
        match self.query.get(name).cloned() {
            None => {
                self.push(json!({
                    "type": "missing", "loc": ["query", name],
                    "msg": "Field required", "input": null,
                }));
                None
            }
            Some(raw) => self.bounded("query", name, &raw, None, None),
        }
    }

    /// FastAPI/pydantic v2 lax bool: `true/1/yes/on/y/t` (any case) and the
    /// `false/...` counterparts; no whitespace stripping; anything else is a
    /// `bool_parsing` 422 item.
    pub fn query_bool(&mut self, name: &str, default: bool) -> bool {
        match self.query.get(name).cloned() {
            None => default,
            Some(raw) => match parse_py_bool(&raw) {
                Some(b) => b,
                None => {
                    self.push(json!({
                        "type": "bool_parsing", "loc": ["query", name],
                        "msg": "Input should be a valid boolean, unable to interpret input",
                        "input": raw,
                    }));
                    default
                }
            },
        }
    }

    pub fn query_opt_str(&mut self, name: &str) -> Option<String> {
        self.query.get(name).cloned()
    }

    /// Required query string with length bounds (pydantic `min_length` /
    /// `max_length` on a required `Query`). Lengths count characters.
    pub fn query_req_str(
        &mut self,
        name: &str,
        min_length: usize,
        max_length: usize,
    ) -> Option<String> {
        let raw = match self.query.get(name).cloned() {
            None => {
                self.push(json!({
                    "type": "missing", "loc": ["query", name],
                    "msg": "Field required", "input": null,
                }));
                return None;
            }
            Some(raw) => raw,
        };
        let len = raw.chars().count();
        if len < min_length {
            let noun = if min_length == 1 {
                "character"
            } else {
                "characters"
            };
            self.push(json!({
                "type": "string_too_short", "loc": ["query", name],
                "msg": format!("String should have at least {min_length} {noun}"),
                "input": raw, "ctx": {"min_length": min_length},
            }));
            return None;
        }
        if len > max_length {
            self.push(json!({
                "type": "string_too_long", "loc": ["query", name],
                "msg": format!("String should have at most {max_length} characters"),
                "input": raw, "ctx": {"max_length": max_length},
            }));
            return None;
        }
        Some(raw)
    }

    pub fn query_opt_datetime(&mut self, name: &str) -> Option<NaiveDateTime> {
        let raw = self.query.get(name).cloned()?;
        match parse_py_datetime(&raw) {
            Ok(dt) => Some(dt),
            Err(e) => {
                self.push(json!({
                    "type": "datetime_from_date_parsing", "loc": ["query", name],
                    "msg": format!("Input should be a valid datetime or date, {e}"),
                    "input": raw, "ctx": {"error": e},
                }));
                None
            }
        }
    }

    /// Raw query values by name (last wins), for hand-rolled coercions that
    /// still report errors through `finish` in FastAPI shape.
    pub fn query_map(&self) -> &std::collections::HashMap<String, String> {
        &self.query
    }

    /// Ok if every parameter validated; otherwise FastAPI's 422.
    pub fn finish(self) -> Result<(), ApiError> {
        if self.errors.is_empty() {
            Ok(())
        } else {
            Err(ApiError {
                status: StatusCode::UNPROCESSABLE_ENTITY,
                detail: Value::Array(self.errors),
                bearer_challenge: false,
                retry_after: None,
            })
        }
    }
}

/// Body ints bound for INTEGER columns: Python stores the unbounded int and
/// PostgreSQL rejects out-of-range values (500) — never saturate.
/// Single authoritative copy (was duplicated in reports.rs, game_history.rs).
pub(crate) fn i32col(n: i64) -> Result<i32, ApiError> {
    i32::try_from(n).map_err(|_| ApiError::internal("integer out of range"))
}

/// application/x-www-form-urlencoded pairs (`+` is space, %-decoding).
/// `pub(crate)` so route handlers can read an optional query fallback like
/// Starlette (widened for the blacklist ports; MFA uses it directly).
pub(crate) fn form_urlencoded_pairs(q: &str) -> Vec<(String, String)> {
    fn decode(s: &str) -> String {
        let bytes = s.as_bytes();
        let mut out = Vec::with_capacity(bytes.len());
        let mut i = 0;
        while i < bytes.len() {
            match bytes[i] {
                b'+' => out.push(b' '),
                b'%' if i + 2 < bytes.len() => {
                    let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).ok();
                    match hex.and_then(|h| u8::from_str_radix(h, 16).ok()) {
                        Some(b) => {
                            out.push(b);
                            i += 2;
                        }
                        None => out.push(b'%'),
                    }
                }
                b => out.push(b),
            }
            i += 1;
        }
        String::from_utf8_lossy(&out).into_owned()
    }
    q.split('&')
        .filter(|p| !p.is_empty())
        .map(|p| match p.split_once('=') {
            Some((k, v)) => (decode(k), decode(v)),
            None => (decode(p), String::new()),
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dt(s: &str) -> Result<String, &'static str> {
        parse_py_datetime(s).map(|d| crate::pytime::isoformat(&d))
    }

    #[test]
    fn ints_like_pydantic() {
        for (raw, v) in [
            ("5", 5),
            (" 5", 5),
            ("5 ", 5),
            ("+5", 5),
            ("-5", -5),
            ("05", 5),
            ("5.0", 5),
            ("1_000", 1000),
        ] {
            assert_eq!(parse_py_int(raw), Some(PyInt::Small(v)), "{raw}");
        }
        for raw in ["5.5", "0x10", "", "1e3", "٥", "1__0", "_1", "1_"] {
            assert_eq!(parse_py_int(raw), None, "{raw}");
        }
        assert!(matches!(
            parse_py_int("99999999999999999999"),
            Some(PyInt::Big {
                negative: false,
                ..
            })
        ));
    }

    #[test]
    fn datetimes_like_pydantic_normalized_to_naive_utc() {
        assert_eq!(dt("2026-09-02"), Ok("2026-09-02T00:00:00".into()));
        assert_eq!(dt("2026-09-01T11:00:00"), Ok("2026-09-01T11:00:00".into()));
        assert_eq!(dt("2026-09-01 11:00"), Ok("2026-09-01T11:00:00".into()));
        assert_eq!(dt("2026-09-01t11:00:00"), Ok("2026-09-01T11:00:00".into()));
        assert_eq!(dt("2026-09-01T11:00:00Z"), Ok("2026-09-01T11:00:00".into()));
        assert_eq!(
            dt("2026-09-01T11:00:00+02:00"),
            Ok("2026-09-01T09:00:00".into())
        );
        assert_eq!(
            dt("2026-09-01T11:00:00.1234567"),
            Ok("2026-09-01T11:00:00.123456".into())
        );
        assert_eq!(dt("1756800000"), Ok("2025-09-02T08:00:00".into()));
        assert_eq!(dt("1756800000.5"), Ok("2025-09-02T08:00:00.500000".into()));
        assert_eq!(dt("17568000000000"), Ok("2526-09-16T08:00:00".into()));
        assert_eq!(dt("20260901"), Ok("1970-08-23T12:01:41".into()));
        assert_eq!(dt("-5"), Ok("1969-12-31T23:59:55".into()));
        assert_eq!(dt("0"), Ok("1970-01-01T00:00:00".into()));
    }

    #[test]
    fn datetime_errors_like_pydantic() {
        let cases = [
            ("yesterday", "input is too short"),
            ("", "input is too short"),
            ("2026-9-1", "input is too short"),
            ("1e3", "input is too short"),
            (
                "2026-09-01T11",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01T25:00:00",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01T11:00:60",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01T11:60",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01T11:00:00+2",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01T11:00:00.",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01Z",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-09-01Tx",
                "unexpected extra characters at the end of the input",
            ),
            (
                "2026-13-01",
                "month value is outside expected range of 1-12",
            ),
            ("2026-02-30", "day value is outside expected range"),
            ("2026/09/01", "invalid date separator, expected `-`"),
            ("abcdefghijklmnop", "invalid character in year"),
            ("   2026-09-01", "invalid character in year"),
        ];
        for (raw, err) in cases {
            assert_eq!(dt(raw), Err(err), "{raw}");
        }
    }

    #[test]
    fn bools_like_pydantic() {
        for raw in [
            "true", "True", "TRUE", "1", "yes", "YES", "on", "y", "t", "T",
        ] {
            assert_eq!(parse_py_bool(raw), Some(true), "{raw}");
        }
        for raw in ["false", "False", "0", "no", "off", "n", "f", "F"] {
            assert_eq!(parse_py_bool(raw), Some(false), "{raw}");
        }
        for raw in ["", "2", "maybe", " true", "true ", "10", "yep"] {
            assert_eq!(parse_py_bool(raw), None, "{raw}");
        }
        let mut p = Params::new(Some("flag=maybe"));
        assert!(!p.query_bool("flag", false));
        let err = p.finish().unwrap_err();
        assert_eq!(err.status, StatusCode::UNPROCESSABLE_ENTITY);
        assert_eq!(err.detail[0]["type"], "bool_parsing");
        assert_eq!(err.detail[0]["loc"], serde_json::json!(["query", "flag"]));
    }

    #[test]
    fn query_last_value_wins_and_errors_collect_in_order() {
        let mut p = Params::new(Some("limit=1&limit=7&since=%2B"));
        assert_eq!(p.query_int("limit", 50, Some(1), Some(1000)), 7);
        let mut p = Params::new(Some("limit=0&offset=x"));
        p.query_int("limit", 50, Some(1), Some(1000));
        p.query_int("offset", 0, None, None);
        let err = p.finish().unwrap_err();
        assert_eq!(err.status, StatusCode::UNPROCESSABLE_ENTITY);
        assert_eq!(err.detail[0]["type"], "greater_than_equal");
        assert_eq!(err.detail[1]["type"], "int_parsing");
    }

    #[test]
    fn req_float_shapes() {
        let mut p = Params::new(Some("amount=12.5"));
        assert_eq!(p.query_req_float("amount"), Some(12.5));
        p.finish().unwrap();
        let mut p = Params::new(None);
        assert_eq!(p.query_req_float("amount"), None);
        let err = p.finish().unwrap_err();
        assert_eq!(err.status, StatusCode::UNPROCESSABLE_ENTITY);
        assert_eq!(err.detail[0]["type"], "missing");
        assert_eq!(err.detail[0]["loc"], serde_json::json!(["query", "amount"]));
        let mut p = Params::new(Some("amount=many"));
        assert_eq!(p.query_req_float("amount"), None);
        let err = p.finish().unwrap_err();
        assert_eq!(err.detail[0]["type"], "float_parsing");
        assert_eq!(err.detail[0]["loc"], serde_json::json!(["query", "amount"]));
    }
}
