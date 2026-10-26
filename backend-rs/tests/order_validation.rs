//! Python-oracle parity tests for `zenith::order_validation::validate_order_size`.
//!
//! Every expected value here was recorded by running the real Python
//! `backend/app/services/order_validation.py::validate_order_size` (main-checkout
//! venv, `get_product_minimums` patched to the minimums shown) on
//! base 923db005017a3a262351868d7e1ee439d45e20f1, 2026-10-25. Nothing is
//! hand-derived: messages, exception behavior and check order are copied from
//! the recorded run (including `str(float)` exponent messages like `1e-05`,
//! `str(Decimal)` trailing zeros like `1.00`, and the empty-`base_currency`
//! double space).

use std::str::FromStr;

use rust_decimal::Decimal;
use zenith::order_validation::{OrderMinimums, validate_order_size, validate_order_size_decimal};

/// (quote_min_size, base_min_size, quote_currency, base_currency) — the four
/// keys `get_product_minimums` always returns.
type MinSpec = (&'static str, &'static str, &'static str, &'static str);

const ETH_BTC: MinSpec = ("0.0001", "0.00000001", "BTC", "ETH");
const ETH_USD: MinSpec = ("1.00", "0.001", "USD", "ETH");

fn mins(spec: MinSpec) -> OrderMinimums {
    OrderMinimums {
        quote_min_size: spec.0.to_string(),
        base_min_size: spec.1.to_string(),
        quote_currency: spec.2.to_string(),
        base_currency: spec.3.to_string(),
    }
}

