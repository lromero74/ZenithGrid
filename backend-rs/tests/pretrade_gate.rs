//! Tests for `zenith::pretrade_gate::check_pretrade` (R6, T-rust-pretrade-gate,
//! exact-decimal rework per codex HOLD #5686 / brief #5883 / orchestrator
//! re-scope #6058).
//!
//! ## Oracle provenance (what is Python-recorded, what is gate policy)
//!
//! The numeric vectors are recorded from the real Python helpers, not
//! invented. Exact script used, run from the repo root against this tree:
//!
//! ```python
//! import math, sys; sys.path.insert(0, 'backend')
//! from decimal import Decimal
//! from app.product_precision import (floor_to_precision,
//!     format_quote_amount_for_product, format_base_amount_for_product,
//!     get_base_precision, get_quote_precision)
//! q = 39.26 + 304.71     # 343.96999999999997
//! b = 0.086 + 0.235      # 0.32099999999999995
//! n2 = math.nextafter(2.0, 0.0)   # 1.9999999999999998
//! floor_to_precision(q, 2)                      -> 343.97
//! floor_to_precision(b, 3)                      -> 0.321
//! floor_to_precision(n2, 2)                     -> 2.0
//! format_quote_amount_for_product(343.97, "ETH-USD") -> '343.97'
//! get_base_precision("AAVE-USD")                -> 3   (base_increment 0.001)
//! Decimal('0.321')  <= Decimal('0.321')                    -> True
//! Decimal('0.321')  <= Decimal('0.32099999999999995')      -> False  (case C)
//! Decimal('2.00')   <= Decimal('2')                        -> True   (case E)
//! Decimal('2.00')   <= Decimal('1.9999999999999998')       -> False  (cases D/E)
//! ```
//!
//! One recorded deviation to know about: Python's
//! `format_base_amount_for_product` pads base amounts to 8 decimals
//! (`f"{rounded:.8f}"`), so it renders case B as `'0.32100000'`; the Rust
//! formatter emits the product's own width (`"0.321"`), which is the
//! documented port deviation in `precision.rs` — numerically identical
//! (`0.32100000 == 0.321`), and the approval asserts both.
//!
//! ## What is policy, not parity
//!
//! No single Python function composes these three, so the gate's OWN policy
//! is: authorize first; refuse non-finite/overflowing candidates; require an
//! in-scope exact intent AND exact cap for every present side; approve only
//! `submitted <= intent` and `submitted <= cap` with **no tolerance**; then
//! run the exchange minimums on the exact intent and again on the exact
//! submitted amount (quote first, like Python's `validate_order_size`).
//! That resolves NO-GO #5716 without epsilon slack: accumulated-fill noise
//! (cases A/B) approves because independent authority covers it, while a
//! one-ULP-short cap (case C) and an intent that equals the raw candidate
//! (case D) refuse.
//!
//! Message text, check order, flooring and the dust contract are NOT
//! re-derived here — they come from `order_validation`, `precision` and the
//! catalog. `precision.rs` and every Python file are untouched by this task.

use std::collections::HashSet;
use std::str::FromStr;

use rust_decimal::Decimal;
use serde_json::{Value, json};

use zenith::order_validation::{OrderMinimums, validate_order_size, validate_order_size_decimal};
use zenith::pretrade_gate::{
    BoundProvenance, ExactBound, PretradeApproval, PretradeRejection, SideRequest, check_pretrade,
};
use zenith::trader_product_catalog::{ProductCatalog, ValidatedCatalog};

/// The account every well-scoped bound in this suite authorizes for.
const ACCOUNT: &str = "acct-42";

/// A validated catalog containing exactly these online products.
fn catalog(products: &[&str]) -> ValidatedCatalog {
    let listing: Vec<Value> = products
        .iter()
        .map(|id| json!({ "product_id": *id, "status": "online" }))
        .collect();
    ProductCatalog::validated(&listing, &HashSet::new()).expect("listing must validate")
}

fn mins(quote_min: &str, base_min: &str, quote_ccy: &str, base_ccy: &str) -> OrderMinimums {
    OrderMinimums {
        quote_min_size: quote_min.to_string(),
        base_min_size: base_min.to_string(),
        quote_currency: quote_ccy.to_string(),
        base_currency: base_ccy.to_string(),
    }
}

