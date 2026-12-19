# Committee Memo — Round 3, Member A (Money Principles + Product Semantics)

**Question reopened (Louis, Dec 19, 2026, ~00:17–00:20 PST):** Round 2
rejected pre-acceptance window widening (Member B's union rule), largely
on Member C's arithmetic: a weekend/holiday shift displaces a pull by
exactly 1 business day, and decision 3's ±3-business-day window already
contains it. Louis disputes that this settles it: (1) a pull rescheduled
a day earlier needs funds reserved *sooner*, and he does not accept the
buffer covers it 100% — "things happen"; (2) a pull landing later may
not *reconcile* right away, so funds may need to sit *later* — the
design must take reconciliation windows into account.

**Mandate, as clarified by Louis:** this was a brain dump, not a ruling.
Judge it on the merits; if he is wrong, say so and show why. His stated
criterion: the shipped behavior must match what a reasonable user would
expect — no surprise that makes a user say "that's not how I expected
this to work." He also settled, as a principle, the loss asymmetry this
memo weighs with: a covered, hold-tagged expense takes precedence over
every competing use of the funds; the worst surprise is a bill in
arrears with fees on top; a missed DCA opportunity is a minor surprise
("I'll wait for the next one"). Under-holding is the expensive error;
over-holding is the cheap one. (This reinforces decision 1; it does not
touch round 1's rule that holds bind new risk only — sells, exits, and
stop-losses always pass.)

---

## Verdict up front

**REVISE round 2 — narrowly, and not in Member B's direction.**

Louis is wrong about the early side as he stated it, and right about it
in a form he didn't quite state. He is right about the late side
outright: round 2's model contains no reconciliation variable at all,
and decision 10's fixed window-end release can fire while an attested
charge is still unsettled — the single worst surprise available in this
design, by Louis's own criterion and his settled asymmetry.

The revision is *not* B's union rule, which stays rejected. What
survives scrutiny in Louis's dump is a different mechanism that round 2
never considered because U-1 framed a false binary — predicted date vs.
configured date. The third option is **calendar-possible dates**: when
the calendar itself makes the pull date ambiguous and the user has
never resolved that ambiguity, the window is computed from the range
the calendar leaves open, not from a single guessed date. That is
grounded in facts (the calendar; an outflow's settlement status), not
in learned merchant behavior — and 11b's "offered, never assumed" binds
beliefs, not facts.

Everything else in the round-2 settlement stands untouched: evidence
bars, provenance, proposals-only surfaces, config-governs for *learned*
values.

---

## 1. The steelman — Louis's case at its strongest

### 1.1 The early side: the configured quantity is protection duration, not coverage

C's arithmetic answers this question: *does the actual pull date fall
inside the window?* For the shift facet, inside a 3-rule hypothesis
space, it does — with room. But that is not the quantity the user
configured. Decision 3, in the user's mental model and in Louis's
round-3 words, is: **reserve the funds 3 business days before the
withdrawal.** The user bought a *duration of protection before the
money leaves*.

Run the canonical case under the round-2 design. Nominal due date:
Saturday. Decision 4's shift rule is the untouched default — next
business day — so the anchor is Monday and the window opens the
preceding Wednesday. The merchant actually pulls prior business day:
Friday. C's test passes (Friday is inside the window). The user's test
fails: the money left Friday, the hold engaged Wednesday — the user
received **2 business days of protection, not the 3 they configured**,
and on Monday and Tuesday a scheduled DCA was free to drain exactly
the cash Friday's pull needed (the hold is a sizing lock; before the
window opens it binds nothing). Nothing malfunctioned. The design
silently shortchanged the configured protection by the size of its own
anchor error, in the direction Louis's asymmetry prices as expensive.

Note whose error this is. The default shift rule is, in my round-2
memo's own words, "our guess wearing the config's clothes" (§3.2). The
user never chose Monday over Friday. The round-2 design takes a
placeholder *we* inserted, treats it as a decision *the user* made,
and lets the placeholder's error come out of the user's protection.
That is the strongest form of Louis's early-side point, and it is
correct.

### 1.2 The late side: reconciliation is a real variable round 2 never modeled

C's arithmetic is about the pull *date*. Louis's second point is about
what happens *after* the pull date: settlement. A charge can be
initiated on the pull date and remain pending — funds spoken for, not
yet gone — for one to several days, especially across the same
weekends and holidays that caused the shift. Decision 10's release is
a fixed calendar event: the after-window ends, the hold releases.
Nothing in decisions 1–12 looks at whether the money has actually
finished leaving.

The failure sequence writes itself, and it is the worst one in the
system: pull lands a day late (next business day, as configured),
still pending at window close; hold releases on schedule; a DCA —
doing exactly what decision 1 lets it do outside a window — drains
the freed cash; the pending charge settles against the reduced
balance and fails. The user did everything right: covered the item,
armed the hold, confirmed the hint. The bill goes into arrears with
fees on top. Under Louis's stated criterion this is the paradigm
"that's not how I expected this to work" — worse, it is the precise
outcome the entire feature exists to prevent, produced by the
feature's own release rule. Round 2 has no answer to this because
round 2's model of the late side contains only a date, and Louis is
pointing at a *state*.

### 1.3 The principled distinction: facts vs. beliefs

My round-2 §3.1 and the synthesis rested on one rule: the system never
acts on inference alone; 11b widens what is offered, never what is
assumed. That rule is correct — about *inference*. But round 2 applied
it indiscriminately to two different kinds of input:

- **Beliefs** — learned merchant patterns ("Visible pulls prior
  business day"). Inferred from sparse, rail-contaminated observations;
  the merchant never promised anything. 11b binds these, fully.
- **Facts** — the calendar (no pull occurs on a Saturday; the pull
  occurs on an adjacent business day) and an outflow's settlement
  status (pending is a state the feed reports, not a pattern the
  system divined). Decision 4 *already* acts on calendar facts without
  asking anyone: the shift rule moves the anchor. Nobody proposed a
  proposal for the calendar.

A margin derived from the calendar assumes nothing about the merchant.
It declines to assume: it covers the dates the calendar leaves open
instead of betting the user's protection on one of them. Likewise,
holding funds against an attested, still-pending charge assumes
nothing at all — the user confirmed the payment; the feed says it
hasn't settled; the only "inference" is that unsettled money is not
free yet, which is the user's own expectation stated back to them.

Louis's instinct that the widening is "a different kind of thing" from
B's union rule is, in this form, right — and the difference is exactly
the line 11b draws, correctly located.

---

## 2. Where round 2's reasoning fails

**(a) The absorption argument was already struck — the synthesis used
it anyway.** The adversarial round's own record (C's A-1, adopted in
synthesis §2) struck "the window already absorbs it" as a rationale for
shift materiality, because the anchor sets the gate (decision 1) and
the release (decision 10), not merely coverage. Synthesis §1 then
rejected the union rule on the same absorption arithmetic ("buys zero
coverage… with 2 days to spare"). Both cannot stand. Absorption is
either a valid argument or it isn't; the record says it isn't, because
"coverage" was never the anchor's only job. Round 3 resolves the
inconsistency in the direction the adversarial round established:
absorption is not a valid argument in either place. (B's union rule
still falls — on the consent ground, §3 below — but it falls for the
right reason.)

**(b) The pad is a shared budget, and C's arithmetic spends it three
times.** "Two days to spare" treats the ±3bd pad as if it existed
solely to absorb shift error. The same pad is simultaneously the
margin for cadence error (which grows ~1 day/month, unbounded, until
a proposal lands) and for processing variance. Facet-by-facet, each
error fits; the arithmetic never checks them together. This does not
by itself justify widening — see §3 — but it retires "zero coverage
bought" as a description of the system's actual risk posture.

**(c) Round 2 modeled the late side as a date.** Decisions 10–12 speak
of window *end* as a calendar computation and of confirmed hints as an
early-*release* trigger. The mirror case — attested payment, unsettled
funds, release too early — appears nowhere. Louis's reconciliation
point is not a refinement of round 2's model; it is a variable the
model lacks. A committee that defined the problem as "which date does
the window wrap" could not see a problem whose shape is "the window
ended before the money finished leaving." Louis, thinking about his
actual bank account, saw it immediately.

## 3. Where round 2 holds — and where Louis overreaches

Plainly, as instructed:

**(a) As a coverage claim, the early-side argument fails.** If Louis's
claim were "the pull might land before the window opens," C's
arithmetic refutes it for the shift facet: maximum in-space
displacement is 1 business day; the window opens 3 business days
before the anchor; the pull cannot escape on the early side through
shift alone. I showed the count in §1.1 — Wednesday open, Friday pull.
His stated mechanism ("withdrawn sooner, so reserve sooner") is, taken
literally, already satisfied by the pad. What survives is the
protection-duration reading (§1.1), which is a claim about *how much*
protection he configured, not about whether the pull is covered. His
instinct located a real defect; his sentence described a different
one. The committee should adopt the real one and decline the stated
one.

**(b) "Things happen" proves too much.** As a general warrant for
wider windows it has no stopping point: a merchant who migrates to
pulling 2 business days early (my round-2 adversarial Challenge 2
case), a processor outage, a bank delay — unbounded variance cannot
be windowed, and a window wide enough to try would idle capital
indefinitely, manufacturing the cheap error at scale to chase the
expensive one. The design's honest answers to residual variance are
the ones already built: decision 12's learning (systematic variance
becomes a proposal), the unexplained-observations surfacing (synthesis
§10), and decision 3's per-item override, which puts a longer window
in the *user's* hands as config — intent, not assumption. Round 3
adopts rules for the two mechanisms Louis actually named (calendar
ambiguity; reconciliation lag). It does not adopt a general
things-happen margin.

**(c) B's union rule stays rejected — Louis's case does not need it
and should not be saddled with it.** The union rule widens toward a
*learned predicted* date, can engage at Tier 1 before any proposal
exists, and answers "why didn't my bot trade?" with "because we
predicted." Every one of those defects survives Louis's reopening,
because his two points are not about predictions: the calendar
ambiguity exists with zero observations on file, and the
reconciliation tail hangs off an *attested* event. Adopting Louis's
concern does not rehabilitate B's mechanism. If anything, round 3
sharpens the original objection: now that a fact-grounded route to
Louis's goal exists, the belief-grounded route has no remaining
justification.

**(d) The user-set case is Louis's argument's hard limit — and it
protects him from his own rule.** Where the user personally set the
shift rule, both-ways widening would override an expressed decision
with the system's hedge: "I told it next business day; why is it
holding from Thursday?" is *also* a "not how I expected this to work"
surprise, and under the asymmetry it is the *system's* surprise to
answer for. The calendar rule below therefore applies only where the
ambiguity is genuinely unresolved — default provenance. Where Louis
(or any user) has spoken, his word is the resolution, and the window
obeys it exactly.

## 4. The expectation test, both directions

Louis's criterion, applied to the four candidate surprises:

| Behavior | Surprise | Cost when wrong |
|---|---|---|
| Hold engages 1bd earlier in a weekend-due month, copy states why ("due date falls on a Saturday and no shift preference is set — holding covers both possible pull days") | Low; one-line explanation, errs toward the bill being paid | Cheap: an idle day or two, some cycles |
| Hold releases over a confirmed-but-pending charge; DCA drains the cash; charge settles short; bill in arrears + fees | **Severe** — the feature produced the outcome it exists to prevent | Expensive: fees, arrears, trust |
| Window widens toward a learned prediction, silently, pre-proposal (B) | High in the audit log; unexplainable from anything the user set | Cheap per day, corrosive to trust |
| Window ignores a user's own set shift rule to hedge both ways | Moderate; contradicts an expressed setting | Cheap, but a consent violation |

Round 2's design carries the severe row. The revised rule below
trades it for the low row, refuses the third, and exempts the fourth.

---

## 5. Revised recommendation — exact rule wording

> **Rule 12-R (calendar-true windows; reconciliation tail).** The hold
> window is computed from the item's possible pull dates, not from a
> single assumed date.
>
> **(a) Unambiguous date.** If the nominal due date is a business day,
> the anchor is the nominal date. Window: anchor − N business days to
> anchor + N business days (decision 3; N global default 3, per-item
> override unchanged).
>
> **(b) Calendar ambiguity, unresolved by the user.** If the nominal
> due date falls on a weekend or US holiday **and** the item's shift
> rule carries provenance = default (decision 4's value never touched
> by the user, never set by an accepted proposal), the possible pull
> dates are the prior business day and the next business day. The
> window opens N business days before the prior business day and
> closes N business days after the next business day. The item's copy
> states the reason in one line ("Due date falls on a Saturday and no
> shift preference is set — this hold covers both possible pull
> days"). No learned value is used; no proposal is required; this is
> decision 4's calendar logic completed, not a prediction.
>
> **(c) User-resolved ambiguity governs exactly.** If the shift rule
> is user-set or learned-and-accepted (provenance ≠ default), the
> anchor is the shifted date as configured and no both-ways widening
> applies. Setting the shift rule is the one-time opt-out of (b), and
> the (b) copy may say so ("set a shift preference to hold to one
> date").
>
> **(d) Reconciliation tail.** If the user has confirmed a payment
> hint for this occurrence (decision 11) and the matched outflow has
> not reached a settled state by window close, the hold extends until
> the outflow settles or 2 additional business days pass, whichever
> comes first. The decision-9 audit log records the extension and its
> reason. Manual release (decision 10) overrides the extension at any
> time. If no hint is confirmed, the window closes as computed in
> (a)–(c): the system never extends on an unconfirmed match.
>
> **(e) Beliefs unchanged.** Learned predictions move windows only by
> becoming config through user acceptance (round-2 settlement,
> unchanged). Member B's union rule remains rejected. Nothing in this
> rule narrows a window, releases a hold, or marks anything paid on
> inference.
>
> **(f) Cost bound.** Clause (b) changes nothing in cycles where the
> due date is a business day (the large majority), and adds at most 1
> business day on each end in affected cycles. Clause (d) is capped
> at 2 business days and requires a user attestation to engage at all.

**What does not change:** decisions 1–11c in full; proposal 12's
evidence bars, provenance, surfaces, backfill demotion, and
withdrawal-series exclusion; decision 10's rule against
inference-based release (clause (d) *delays* a release on an attested
fact — the opposite direction from the one decision 10 forbids, and
instantly user-overridable). Decision 1 is reinforced, per Louis's
settled asymmetry: inside any window, however computed, the covered
expense outranks DCA and safety orders, because arrears-plus-fees is
the expensive surprise and a missed DCA is, in the owner's words, "I'll
wait for the next one."

## Bottom line

Round 2 answered the question it framed — *may a prediction move a
window?* — correctly: no. Louis's brain dump exposed that the framing
had defined two real problems out of existence: a configured protection
duration silently shortchanged by our own default guess, and a release
rule blind to settlement. Neither problem is a prediction problem, so
neither fix needs the prediction machinery round 2 rightly restrained.
Adopt Rule 12-R; uphold the rest of the settlement; close U-1 as:
*windows wrap the configured date, computed calendar-truly under 12-R,
and wrap a learned date only once the user has made it config.*

*— Member A, money principles + product semantics, round 3*
