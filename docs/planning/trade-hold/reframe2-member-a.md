# Trade-Hold Committee — REFRAMING ROUND, Member A (Principles / Semantics)

**Charge:** reframe ruling item 2 (the 12-R(e) settlement-tail scope)
and the reopened lump-allocation question on the corrected premise of
decision 22. Louis's premise, not the committee's discarded gloss:
a user who itemizes a bill in this app expects to pay it from the
trading account, or to fund it by withdrawing from the trading
account in time; withdrawals may be an aggregate lump covering
several bills due the same week; the user manually flagging an item
as paid/covered is the expected journal path in that case.

## 0. What the correction actually changes

The old (e) carve-out was drawn on a picture in which invisibility
was the norm: most bills were imagined to be paid from a bank, so
most items would never produce a settlement signal, and excluding
them from the tail was a narrow exception for a signal-less class.
Decision 22 inverts the picture. On Louis's model, **the account is
the payment system**: every listed item is expected to produce an
observable event at the account boundary — a card spend that IS the
payment, or a withdrawal that FUNDS the payment, or the user's own
flag attesting to it. The signal-less item is no longer the common
case with a tail attached; it is the residue.

That inversion rests on a semantic point round 3 already recorded
and then left idle: "bank-side reconciliation after a withdrawal
has left the account is beyond a hold's reach." Decision 6 says
"available" means available *to withdraw*. The hold's jurisdiction
is the account boundary. Its job is to guarantee the money is there
when the payment act reaches the boundary — and every payment path
in Louis's model crosses that boundary observably. "Settled," for
hold purposes, should therefore be defined at the boundary, per
path — never as the downstream bank payment, which the hold cannot
see and was never protecting.

## Q1 — Settlement-tail scope on the corrected premise

### The classes that actually exist

Classes attach to an occurrence's settlement path; an item's
standing posture is read from its own history of observable events
(an operational posture, revisable by any new event — it marks
nothing paid and teaches the matcher nothing).

- **Class D — direct payment.** The outflow leaving the account IS
  the payment (the Coinbase debit card; `cardspend` is the proven
  instance, per decision 10d/10e). The matcher sees amount +
  timestamp; no merchant name.
- **Class W — withdrawal-funded.** The user withdraws from the
  trading account and pays the bill from the proceeds. The
  observable event is the fiat withdrawal — amount + date, no
  payee (decision 10). Sub-classes: **W1**, a withdrawal matching
  one item; **W2**, a lump withdrawal covering several items (Q2).
- **Class N — no observable event.** The residual class: the user
  funds the bill wholly outside this account and never flags it.
  Decision 6's "treat every item the same" still governs coverage
  and arming; this class is only about settlement evidence. It is
  now small by premise, and — critically — it is *demonstrated*,
  not presumed (see posture rule below).

### Recommendation

**The tail applies to classes D and W, and to any item whose
posture is not yet N. The (e) carve-out survives only as a
per-item, evidence-earned posture — never as a premise about
bills in general.**

- **Class D:** tail exactly as settled — 12-R(d) as narrowed by
  the exact-signature band policy. *Settled* = confirmed hint
  (attestation), band auto-release (state: released-unconfirmed),
  or manual release. Cap: unconditional release at +2bd, flagged
  "released without a confirmed payment," `hold_released_cap`,
  never teaches. Nothing here changes.
- **Class W:** the tail applies, but its meaning flips. For D the
  tail waits for a posting that lags an act already taken; for W
  it waits for the funding act itself, which may simply be late —
  payday timing, a busy week. *Settled* = the first of:
  (1) a withdrawal allocated to the item by user-confirmed
  allocation (Q2) or by manual flag — attestation; the occurrence
  is marked paid on the user's word, exactly as a decision-11
  confirm is, with `release_reason = confirmed_payment` and the
  payload recording the funding source;
  (2) at window end or during the tail only, an auto-settle
  analogous to the band: a single-item withdrawal, exact to the
  cent against the item's expected amount, uniquely paired (no
  competing claim, no twin), against an established attested
  pattern (≥2 prior user-confirmed withdrawal settlements for
  this item, 0 rejected pairings). State: released-unconfirmed;
  `release_reason` gets a distinct value (e.g.
  `withdrawal_observed`) because the honest sentence differs —
  "funds withdrawn," not "payment posted" — and the three band
  disciplines bind verbatim: never marks paid, never teaches,
  never shortens the window;
  (3) manual release, as always.
  Cap: identical to D — +2bd, unconditional flagged release. The
  semantic ground for settling a W hold on the withdrawal itself:
  the hold promised the funds would be *available to withdraw*;
  once withdrawn for the bill, the promise is kept and the hold's
  work is done. Whether the bank-side payment then lands is real,
  but it is outside the hold's jurisdiction — round 3's residue,
  now load-bearing instead of parenthetical.
