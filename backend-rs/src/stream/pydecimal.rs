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
///
/// Exponent text (`1e-05`, `5E+0`, `1.99999999999999999999999999999e0`) is
/// first expanded to plain decimal text by [`expand_exponent`] — pure string
/// work, so no rounding can occur — and then parsed with the SAME
/// `from_str_exact` as plain text. It used to route through a lossy mantissa
/// parser instead, which silently rounded a 30-digit exact cap upward while
/// the identical plain text refused (NO-GO #6128/#6135): exponent form and
/// plain form must always agree, both in value and in failure.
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
        let plain = expand_exponent(&text)?;
        Decimal::from_str_exact(&plain).map_err(|e| e.to_string())
    } else {
        Decimal::from_str_exact(&text).map_err(|e| e.to_string())
    }
}

/// Rewrite `[-+]digits[.digits][eE][-+]digits` as plain decimal text by
/// moving the decimal point — string arithmetic only, never float or
/// `Decimal` arithmetic, so the value is either represented exactly or
/// rejected by the caller's `from_str_exact` (28-29 significant digits,
/// scale <= 28: rust_decimal's limits, and always in the refuse direction).
///
/// `Err` for a malformed exponent, a missing or malformed mantissa, or an
/// exponent outside ±1000 (the bound only keeps the point-shift allocation
/// bounded — such a value cannot be represented anyway, so refusing is the
/// same fail-closed answer the plain branch gives).
fn expand_exponent(text: &str) -> Result<String, String> {
    let Some(e_pos) = text.find(['e', 'E']) else {
        return Err(format!("no exponent marker in {text:?}"));
    };
    let mantissa = &text[..e_pos];
    let exponent = &text[e_pos + 1..];
    let shift: i64 = exponent
        .parse()
        .map_err(|_| format!("invalid exponent {exponent:?} in {text:?}"))?;
    if !(-1000..=1000).contains(&shift) {
        return Err(format!("exponent out of range in {text:?}"));
    }

    // Sign / integer part / fraction part. Python accepts digit-group
    // underscores (`Decimal("1_0") == 10`); removing them never changes the
    // value.
    let (sign, body) = if let Some(rest) = mantissa.strip_prefix('-') {
        ("-", rest)
    } else if let Some(rest) = mantissa.strip_prefix('+') {
        ("+", rest)
    } else {
        ("", mantissa)
    };
    let body = body.replace('_', "");
    let (int_part, frac_part) = match body.split_once('.') {
        Some((i, f)) => (i, f),
        None => (body.as_str(), ""),
    };
    if int_part.is_empty() && frac_part.is_empty() {
        return Err(format!("missing mantissa digits in {text:?}"));
    }
    if !int_part.chars().all(|c| c.is_ascii_digit())
        || !frac_part.chars().all(|c| c.is_ascii_digit())
    {
        return Err(format!("invalid mantissa in {text:?}"));
    }

    // Where the decimal point lands once the exponent is applied.
    let digits = format!("{int_part}{frac_part}");
    let point = int_part.len() as i64 + shift;
    Ok(if point <= 0 {
        format!("{sign}0.{}{digits}", "0".repeat((-point) as usize))
    } else if point >= digits.len() as i64 {
        format!(
            "{sign}{digits}{}",
            "0".repeat((point - digits.len() as i64) as usize)
        )
    } else {
        let cut = point as usize;
        format!("{sign}{}.{}", &digits[..cut], &digits[cut..])
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::str::FromStr;

    fn s(x: &str) -> String {
        py_str(&Decimal::from_str(x).unwrap())
    }

    fn p(text: &str) -> Result<Decimal, String> {
        parse_py_decimal(&serde_json::Value::String(text.to_string()))
    }

    /// NO-GO #6128 (codex) / #6135 (official): exponent text used to go
    /// through the LOSSY mantissa parser, so a 30-digit exact cap rounded
    /// upward to 2.00 while the identical plain text refused. Python ground
    /// truth, recorded 2026-10-26:
    ///
    /// ```text
    /// Decimal("1.99999999999999999999999999999e0") -> 1.99999999999999999999999999999
    /// Decimal("2.00") <= that value -> False
    /// ```
    ///
    /// rust_decimal holds 28-29 significant digits, so the exact result for
    /// these is `Err` — the same fail-closed answer the plain branch already
    /// gave — never a rounded value.
    #[test]
    fn exponent_form_never_rounds_beyond_decimal_capacity() {
        for exponent_form in [
            "1.99999999999999999999999999999e0",
            "1.99999999999999999999999999999E0",
            "1.99999999999999999999999999999e+0",
            "1.99999999999999999999999999999e-0",
            // the loss goes BOTH ways: this one used to round DOWN
            "1.00000000000000000000000000001e0",
        ] {
            assert!(
                p(exponent_form).is_err(),
                "{exponent_form} must fail closed"
            );
        }
        // Plain forms it must agree with (they already refused).
        for plain in [
            "1.99999999999999999999999999999",
            "1.00000000000000000000000000001",
        ] {
            assert!(p(plain).is_err(), "{plain} must fail closed");
        }
    }

    /// The contract that makes the fix safe to share: exponent text must
    /// yield EXACTLY what the equivalent plain decimal text yields — Ok with
    /// the identical value, or Err for both. No third outcome.
    #[test]
    fn exponent_form_equals_its_plain_form_exactly() {
        let pairs: &[(&str, &str)] = &[
            (
                "1.99999999999999999999999999999e0",
                "1.99999999999999999999999999999",
            ),
            (
                "1.00000000000000000000000000001e0",
                "1.00000000000000000000000000001",
            ),
            ("5E+0", "5"),
            ("5e0", "5"),
            ("5e-0", "5"),
            ("+5e0", "+5"),
            ("1e0", "1"),
            ("0.5e1", "5"),
            ("1.5E+3", "1500"),
            ("2E+10", "20000000000"),
            // py_repr_float emits exponent text for tiny amounts — the
            // float validator depends on this parsing exactly.
            ("1e-05", "0.00001"),
            ("1.2345678901234567e-5", "0.000012345678901234567"),
            ("1.5e-7", "0.00000015"),
            // beyond rust_decimal's range: Err on BOTH forms, like Python
            // representing it while we cannot.
            ("1e30", "1000000000000000000000000000000"),
            ("1e-30", "0.000000000000000000000000000001"),
            ("1_0e1", "100"),
            // Python accepts these spellings; they must expand, not refuse:
            // Decimal("1.e5") -> 1E+5, Decimal(".5e2") -> 5E+1.
            ("1.e5", "100000"),
            (".5e2", "50"),
        ];
        for (exponent_form, plain_form) in pairs {
            match (p(exponent_form), p(plain_form)) {
                (Ok(a), Ok(b)) => assert_eq!(a, b, "{exponent_form} vs {plain_form}"),
                (Err(_), Err(_)) => {}
                (a, b) => panic!("{exponent_form} -> {a:?} but plain {plain_form} -> {b:?}"),
            }
        }
        // Explicit values where Python's Decimal is unambiguous.
        assert_eq!(p("5E+0").map(|d| py_str(&d)), Ok("5".to_string()));
        assert_eq!(p("1e-05").map(|d| py_str(&d)), Ok("0.00001".to_string()));
        assert_eq!(
            p("1.2345678901234567e-5").map(|d| py_str(&d)),
            Ok("0.000012345678901234567".to_string())
        );
        assert_eq!(p("1.5E+3").map(|d| py_str(&d)), Ok("1500".to_string()));

        // Malformed exponent text fails closed either way (Python raises
        // InvalidOperation for every one of these, recorded 2026-10-26).
        for bad in ["1e", "1e+", "1e-", "e5", "1e5e5", "1e0.5"] {
            assert!(p(bad).is_err(), "{bad} must be Err");
        }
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