struct Case {
    name: &'static str,
    spec: MinSpec,
    product: &'static str,
    quote: Option<f64>,
    base: Option<f64>,
    want: (bool, Option<&'static str>),
}

fn case(
    name: &'static str,
    spec: MinSpec,
    product: &'static str,
    quote: Option<f64>,
    base: Option<f64>,
    want: (bool, Option<&'static str>),
) -> Case {
    Case {
        name,
        spec,
        product,
        quote,
        base,
        want,
    }
}

#[test]
fn matches_python_oracle_vectors() {
    let cases = vec![
        case(
            "quote above minimum",
            ETH_BTC,
            "ETH-BTC",
            Some(0.001),
            None,
            (true, None),
        ),
        case(
            "quote below minimum (exp repr)",
            ETH_BTC,
            "ETH-BTC",
            Some(0.00001),
            None,
            (
                false,
                Some("Order size 1e-05 BTC is below minimum 0.0001 BTC for ETH-BTC"),
            ),
        ),
        case(
            "quote exactly at minimum",
            ETH_BTC,
            "ETH-BTC",
            Some(0.0001),
            None,
            (true, None),
        ),
        case(
            "quote just under minimum",
            ETH_BTC,
            "ETH-BTC",
            Some(0.00009),
            None,
            (
                false,
                Some("Order size 9e-05 BTC is below minimum 0.0001 BTC for ETH-BTC"),
            ),
        ),
        case(
            "quote 2e-05 message",
            ETH_BTC,
            "ETH-BTC",
            Some(0.00002),
            None,
            (
                false,
                Some("Order size 2e-05 BTC is below minimum 0.0001 BTC for ETH-BTC"),
            ),
        ),
        case(
            "base above minimum",
            ETH_USD,
            "ETH-USD",
            None,
            Some(0.01),
            (true, None),
        ),
        case(
            "base below minimum",
            ETH_USD,
            "ETH-USD",
            None,
            Some(0.0001),
            (
                false,
                Some("Order size 0.0001 ETH is below minimum 0.001 ETH for ETH-USD"),
            ),
        ),
        case(
            "base exactly at minimum",
            ETH_USD,
            "ETH-USD",
            None,
            Some(0.001),
            (true, None),
        ),
        case(
            "base just under minimum",
            ETH_USD,
            "ETH-USD",
            None,
            Some(0.0009),
            (
                false,
                Some("Order size 0.0009 ETH is below minimum 0.001 ETH for ETH-USD"),
            ),
        ),
        case(
            "no amounts provided",
            ETH_BTC,
            "ETH-BTC",
            None,
            None,
            (true, None),
        ),
        case(
            "both below: quote wins",
            ETH_BTC,
            "ETH-BTC",
            Some(0.00005),
            Some(0.000000005),
            (
                false,
                Some("Order size 5e-05 BTC is below minimum 0.0001 BTC for ETH-BTC"),
            ),
        ),
        case(
            "quote ok, base below",
            ETH_USD,
            "ETH-USD",
            Some(5.0),
            Some(0.0005),
            (
                false,
                Some("Order size 0.0005 ETH is below minimum 0.001 ETH for ETH-USD"),
            ),
        ),
        case(
            "message float formatting",
            ETH_USD,
            "ETH-USD",
            Some(0.5),
            None,
            (
                false,
                Some("Order size 0.5 USD is below minimum 1.00 USD for ETH-USD"),
            ),
        ),
        case(
            "empty base_currency message",
            ("10.00", "0.001", "USDC", ""),
            "FOO-USDC",
            None,
            Some(0.0005),
            (
                false,
                Some("Order size 0.0005  is below minimum 0.001  for FOO-USDC"),
            ),
        ),
        case(
            "decimal-vs-float edge",
            ("0.30000000000000005", "0.00000001", "USD", "EDGE"),
            "EDGE-USD",
            Some(0.1 + 0.2),
            None,
            (
                false,
                Some(
                    "Order size 0.30000000000000004 USD is below minimum 0.30000000000000005 USD for EDGE-USD",
                ),
            ),
        ),
        case(
            "decimal equality edge (0.1+0.2 vs 0.3)",
            ("0.3", "0.00000001", "USD", "EDGE2"),
            "EDGE2-USD",
            Some(0.1 + 0.2),
            None,
            (true, None),
        ),
    ];

    let mut failures = Vec::new();
    for c in &cases {
        match validate_order_size(&mins(c.spec), c.product, c.quote, c.base) {
            Ok((valid, error)) => {
                if valid != c.want.0 || error.as_deref() != c.want.1 {
                    failures.push(format!(
                        "{}: got ({valid:?}, {error:?}), want ({:?}, {:?})",
                        c.name, c.want.0, c.want.1
                    ));
                }
            }
            Err(e) => failures.push(format!("{}: unexpected Err({e})", c.name)),
        }
    }
    assert!(
        failures.is_empty(),
        "validate_order_size parity failures:\n{}",
        failures.join("\n")
    );
}

#[test]
fn non_finite_amounts_match_python() {
    let m = mins(ETH_USD);
    // +inf: Python compares `Decimal('Infinity')` fine and passes.
    assert_eq!(
        validate_order_size(&m, "ETH-USD", Some(f64::INFINITY), None),
        Ok((true, None))
    );
    // -inf: below any finite minimum; message renders `-inf`.
    assert_eq!(
        validate_order_size(&m, "ETH-USD", Some(f64::NEG_INFINITY), None),
        Ok((
            false,
            Some("Order size -inf USD is below minimum 1.00 USD for ETH-USD".to_string())
        ))
    );
    // nan: Python raises decimal.InvalidOperation at the comparison.
    let nan = validate_order_size(&m, "ETH-USD", Some(f64::NAN), None);
    assert!(
        nan.is_err(),
        "nan quote must raise like Python, got {nan:?}"
    );
    let nan_base = validate_order_size(&m, "ETH-USD", None, Some(f64::NAN));
    assert!(
        nan_base.is_err(),
        "nan base must raise like Python, got {nan_base:?}"
    );
}

// ---------------------------------------------------------------------------
// Exact-decimal entry point (pre-trade gate's authoritative amounts)
// ---------------------------------------------------------------------------

fn dec(text: &str) -> Decimal {
    Decimal::from_str(text).expect("exact decimal text")
}

#[test]
fn exact_path_matches_the_float_path_where_rendering_agrees() {
    // Same messages as the Python-recorded float path for every amount whose
    // str(float) and str(Decimal) render identically — proof the exact entry
    // point is the SAME formula and the SAME builder, only fed exact values.
    for (amount, text) in [(0.5, "0.5"), (1.999, "1.999"), (0.0005, "0.0005")] {
        let spec = ETH_USD;
        assert_eq!(
            validate_order_size(&mins(spec), "ETH-USD", Some(amount), None),
            validate_order_size_decimal(&mins(spec), "ETH-USD", Some(dec(text)), None),
            "float and exact paths must agree on {text}"
        );
    }
}

#[test]
fn exact_amount_equal_to_the_minimum_is_not_below_it() {
    // The minimum trap: an amount sitting EXACTLY on the minimum must pass,
    // with no epsilon pushing it either way ("1.00" < "1.00" is false).
    assert_eq!(
        validate_order_size_decimal(&mins(ETH_USD), "ETH-USD", Some(dec("1.00")), None),
        Ok((true, None))
    );
    // ...and one tick under it still refuses, rendering the exact scale the
    // caller supplied (str(Decimal) keeps trailing zeros).
    assert_eq!(
        validate_order_size_decimal(&mins(ETH_USD), "ETH-USD", Some(dec("0.999")), None),
        Ok((
            false,
            Some("Order size 0.999 USD is below minimum 1.00 USD for ETH-USD".to_string())
        ))
    );
}

#[test]
fn exact_sub_minimum_amount_keeps_its_decimal_scale_in_the_message() {
    // str(Decimal) keeps the cents scale where str(float) would render 0.0:
    // the message shows exactly what would have been submitted.
    assert_eq!(
        validate_order_size_decimal(&mins(ETH_USD), "ETH-USD", Some(dec("0.00")), None),
        Ok((
            false,
            Some("Order size 0.00 USD is below minimum 1.00 USD for ETH-USD".to_string())
        ))
    );
}

#[test]
fn exact_path_checks_quote_first_when_both_sides_are_below() {
    // Same precedence as the float path: quote wins (Python's
    // validate_order_size order, recorded in matches_python_oracle_vectors).
    assert_eq!(
        validate_order_size_decimal(
            &mins(ETH_USD),
            "ETH-USD",
            Some(dec("0.5")),
            Some(dec("0.0005"))
        ),
        Ok((
            false,
            Some("Order size 0.5 USD is below minimum 1.00 USD for ETH-USD".to_string())
        ))
    );
}

#[test]
fn exact_path_parses_both_minimums_before_touching_any_amount() {
    // Python raises ConversionSyntax on the malformed base minimum even when
    // only a quote amount is supplied — the exact path must fail closed the
    // same way, before any amount is judged.
    let spec: MinSpec = ("1.00", "not-a-number", "USD", "ETH");
    assert!(
        validate_order_size_decimal(&mins(spec), "ETH-USD", Some(dec("100.00")), None).is_err(),
        "malformed minimum must raise before the amount is checked"
    );
    // And no amounts at all is still valid when the minimums are readable.
    assert_eq!(
        validate_order_size_decimal(&mins(ETH_USD), "ETH-USD", None, None),
        Ok((true, None))
    );
}

#[test]
fn malformed_minimums_raise_like_python() {
    // Python parses BOTH minimum strings up front, before touching any amount,
    // so a malformed base minimum raises even when only a quote amount is
    // supplied (ConversionSyntax).
    let bad_quote = mins(("abc", "0.001", "USD", "ETH"));
    let err = validate_order_size(&bad_quote, "ETH-USD", Some(5.0), None);
    assert!(
        err.is_err(),
        "malformed quote_min_size must raise like Python, got {err:?}"
    );

    let bad_base = mins(("1.00", "abc", "USD", "ETH"));
    let err = validate_order_size(&bad_base, "ETH-USD", Some(5.0), None);
    assert!(
        err.is_err(),
        "malformed base_min_size must raise even quote-only, got {err:?}"
    );
}
