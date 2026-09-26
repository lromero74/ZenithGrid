//! Python `decimal.Decimal` string semantics for rust_decimal values.

use rust_decimal::Decimal;

/// `str(Decimal)`: plain notation while `exp <= 0 and adjusted >= -6`,
/// otherwise scientific (`1E-7`, `1.23E-7`). Trailing zeros are preserved.
pub fn py_str(d: &Decimal) -> String {
    let negative = d.is_sign_negative() && !d.is_zero();
    let digits = d.mantissa().unsigned_abs().to_string();
    let exp = -(d.scale() as i64);
    let n = digits.len() as i64;
    let adjusted = exp + n - 1;
    let body = if exp <= 0 && adjusted >= -6 {
        if exp == 0 {
            digits
        } else {
            let point = n + exp;
            if point <= 0 {
                format!("0.{}{}", "0".repeat((-point) as usize), digits)
            } else {
                format!(
                    "{}.{}",
                    &digits[..point as usize],
                    &digits[point as usize..]
                )
            }
        }
    } else {
        let mut s = digits[..1].to_string();
        if digits.len() > 1 {
            s.push('.');
            s.push_str(&digits[1..]);
        }
        s.push('E');
        if adjusted > 0 {
            s.push('+');
        }
        s.push_str(&adjusted.to_string());
        s
    };
    if negative { format!("-{body}") } else { body }
}

/// `Decimal(str(value))` for a JSON value; Err when Python raises.
pub fn parse_py_decimal(v: &serde_json::Value) -> Result<Decimal, String> {
    let text = match v {
        serde_json::Value::String(s) => s.trim().to_string(),
        serde_json::Value::Number(n) => n.to_string(),
        other => return Err(format!("unsupported numeric value {other}")),
    };
    if text.is_empty() {
        return Err("empty numeric value".into());
    }
    let lower = text.to_ascii_lowercase();
    if lower.contains("inf") || lower.contains("nan") {
        return Err("numeric value must be finite".into());
    }
    if lower.contains('e') {
        Decimal::from_scientific(&text).map_err(|e| e.to_string())
    } else {
        Decimal::from_str_exact(&text).map_err(|e| e.to_string())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::str::FromStr;

    fn s(x: &str) -> String {
        py_str(&Decimal::from_str(x).unwrap())
    }

    #[test]
    fn matches_python_str_decimal() {
        assert_eq!(s("100.50"), "100.50");
        assert_eq!(s("0.00012300"), "0.00012300");
        assert_eq!(s("0.000001"), "0.000001");
        assert_eq!(s("0.0000001"), "1E-7");
        assert_eq!(s("0.00000012300"), "1.2300E-7");
        assert_eq!(s("0"), "0");
        assert_eq!(s("0.000"), "0.000");
        assert_eq!(s("-2.5"), "-2.5");
        assert_eq!(s("12345"), "12345");
    }
}