/// The `ETH-USD` minimums used by `tests/order_validation.rs` (recorded from
/// Python): quote 1.00 USD, base 0.001 ETH.
fn eth_usd_mins() -> OrderMinimums {
    mins("1.00", "0.001", "USD", "ETH")
}

/// AAVE-USD: base increment 0.001 (base precision 3), quote cents.
fn aave_usd_mins() -> OrderMinimums {
    mins("1.00", "0.001", "USD", "AAVE")
}

/// Exact decimal text with explicit provenance — the raw building block, so
/// mismatch tests can put anything anywhere.
fn bound(amount: &str, account: &str, product: &str, currency: &str, side: &str) -> ExactBound {
    ExactBound {
        amount: amount.to_string(),
        provenance: BoundProvenance {
            account_id: account.to_string(),
            product_id: product.to_string(),
            currency: currency.to_string(),
            side: side.to_string(),
        },
    }
}

/// A side request whose provenance matches `(account, product, currency,
/// side)` — i.e. what a trusted server allocation would hand the gate.
fn side(
    candidate: f64,
    intent: &str,
    cap: &str,
    account: &str,
    product: &str,
    currency: &str,
    side: &str,
) -> SideRequest {
    SideRequest {
        candidate,
        intent: Some(bound(intent, account, product, currency, side)),
        cap: Some(bound(cap, account, product, currency, side)),
    }
}

/// Well-scoped ETH-USD quote side for the standard request.
fn quote_side(candidate: f64, intent: &str, cap: &str) -> SideRequest {
    side(candidate, intent, cap, ACCOUNT, "ETH-USD", "USD", "quote")
}

fn dec(text: &str) -> Decimal {
    Decimal::from_str(text).expect("exact decimal text")
}

// ---------------------------------------------------------------------------
// Preserved coverage (the pre-rework gate's cases, on the new API)
// ---------------------------------------------------------------------------

#[test]
fn authorized_amount_above_minimum_is_approved_with_floored_quote() {
    let approval = check_pretrade(
        &catalog(&["ETH-USD", "XLM-BTC"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(12.349, "12.349", "50")),
        None,
    )
    .expect("12.349 clears the 1.00 minimum and its own exact intent");
    assert_eq!(
        approval,
        PretradeApproval {
            quote_amount: Some(dec("12.34")),
            base_amount: None,
        }
    );
    // The approval IS the wire text: nothing downstream re-rounds through f64.
    assert_eq!(approval.quote_amount.unwrap().to_string(), "12.34");
}

#[test]
fn product_absent_from_validated_catalog_is_refused_even_when_size_is_fine() {
    let err = check_pretrade(
        &catalog(&["BTC-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(100.0, "100", "1000")),
        None,
    )
    .expect_err("ETH-USD is not in the catalog");
    assert_eq!(err, PretradeRejection::ProductNotAuthorized);
}

#[test]
fn size_below_minimum_is_refused_with_python_message() {
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(0.5, "0.5", "10")),
        None,
    )
    .expect_err("0.5 is below the 1.00 minimum");
    assert_eq!(
        err,
        PretradeRejection::BelowMinimum {
            message: "Order size 0.5 USD is below minimum 1.00 USD for ETH-USD".to_string(),
        }
    );
}

#[test]
fn amount_above_minimum_before_floor_is_refused_after_flooring() {
    let mins = mins("0.001", "0.001", "USD", "ETH");

    // Proof that this case is the composition's whole point: the exact
    // intent clears the minimum on its own, so only floor-then-check can
    // refuse it.
    assert_eq!(
        validate_order_size_decimal(&mins, "ETH-USD", Some(dec("0.0099")), None),
        Ok((true, None)),
        "exact intent must clear the minimum on its own"
    );
    assert_eq!(
        validate_order_size(&mins, "ETH-USD", Some(0.0099), None),
        Ok((true, None)),
        "float validator untouched: raw amount still passes on its own"
    );

    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &mins,
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(0.0099, "0.0099", "1")),
        None,
    )
    .expect_err("0.0099 floors to 0.00 at ETH-USD quote precision 2");
    // The message renders the EXACT as-submitted decimal (str(Decimal) keeps
    // the scale: "0.00"), where the float entry point renders str(float)
    // ("0.0"). Same builder, same format string — the amount is the decimal
    // that would actually be submitted.
    assert_eq!(
        err,
        PretradeRejection::BelowMinimum {
            message: "Order size 0.00 USD is below minimum 0.001 USD for ETH-USD".to_string(),
        }
    );
}

