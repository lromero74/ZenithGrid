# Trade-Hold Committee — Round 3 SYNTHESIS (Revised Decision on U-1)

**Question:** Louis reopened U-1 (Dec 19 ~00:17 PST): he disputed the
round-2 rejection of window widening — (1) an earlier-rescheduled pull
needs funds reserved sooner; (2) a later pull may not reconcile right
away, so funds may need to sit later. Mandate as clarified by Louis:
a brain dump, not a ruling — judge it on the merits, tell him if he is
wrong. Settled weighting (Louis): a covered, hold-tagged expense
outranks every competing use of the funds; a bill in arrears with fees
is the expensive error, a missed DCA the cheap one. Criterion: shipped
behavior must match what a reasonable user expects.

**Process:** three independent round-3 memos (A principles, B engine,
C data), each charged to steelman Louis's concern and then rule on the
evidence. This synthesis reconciles them. The committee did not fold:
on the claim as Louis stated it, he loses; on the substance underneath
it, he wins twice.

## Verdict: Round 2 REVISED — narrowly, on facts, not predictions.

B's union rule stays REJECTED (all three members, including B). What
replaces the rejection is decision 12-R below. The principled line,
from A, adopted by the synthesis: **decision 11b binds beliefs —
learned merchant patterns. The calendar and an outflow's settlement
status are facts. Decision 4 already acts on calendar facts without
asking anyone. A margin grounded in facts is a different kind of
thing from acting on inference.** Every mechanism in 12-R is keyed to
the calendar, to provenance, or to observed settlement — never to a
learned prediction. Predictions still move windows only by becoming
config through acceptance.

## Where Louis was wrong (said plainly, as he asked)

