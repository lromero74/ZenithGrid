# Committee Memo — Member B, ADVERSARIAL Round on Proposal 12

**Role this round:** attack Members A and C where their positions are weak,
wrong, internally inconsistent, or in conflict with settled decisions 3, 4,
9, 10, 11, 11b; state where their memos force revisions to my own position.
No consensus-seeking. Unresolved conflicts are flagged for the synthesis.

**Documents read:** DECISIONS.md in full; round2-member-a-principles.md;
round2-member-c-data.md; my own round2-member-b-engine.md.

---

## Part 1 — Challenges to Member A (principles)

### B→A.1 — A's display-only rule (his §3.1) defeats proposal 12's stated
### purpose, and cadence drift is the concrete kill case

A holds that while a proposal is pending, "config wins — completely,"
prediction is "display-only," and windows never move on inference. This
sounds like decision 10/11 discipline. It is not. Decisions 10 and 11 forbid
*releasing a hold* and *marking an occurrence paid* on inference — actions
that spend the user's money or end protection early. My union rule does
neither: it only ever **widens** a window, starting it earlier or ending it
later than config alone would. A never engages with the direction of the
error. His rule treats "hold a few extra days on strong evidence" and
"release a hold on a guess" as the same sin. They are opposites.

The failure is not hypothetical; it is arithmetic, and cadence is where it
bites. Take an item configured monthly, due day 15, that actually runs a
30-day cycle (Louis's named case). The actual pull walks backward against
the configured date by ~1 day per month (more across February). By month 4
the pull lands ~4 days before the nominal date. The round-1 window opens 3
business days before the anchor — call it 4–5 calendar days. By month 5–6
the pull is 5–6 days early and lands **before the window opens**: the hold
engages after the money has already left. Under my tiering, that item
reaches Tier 1 (internal prediction, ≥2 consistent intervals) around month
3 and Tier 2 (proposal) at 3 consistent intervals. Under A's rule, if the
user doesn't happen to open the items list and answer the proposal — and
A's own §2.1 insists proposals "wait there quietly," never escalate, never
badge — the system sits on a correct prediction, displays it as a forecast
label, and lets the hold miss the pull month after month. A has designed a
system that knows the money leaves on the 9th, says so on screen, and holds
starting the 12th. Proposal 12's text says windows "should wrap the
PREDICTED actual pull date." A's §3.1 quietly amends that to "…after the
user ratifies the prediction," which is a different proposal than the one
Louis sent us. If A wants to overrule Louis's text, he should say so in
those words, not smuggle it in as a principle.

Note also that Member C's memo already assumes prediction-anchored windows
exist: his §6 requires hold-state copy saying when "a window is anchored to
a predicted date rather than the configured date." A's rule would make that
copy describe a state that can never occur pre-acceptance. A and C cannot
both be adopted as written. (Flagged as Conflict 1.)

### B→A.2 — A's materiality bar (§1.3) is internally inconsistent with his
### own §3.1

A's §1.3: no proposal whose acceptance "wouldn't change a future predicted
pull date in a way that matters to the hold window" — because the ±3
business day window "already absorbs" a one-day shift. But under A's §3.1,
windows NEVER move pre-acceptance; acceptance is the only mechanism by
which a learned shift can ever affect a window. So under A's own rules,
every systematic shift proposal is material by construction: accepting it
is the difference between the window anchoring to the wrong date forever
and anchoring to the right one. The "already absorbed" argument only works
if something else — a prediction, a union rule — is already compensating,
which §3.1 forbids. A is using my union rule's benefit as his reason to
suppress proposals while rejecting the union rule that provides the
benefit. He must pick: either windows compensate pre-acceptance (union
rule; then §1.3's bar has meaning) or they don't (§3.1; then §1.3's bar
almost never suppresses a systematic-shift proposal and should be
rewritten to say so). As written, the two sections contradict.

### B→A.3 — A's evidence bars are stated in the right units but his
### cadence bar omits the discriminator that makes it safe

Credit where due: A's §1.1 counts *relevant events* for shift, not bills
paid — that matches my informative-observation framing, and his 2-and-0
shift bar is compatible with my Tier 2. His cadence bar is weaker than it
looks, though. A requires "3 intervals all consistent with the proposed
cadence, ≥2 inconsistent with the configured cadence." He does not require
the intervals to be computed on **de-shifted** dates. Raw intervals from a
calendar-monthly item whose nominal date keeps landing on weekends carry
±1–3 days of shift jitter: Mar 15 (Sun) → pulled Fri Mar 13; Apr 15 (Wed)
→ Apr 15; May 15 (Fri) → May 15 gives raw intervals of 33 and 30 days —
"inconsistent with monthly," spuriously suggestive of an irregular or
~30-day pattern. Run A's bar on raw dates and jitter manufactures cadence
evidence; run it on de-shifted dates (my §3) and the series is a clean
31/30. A mentions the migration signature only as a §4.4 add-on for
month-end items. It is not an add-on; de-shifting is a precondition for
ANY cadence inference, and a bar stated without it will be implemented
without it.

### B→A.4 — A's "observations must be ALL outflows" principle (§4.5) is
### unimplementable as stated, and would recreate the collision problem

A hands me a principle: learning observations "must be all outflows matched
to the item, not only those inside the predicted window," lest the evidence
base self-confirm. The concern is real; the prescription is not. Decision
11's matcher only ever *offers* candidates within its date/amount
tolerance — that is what a hint is. "All outflows matched to the item"
presupposes a matcher with unbounded tolerance, and an unbounded matcher
against a $25.00 Visible bill surfaces every $25 outflow on the account
(the probe in 10e showed amount collisions are the norm, not the edge
case: $25 and $12 spends recur across merchants). Flooding the user with
candidate pairings to keep the evidence base pure converts decision 11's
one-tap attestation into exactly the transaction-digging homework Louis
forbade. What CAN be recorded — and what actually answers A's concern — is
the negative space the matcher already touches: rejected pairings (already
stored, per decision 11) and same-amount outflows the matcher considered
and did not offer. A's underlying demand, that a proposal show the FULL
confirmed record rather than the agreeing subset, I accept without
reservation (see Concessions). His mechanism for getting there, I reject.

### B→A.5 — A's pinning regime (§3.2–3.3) is three gates stacked with no
### defined interaction, and it conflicts with both other memos

For a user-set value, A simultaneously requires: (i) the evidence bar rises
by one observation (§1.1); (ii) the value is "pinned" and learning "does
not propose against it" except on "repeated direct contradiction" (§3.3);
(iii) a manual edit is "a final answer" that stops proposals for that
aspect (§2.3). These are three different rules wearing one coat. Is a
user-set shift rule with 3 agreeing informative observations and 1
contradiction proposable? §1.1+§3.3 say the bar is 3 with the contradiction
framed; §2.3 says the manual edit already answered the question forever.
A never says which governs. Meanwhile C's §5 says a proposal "may still be
generated" against a user-typed rule at +1 observation, and my §7 says a
manual shift edit demotes the learned hypothesis to Tier 0 and makes it
re-earn Tier 2 from new observations. Three members, three incompatible
manual-edit semantics. This is not a nuance; the build cannot implement all
three. (Flagged as Conflict 2. My own position is revised in Concessions,
but A's version — pinning with an undefined contradiction escape hatch —
is the least implementable of the three because "repeatedly contradict"
has no count attached to it anywhere in his memo.)

---

## Part 2 — Challenges to Member C (data model & surfaces)

### B→C.1 — C's flat "3 confirmed observations, majority holds" minimum
### (§4) is denominated in the wrong unit and fires on mixed evidence

C's data-side condition: "no proposal generates on fewer than 3 confirmed
observations for the facet it concerns, with the pattern holding in a
majority of them." Two concrete failures:

(a) **Wrong denominator for shift.** Three confirmed observations of a
monthly item can contain ZERO informative events — nominal dates on
ordinary business days, pulls on the day, nothing learned about shift —
while the count says "3." Conversely, an item with exactly 2 confirmed
observations, both informative and agreeing (nominal Saturday → pulled
Friday, twice), satisfies A's bar and my Tier 2 and is blocked by C's
flat 3 until an unrelated third payment happens to be confirmed. C's own
schema stores `shift_for` / `shift_against` — the informative counts —
and then his threshold ignores them in favor of the raw total. The
threshold must be denominated in the facet's own evidence units
(informative events for shift, intervals for cadence), or it is a number
that measures time, not knowledge.

(b) **"Majority" proposes on mixed behavior.** 2-for / 1-against is a
majority. It is also exactly the mixed-behavior case: A §4.3 (silence),
my §2 (votes must agree; a contradiction suspends proposing), and common
sense all say a merchant who pulled early twice and on-time once has not
exhibited a rule. C's majority rule would generate a shift proposal on
that record. C built the counts to make thresholds "a read-time policy,"
then stated a policy in his memo that contradicts both other members and
the feature's core safety property. If the synthesis adopts C's schema,
it must explicitly reject C's stated threshold.

### B→C.2 — C's stored profile cannot express the cadence discriminator,
### and his median is an actively misleading statistic

C's cadence facet stores `observed_interval_days` — "median of confirmed
intervals" — plus `interval_n`. My §3's inference is a *comparison*: is
the interval series stable while day-of-month walks (fixed-N cycle), or
is day-of-month stable while intervals vary 28–31 (calendar-monthly)? A
median interval answers neither question and points the wrong way on the
canonical case: a calendar-monthly item's intervals 28, 31, 30, 31 have
median 30.5 — a stored value that reads as "≈30-day cycle" for an item
that is perfectly monthly. Whoever consumes `observed_interval_days`
(the proposal generator, the report, a future maintainer) inherits a
number that misclassifies the exact case proposal 12 exists to catch.
The schema needs, at minimum, the interval series' spread AND the
day-of-month series (or its spread) — two small integers' worth of
additional state — or it should store neither and let the single Python
writer emit a classified verdict with its evidence. As specified, C's
profile stores a statistic the inference cannot use and the UI will
inevitably misuse.

There is a second, quieter defect. C computes profile statistics over a
**trailing ~13-month window** but writes the profile only at verdict time
(his §3: "computed at write time by one authoritative Python writer (the
hint-verdict path)"). A trailing window moves with the clock; the profile
row does not. An item whose last verdict was 14 months ago carries counts
whose window has silently slid past every observation that produced them
— the row asserts `shift_for=2` over a window that, read today, contains
zero observations. No write event ever triggers the recompute that would
expose this, because recompute only happens on the next verdict, which
may never come. C calls the profile "rebuildable," but his design rebuilds
it only on writes, so in the steady state it is a stale cache that every
reader treats as current. My derived-from-the-log pure function has no
such failure mode: the log is the state, evaluation is at read time, and
"as of now" is always true. C rejected derivation because of Python/Rust
parity — a real concern for *displayed predictions*, which I address by
passing computed dates as data (my §7). But parity argues for computing
the *displayed artifacts* once, not for freezing the *statistics* at
write time. C has optimized for the wrong invariant.

And the two counters disagree with each other: C's dismissal watermark
uses cumulative `confirmed_count` (never decreases), while his profile
counts are windowed (decrease as observations age out). After the window
slides, a dismissed proposal's watermark comparison ("confirmed_count has
advanced past evidence_watermark") can be satisfied by confirmations whose
evidence the profile no longer counts — a re-ask justified by a counter
whose underlying evidence has expired. A's rule (dismissal binds the
evidence SET) cannot be implemented on C's two-counter design without
reconciling this, and C does not notice the seam. (Flagged as Conflict 3.)

### B→C.3 — C's backfill queue (§7) cannot seed the evidence C most wants
### it to seed, and his cold-start arithmetic is wrong for shift

C's pitch: backfill solves cold start; without it "shift learning needs 3+
live monthly cycles — a quarter of a year." That sentence conflates the
two facets. Three live monthly cycles is the *cadence* timescale (3
intervals ≈ 4 observations ≈ 4 months — C even understates his own case).
For *shift*, 3 cycles yield an expected ~1 informative event (3 × ~2/7
weekend rate, plus rare holidays): live-only shift learning to A's/his
bar takes roughly 6–12 months, as my memo stated. C's quarter-year figure
is wrong by 2–4× for the facet where cold start actually hurts.

Worse, backfill's matching premise defeats it for cadence. C generates
backfill candidates by running the matcher over historical transfers
"against past scheduled occurrences… derivable from the existing schedule
fields." Past occurrences are computed from CURRENT config. If the user's
config is wrong in the way proposal 12 exists to fix — configured monthly,
merchant on a 30-day cycle — the historical nominal dates drift further
from the actual pulls the further back you go (by month −6, ~6 days off),
outside any sane matching tolerance. The matcher finds nothing, or finds
amount-collisions near the wrong dates. Backfill therefore seeds evidence
well exactly when config was already right (Louis's Visible/Zoho, where it
works and is worth having) and seeds almost nothing for the mis-configured
items whose correction is the feature's headline value. C presents
backfill as the cold-start solution; it is, at best, a cold-start solution
for shift on well-configured items. The synthesis should adopt it with
that scope stated, not C's.

One more: C's grouped confirm ("confirm per item-group") sits
uncomfortably against his own Risk 1, which calls a "confirm all" button
"the system assuming, with extra steps" and sets per-group confirm as
"the floor." A group of 6 backfill pairings confirmed in one tap is one
attestation covering 6 past facts the user did not individually see —
closer to confirm-all than to decision 11's one-spend-one-verdict. The
per-row reject C offers mitigates only for users who read all 6 rows,
which is the homework posture decision 11 forbids requiring. I flag this
as a genuine tension inside C's memo, not a fatal flaw: the synthesis
should decide whether group-confirm is attestation or convenience,
because C's memo claims it is both.

### B→C.4 — C's §6 quietly presupposes the union rule he never defends

C's budget-view section requires: "when a window is anchored to a
predicted date rather than the configured date, the hold state copy must
say so." Good copy rule. But it presupposes prediction-anchored windows
exist pre-acceptance — my §5, against A's §3.1. C never states a position
on the central question of this round (do predictions move windows before
acceptance?) while designing surfaces that assume the answer is yes. If
the synthesis adopts A, C's copy rule is dead text; if it adopts the union
rule, C owes us the data-side account of it (what does the profile store
about a union-anchored window for the audit log to explain it later?).
Either way, C's memo is incomplete on the round's main event, and the
synthesis should not mistake his surface design for agreement with me —
or with A.

---

## Part 3 — Unresolved conflicts flagged for the synthesis

1. **Pre-acceptance window anchoring (the central conflict).** A:
   display-only, config governs completely (§3.1). B: union rule — widen
   only, never narrow, extinguished by rejection (§5). C: silent, but his
   §6 copy presupposes prediction-anchored windows. Louis's proposal text
   ("windows should wrap the PREDICTED actual pull date") supports B's
   reading; decisions 10/11's no-action-on-inference rule is A's. This
   needs a decision, not an average.
2. **Manual-edit semantics.** A: pin + raised bar + edit-is-final-answer
   (three overlapping rules). B (revised, see below): manual shift edit
   demotes the learned hypothesis; provenance determines the bar. C:
   facets stale-mark; proposals may still generate at +1. Pick one.
3. **Evidence accounting.** A: dismissal binds the evidence set. B: counts
   of informative events/intervals, anti-nag = 2 new agreeing
   observations. C: cumulative watermark vs. windowed profile counts —
   internally inconsistent (B→C.2). The dismissal/no-re-ask mechanism
   cannot be specified until one accounting model wins.
4. **Decay model.** B: explicit contradiction handling, no time decay at
   n≈3. C: trailing 13-month statistical window. A: silent on mechanism,
   requires re-questioning on contradiction (§4.2). B and C cannot both
   be implemented; note C's window also interacts badly with his own
   watermark (Conflict 3).
5. **Evidence thresholds.** Shift: A 2-and-0, B 2 agreeing (3 =
   settled-grade), C flat-3-and-majority. Cadence: A 3 intervals
   (de-shifting unspecified), B 3 de-shifted intervals + ≥1-day material
   difference, C subsumed under flat-3. The numbers are close enough to
   reconcile EXCEPT C's flat-3/majority, which should be rejected
   outright (B→C.1).

---

## Part 4 — Concessions: where A and C force revisions to MY position

**Concession 1 (to A §3.2, reinforced by C §5): provenance must be a
first-class stored property of the learned/config value, not an audit-log
footnote. My §7 framing is revised.** I wrote that an accepted proposal
"writes into config through the same path as a manual edit" and treated
the audit trail as the record of its origin. A is right that this is
insufficient, and my own memo proves it: my §7 rule — a manual edit of the
shift rule demotes the learned hypothesis to Tier 0 — requires the system,
at evaluation time, to distinguish a shift value the user typed from one
the user accepted from a proposal from one that is still the untouched
default. Three provenances, three different evidence bars (A §1.1's
asymmetry, which I accept), and the audit log cannot answer "what is this
value's provenance?" as a cheap read-time lookup on every window
evaluation. **Revision: the shift rule (and any future learnable field)
carries a stored provenance tag — user-set / default / learned-accepted —
written by whichever writer last set the value, displayed on the item per
A §3.2.** "One field, two writers" becomes "one field, two writers, one
provenance tag." This also strengthens my demote rule: a manual edit sets
provenance=user-set AND demotes the hypothesis; an accepted proposal sets
provenance=learned-accepted and does NOT demote (the evidence stands; the
value is re-questionable per A §4.2, which I also accept).

**Concession 2 (to C §2): my observation record must snapshot the raw
outflow timestamp, not only the normalized local date.** My §1 stored
`actual_date` normalized to America/Los_Angeles at write time and an
`outflow_id` join. C's snapshot argument — transfer sync upserts rows in
place when Coinbase corrects them — applies to my design too: if a
transfer's `occurred_at` is corrected after confirmation, my stored date
and the joined row diverge with no record of what the user saw, and worse,
my normalization discards the raw UTC instant, so a later dispute about
whether the timezone handling manufactured a shift (my own §1 "cheapest
bug") cannot be re-adjudicated from the record. **Revision: the
observation stores the raw `occurred_at` timestamp snapshot AND the
normalized local date; normalization is re-derivable, the raw value is
the evidence.** C is right on the general doctrine: snapshots are the
evidence, the FK is traceability.

**Concession 3 (to A §4.4 and C §1.3): my memo's "merchant rule"
language overclaims what the evidence is about.** I framed hypotheses as
rules about merchant behavior throughout ("this merchant pulls the prior
business day"). A and C converge on the correction from different sides:
the observation is of money moving on a rail (posting lag included), and
the unit of learning is the item, not a merchant (no merchant string
exists in our data — 10d/10e). **Revision: hypotheses, proposal copy, and
my §6 series labels are restated in observation language — "this item's
payments landed the prior business day the last 2 times the date fell on
a weekend."** This is not cosmetic: under merchant language, two items at
the same merchant with different observed patterns look like a system
contradiction; under item language they are just two facts. My §6
two-series separation (cardspend vs. withdrawal evidence) stands
unchanged and is, if anything, easier to state honestly in the revised
language.

**Not conceded.** A's display-only rule (B→A.1, B→A.2), C's flat-3/
majority threshold (B→C.1), C's median-interval facet and write-time
profile staleness (B→C.2), and C's backfill scope claim (B→C.3) stand as
challenges above. My union rule, informative-event denominators,
de-shift-before-cadence, contradiction-over-decay, and the two-series
separation are unchanged.

---

*Member B — engine/prediction lens, adversarial round. Design only; no
code changed. Challenges are stated against the memos as written; where
the memos were right against me, the revision is recorded in Part 4
rather than defended around.*
