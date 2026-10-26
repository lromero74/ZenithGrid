//! Single fail-closed pre-trade gate (R6, T-rust-pretrade-gate), reworked to
//! the exact-decimal authorization HOLD (codex #5686, brief #5883, re-scope
//! #6058): an approval is only ever granted when an INDEPENDENT exact decimal
//! authority says the submitted amount is covered.
//!
//! One pure function — [`check_pretrade`] — composing existing
//! implementations instead of re-deriving any of them:
//!
//! * [`crate::trader_product_catalog::ValidatedCatalog::authorize`] — the
//!   product must be in a listing that already passed full validation;
//! * [`crate::precision`] — `floor_to_precision` at `quote_precision` /
//!   `base_precision` (the port of `backend/app/product_precision.py`,
//!   including its intentional 1e-6 float-error tolerance, dust contract
//!   #1182, UNCHANGED here), then the product formatters, which produce the
//!   canonical submitted decimal text — never `Decimal::from_f64`, which
//!   would expand the binary float error into the comparison;
//! * [`crate::order_validation`] — the exchange minimums and their exact
//!   messages, now also in an exact-decimal flavour
//!   ([`crate::order_validation::validate_order_size_decimal`]) so the
//!   authoritative intent and the as-submitted amount are judged as decimals,
//!   never re-rounded through `f64`.
//!
//! **The authorization model (why there is no epsilon slack here).** The old
//! float-only API could not tell accumulated-fill noise from a genuine
//! quantity: `0.086 + 0.235` is `0.32099999999999995`, and so is a real
//! authorization of `0.32099999999999995`. So the gate no longer guesses from
//! the float. Each present side supplies, beside its candidate `f64`:
//!
//! * the **exact intended amount** — what the caller means to trade, and
//! * the **exact authorized cap** — the spendable/holdable ceiling for this
//!   very order,
//!
//! both as canonical decimal text with
//! [`BoundProvenance`] (account, product, currency, side). Approval requires
//! `submitted <= exact_intent` AND `submitted <= exact_cap`, exact decimal
//! comparisons with **no tolerance**: representational noise is approved only
//! when independent authority proves coverage (case A/B: candidate
//! `343.96999999999997`, intent and cap `343.97` -> approve `343.97`), and a
//! cap that is one ULP short refuses (case C). Authorization is never inferred
//! from `<= 4 ULP` of the candidate.
//!
//! **Caller contract (documented, not machine-enforceable in a pure
//! function).** Both exact values MUST come from a trusted server allocation,
//! the ledger, exchange decimal strings, or exact fill sums — never
//! `str()`/`format()` of a computed float. The cap must be the amount THIS
//! order may consume (position allocation + reservations + fees), not a whole
//! wallet balance and never another account's: every bound is checked against
//! the request's `account_id`, `product_id`, currency and side, and any
//! mismatch, missing bound, unparseable/non-finite/negative value or empty
//! account refuses. The runtime cap producer, its locks and fresh increments
//! are explicit WIRING prerequisites — this module supplies neither (it is
//! unwired: no caller, no I/O, no state), so merging changes no runtime
//! behavior.
//!
//! **Direction of the bound (Sonnet n1, #6125):** the gate constrains the
//! submitted amount from ABOVE only (`<= intent`, `<= cap`). A candidate far
//! BELOW the intent is approved at its own floored value — funds-safe, and
//! the minimums still apply — so the wiring must pass a candidate consistent
//! with the exact intent it claims; nothing here can detect a caller that
//! under-supplies relative to its own stated intent.
//!
//! **Bound text** is parsed by [`crate::stream::pydecimal::parse_py_decimal`],
//! which expands exponent text to plain decimal text with string arithmetic
//! and then parses it EXACTLY. This matters for authority: a 30-digit cap
//! written `...999999e0` used to take a lossy path and round up to `2.00`,
//! approving what the identical plain spelling refused (NO-GO #6128/#6135).
//! Exponent and plain spellings of one value now always agree — in value and
//! in failure — so an over-precision intent, cap or minimum refuses on both
//! spellings (Python's `Decimal` keeps all 30 digits and
//! `Decimal("2.00") <= that` is False, so refusing is the parity answer).
//!
//! **Order of checks (fail closed):** catalog, then per side — finite
//! candidate, flooring overflow, bound presence, provenance scope, exact
//! bound parse (finite, non-negative), `submitted <= intent`, `submitted <=
//! cap` (quote side first) — then the exchange minimums on the exact intent
//! and again on the exact as-submitted amount (quote wins when both sides are
//! below, exactly like Python's `validate_order_size`). Every `Err` variant
//! is a refusal; there is no approve-with-warnings path.
//!
//! **Strictly refuse-only relative to Python** — this gate never approves
//! something Python would reject: `+inf`/`NaN` candidates, a flooring that
//! overflows, unknown minimums, and any intent/cap below the minimum all
//! refuse. What it deliberately no longer does is the old strict
//! `floored > candidate` rule, which refused ordinary accumulated-fill sums
//! (NO-GO #5716, measured 13.53% of synthetic 2–4 fill sums); that decision
//! now belongs to the exact intent/cap comparison instead.

