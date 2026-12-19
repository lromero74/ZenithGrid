# Auto-Release Confidence Policy for 12-R(d) — Recommendation

**Question (narrow, per the CLARIFICATION note in DECISIONS.md):** 12-R(d)
makes "an observed matching outflow that has posted" a settlement ground
for releasing a trade hold. But there is no merchant data (decision 10e
probe: cardspend payloads carry exactly 8 fields, no merchant), so an
"observed match" is the decision-11 matcher's amount+date judgment — a
confidence figure (decision 11c), not a certainty. Under what confidence
policy may the system AUTO-RELEASE on an observed match, given Louis's
hard constraint that release is automatic and never homework?

## Recommendation: policy (ii), narrowed to an exact-signature band

**Auto-release on an observed match is permitted only when the match
meets ALL of the hard conditions in §2 (the "exact-signature band").
Every other posted match extends the tail exactly as 12-R(d) already
specifies — hint offered, cap at +2bd, flagged release. The band is
defined by conditions on the matcher's actual inputs, not by a bare
percentage cut.**

This amends 12-R(d)'s middle leg; it does not strike it (policy iii)
and does not leave it unqualified (policy i, the current text, which is
what Louis caught).

## 1. Why not the other two

**(i) Any posted match auto-releases — rejected.** Its failure is the
coincidental match, and it cuts in the EXPENSIVE direction under Louis's
settled asymmetry. A different spend of the same amount posts inside the
window (a second $25.00 purchase the same week as the $25.00 Visible
bill — round 2 already flagged $25 as a collision-prone amount, and
Louis's own live items, $25 Visible and $12 Zoho, sit squarely in the
collision-prone class). The hold releases, the decision-1 DCA gate
lifts, funds drain, the real bill pulls against a short balance and
fails: arrears plus fees, produced silently by the feature's own
release rule, for a user who did everything right. Decision 10's
original reasoning named this exactly: matching by amount alone "would
be guesswork that releases holds wrongly." Decision 11 then settled the
principle: "the system never releases on inference alone." 12-R(d)'s
unqualified middle leg contradicts both. It cannot stand as written.

**(iii) No auto-release at all — rejected, but it is the runner-up.**
It is fully consistent with decisions 10/11 and fully satisfies
no-homework (the cap releases everyone). Its cost is bounded and in
the cheap direction: every observable-channel occurrence rides the
full +2bd tail unless the user happens to confirm. Two things argue
against making that the permanent rule. First, it taxes the strongest
case forever: an exact-amount outflow, posted on the expected day, for
the third consecutive month against a user-confirmed pattern, is as
close to observed fact as this data ever gets; holding two more days
past it protects against a payment that has already left — and because
the outflow has already dropped the balance, the continuing hold
double-counts money that is gone, misstating what is available to
trade. Second, it creates the opposite expectation failure under
Louis's criterion: "the payment posted Tuesday, why is it still
holding on Friday?" A settlement mechanism that never settles on
observation is a timer wearing settlement's clothes; the honest
version of (iii) is a flat +2bd window, which round 3 already declined
to adopt. (iii) remains the correct fallback if the band below proves
leaky in operation (see §6).

## 2. The exact-signature band — all conditions required

An observed match may auto-release only if, at evaluation time:

1. **Exact amount.** The outflow amount equals the item's current
   expected amount to the cent (the 11b baseline). Any drift — even
   the benign 40¢ price rise of 11b's example — fails the band. The
   11b ratchet moves baselines only through user confirmation, so an
   unconfirmed drifted amount must never auto-anything.
2. **Established signature.** The item's payment signature exists
   because the user attested it: at least **2 prior user-confirmed
   occurrences** for this item, with **0 rejected pairings** on
   record. First and second occurrences can never auto-release; the
   band is earned from attested history, the same posture as decision
   12 (config governs until acceptance; learning earns scope through
   confirmations, never before).
3. **Expected timing.** The outflow posts on the item's expected pull
   date — the anchor under the item's own locale calendar (decisions
   4, 12-R, 13) — or on the first business day after it (ordinary
   posting lag). A same-amount spend posting before the anchor, or
   drifting later into the window, is the coincidence shape and fails.
4. **Unique pairing, both ways.** This outflow is the only candidate
   match for the occurrence; no other unsettled occurrence (any item)
   claims the same outflow; and no second unclaimed outflow of the
   same amount posted inside the window. Two $25 spends in the window
   destroy uniqueness — the system cannot know which one was the bill,
   so it does not guess.
5. **Observable channel.** The item has one (12-R(d)'s existing scope;
   12-R(e) items are untouched).

