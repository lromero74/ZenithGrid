//! Port of `backend/app/product_precision.py` (pre-wiring gate, unwired).
//!
//! Mirrors, in order: `FIAT_PEGGED_QUOTES`, `get_quote_precision`,
//! `get_base_precision`, `floor_to_precision` (including the 1e-6 epsilon at
//! `product_precision.py:143`), `format_quote_amount_for_product`
//! (`:146-171`) and `format_base_amount_for_product` (`:227-245`).
//!
//! Table: static snapshot of `product_precision.seed.json` in
//! `precision_table.rs` (830 products). A snapshot — not a runtime fetch —
//! because this client is unwired (no HTTP outside order placement, no
//! async refresh path); Python's `ensure_product_precision` fail-closed
//! fetch stays Python-side until wiring. Staleness cannot go silent: the
//! `precision_table_matches_python_seed` test below loads the seed JSON
//! and fails on any added/removed product or changed increment.
//!
//! One deliberate shape deviation: Python pads base amounts to 8 decimals
//! (`f"{rounded:.8f}"`, `:245`) even for coarse increments, so XLM-BTC
//! yields `'5.00000000'`. This port emits the product's own width instead
//! (`"5"`), which is what the pre-wiring gate requires
//! (precision-0 yields no decimals). The values are numerically identical
//! — both exact multiples of the increment — and the quote side already
//! uses native width in Python (`f"{rounded:.{precision}f}"`, `:171`).

use crate::precision_table::TABLE;

/// Quote currencies pegged to fiat (mirrors `FIAT_PEGGED_QUOTES`).
const FIAT_PEGGED_QUOTES: &[&str] = &["USD", "USDC", "USDT", "EURC", "DAI", "PYUSD"];

/// (base_decimals, quote_decimals) from the snapshot, `None` when unknown.
fn lookup(product_id: &str) -> Option<(u8, u8)> {
    TABLE
        .binary_search_by(|(pid, _, _)| pid.cmp(&product_id))
        .ok()
        .map(|i| (TABLE[i].1, TABLE[i].2))
}

/// Required quote-currency decimals (mirrors `get_quote_precision`).
pub fn quote_precision(product_id: &str) -> u8 {
    let quote = match product_id.rsplit('-').next() {
        Some(q) if product_id.contains('-') => q,
        _ => "BTC",
    };
    if quote == "USD" {
        return 2;
    }
    if let Some((_, q)) = lookup(product_id) {
        return q;
    }
    if quote == "BTC" {
        return 6;
    }
    if FIAT_PEGGED_QUOTES.contains(&quote) {
        return 2;
    }
    8
}

/// Required base-currency decimals (mirrors `get_base_precision`).
pub fn base_precision(product_id: &str) -> u8 {
    lookup(product_id).map(|(b, _)| b).unwrap_or(8)
}

/// Floor to N decimals, never rounding up (mirrors `floor_to_precision`).
pub fn floor_to_precision(amount: f64, precision: u8) -> f64 {
    let factor = 10f64.powi(i32::from(precision));
    (amount * factor + 1e-6).floor() / factor
}

/// Truncate a shortest-roundtrip decimal string toward zero at `precision`
/// (mirrors `Decimal(str(amount)).quantize(..., ROUND_DOWN)`).
fn floor_decimal_str(text: &str, precision: u8) -> Option<String> {
    let (neg, digits) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text),
    };
    let (int, frac) = match digits.split_once('.') {
        Some((i, f)) => (i, f),
        None => (digits, ""),
    };
    if !int.chars().all(|c| c.is_ascii_digit())
        || !frac.chars().all(|c| c.is_ascii_digit())
        || int.is_empty()
    {
        return None;
    }
    let mut out = String::new();
    if neg {
        out.push('-');
    }
    out.push_str(int);
    if precision > 0 {
        out.push('.');
        out.push_str(&frac[..frac.len().min(precision as usize)]);
        for _ in frac.len()..precision as usize {
            out.push('0');
        }
    }
    Some(out)
}

/// Format at the product's own decimal width, truncating toward zero.
///
/// The fallback below only runs when `amount.to_string()` is not a plain
/// decimal (NaN/inf — Rust `Display` never emits exponents for finite
/// f64). Every order-path caller rejects non-finite amounts via
/// `parse_order_amount` before reaching here, so the fallback is
/// unreachable in practice; it rounds instead of truncating, which is
/// acceptable only because it can never see a real amount.
fn format_at(amount: f64, precision: u8) -> String {
    if let Some(s) = floor_decimal_str(&amount.to_string(), precision) {
        return s;
    }
    debug_assert!(
        !amount.is_finite(),
        "format_at fallback reached with a finite amount"
    );
    let width = precision as usize;
    format!("{amount:.width$}")
}

/// Quote amount at the product's quote precision (mirrors
/// `format_quote_amount_for_product`).
pub fn format_quote_amount_for_product(amount: f64, product_id: &str) -> String {
    format_at(amount, quote_precision(product_id))
}