**Claim (1) as stated fails, unanimously, in act terms AND posting
terms.** A pure weekend/holiday reschedule displaces a pull by exactly
1 business day in every configuration — business-day counting steps
over holidays, so clusters stretch calendar days, not business days
(B's proofs: Juneteenth 2026, Christmas 2026). Posting lag is
one-directional (never earlier than the act), so the earliest
observable outflow is nominal −1bd; the hold engages at anchor −3bd;
worst-case slack is 1 full business day (wrong-direction anchor) and
3bd with a correct one (C's recomputation). The funds already ARE
reserved sooner than any rescheduled pull can arrive. No widening is
adopted for the reschedule itself. (C's caveat, recorded: a merchant
habitually pulling 4+bd early is not a shift, it is a wrong nominal
date in config; learning and user edits fix that, window geometry
cannot.)

**Record correction:** the round-2 synthesis struck "the window
absorbs it" as a rationale in its §2 while using that same absorption
arithmetic in §1 to kill the union rule (A's catch). The absorption
rationale is struck everywhere. The union rule stands rejected on
11b grounds alone: it prices inference.

## Where Louis was right — the two mechanisms round 2 missed

**1. Protection duration (early side, restated by A).** What the user
configured in decision 3 is a DURATION of protection before the money
leaves, not mere pull-date coverage. When decision 4's shift rule is
the untouched default — our guess, never the user's choice — and the
guess is wrong (anchor Monday, actual pull Friday), the hold engages
Wednesday: the user silently receives 2 of the 3 business days of
protection they configured, and our placeholder's error comes out of
their protection. Coverage passes; the configured promise fails.

**2. Reconciliation (late side, outright).** Round 2's model had no
settlement variable: it silently set anchor error and posting lag to
zero. Restored, the stack escapes on the after side with a CORRECT
config (B's worked example L-1, Christmas–New Year 2026–27): nominal
Mon Dec 28, window ends Thu Dec 31; merchant initiates Wed Dec 30
(inside the window, ordinary 2bd processing delay); posting takes the
cluster path and the money is gone Mon Jan 4 = anchor +4bd — one
business day AFTER decision 10's fixed release. C's corrected slack
agrees: B-1's "2bd to spare" on the after side is really 1bd, and one
further ordinary settlement day puts the posting exactly ON the
release date, where intraday ordering decides whether the bill pulls
against traded funds. A confirmed-but-pending charge at window close
followed by a DCA drain and a short settlement is the worst surprise
in the design by Louis's own criterion — a bill in arrears with fees,
produced by the feature's own release rule.

## Decision 12-R — calendar-true windows; settlement-aware release

Adopted as an amendment to decisions 3, 4, and 10; everything else in
the round-2 settlement (evidence bars, provenance, proposals,
backfill, surfaces) stands.

- **(a) Baseline (unchanged):** window = anchor ± N business days
  (decision 3 defaults 3/3, per-item override), anchor = nominal date
  shifted by the item's decision-4 rule.
- **(b) Calendar-true span (A):** if the nominal due date falls on a
  weekend or US holiday AND the item's shift rule is untouched default
  (provenance = default), the window opens N business days before the
  PRIOR business day and closes N business days after the NEXT
  business day — spanning both calendar-possible pull dates instead of
  betting the user's protection on our guess. One line of copy on the
  item explains why. If the shift rule is user-set or
  learned-and-accepted, the anchor is exactly as configured: no
  widening, ever — setting the rule is the opt-out, and an expressed
  decision is never second-guessed.
- **(c) Cluster extension (B):** if any US holiday falls within a
  side's span — the after side measured from the anchor through window
  end plus a 2-business-day posting horizon — that side extends by
  1 business day for that occurrence. A deterministic function of
  calendar + config only; dormant for the majority of occurrences.
  Closes B's dated escapes exactly (E-1 Thanksgiving compound case;
  L-1/L-2 posting cases). (b) and (c) may stack in a dense cluster;
  each layer exists because a named, dated case requires it, and the
  total is bounded and mostly dormant. Priced under Louis's
  asymmetric weighting the cost is decisive (B: ≥15:1 even at
  aggressive idle-cost bounds); B notes the same rules win on expected
  value at symmetric weights, and no larger margin is supported
  either way.
- **(d) Settlement-aware release (C's framing, B's scoping; AMENDS
  decision 10):** a hold releases at window end (as extended by (c))
  only if the occurrence is SETTLED — a confirmed hint (decision 11),
  an observed matching outflow that has posted, or manual release
  (decision 10's manual release is unchanged and available at any
  time). If unsettled at window end AND the item has an observable
  payment channel, the hold extends one business day at a time until
  settlement is observed or confirmed, manual release, or a hard cap
  of **+2 business days** beyond window end (A and B both sized the
  tail at +2; the cluster extension already absorbs the dated +4bd
  posting cases, leaving the tail to cover silence and retries). An
  unanswered hint does not end the extension; a verdict does. At the
  cap the hold releases unconditionally and is loudly surfaced as
  "released without a confirmed payment." This does not violate
  decision 10's "never release on inference alone": the tail never
  releases on inference — it declines to release on a date. Every
  release still happens on attestation, manual action, or a fixed
  bound. Applies from an item's first occurrence (no learning needed —
  which is when the failure stack is likeliest). The held amount
  never changes.
- **(e) Scope boundary (B, adopted over C's broader trigger):** items
  with NO observable payment channel have no settlement signal; they
  release at window end per (a)–(c) as originally settled. Extending
  them to cap every cycle would be a flat widening on zero
  information. This is the synthesis's one judgment call beyond the
  members' convergence; it is flagged here for Louis to overrule if
  he chooses.
- **(f) Data and surfaces (C):** each occurrence carries a settlement
  state and a release_reason ∈ {confirmed_payment, manual, window_end,
  cap_unsettled}; new audit events `hold_extended_unsettled` and
  `hold_released_cap` join the decision-9 log; cap-reached occurrences
  are audit facts and never teach the matcher; item-row copy leads
  with the bill ("Still holding $25.00 for Visible — the payment
  hasn't landed yet"), never with system mechanics.

## Honest residue (C, recorded without remedy)

"100% covered" was never a true sentence, and Louis's skepticism
toward it was warranted even where his mechanism was wrong. Two
boundaries remain outside any window geometry: bank-side
reconciliation after a withdrawal has left the account is beyond a
hold's reach, and failed-pull re-presentment on partially covered
items is a coverage-amount problem, not a window problem. The design
now says so instead of implying otherwise.

## U-1: CLOSED

Windows wrap the configured date, computed calendar-truly under
12-R, and wrap a learned date only once the user has made it config.
Louis's proposal-12 sentence is satisfied in its post-acceptance
reading; his round-3 concern is satisfied through facts — the
calendar and settlement state — not through the prediction-based
widening he first reached for, which the committee rejects with his
own 11b as the reason.