#[test]
fn nan_amount_is_refused() {
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(f64::NAN, "1", "10")),
        None,
    )
    .expect_err("NaN must never pass a trade gate");
    assert!(matches!(
        err,
        PretradeRejection::NonFiniteAmount { side: "quote", .. }
    ));
}

#[test]
fn infinite_amounts_are_refused_even_though_python_passes_positive_inf() {
    for value in [f64::INFINITY, f64::NEG_INFINITY] {
        let err = check_pretrade(
            &catalog(&["ETH-USD"]),
            &eth_usd_mins(),
            ACCOUNT,
            "ETH-USD",
            Some(quote_side(value, "1", "10")),
            None,
        )
        .expect_err("no infinite amount is submittable");
        assert!(matches!(
            err,
            PretradeRejection::NonFiniteAmount { side: "quote", .. }
        ));
    }
}

#[test]
fn malformed_minimum_fails_closed_instead_of_approving() {
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &mins("not-a-number", "0.001", "USD", "ETH"),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(100.0, "100", "1000")),
        None,
    )
    .expect_err("unreadable minimums must refuse, never approve");
    assert!(matches!(err, PretradeRejection::ValidatorError { .. }));
}

#[test]
fn catalog_authorization_is_checked_before_any_size_logic() {
    let err = check_pretrade(
        &catalog(&["BTC-USD"]),
        &mins("not-a-number", "0.001", "USD", "ETH"),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(f64::NAN, "1", "10")),
        None,
    )
    .expect_err("unauthorized product refuses before minimums or amounts are read");
    assert_eq!(err, PretradeRejection::ProductNotAuthorized);
}

#[test]
fn authorized_product_with_no_amounts_is_approved_unchanged() {
    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        None,
        None,
    )
    .expect("no amounts matches Python's 'no amounts is valid'");
    assert_eq!(
        approval,
        PretradeApproval {
            quote_amount: None,
            base_amount: None,
        }
    );
}

#[test]
fn base_amount_is_floored_to_base_precision() {
    // XLM-BTC's base increment is a whole unit, so 5.7 submits as 5.
    let approval = check_pretrade(
        &catalog(&["XLM-BTC"]),
        &mins("0.0001", "1", "BTC", "XLM"),
        ACCOUNT,
        "XLM-BTC",
        None,
        Some(side(5.7, "5.7", "10", ACCOUNT, "XLM-BTC", "XLM", "base")),
    )
    .expect("5.0 still clears the base minimum of 1");
    assert_eq!(
        approval,
        PretradeApproval {
            quote_amount: None,
            base_amount: Some(dec("5")),
        }
    );
    assert_eq!(approval.base_amount.unwrap().to_string(), "5");
}

#[test]
fn finite_amount_that_overflows_while_flooring_is_refused() {
    // codex OBJECT #5560 P2(1): the raw value IS finite, so a raw-only
    // non-finite check passes it, but flooring multiplies by the increment
    // factor and overflows to +inf — and `validate_order_size` passes +inf.
    // Python's `floor_to_precision` fails here too (`math.floor(inf)` raises
    // OverflowError), so refusing mirrors Python's failure mode exactly.
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(f64::MAX, "1000000", "1000000000")),
        None,
    )
    .expect_err("a finite-but-overflowing amount must refuse, never approve inf");
    assert!(
        matches!(
            err,
            PretradeRejection::FlooredNotFinite { side: "quote", raw } if raw == f64::MAX
        ),
        "got {err:?}"
    );
}

#[test]
fn raw_amount_below_minimum_is_refused_with_the_raw_value_in_the_message() {
    // The exact INTENT must clear the minimum (Python's buy-side check on
    // the raw amount), not just whatever flooring produces: 1.999 is below
    // 2.00 even though its floored value is 1.99. This is also case D's
    // "min 2 regression": minimum 2.00 with an intent under 2 refuses.
    let mins = mins("2.00", "0.001", "USD", "ETH");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &mins,
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(1.999, "1.999", "10")),
        None,
    )
    .expect_err("exact intent 1.999 is below the 2.00 minimum");
    assert_eq!(
        err,
        PretradeRejection::BelowMinimum {
            message: "Order size 1.999 USD is below minimum 2.00 USD for ETH-USD".to_string(),
        }
    );
}