/// Base amount at the product's base precision (mirrors
/// `format_base_amount_for_product`, except the 8-decimal padding — see
/// the module docs).
pub fn format_base_amount_for_product(amount: f64, product_id: &str) -> String {
    format_at(amount, base_precision(product_id))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coarse_base_uses_own_increment() {
        assert_eq!(base_precision("XLM-BTC"), 0);
        assert_eq!(format_base_amount_for_product(5.7, "XLM-BTC"), "5");
        assert_eq!(format_base_amount_for_product(10.0 / 2.0, "XLM-BTC"), "5");
        assert_eq!(format_base_amount_for_product(1.234, "DOGE-BTC"), "1.2");
    }

    #[test]
    fn limit_price_uses_quote_precision() {
        assert_eq!(quote_precision("DASH-BTC"), 6);
        assert_eq!(
            format_quote_amount_for_product(0.00010174, "DASH-BTC"),
            "0.000101"
        );
        assert_eq!(
            format_quote_amount_for_product(123.456, "ETH-USD"),
            "123.45"
        );
        assert_eq!(
            format_quote_amount_for_product(2500.0, "ETH-USD"),
            "2500.00"
        );
        assert_eq!(quote_precision("ETH-BTC"), 5);
    }

    #[test]
    fn unknown_product_falls_back_exactly_like_python() {
        // No dash-free or fiat/BTC-quote special cases here: FOO-BAR hits
        // Python's final `return 8` on both sides.
        assert_eq!(base_precision("FOO-BAR"), 8);
        assert_eq!(quote_precision("FOO-BAR"), 8);
        assert_eq!(
            format_base_amount_for_product(0.123456789, "FOO-BAR"),
            "0.12345678"
        );
        assert_eq!(
            format_quote_amount_for_product(0.123456789, "FOO-BAR"),
            "0.12345678"
        );
        // Python's narrower fallbacks still hold and are mirrored.
        assert_eq!(quote_precision("FOO-USD"), 2);
        assert_eq!(quote_precision("FOO-BTC"), 6);
        assert_eq!(quote_precision("FOO-USDC"), 2);
    }

    #[test]
    fn direction_never_rounds_up() {
        assert_eq!(
            format_base_amount_for_product(10.0 / 3.0, "BTC-USD"),
            "3.33333333"
        );
        assert_eq!(
            format_base_amount_for_product(100.0 / 333.333, "BTC-USD"),
            "0.30000030"
        );
        assert_eq!(
            format_quote_amount_for_product(0.00010174, "DASH-BTC"),
            "0.000101"
        );
        assert_eq!(
            format_quote_amount_for_product(123.456, "ETH-USD"),
            "123.45"
        );
        assert_eq!(floor_to_precision(0.32099999999999995, 2), 0.32);
        assert_eq!(floor_to_precision(5.7, 0), 5.0);
    }

    #[test]
    fn matches_python_oracle_vectors() {
        // Recorded from `backend/app/product_precision.py` on the seed table.
        for (amount, product, want) in [
            // BTC-USD quote precision is 2: sub-cent floors to zero, like Python.
            (0.002, "BTC-USD", "0.00"),
            (0.00010174, "XLM-BTC", "0.00010174"),
            (10.0, "BTC-USD", "10.00"),
        ] {
            assert_eq!(format_quote_amount_for_product(amount, product), want);
        }
        for (amount, product, want) in [
            (3.3333333333333335, "BTC-USD", "3.33333333"),
            (0.3000003000003, "BTC-USD", "0.30000030"),
            (0.123456789, "FOO-BTC", "0.12345678"),
            (0.32099999999999995, "BTC-USD", "0.32099999"),
        ] {
            assert_eq!(format_base_amount_for_product(amount, product), want);
        }
    }

    #[test]
    fn precision_table_matches_python_seed() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../backend/app/product_precision.seed.json"
        );
        let raw = std::fs::read_to_string(path).expect("seed JSON readable");
        let seed: serde_json::Map<String, serde_json::Value> =
            serde_json::from_str(&raw).expect("seed JSON parses");
        let mut expected: Vec<(String, u8, u8)> = seed
            .iter()
            .map(|(pid, e)| {
                let base_inc = e
                    .get("base_increment")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                let base = if base_inc.is_empty() {
                    8
                } else if let Some(dot) = base_inc.find('.') {
                    base_inc[dot + 1..].trim_end_matches('0').len() as u8
                } else {
                    0
                };
                let quote = e
                    .get("quote_decimals")
                    .and_then(|v| v.as_u64())
                    .unwrap_or(8) as u8;
                (pid.clone(), base, quote)
            })
            .collect();
        expected.sort();
        let actual: Vec<(String, u8, u8)> = TABLE
            .iter()
            .map(|(pid, b, q)| (pid.to_string(), *b, *q))
            .collect();
        assert_eq!(actual.len(), expected.len(), "product count drift");
        assert_eq!(actual, expected, "snapshot drift vs seed JSON");
    }
}