- **Class N:** no tail; release at window end per 12-R(a)–(c),
  exactly the old (e) treatment. **Posture rule:** every item
  starts tailed (round 3 already applies the tail from the first
  occurrence, when the failure stack is likeliest). An item earns
  N posture only after **2 consecutive occurrences** producing no
  observable event of any kind — no cardspend match, no
  withdrawal, no flag. Any single observable event restores the
  tail immediately. Rationale for keeping the carve-out at all,
  restated on the corrected premise: for an item whose own record
  is silence, extension buys nothing (there is no late withdrawal
  in its pattern to protect) and costs a monthly "released without
  a confirmed payment" flag for a payment that was never going to
  be confirmed here — a confusion-class surprise that teaches the
  user to ignore the flag on items where it matters.

Copy follows the class, leading with the bill (12-R(f)): D —
"the payment hasn't landed yet"; W — "the withdrawal hasn't
happened yet"; N items never generate tail copy at all.

### Pricing under decision 21

*Under-tailing (keeping the old (e) scope for non-cardspend
items):* this is now the expensive direction, and it is the main
case, not an edge. A W user who withdraws one or two business
days after window end finds the hold already released and the
funds traded or DCA-consumed; the withdrawal comes up short and
the bill goes to arrears with fees — Louis's named worst outcome,
produced by the feature's own release rule, for the exact
behavior decision 6 describes as expected. The old scope priced
this as a rare miss because it assumed the behavior was rare;
decision 22 removed that assumption, and the price inverts with
it.

*Over-tailing (tail for everything, no N posture):* bounded idle
funds, ≤ +2bd per occurrence, in the cheap direction — plus the
flag-noise cost above for genuinely external items. The posture
rule caps that cost at two occurrences per item before silence
earns its exemption, while the asymmetry (false-covered weighted
well above false-uncovered) says the benefit of the doubt goes to
protection for every unproven item. Net: tail D, W, and the
unproven; exempt only demonstrated silence.

## Q2 — Lump-withdrawal allocation

