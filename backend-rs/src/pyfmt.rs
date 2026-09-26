//! Small Python builtins whose exact semantics show up in API output.

/// `round(x, ndigits)` for floats: correctly rounded to the nearest decimal
/// (ties to even on the exact binary value), like CPython.
pub fn py_round(x: f64, ndigits: usize) -> f64 {
    if !x.is_finite() {
        return x;
    }
    format!("{x:.ndigits$}").parse().unwrap_or(x)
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