#[test]
fn quote_message_wins_when_both_sides_are_below() {
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(0.5, "0.5", "10")),
        Some(side(
            0.0005, "0.0005", "1", ACCOUNT, "ETH-USD", "ETH", "base",
        )),
    )
    .expect_err("both sides are below their minimums");
    // Check order is `validate_order_size_decimal`'s: quote first.
    assert_eq!(
        err,
        PretradeRejection::BelowMinimum {
            message: "Order size 0.5 USD is below minimum 1.00 USD for ETH-USD".to_string(),
        }
    );
}

// ---------------------------------------------------------------------------
// Case A/B: accumulated-fill noise approves when exact authority covers it
// (this is the strand-the-exit NO-GO #5716, answered without epsilon slack)
// ---------------------------------------------------------------------------

#[test]
fn case_a_accumulated_quote_sum_within_exact_intent_and_cap_approves() {
    // 39.26 + 304.71 is 343.96999999999997 in binary floating point; the
    // product's floor helper carries it to 343.97, and BOTH exact bounds say
    // 343.97 — so the carry-up is covered, not guessed.
    let candidate = 39.26 + 304.71;
    assert_eq!(candidate, 343.96999999999997, "recorded Python value");

    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(candidate, "343.97", "343.97")),
        None,
    )
    .expect("1 ULP of accumulated-fill noise is covered by exact authority");
    assert_eq!(
        approval.quote_amount,
        Some(dec("343.97")),
        "approve exactly 343.97"
    );
    assert_eq!(approval.quote_amount.unwrap().to_string(), "343.97");
}

#[test]
fn case_b_aave_base_dust_sum_with_exact_authority_approves() {
    // The very input the shared 1e-6 epsilon exists for (dust contract #1182
    // / AIOZ): 0.086 + 0.235 is 0.32099999999999995, floors to 0.321 at
    // AAVE-USD base precision 3, and both exact bounds authorize 0.321.
    let candidate = 0.086 + 0.235;
    assert_eq!(candidate, 0.32099999999999995, "recorded Python value");

    let approval = check_pretrade(
        &catalog(&["AAVE-USD"]),
        &aave_usd_mins(),
        ACCOUNT,
        "AAVE-USD",
        None,
        Some(side(
            candidate, "0.321", "0.321", ACCOUNT, "AAVE-USD", "AAVE", "base",
        )),
    )
    .expect("the dust case that stranded exits must approve once authorized");
    assert_eq!(
        approval.base_amount,
        Some(dec("0.321")),
        "approve exactly 0.321"
    );
    // Rust emits the product's own width ("0.321"); Python pads base text to
    // 8 decimals ('0.32100000') — numerically identical, recorded in the
    // module docs above.
    assert_eq!(approval.base_amount.unwrap().to_string(), "0.321");
}

// ---------------------------------------------------------------------------
// Case C: authorization is exact — one ULP of cap is still short
// ---------------------------------------------------------------------------

#[test]
fn case_c_cap_one_ulp_short_refuses_even_though_intent_covers_it() {
    let candidate = 0.086 + 0.235;
    let err = check_pretrade(
        &catalog(&["AAVE-USD"]),
        &aave_usd_mins(),
        ACCOUNT,
        "AAVE-USD",
        None,
        Some(side(
            candidate,
            "0.321",
            "0.32099999999999995",
            ACCOUNT,
            "AAVE-USD",
            "AAVE",
            "base",
        )),
    )
    .expect_err("0.321 submitted against a cap of 0.32099999999999995 exceeds the cap");
    assert_eq!(
        err,
        PretradeRejection::ExceedsCap {
            side: "base",
            submitted: "0.321".to_string(),
            cap: "0.32099999999999995".to_string(),
        }
    );
}

// ---------------------------------------------------------------------------
// Case D: intent that matches the raw candidate refuses the carried-up value
// ---------------------------------------------------------------------------