use rust_decimal::Decimal;

use crate::order_validation::{OrderMinimums, validate_order_size_decimal};
use crate::precision::{
    base_precision, floor_to_precision, format_base_amount_for_product,
    format_quote_amount_for_product, quote_precision,
};
use crate::stream::pydecimal::parse_py_decimal;
use crate::trader_product_catalog::ValidatedCatalog;

/// Where an exact bound's authority comes from. Checked against the request
/// on every bound: `account_id` first (never run the gate unscoped — the
/// cross-account contamination hard rule), then product, currency and side.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BoundProvenance {
    pub account_id: String,
    pub product_id: String,
    pub currency: String,
    /// `"quote"` or `"base"` — the side this bound authorizes.
    pub side: String,
}

/// An exact decimal bound (the intended amount or the authorized cap) as
/// canonical decimal text plus the authority that produced it.
///
/// `amount` must be a trusted decimal string (ledger / allocation / exchange
/// / exact fill sums) — never a float rendered to text.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExactBound {
    pub amount: String,
    pub provenance: BoundProvenance,
}

/// One side of the order: the noisy candidate the caller computed, plus the
/// exact authority that covers it. A side the caller does not want to trade
/// is `None` at the [`check_pretrade`] call, which matches Python's "no
/// amounts is valid".
#[derive(Debug, Clone, PartialEq)]
pub struct SideRequest {
    pub candidate: f64,
    pub intent: Option<ExactBound>,
    pub cap: Option<ExactBound>,
}

/// What the gate approves: each side's as-submitted amount as the exact
/// decimal that would go on the wire (product increment, `str(Decimal)`
/// scale preserved — `to_string()` IS the wire text), so nothing downstream
/// re-rounds it through `f64`.
#[derive(Debug, Clone, PartialEq)]
pub struct PretradeApproval {
    pub quote_amount: Option<Decimal>,
    pub base_amount: Option<Decimal>,
}

