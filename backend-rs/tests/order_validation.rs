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
use zenith::order_validation::{
    OrderMinimums, calculate_minimum_budget_percentage, default_minimums, validate_order_size,
    validate_order_size_decimal,
};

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

/// The ONE intentional divergence from Python, pinned per the orchestrator's
/// decision (option (b), #7812) on Sonnet's P2 parity finding (#7811):
/// finite amounts whose `Decimal(str(x))` falls outside rust_decimal's
/// 28-digit range.
///
/// Python's `Decimal(str(x))` always succeeds for a finite float, so Python
/// returns a verdict. Recorded from the real
/// `order_validation.py::validate_order_size` (main-checkout venv,
/// `get_product_minimums` patched to `ETH_USD`, base 3ebfba39d, 2026-10-27):
///
/// * quote `1e-30`  -> `(False, 'Order size 1e-30 USD is below minimum 1.00 USD for ETH-USD')`
/// * quote `1e-300` -> `(False, 'Order size 1e-300 USD is below minimum 1.00 USD for ETH-USD')`
/// * quote `5e-324` -> `(False, 'Order size 5e-324 USD is below minimum 1.00 USD for ETH-USD')`
/// * quote `1e29` / `1e30` / `1e300` -> `(True, None)`
/// * base  `5e-324` -> `(False, 'Order size 5e-324 ETH is below minimum 0.001 ETH for ETH-USD')`
/// * base  `1e30`   -> `(True, None)`
///
/// Rust refuses instead: an explicit fail-closed `Err`, deliberately on the
/// refuse side. These are not realistic order sizes, and a magnitude fallback
/// would be new untested logic in a financial path — so the divergence is a
/// documented, pinned decision rather than an accident. The six exact `Err`
/// strings below are asserted byte-for-byte so this divergence can never
/// widen or change shape silently; in-range amounts keep exact parity (also
/// pinned here, so the boundary cannot drift).
///
/// Revisit if a real order size can ever reach this range.
#[test]
fn amounts_outside_decimal_scale_fail_closed_and_differ_from_python() {
    let m = mins(ETH_USD);

    // Tiny finite amounts: Python says "below minimum", Rust errs.
    let tiny: &[(f64, &str)] = &[
        (
            1e-30,
            "decimal.InvalidOperation on Decimal(str(1e-30)): Number has a high precision that can not be represented.",
        ),
        (
            1e-300,
            "decimal.InvalidOperation on Decimal(str(1e-300)): Number has a high precision that can not be represented.",
        ),
        (
            5e-324,
            "decimal.InvalidOperation on Decimal(str(5e-324)): Number has a high precision that can not be represented.",
        ),
    ];
    for (amount, want) in tiny {
        assert_eq!(
            validate_order_size(&m, "ETH-USD", Some(*amount), None),
            Err((*want).to_string()),
            "quote {amount} must fail closed (Python would answer below-minimum)"
        );
    }

    // Huge finite amounts: Python says (True, None), Rust errs.
    let huge: &[(f64, &str)] = &[
        (
            1e29,
            "decimal.InvalidOperation on Decimal(str(1e+29)): Invalid decimal: overflow from too many digits",
        ),
        (
            1e30,
            "decimal.InvalidOperation on Decimal(str(1e+30)): Invalid decimal: overflow from too many digits",
        ),
        (
            1e300,
            "decimal.InvalidOperation on Decimal(str(1e+300)): Invalid decimal: overflow from too many digits",
        ),
    ];
    for (amount, want) in huge {
        assert_eq!(
            validate_order_size(&m, "ETH-USD", Some(*amount), None),
            Err((*want).to_string()),
            "quote {amount} must fail closed (Python would answer (True, None))"
        );
    }

    // The helper is shared: the base amount diverges the same way.
    assert_eq!(
        validate_order_size(&m, "ETH-USD", None, Some(5e-324)),
        Err(
            "decimal.InvalidOperation on Decimal(str(5e-324)): Number has a high precision that can not be represented."
                .to_string()
        ),
        "base 5e-324 must fail closed (Python: below-minimum message)"
    );
    assert_eq!(
        validate_order_size(&m, "ETH-USD", None, Some(1e30)),
        Err(
            "decimal.InvalidOperation on Decimal(str(1e+30)): Invalid decimal: overflow from too many digits"
                .to_string()
        ),
        "base 1e30 must fail closed (Python: (True, None))"
    );

    // In-range amounts keep EXACT Python parity across the same boundary:
    // negative zero parses (and is below the minimum), 1.5e28 is in range.
    assert_eq!(
        validate_order_size(&m, "ETH-USD", Some(-0.0), None),
        Ok((
            false,
            Some("Order size -0.0 USD is below minimum 1.00 USD for ETH-USD".to_string())
        )),
        "-0.0 quote must match Python"
    );
    assert_eq!(
        validate_order_size(&m, "ETH-USD", None, Some(-0.0)),
        Ok((
            false,
            Some("Order size -0.0 ETH is below minimum 0.001 ETH for ETH-USD".to_string())
        )),
        "-0.0 base must match Python"
    );
    assert_eq!(
        validate_order_size(&m, "ETH-USD", Some(1.5e28), None),
        Ok((true, None)),
        "1.5e28 quote must match Python"
    );
    assert_eq!(
        validate_order_size(&m, "ETH-USD", None, Some(1.5e28)),
        Ok((true, None)),
        "1.5e28 base must match Python"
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

/// Recorded from the real Python `calculate_minimum_budget_percentage`
/// (`quote_min_size` supplied through a stubbed `get_product_minimums`),
/// main-checkout venv, base b3faa0781, 2026-10-27. The `Err` strings are
/// the Python exception text `round()` raises for NaN / infinity.
#[test]
fn minimum_budget_percentage_matches_python_oracle() {
    let cases: &[(&str, f64, Result<f64, &str>)] = &[
        ("1.00", 100.0, Ok(1.0)),
        ("1.00", 33.0, Ok(3.0)),
        ("1.00", 3.0, Ok(33.3)),
        ("1.00", 0.0, Ok(100.0)),
        ("1.00", -7.5, Ok(100.0)),
        ("1.00", 1e-09, Ok(100000000000.0)),
        ("1.00", f64::INFINITY, Ok(0.0)),
        (
            "1.00",
            f64::NAN,
            Err("ValueError: cannot convert float NaN to integer"),
        ),
        ("0.0001", 50.0, Ok(0.0)),
        ("0.0001", 0.07, Ok(0.1)),
        ("10.00", 777.777, Ok(1.3)),
        ("10.00", 0.001, Ok(1000000.0)),
        ("0.001", 1234.5678, Ok(0.0)),
        ("0.001", 0.5, Ok(0.2)),
        ("0.1", 0.7, Ok(14.3)),
        ("0.1", 0.3, Ok(33.3)),
        ("0.1", 0.5, Ok(20.0)),
        ("0.3", 1.0, Ok(30.0)),
        ("0.7", 1.0, Ok(70.0)),
        ("0.05", 1.0, Ok(5.0)),
        ("0.15", 1.0, Ok(15.0)),
        ("0.25", 1.0, Ok(25.0)),
        ("0.00000001", 100000.0, Ok(0.0)),
        ("12345.67891", 98765.4321, Ok(12.5)),
        ("1.0", 80.0, Ok(1.2)),
        ("1.0", 1.6, Ok(62.5)),
        ("5.0", 40.0, Ok(12.5)),
        ("1.0", 40000.0, Ok(0.0)),
        ("7.0", 80.0, Ok(8.8)),
        ("1.0", 0.3333333333333333, Ok(300.0)),
        ("2.0", 0.999, Ok(200.2)),
        ("2.0", 1e+18, Ok(0.0)),
        (
            "2.0",
            5e-324,
            Err("OverflowError: cannot convert float infinity to integer"),
        ),
    ];
    for (quote_min, balance, want) in cases {
        let got = calculate_minimum_budget_percentage(quote_min, *balance);
        let got = got.as_ref().map(|v| *v).map_err(|e| e.as_str());
        assert_eq!(got, *want, "quote_min_size={quote_min:?} balance={balance}");
    }
}

/// T-order-precision-nits (Sonnet P4 #7998): negative-side rounding, recorded
/// from the real Python `calculate_minimum_budget_percentage` (main-checkout
/// venv, 2026-10-27). The oracle table above only ever quotes positive
/// minimums. The `(-1.00, 80.0)` row is the negative tie: `-12.5` rounds to
/// `-12` (ties to EVEN) so the answer is `-1.2`; half-away `round()` would
/// say `-13 -> -1.3`, and truncation of the `-12.857…` row below would say
/// `-12 -> -1.2` instead of `-1.3`.
#[test]
fn negative_minimums_round_ties_to_even_like_python() {
    let cases: &[(&str, f64, f64)] = &[
        ("-1.00", 80.0, -1.2),
        ("-1.00", 33.0, -3.0),
        ("-10.00", 777.777, -1.3),
        ("-0.1", 0.7, -14.3),
        ("-1.00", 40.0, -2.5),
        ("-2.0", 0.999, -200.2),
        ("-1.00", 8.0, -12.5),
        ("-7.0", 80.0, -8.8),
    ];
    for (quote_min, balance, want) in cases {
        let got = calculate_minimum_budget_percentage(quote_min, *balance);
        assert_eq!(
            got,
            Ok(*want),
            "quote_min_size={quote_min:?} balance={balance}"
        );
    }
}

/// T-order-precision-nits: expression-order pin for the scaled product.
/// Python evaluates `((quote_min / quote_balance) * 100) * 10` — two
/// roundings — while a fused `* 1000` folds them into one; the orders
/// disagree once the double-rounded value lands just past a `.5` tie. For
/// `quote_min_size="0.0145"`, `balance=1.0`: Python computes
/// `round(14.500000000000002) = 15 -> 1.5`, the fused form would take
/// `round_ties_even(14.5) = 14 -> 1.4`. Recorded from the real Python
/// (main-checkout venv, 2026-10-27).
#[test]
fn scaled_multiply_order_matches_python_double_rounding() {
    let cases: &[(&str, f64, f64)] = &[
        ("0.0145", 1.0, 1.5),
        ("0.0245", 1.0, 2.4),
        ("0.0145", 2.0, 0.7),
        ("0.0145", 0.5, 2.9),
    ];
    for (quote_min, balance, want) in cases {
        let got = calculate_minimum_budget_percentage(quote_min, *balance);
        assert_eq!(
            got,
            Ok(*want),
            "quote_min_size={quote_min:?} balance={balance}"
        );
    }
}

/// T-order-precision-nits: non-finite MINIMUM STRINGS — pinned fail-closed,
/// with the Python divergence stated. Python's `Decimal("nan")` /
/// `Decimal("inf")` are valid, so Python reaches `round()` and raises
/// `ValueError` / `OverflowError` THERE (oracle, main-checkout venv,
/// 2026-10-27); the Rust port parses through `stream/pydecimal.rs`
/// `parse_py_decimal`, which refuses every non-finite text up front
/// (`numeric value must be finite`) — the same fail-closed choice that
/// shared parser documents and the same shape the orchestrator pinned as
/// intentional in #7812: Rust refuses where Python would answer. A
/// `<= 0` balance still returns `100.0` before any parse, matching Python.
///
/// Why it earns its rows: every other vector in this file reaches the
/// NaN/inf `round()` branches only via a NaN/inf *balance*, so a mutant
/// that tests `quote_balance` instead of the scaled product
/// (`quote_balance.is_nan()`) passes them all. REVISIT if a real minimums
/// source can carry non-finite text.
#[test]
fn non_finite_minimum_strings_fail_closed_at_parse() {
    for quote_min in ["nan", "NaN", "inf", "-inf", "Infinity"] {
        assert_eq!(
            calculate_minimum_budget_percentage(quote_min, 1.0),
            Err(format!(
                "decimal.InvalidOperation (ConversionSyntax) on {quote_min:?}: numeric value must be finite"
            )),
            "quote_min_size={quote_min:?} balance=1.0",
        );
    }
    for quote_min in ["nan", "inf"] {
        assert_eq!(
            calculate_minimum_budget_percentage(quote_min, 0.0),
            Ok(100.0),
            "quote_min_size={quote_min:?} balance=0.0: guard runs first, like Python",
        );
    }
}

/// T-order-precision-nits (Sonnet P4 #7998): the balance guard runs BEFORE
/// the minimum is parsed — the first parity point documented on the fn.
/// Recorded from the real Python (main-checkout venv, 2026-10-27): with
/// `quote_balance <= 0` Python returns `100.0` without ever reaching
/// `Decimal(minimums["quote_min_size"])`, so a malformed minimum does NOT
/// raise; a positive, NaN or infinite balance falls through to the parse and
/// raises `InvalidOperation` exactly like the valid-minimum vectors pin the
/// other errors. A parse-before-guard implementation flips the first four
/// assertions to `Err`.
#[test]
fn balance_guard_precedes_minimum_parse_like_python() {
    for balance in [0.0, -7.5] {
        assert_eq!(
            calculate_minimum_budget_percentage("not-a-number", balance),
            Ok(100.0),
            "balance={balance}: guard must return before the parse",
        );
    }
    for balance in [100.0, f64::NAN, f64::INFINITY] {
        let got = calculate_minimum_budget_percentage("not-a-number", balance);
        assert!(
            got.is_err(),
            "balance={balance}: parse must raise like Python, got {got:?}",
        );
    }
}

/// One oracle table checked the same way for both fallback tests:
/// `(product_id, quote_min_size, base_min_size, quote_currency, base_currency)`.
fn assert_default_minimums(cases: &[(&str, &str, &str, &str, &str)]) {
    for (product, quote_min, base_min, quote_ccy, base_ccy) in cases {
        let got = default_minimums(product);
        assert_eq!(
            (
                got.quote_min_size.as_str(),
                got.base_min_size.as_str(),
                got.quote_currency.as_str(),
                got.base_currency.as_str(),
            ),
            (*quote_min, *base_min, *quote_ccy, *base_ccy),
            "product_id={product:?}",
        );
    }
}

/// Recorded from the real Python `get_product_minimums` fallback path (an
/// exchange whose `get_product` raises, empty cache), main-checkout venv,
/// base b3faa0781, 2026-10-27.
#[test]
fn default_minimums_fallback_matches_python() {
    let cases: &[(&str, &str, &str, &str, &str)] = &[
        ("BTC-USD", "1.00", "0.00000001", "USD", "BTC"),
        ("ETH-USDT", "10.00", "0.001", "USDT", "ETH"),
        ("XLM-BTC", "0.0001", "0.00000001", "BTC", "XLM"),
        ("DOGE-USD", "1.00", "0.00000001", "USD", "DOGE"),
        ("FOO-XYZ", "0.0001", "0.00000001", "XYZ", "FOO"),
        ("NODASH", "0.0001", "0.00000001", "BTC", ""),
        ("A-B-C", "0.0001", "0.00000001", "B", "A"),
        ("-USD", "1.00", "0.00000001", "USD", ""),
        ("BTC-", "0.0001", "0.00000001", "", "BTC"),
    ];
    assert_default_minimums(cases);
}

/// T-order-precision-nits (Sonnet P4 #7998): every one of the five
/// `DEFAULT_MINIMUMS` quote rows, recorded from the REAL fallback path
/// (exchange raising, empty cache), main-checkout venv, 2026-10-27. The
/// original nine-vector table above never quotes in USDC or ETH, so a
/// dropped or corrupted `("USDC", …)` / `("ETH", …)` row used to pass.
#[test]
fn default_minimums_covers_every_default_currency_row() {
    let cases: &[(&str, &str, &str, &str, &str)] = &[
        ("BTC-USDC", "10.00", "0.001", "USDC", "BTC"),
        ("ETH-USDC", "10.00", "0.001", "USDC", "ETH"),
        ("BTC-ETH", "0.001", "0.00000001", "ETH", "BTC"),
        ("XLM-ETH", "0.001", "0.00000001", "ETH", "XLM"),
        ("BTC-USDT", "10.00", "0.001", "USDT", "BTC"),
        ("BTC-USD", "1.00", "0.00000001", "USD", "BTC"),
        ("BTC-BTC", "0.0001", "0.00000001", "BTC", "BTC"),
    ];
    assert_default_minimums(cases);
}