#[test]
fn case_d_intent_matching_raw_candidate_refuses_the_floor_carry_up() {
    let mins = mins("2.00", "0.001", "USD", "ETH");
    // Proof the overshoot (not the minimum) is the deciding factor: 2.00
    // itself clears the 2.00 minimum.
    assert_eq!(
        validate_order_size_decimal(&mins, "ETH-USD", Some(dec("2.00")), None),
        Ok((true, None)),
        "2.00 must clear the 2.00 minimum on its own"
    );

    for (raw, intent) in [
        (1.9999999999f64, "1.9999999999"),
        (1.9999999999999f64, "1.9999999999999"),
    ] {
        let err = check_pretrade(
            &catalog(&["ETH-USD"]),
            &mins,
            ACCOUNT,
            "ETH-USD",
            Some(quote_side(raw, intent, "2")),
            None,
        )
        .expect_err("flooring must not submit more than the exact intent allows");
        assert_eq!(
            err,
            PretradeRejection::ExceedsIntent {
                side: "quote",
                submitted: "2.00".to_string(),
                intent: intent.to_string(),
            },
            "raw {raw}"
        );
    }
}

// ---------------------------------------------------------------------------
// Case E: the same f64 bits approve or refuse depending ONLY on the exact
// intent — authorization is never inferred from the float
// ---------------------------------------------------------------------------

#[test]
fn case_e_identical_bits_decide_on_exact_intent_alone() {
    let mins = mins("2.00", "0.001", "USD", "ETH");
    // next_down(2.0) == 1.9999999999999998, bit for bit: 2.0 has an all-zero
    // mantissa, so the next value below it is simply bits-1.
    let candidate = 1.9999999999999998f64;
    assert_eq!(
        candidate.to_bits(),
        2.0f64.to_bits() - 1,
        "candidate must be exactly next_down(2)"
    );

    // Exact intent AND cap of 2: the floored 2.00 is authorized -> approve 2.
    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &mins,
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(candidate, "2", "2")),
        None,
    )
    .expect("next_down(2) normalizes to 2.00 and the exact authority covers it");
    assert_eq!(approval.quote_amount, Some(dec("2")));
    assert_eq!(
        approval.quote_amount.unwrap().to_string(),
        "2.00",
        "wire text keeps the product's cents scale"
    );

    // IDENTICAL candidate bits, exact intent 1.9999999999999998 -> refuse:
    // nothing about the float changed, only the authority.
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &mins,
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(candidate, "1.9999999999999998", "2")),
        None,
    )
    .expect_err("2.00 exceeds an intent of 1.9999999999999998");
    assert_eq!(
        err,
        PretradeRejection::ExceedsIntent {
            side: "quote",
            submitted: "2.00".to_string(),
            intent: "1.9999999999999998".to_string(),
        }
    );
}

// ---------------------------------------------------------------------------
// Case F: cap equality, both sides, and every fail-closed refusal
// ---------------------------------------------------------------------------

#[test]
fn case_f_cap_equality_approves() {
    // `<=` with no tolerance: submitting exactly the cap is authorized.
    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(100.0, "100.00", "100.00")),
        None,
    )
    .expect("submitted == cap == intent must approve");
    assert_eq!(approval.quote_amount, Some(dec("100.00")));
    assert_eq!(approval.quote_amount.unwrap().to_string(), "100.00");
}

#[test]
fn case_f_both_sides_are_resolved_and_checked_independently() {
    // Both sides fine -> both approved as exact wire decimals.
    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(12.349, "12.349", "50")),
        Some(side(0.5, "0.5", "1", ACCOUNT, "ETH-USD", "ETH", "base")),
    )
    .expect("both sides are covered");
    assert_eq!(approval.quote_amount, Some(dec("12.34")));
    assert_eq!(approval.base_amount, Some(dec("0.5")));
    assert_eq!(approval.base_amount.unwrap().to_string(), "0.50000000");

    // A fine quote side must not mask a base side over its cap.
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(12.349, "12.349", "50")),
        Some(side(0.5, "0.5", "0.4", ACCOUNT, "ETH-USD", "ETH", "base")),
    )
    .expect_err("base cap 0.4 cannot cover a submitted 0.50000000");
    assert_eq!(
        err,
        PretradeRejection::ExceedsCap {
            side: "base",
            submitted: "0.50000000".to_string(),
            cap: "0.4".to_string(),
        }
    );
}

