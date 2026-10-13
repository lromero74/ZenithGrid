//! Small Python builtins whose exact semantics show up in API output.

/// Python `f"{x:.prec$f}"` (fixed-point). Rust's `{:.N}` already matches for
/// finite values and `inf`/`-inf`, but prints `NaN` where Python prints `nan`;
/// route float interpolations through here when a non-finite value can reach
/// them (e.g. a book level whose `price` string is `"nan"`).
pub fn py_fixed(x: f64, prec: usize) -> String {
    if x.is_nan() {
        return "nan".to_string();
    }
    format!("{x:.prec$}")
}

/// `round(x, ndigits)` for floats: correctly rounded to the nearest decimal
/// (ties to even on the exact binary value), like CPython.
pub fn py_round(x: f64, ndigits: usize) -> f64 {
    if !x.is_finite() {
        return x;
    }
    format!("{x:.ndigits$}").parse().unwrap_or(x)
}

/// Normalize negative zero to positive zero for JSON output. Python's
/// `sum()` starts from int `0`, so zero-valued stats serialize as `0.0`;
/// Rust float sums can produce `-0.0` (serde_json renders it `"-0.0"`),
/// which the shadow diff flags against Python's `0.0`.
pub fn no_neg_zero(v: f64) -> f64 {
    if v == 0.0 { 0.0 } else { v }
}

/// Python truthiness for JSON values (`or`-chains, `py_truthy` filters).
pub fn py_truthy(v: &serde_json::Value) -> bool {
    match v {
        serde_json::Value::Null => false,
        serde_json::Value::Bool(b) => *b,
        serde_json::Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        serde_json::Value::String(s) => !s.is_empty(),
        serde_json::Value::Array(a) => !a.is_empty(),
        serde_json::Value::Object(m) => !m.is_empty(),
    }
}

/// `str.title()`: uppercase the first cased char after any uncased char,
/// lowercase the rest.
pub fn py_title(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut prev_cased = false;
    for ch in s.chars() {
        let cased = ch.is_lowercase() || ch.is_uppercase();
        if cased && !prev_cased {
            out.extend(ch.to_uppercase());
        } else {
            out.extend(ch.to_lowercase());
        }
        prev_cased = cased;
    }
    out
}

/// `TradeResponse.trade_type_display` (`schemas/position.py`): one
/// authoritative implementation shared by every route that serializes
/// trades, so dust closes can't render differently per endpoint.
pub fn trade_type_display(side: &str, trade_type: &str) -> String {
    if side.to_uppercase() == "SELL" {
        if trade_type == "dust" {
            return "Dust Close".to_string();
        }
        if trade_type.to_lowercase().contains("limit") {
            return "Take Profit (Limit)".to_string();
        }
        return "Take Profit".to_string();
    }
    if trade_type == "initial" {
        return "Base Order".to_string();
    }
    if trade_type == "dca" {
        return "Safety Order".to_string();
    }
    if let Some(num) = trade_type.strip_prefix("safety_order_") {
        return format!("Safety Order {num}");
    }
    py_title(&trade_type.replace('_', " "))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_like_python() {
        assert_eq!(py_round(33.333333333333336, 2), 33.33);
        assert_eq!(py_round(2.675, 2), 2.67); // binary value is below .675
        assert_eq!(py_round(0.125, 2), 0.12); // exact tie -> even
        assert_eq!(py_round(0.375, 2), 0.38);
        assert_eq!(py_round(100.0, 2), 100.0);
    }

    #[test]
    fn fixed_point_like_python() {
        // Values checked against CPython 3.12: `f"{v:.4f}"`.
        assert_eq!(py_fixed(95.0, 4), "95.0000");
        assert_eq!(py_fixed(99.5, 2), "99.50");
        assert_eq!(py_fixed(0.00012345, 8), "0.00012345");
        assert_eq!(py_fixed(f64::NAN, 8), "nan");
        assert_eq!(py_fixed(f64::NAN, 2), "nan");
        assert_eq!(py_fixed(f64::INFINITY, 4), "inf");
        assert_eq!(py_fixed(f64::NEG_INFINITY, 4), "-inf");
    }

    #[test]
    fn trade_type_display_like_python() {
        // Mirrors TradeResponse.trade_type_display (schemas/position.py):
        // SELL+dust is "Dust Close", not "Take Profit".
        assert_eq!(trade_type_display("SELL", "dust"), "Dust Close");
        assert_eq!(trade_type_display("sell", "market"), "Take Profit");
        assert_eq!(trade_type_display("SELL", "limit"), "Take Profit (Limit)");
        assert_eq!(trade_type_display("BUY", "initial"), "Base Order");
        assert_eq!(trade_type_display("BUY", "dca"), "Safety Order");
        assert_eq!(
            trade_type_display("BUY", "safety_order_2"),
            "Safety Order 2"
        );
    }

    #[test]
    fn repr_float_like_python() {
        // Values checked against CPython repr().
        assert_eq!(py_repr_float(0.0), "0.0");
        assert_eq!(py_repr_float(-0.0), "-0.0");
        assert_eq!(py_repr_float(1.0), "1.0");
        assert_eq!(py_repr_float(-5.0), "-5.0");
        assert_eq!(py_repr_float(2.5), "2.5");
        assert_eq!(py_repr_float(100.0), "100.0");
        assert_eq!(py_repr_float(0.1), "0.1");
        assert_eq!(py_repr_float(0.001), "0.001");
        assert_eq!(py_repr_float(0.0001), "0.0001");
        assert_eq!(py_repr_float(0.00001), "1e-05");
        assert_eq!(py_repr_float(1e10), "10000000000.0");
        assert_eq!(py_repr_float(1e16), "1e+16");
        assert_eq!(py_repr_float(1234567890123456.0), "1234567890123456.0");
        assert_eq!(py_repr_float(3.3000000000000003), "3.3000000000000003");
        assert_eq!(py_repr_float(2500.25), "2500.25");
        assert_eq!(py_repr_float(-12.0), "-12.0");
    }

    #[test]
    fn neg_zero_normalizes_to_positive_zero() {
        assert_eq!(no_neg_zero(-0.0).to_bits(), 0.0f64.to_bits());
        assert_eq!(no_neg_zero(0.0).to_bits(), 0.0f64.to_bits());
        assert_eq!(no_neg_zero(13.0), 13.0);
        assert_eq!(no_neg_zero(-2.5), -2.5);
    }

    #[test]
    fn title_like_python() {
        assert_eq!(py_title("take profit"), "Take Profit");
        assert_eq!(py_title("o'neil 2nd"), "O'Neil 2Nd");
        assert_eq!(py_title("ORDER"), "Order");
    }
}