**Why conditions, not a percentage threshold.** Decision 11c's number
is a heuristic score (amount proximity, date proximity, pattern fit),
uncalibrated until confirmation outcomes accumulate; at launch it is a
score wearing a percentage's clothes. That is fine for display on a
hint, where a human makes the call. It is not a foundation for an
automatic funds decision, and a bare cut (release at ≥95%) would let a
drifted amount or an ambiguous date pass on the strength of the other
inputs. The band's conditions are individually auditable and
explainable in one line of copy. As calibration: matches meeting all
five conditions will naturally sit at the top of the 11c scale (~99%
in Louis's example terms). If the build wants a numeric belt-and-braces
gate as well, it may require ≥98% **in addition to** all five
conditions — never the number alone.

**Scope limit.** The auto leg operates only at window end and during
the tail — it resolves "settled" for release purposes. It never
releases before window end. A confirmed hint may release early
(attested, decision 11); an observed match, however strong, may not.
Mid-window, the real pull can still be ahead of a coincidental spend;
by window end the expected pull date has passed, which is itself part
of the evidence.

## 3. The 11b test — and a repair to the round-3 synthesis

Decision 11b: tolerance "widens what gets OFFERED as a hint, never what
gets assumed." Auto-release inside the band does **not** cross it,
provided three disciplines hold — and they are normative, not
decorative:

- **It never marks the occurrence paid.** The settlement state stays
  *released-unconfirmed*. Budget and report surfaces must not show the
  occurrence as paid; only a user confirmation (or manual release)
  earns that word.
- **It never teaches.** No observation row is written, no baseline
  moves, no facet learns. Learning eats only attestations (11b/12).
  An auto-released occurrence is invisible to the matcher as evidence.
- **It never shortens the configured window.** Inference resolves only
  the tail — a period that exists because of inference-grade
  uncertainty in the first place.

Within those disciplines, releasing is an operational act about funds
availability for a bounded period, fully logged and correctable in the
record; marking-paid is a *claim* and learning is a *belief update*.
11b protects claims and beliefs. That is the categorical difference
Louis's question asked for.

**The synthesis's claim, tested, does not survive as written.**
Round-3 §(d) says "the tail never releases on inference — it declines
to release on a date. Every release still happens on attestation,
manual action, or a fixed bound." That sentence is true of the
extension mechanism and false of the observed-match leg it was
defending: an amount+date match **is** an inference, and releasing on
it is releasing on inference. The outflow's existence is a fact; its
identity as this item's payment is a judgment. The honest replacement
sentence, which this policy makes true: *"The tail releases on
attestation, on manual action, on a fixed bound, or on an observed
match meeting the exact-signature band — and only attestation and
manual action are ever recorded as payment."*

## 4. What the user sees, per band

No band ever requires action. Confirm/reject, where shown, is decision
11's optional one-tap — the release never waits on it.

- **Band A (exact signature; auto-released at window end or when the
  match posts during the tail):** "Released — a payment of $25.00
  posted Fri Sep 18, an exact match for this bill." The decision-11
  hint still renders beneath it with its 11c confidence ("Was that
  this bill?") so the user *can* attest or correct, but the funds are
  already free either way.
- **Band B (posted match below the band):** the tail runs. "Still
  holding $25.00 for Visible — a possible payment of $25.40 posted
  Sep 19 (85% match). Holding until it settles or Dec 30." Plus the
  hint's one-tap Confirm/Reject for users who are looking.
- **Band C (no match):** 12-R(f) copy as settled: "Still holding
  $25.00 for Visible — the payment hasn't landed yet."
- **Cap:** as settled: "Released without a confirmed payment."

Copy rules carried from the record: lead with the bill, never with
system mechanics; the word "paid" appears only after attestation;
auto-releases say "match," never "payment confirmed."

## 5. Audit log (decision 9)

- **Band A release:** new event `hold_released_observed_match`;
  `release_reason = observed_match` (extending the 12-R(f) enum —
  deliberately distinct from `confirmed_payment`). Payload: outflow
  id, amount, posted date, matcher confidence %, and the band checklist
  (exact_amount, signature_confirmations count, on_expected_day,
  unique_pairing), plus `teaches_matcher: false` and settlement state
  `released_unconfirmed`.
- **Post-release verdict on a Band A pairing** (the hint is still
  answerable): Confirm → `hold_release_match_confirmed` — the record
  upgrades to attested, an observation is written, and only then may
  it teach (11b). Reject → `hold_release_match_rejected` — the release
  stands (funds already moved; nothing is clawed back), the event is
  recorded as a likely-coincidental release, and it counts as a
  contradiction against the item's signature: **the item's band
  eligibility is suspended until re-established by new user
  confirmations.** One coincidence burns the band; the band defends
  itself.
- **Band B extension:** `hold_extended_unsettled` (existing) carries
  the candidate outflow and its confidence in its payload.
- **Cap:** `hold_released_cap` (existing), unchanged.

## 6. The risk this knowingly accepts

The residual coincidence inside the band: an exact-amount spend, on
the expected day, uniquely paired, against an established pattern —
that is nonetheless not the bill (a $25.00 gift card bought the day
Visible pulls; Visible's own pull posts a day later, after the
auto-release, and a DCA drains into the gap). The band shrinks this to
same amount + same day + no twin + attested pattern, and the failure
still needs the full drain-and-shortfall chain behind it — but it is
not zero, and it fails in the expensive direction. The policy accepts
it because the alternative taxes every established-pattern occurrence
the full tail forever to insure against it, and because the audit
trail plus the self-suspending band keep each occurrence visible,
attributable, and non-recurring per item. If `hold_release_match_rejected`
events accumulate across items in operation, that is a launch-review
trigger to fall back to policy (iii) globally — the data will say
whether the band earned its keep.

*Status: recommendation for Louis's settlement. If accepted, 12-R(d)'s
middle leg is amended to read "an observed matching outflow that has
posted AND meets the exact-signature band (auto-release-confidence.md)";
until then the CLARIFICATION note's caution stands — "settled" is
always explained as "observed match posted," never merchant-verified.*