#[test]
fn case_f_missing_intent_or_cap_refuses() {
    // Missing exact intent: no authority, no approval.
    let no_intent = SideRequest {
        candidate: 12.349,
        intent: None,
        cap: Some(bound("50", ACCOUNT, "ETH-USD", "USD", "quote")),
    };
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(no_intent),
        None,
    )
    .expect_err("a present side must carry its exact intent");
    assert_eq!(
        err,
        PretradeRejection::MissingBound {
            side: "quote",
            what: "intent",
        }
    );

    // Missing exact cap: same, fail closed.
    let no_cap = SideRequest {
        candidate: 12.349,
        intent: Some(bound("12.349", ACCOUNT, "ETH-USD", "USD", "quote")),
        cap: None,
    };
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(no_cap),
        None,
    )
    .expect_err("a present side must carry its exact cap");
    assert_eq!(
        err,
        PretradeRejection::MissingBound {
            side: "quote",
            what: "cap",
        }
    );
}

#[test]
fn case_f_scope_mismatch_refuses_account_product_currency_and_side() {
    // Another account's cap never authorizes this request (cross-account
    // contamination hard rule).
    let wrong_account = SideRequest {
        candidate: 12.349,
        intent: Some(bound("12.349", ACCOUNT, "ETH-USD", "USD", "quote")),
        cap: Some(bound("50", "acct-999", "ETH-USD", "USD", "quote")),
    };
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(wrong_account),
        None,
    )
    .expect_err("a cap scoped to another account must refuse");
    assert!(matches!(
        err,
        PretradeRejection::ScopeMismatch { side: "quote", .. }
    ));

    // Another product.
    let wrong_product = side(12.349, "12.349", "50", ACCOUNT, "BTC-USD", "USD", "quote");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(wrong_product),
        None,
    )
    .expect_err("a cap scoped to another product must refuse");
    assert!(matches!(
        err,
        PretradeRejection::ScopeMismatch { side: "quote", .. }
    ));

    // Another currency.
    let wrong_currency = side(12.349, "12.349", "50", ACCOUNT, "ETH-USD", "EUR", "quote");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(wrong_currency),
        None,
    )
    .expect_err("a cap scoped to another currency must refuse");
    assert!(matches!(
        err,
        PretradeRejection::ScopeMismatch { side: "quote", .. }
    ));

    // The base side's provenance presented as the quote side.
    let wrong_side = side(12.349, "12.349", "50", ACCOUNT, "ETH-USD", "USD", "base");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(wrong_side),
        None,
    )
    .expect_err("a bound provenanced for another side must refuse");
    assert!(matches!(
        err,
        PretradeRejection::ScopeMismatch { side: "quote", .. }
    ));

    // An empty account is never a scope: the gate must not run unscoped.
    let empty_account = side(12.349, "12.349", "50", "", "ETH-USD", "USD", "quote");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(empty_account),
        None,
    )
    .expect_err("an empty provenance account must refuse");
    assert!(matches!(
        err,
        PretradeRejection::ScopeMismatch { side: "quote", .. }
    ));

    // ...and so is an empty request account.
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        "",
        "ETH-USD",
        Some(quote_side(12.349, "12.349", "50")),
        None,
    )
    .expect_err("the request itself must carry an account");
    assert!(matches!(
        err,
        PretradeRejection::ScopeMismatch { side: "quote", .. }
    ));
}