/// Python float `x // y` (CPython `_float_div_mod`): fmod-based, so it can
/// differ from `(x / y).floor()` when the quotient rounds across an integer.
pub fn py_floordiv(x: f64, y: f64) -> f64 {
    let m = x % y;
    let mut div = (x - m) / y;
    if m != 0.0 && (y < 0.0) != (m < 0.0) {
        div -= 1.0;
    }
    if div != 0.0 {
        let floor = div.floor();
        if div - floor > 0.5 {
            floor + 1.0
        } else {
            floor
        }
    } else {
        0.0_f64.copysign(x / y)
    }
}

/// Python `repr`/`str` of a finite float: shortest round-trip digits, `repr`
/// layout (scientific when E <= -4 or E >= 17 for value = 0.sig * 10^E,
/// `.0` for integral values). Used for error messages that interpolate
/// floats (`validate_strategy_config_bounds`, bidirectional budget sums).
pub fn py_repr_float(v: f64) -> String {
    if v.is_nan() {
        return "nan".to_string();
    }
    if v.is_infinite() {
        return if v > 0.0 {
            "inf".to_string()
        } else {
            "-inf".to_string()
        };
    }
    if v == 0.0 {
        return if v.is_sign_negative() {
            "-0.0".to_string()
        } else {
            "0.0".to_string()
        };
    }
    // Rust `{}` renders shortest round-trip decimal digits without exponent.
    let raw = format!("{v}");
    let neg = raw.starts_with('-');
    let digits: String = raw.chars().filter(|c| c.is_ascii_digit()).collect();
    let int_len: i64 = match raw.find('.') {
        Some(i) => (i - usize::from(neg)) as i64,
        None => digits.len() as i64,
    };
    let leading_zeros = digits.len() - digits.trim_start_matches('0').len();
    let sig = digits.trim_start_matches('0');
    let sig = if sig.is_empty() { "0" } else { sig };
    // E: value = 0.sig * 10^E (E = floor(log10(v)) + 1). CPython uses
    // scientific notation exactly when E <= -4 or E >= 17.
    let exp = int_len - leading_zeros as i64;
    let sign = if neg { "-" } else { "" };
    if exp <= -4 || exp >= 17 {
        let e = exp - 1;
        let rest = sig[1..].trim_end_matches('0');
        let mantissa = if rest.is_empty() {
            sig[..1].to_string()
        } else {
            format!("{}.{}", &sig[..1], rest)
        };
        if e >= 0 {
            format!("{sign}{mantissa}e+{e:02}")
        } else {
            format!("{sign}{mantissa}e-{e_abs:02}", e_abs = e.abs())
        }
    } else if exp <= 0 {
        format!("{sign}0.{zeros}{sig}", zeros = "0".repeat((-exp) as usize))
    } else {
        let sig_len = sig.len() as i64;
        if exp >= sig_len {
            let int_part = format!("{sig}{}", "0".repeat((exp - sig_len) as usize));
            format!("{sign}{int_part}.0")
        } else {
            let (head, tail) = sig.split_at(exp as usize);
            let tail = tail.trim_end_matches('0');
            if tail.is_empty() {
                format!("{sign}{head}.0")
            } else {
                format!("{sign}{head}.{tail}")
            }
        }
    }
}

/// Python `str()` of a JSON value (config-change messages): `None` / `True` /
/// `False`, strings verbatim, numbers via `py_repr_num`.
pub fn py_str(v: &serde_json::Value) -> String {
    match v {
        serde_json::Value::Null => "None".to_string(),
        serde_json::Value::Bool(b) => {
            if *b {
                "True".to_string()
            } else {
                "False".to_string()
            }
        }
        serde_json::Value::String(s) => s.clone(),
        _ => py_repr_num(v),
    }
}

/// Python `str` of a JSON number: ints plain, floats via `py_repr_float`.
pub fn py_repr_num(v: &serde_json::Value) -> String {
    match v {
        serde_json::Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                i.to_string()
            } else if let Some(f) = n.as_f64() {
                py_repr_float(f)
            } else {
                n.to_string()
            }
        }
        _ => v.to_string(),
    }
}

#[cfg(test)]
mod floordiv_tests {
    use super::py_floordiv;

    #[test]
    fn matches_python_floor_division() {
        // Values checked against CPython 3.12.
        assert_eq!(py_floordiv(7.5, 2.0), 3.0);
        assert_eq!(py_floordiv(-7.5, 2.0), -4.0);
        assert_eq!(py_floordiv(1790006395.0, 60.0), 29833439.0);
        assert_eq!(py_floordiv(0.3, 0.1), 2.0); // (0.3 / 0.1).floor() would be 3
    }
}