/// Why the gate refused. Every variant is a refusal.
#[derive(Debug, Clone, PartialEq)]
pub enum PretradeRejection {
    /// Product absent from the validated catalog: refused before any size
    /// math runs.
    ProductNotAuthorized,
    /// The candidate amount is not finite (NaN or ±inf), so there is no
    /// submittable value to validate.
    NonFiniteAmount { side: &'static str, value: f64 },
    /// The candidate was finite, but flooring multiplied it by the product's
    /// increment factor and overflowed (e.g. `f64::MAX` at precision 2).
    /// Python fails the same way (`math.floor(inf)` raises `OverflowError`).
    FlooredNotFinite { side: &'static str, raw: f64 },
    /// A present side did not supply its exact intent or its exact cap.
    /// Missing authority can never approve.
    MissingBound {
        side: &'static str,
        what: &'static str,
    },
    /// A bound is not usable exact decimal text: unparseable, non-finite
    /// (`NaN`/`Infinity`) or negative.
    InvalidBound {
        side: &'static str,
        what: &'static str,
        detail: String,
    },
    /// A bound's provenance does not scope to this request (account, product,
    /// currency or side), or the account is empty — a cap from another
    /// account/product/side never authorizes this order.
    ScopeMismatch { side: &'static str, detail: String },
    /// The exact as-submitted amount exceeds the exact intended amount. This
    /// is what refuses flooring carry-up when the authority says otherwise
    /// (candidate `1.9999999999`, intent `1.9999999999999998` -> `2.00`).
    ExceedsIntent {
        side: &'static str,
        submitted: String,
        intent: String,
    },
    /// The exact as-submitted amount exceeds the exact authorized cap — even
    /// by one ULP of the cap.
    ExceedsCap {
        side: &'static str,
        submitted: String,
        cap: String,
    },
    /// `validate_order_size_decimal` itself errored (malformed minimum
    /// string): unknown inputs never approve.
    ValidatorError { detail: String },
    /// Below the exchange minimum — on the exact intent or on the exact
    /// submitted amount — carrying the shared Python-exact message.
    BelowMinimum { message: String },
}

/// The static per-side facts resolved once from the request and minimums.
struct SideSpec {
    side: &'static str,
    precision: u8,
    currency: String,
}

/// The request-level scope every bound must match.
struct GateScope<'a> {
    account_id: &'a str,
    product_id: &'a str,
}

/// One side resolved down to exact decimals: the as-submitted amount plus
/// the exact intent the minimums are checked against. (The cap is consumed
/// by the comparison itself; the submitted text is consumed by the refusal
/// messages.)
struct Resolved {
    submitted: Decimal,
    intent: Decimal,
}

/// Parse a bound into an exact decimal, refusing anything that is not finite
/// non-negative exact decimal text.
fn parse_bound(
    text: &str,
    side: &'static str,
    what: &'static str,
) -> Result<Decimal, PretradeRejection> {
    let value = parse_py_decimal(&serde_json::Value::String(text.to_string())).map_err(|e| {
        PretradeRejection::InvalidBound {
            side,
            what,
            detail: format!("{text:?}: {e}"),
        }
    })?;
    if value.is_sign_negative() && !value.is_zero() {
        return Err(PretradeRejection::InvalidBound {
            side,
            what,
            detail: format!("{text:?}: negative bound"),
        });
    }
    Ok(value)
}

/// Every bound must scope to this request: same account (never empty — an
/// unscoped cap would cover all accounts), same product, same currency, same
/// side.
fn check_scope(
    bound: &ExactBound,
    side: &'static str,
    what: &'static str,
    scope: &GateScope<'_>,
    spec: &SideSpec,
) -> Result<(), PretradeRejection> {
    let p = &bound.provenance;
    let mismatch = |detail: String| PretradeRejection::ScopeMismatch { side, detail };
    if scope.account_id.is_empty() || p.account_id.is_empty() {
        return Err(mismatch(format!(
            "{what} provenance must carry a non-empty account_id (got {:?} for request {:?})",
            p.account_id, scope.account_id
        )));
    }
    if p.account_id != scope.account_id {
        return Err(mismatch(format!(
            "{what} account {:?} != request account {:?}",
            p.account_id, scope.account_id
        )));
    }
    if p.product_id != scope.product_id {
        return Err(mismatch(format!(
            "{what} product {:?} != request product {:?}",
            p.product_id, scope.product_id
        )));
    }
    if p.currency != spec.currency {
        return Err(mismatch(format!(
            "{what} currency {:?} != {} side currency {:?}",
            p.currency, side, spec.currency
        )));
    }
    if p.side != side {
        return Err(mismatch(format!(
            "{what} provenance side {:?} != {} side",
            p.side, side
        )));
    }
    Ok(())
}

/// Resolve one present side: finite candidate, flooring that cannot overflow,
/// both exact bounds present, in scope, parseable — then the exact
/// comparisons. `None` side stays `None`.
fn resolve(
    request: Option<&SideRequest>,
    spec: &SideSpec,
    scope: &GateScope<'_>,
    format: fn(f64, &str) -> String,
) -> Result<Option<Resolved>, PretradeRejection> {
    let Some(request) = request else {
        return Ok(None);
    };

    // 1. No submittable value without a finite candidate.
    if !request.candidate.is_finite() {
        return Err(PretradeRejection::NonFiniteAmount {
            side: spec.side,
            value: request.candidate,
        });
    }

    // 2. Pre-submit flooring at the product's increment; a candidate whose
    //    flooring overflows has no submittable value (Python raises).
    let floored = floor_to_precision(request.candidate, spec.precision);
    if !floored.is_finite() {
        return Err(PretradeRejection::FlooredNotFinite {
            side: spec.side,
            raw: request.candidate,
        });
    }

    // 3. A present side must carry BOTH exact authorities — a capless side
    //    can never approve (missing authority is a refusal, not a default).
    let Some(intent_bound) = request.intent.as_ref() else {
        return Err(PretradeRejection::MissingBound {
            side: spec.side,
            what: "intent",
        });
    };
    let Some(cap_bound) = request.cap.as_ref() else {
        return Err(PretradeRejection::MissingBound {
            side: spec.side,
            what: "cap",
        });
    };

    // 4. Both bounds must scope to THIS request: account, product, currency
    //    and side. A bound from anywhere else authorizes nothing.
    check_scope(intent_bound, spec.side, "intent", scope, spec)?;
    check_scope(cap_bound, spec.side, "cap", scope, spec)?;

    // 5. Both bounds must be exact, finite, non-negative decimal text —
    //    never a float rendered to text (see the module docs).
    let intent = parse_bound(&intent_bound.amount, spec.side, "intent")?;
    let cap = parse_bound(&cap_bound.amount, spec.side, "cap")?;

    // 6. The submitted amount: floor once, format ONCE with the product
    //    formatter (canonical submitted decimal text), then parse THAT text.
    //    Never `Decimal::from_f64`, which would bake the binary float error
    //    into the comparison.
    let submitted_text = format(floored, scope.product_id);
    let submitted = parse_bound(&submitted_text, spec.side, "submitted")?;

    // 7. Exact authorization, no tolerance in either comparison. This is
    //    where accumulated-fill noise is approved (covered by authority)
    //    and where a one-ULP-short cap or an intent equal to the raw
    //    candidate refuses.
    if submitted > intent {
        return Err(PretradeRejection::ExceedsIntent {
            side: spec.side,
            submitted: submitted_text.clone(),
            intent: intent_bound.amount.clone(),
        });
    }
    if submitted > cap {
        return Err(PretradeRejection::ExceedsCap {
            side: spec.side,
            submitted: submitted_text,
            cap: cap_bound.amount.clone(),
        });
    }

    Ok(Some(Resolved { submitted, intent }))
}

/// Map a `validate_order_size_decimal` result onto a refusal.
fn enforce(result: Result<(bool, Option<String>), String>) -> Result<(), PretradeRejection> {
    match result {
        Err(detail) => Err(PretradeRejection::ValidatorError { detail }),
        Ok((true, _)) => Ok(()),
        Ok((false, Some(message))) => Err(PretradeRejection::BelowMinimum { message }),
        // Unreachable in the validator, but a refusal without a reason must
        // still refuse.
        Ok((false, None)) => Err(PretradeRejection::ValidatorError {
            detail: "validate_order_size_decimal refused without a message".to_string(),
        }),
    }
}

/// The pre-trade gate: `Ok` only when the product is authorized, every
/// present side is finite, floored without overflow, covered by in-scope
/// exact intent AND exact cap (`submitted <= intent <= ... ` with no
/// tolerance), and both the exact intent and the exact as-submitted amounts
/// clear the exchange minimums.
///
/// Pure — no I/O, no state, no network. See the module docs for the caller
/// contract on where the exact bounds must come from.
pub fn check_pretrade(
    catalog: &ValidatedCatalog,
    minimums: &OrderMinimums,
    account_id: &str,
    product_id: &str,
    quote: Option<SideRequest>,
    base: Option<SideRequest>,
) -> Result<PretradeApproval, PretradeRejection> {
    // 1. Fail closed on the product itself: an unauthorized pair refuses
    //    before minimums or amounts are even read.
    if !catalog.authorize(product_id) {
        return Err(PretradeRejection::ProductNotAuthorized);
    }

    let scope = GateScope {
        account_id,
        product_id,
    };
    let quote_spec = SideSpec {
        side: "quote",
        precision: quote_precision(product_id),
        currency: minimums.quote_currency.clone(),
    };
    let base_spec = SideSpec {
        side: "base",
        precision: base_precision(product_id),
        currency: minimums.base_currency.clone(),
    };

    let quote = resolve(
        quote.as_ref(),
        &quote_spec,
        &scope,
        format_quote_amount_for_product,
    )?;
    let base = resolve(
        base.as_ref(),
        &base_spec,
        &scope,
        format_base_amount_for_product,
    )?;

    // 2. The exchange minimums on the EXACT intent first (the authoritative
    //    request, never the noisy candidate), then on the exact as-submitted
    //    amount (what the exchange would receive). Quote wins when both
    //    sides are below, exactly like Python's validate_order_size.
    enforce(validate_order_size_decimal(
        minimums,
        product_id,
        quote.as_ref().map(|r| r.intent),
        base.as_ref().map(|r| r.intent),
    ))?;
    enforce(validate_order_size_decimal(
        minimums,
        product_id,
        quote.as_ref().map(|r| r.submitted),
        base.as_ref().map(|r| r.submitted),
    ))?;

    Ok(PretradeApproval {
        quote_amount: quote.map(|r| r.submitted),
        base_amount: base.map(|r| r.submitted),
    })
}