Decision 10 already planted the seed ("a completed fiat
withdrawal of the held amount inside the window could optionally
be offered as an early-release hint"); decision 22 makes the lump
the expected shape, so the question is now central, not optional.

### The options

- **Pure manual flagging.** Pure attestation, zero inference
  risk, and decision 22 names it the expected journal path. But
  as the *only* path it violates decision 11's governing
  principle — the system does the homework, the user answers yes
  or no. Ticking four items is homework; worse, a user who never
  learns flagging is expected leaves every lump-funded item
  riding the tail to a "released without a confirmed payment"
  flag that cries wolf in the common case. Manual-only maximizes
  false-unsettled noise.
- **Silent/auto allocation** (e.g., allocate by list order, or
  by best subset, without asking). **Rejected outright.** It
  *assumes* what 11b says may only be offered. List order in
  particular is a coverage-triage order (decision 24 settled it
  as exactly that); it is not a payment-attribution order, and
  using it to declare items settled would manufacture
  false-settled states — holds released, occurrences marked
  covered, on arithmetic the user never attested. This is the
  expensive direction with no consent anywhere in it.
- **System-proposed allocation (recommended).** Decision 11's
  pattern scaled from one item to a set: the system does the
  subset-sum homework; the user answers yes or no; the
  confirmation is attestation and settles; inference never does.

### Recommendation — the hybrid, with exactness as the gate

Manual flagging is always available and always authoritative.
On top of it, the system proposes an allocation for a withdrawal
**only when the math earns the right to ask**:

1. **Candidate set:** occurrences unsettled at the withdrawal's
   posting whose hold windows contain the withdrawal date, or
   whose due date falls within the same week (Louis's framing) —
   occurrences this withdrawal could plausibly fund under each
   item's own calendar. Never the whole list.
2. **Exact and unique, or silence.** A proposal is made only if
   exactly one subset of candidates sums to the withdrawal
   amount **to the cent** against current expected amounts. If
   no subset matches, or two subsets both match, no proposal is
   made for that withdrawal (a rejected proposal may be followed
   by one alternative subset if a second unique exact match
   emerges after rejection — then no more). Ambiguity falls back
   to manual flags, with the withdrawal still visible in the
   record. Exactness is the containment: one careless "yes" to a
   lump proposal settles N items at once, so the blast radius of
   a wrong proposal is N times a single hint's; only an exact,
   unique sum is trustworthy enough to put in front of a one-tap
   answer. Drift (11b) is deliberately *not* extended to lump
   proposals — per-item tolerances compound across a subset and
   multiply false matches; a drifted reality simply falls back
   to manual flags, and the user's flags still teach each item's
   baseline exactly as 11b settles.
3. **Partial lumps** are the subset-sum's natural case: the
   matching subset IS the covered set, and the remaining due
   items stay unsettled — their holds continue, and a later
   withdrawal gets its own proposal round against what remains.
   No ordering rule decides settlement: not list order, not due
   date. The math proposes; the user disposes; manual flags are
   how the user picks a different split. Allocation is
   **whole-item only** — a withdrawal either covers an item's
   full expected amount or does not include it. Splitting one
   withdrawal across part of an item is indistinguishable from
   coincidence on amount+date data, and partial coverage of an
   item remains what decision 2 already made it: a waterfall
   state, not an allocation outcome.
4. **Over-lumps** (withdrawal exceeds every candidate sum): no
   proposal under the exactness gate; the excess is unattributed
   by construction and the withdrawal stands in the record as an
   ordinary outflow. (Whether Louis wants a bounded over-lump
   proposal is Question 3 below; my recommendation is no for v1 —
   an emergency withdrawal, decision 15's scenario, should not be
   met with a "was this for your bills?" prompt, and rounding-up
   users lose only the convenience, never the manual path.)
5. **What a confirmation is:** attestation, identical in species
   to a decision-11 confirm and to the manual flag decision 22
   describes — it is the flag, batched and system-drafted. It
   settles each listed occurrence for hold purposes and marks it
   paid on the user's attestation. It teaches: confirmed
   allocations are attestations, so they may build the item's
   withdrawal-settlement pattern (the Q1 W-band analog's
   signature). Auto-settles and unallocated withdrawals teach
   nothing, per the standing disciplines.

**Audit record (decision 9 log):** proposal offered —
`withdrawal_allocation_proposed` (withdrawal id, candidate item
set with amounts, sum, exactness basis; the proposal's displayed
evidence is the exactness itself, per 11c's scope note that
proposals show evidence, not a bare percentage). Confirm —
`withdrawal_allocation_confirmed`, one event naming the
withdrawal and each settled item, each occurrence's release
carrying `release_reason = confirmed_payment` with payload
`source = lump_allocation`. Reject —
`withdrawal_allocation_rejected`; the (withdrawal × subset)
pairing is dismissed permanently, mirroring decision 11's reject
semantics, and the withdrawal remains unallocated. Manual flags
audit as decision-11 confirms already do. One boundary to state
in the record: allocation changes *occurrence settlement state
only* — it does not alter the coverage waterfall's view of the
withdrawal, which decision 15/15b's detector classifies on its
own terms (an allocation confirmed later can be linked from the
detector's interval record, never rewritten into it).

### Pricing under decision 21

*False-settled (allocation assumed or wrongly confirmed):* the
expensive direction — holds release on money that funded
something else, and the real bill's funding moment finds the
account traded down. Contained by: no auto-allocation ever,
proposals gated on unique exact sums, reject burns the pairing,
and proposal copy that lists every item and amount so the "yes"
is informed. The residual is the careless confirm of a
coincidental exact match — the same residual class decision 11
already accepts for single hints, with the N-item blast radius
named and the exactness gate as its mitigation.
*False-unsettled (no proposal when the lump really was the
funding):* items ride the tail to the cap and release flagged —
alarm in the common case if proposals were absent, which is why
pure manual loses. Under the hybrid, fixed-amount bills (the
common lump case: $25, $12, the amounts Louis's own list runs
on) will ordinarily produce the exact unique subset and settle
on one tap; variable-amount weeks fall back to flags, which
decision 22 already establishes as an expected, respectable
path rather than a failure.

## What still needs Louis's ruling

1. **N-posture threshold:** should an item earn the no-tail
   (class N) treatment after 2 consecutive occurrences with no
   observable event, as recommended — or a different count, or
   never (tail for every item forever)?
2. **Declared funding path:** may a user mark an item at setup
   as "paid outside this account" — immediate class N, no tail,
   no unconfirmed-payment flags — or does decision 6's "treat
   every item the same" foreclose a declared exception?
3. **Over-lump proposals:** exact-sum only (recommended), or
   may the system also propose when a withdrawal exceeds the
   due sum, showing the excess as unattributed and asking
   whether the due portion covered the listed bills?

*Member A — principles/semantics lens. No code proposed; class
definitions, settlement semantics, and word discipline only.*