#[test]
fn case_f_exponent_form_bounds_never_round_the_authority() {
    // NO-GO #6128 (codex P1) / #6135 (official): exponent-form bound text
    // used to take the LOSSY parser branch, so appending "e0" to a 30-digit
    // exact cap silently rounded it to 2.00 and the gate APPROVED what the
    // identical plain text refuses. Python ground truth recorded 2026-10-26:
    // Decimal("1.99999999999999999999999999999e0") keeps all 30 digits and
    // Decimal("2.00") <= it is False — so Python refuses, and so must we.
    let two_mins = mins("2.00", "0.001", "USD", "ETH");

    for cap in [
        "1.99999999999999999999999999999",
        "1.99999999999999999999999999999e0",
        "1.99999999999999999999999999999E0",
        "1.99999999999999999999999999999e+0",
        "1.99999999999999999999999999999e-0",
    ] {
        let err = check_pretrade(
            &catalog(&["ETH-USD"]),
            &two_mins,
            ACCOUNT,
            "ETH-USD",
            Some(quote_side(2.0, "2", cap)),
            None,
        )
        .expect_err("an unrepresentable exact cap must never approve 2.00");
        assert!(
            matches!(
                err,
                PretradeRejection::InvalidBound {
                    side: "quote",
                    what: "cap",
                    ..
                }
            ),
            "cap {cap}: {err:?}"
        );
    }

    // The same asymmetry existed on the INTENT: it must refuse there too.
    for intent in [
        "1.99999999999999999999999999999",
        "1.99999999999999999999999999999e0",
    ] {
        let err = check_pretrade(
            &catalog(&["ETH-USD"]),
            &two_mins,
            ACCOUNT,
            "ETH-USD",
            Some(quote_side(2.0, intent, "2")),
            None,
        )
        .expect_err("an unrepresentable exact intent must never approve 2.00");
        assert!(
            matches!(
                err,
                PretradeRejection::InvalidBound {
                    side: "quote",
                    what: "intent",
                    ..
                }
            ),
            "intent {intent}: {err:?}"
        );
    }

    // ...and on the EXCHANGE MINIMUMS (a rounded-up minimum would also
    // silently weaken the backstop): fail closed with the validator error.
    let overprecise_mins = mins("1.99999999999999999999999999999e0", "0.001", "USD", "ETH");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &overprecise_mins,
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(2.0, "2", "2")),
        None,
    )
    .expect_err("an unrepresentable exponent minimum must refuse, never round");
    assert!(
        matches!(err, PretradeRejection::ValidatorError { .. }),
        "{err:?}"
    );

    // Representable exponent text keeps parsing exactly — nothing about
    // legitimate scientific notation may regress (py_repr_float emits
    // "1e-05"-style text, and callers pass "5E+0").
    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(5.0, "5E+0", "5e0")),
        None,
    )
    .expect("representable exponent bounds must still parse exactly");
    assert_eq!(approval.quote_amount, Some(dec("5.00")));
    assert_eq!(approval.quote_amount.unwrap().to_string(), "5.00");

    let approval = check_pretrade(
        &catalog(&["ETH-USD"]),
        &mins("1e-05", "0.001", "USD", "ETH"),
        ACCOUNT,
        "ETH-USD",
        Some(quote_side(5.0, "5", "5")),
        None,
    )
    .expect("exponent-form minimum that IS representable must parse exactly");
    assert_eq!(approval.quote_amount, Some(dec("5.00")));
}

#[test]
fn case_f_invalid_or_negative_bound_refuses() {
    let malformed = quote_side(12.349, "not-a-number", "50");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(malformed),
        None,
    )
    .expect_err("unparseable exact intent must refuse");
    assert!(matches!(
        err,
        PretradeRejection::InvalidBound {
            side: "quote",
            what: "intent",
            ..
        }
    ));

    let negative = quote_side(12.349, "12.349", "-1");
    let err = check_pretrade(
        &catalog(&["ETH-USD"]),
        &eth_usd_mins(),
        ACCOUNT,
        "ETH-USD",
        Some(negative),
        None,
    )
    .expect_err("a negative cap authorizes nothing");
    assert!(matches!(
        err,
        PretradeRejection::InvalidBound {
            side: "quote",
            what: "cap",
            ..
        }
    ));

    for bad in ["Infinity", "-Infinity", "NaN"] {
        let bound_case = quote_side(12.349, "12.349", bad);
        let err = check_pretrade(
            &catalog(&["ETH-USD"]),
            &eth_usd_mins(),
            ACCOUNT,
            "ETH-USD",
            Some(bound_case),
            None,
        )
        .expect_err("non-finite exact bound text must refuse");
        assert!(
            matches!(
                err,
                PretradeRejection::InvalidBound {
                    side: "quote",
                    what: "cap",
                    ..
                }
            ),
            "got {err:?} for cap {bad}"
        );
    }
}
