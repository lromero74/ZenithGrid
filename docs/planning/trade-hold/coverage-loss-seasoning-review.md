# Committee Review — Decision 19 / 19b: Symmetric Seasoning as a Coverage Basis

*Design judgment only; no code changed. Evaluates Louis's proposal
(decision 19, refined by 19b) against decisions 14, 15, 15b, 15c,
15d, 18, the three member memos on coverage loss, both adversarial
reviews, and the simulation verdicts (S8 runs separately; nothing
here depends on its numbers, and where S8 could overturn a judgment
below, that is said).*

## Verdict up front

**Adopt with named modifications.** Symmetric seasoning, keyed per
19b to each item's own billing period, is a real mechanism and it
supplies the one part of decision 18 the rest of the package most
conspicuously lacks — 18(iv)'s indicated-vs-drawable distinction —
in a form that generalizes. It partly serves 18(i) and 18(iii). It
does **not** supply 18(ii)'s gains-vs-principal segmentation, and
it does **not** substitute for the projection-formula fix, the flow
segmentation the simulations' closing section specifies, or Member
B's payment-adjusted evaluation. It can stand alongside decision 15
only under a three-basis architecture stated precisely in §3; under
that architecture the two decisions stop competing because they
govern different questions. One question genuinely needs Louis's
ruling (§6) — whether decision 15(ii)'s "stops treating it as
covered" binds the planning verdict or only the status of record.

---

## 1. What seasoning is, mechanically (19 + 19b)

A flow — deposit, gain, withdrawal, payment — counts toward an
item's coverage basis only once it is older than that item's own
billing period (19b: configured cadence governs; a learned cadence
counts only once accepted into config, per decision 12's standing
config-governs rule — 19b itself records this, and this review
confirms it is the only reading consistent with 12's provenance
doctrine).

The clean operational form: **item *i*'s seasoned balance at time
*t* is the account balance as of (*t* − period_i)**, read from the
daily snapshot series, with seasoned projected income derived from
that vintage. Every flow younger than the item's period is excluded
in both directions — additions not yet counted (Louis's "prove
they've contributed"), withdrawals not yet counted (the symmetric
half). One list therefore mixes horizons by design: a biweekly item
is judged on the balance of two weeks ago while a monthly item on
the same list is judged on the balance of a month ago. That is not
an inconsistency to apologize for; it is 19b's stated intent — each
item's basis matures exactly when its next debit comes due.

Two prerequisites this formulation exposes, both already owed on
other grounds:

- **The daily balance series must become immutable.** The
  simulations found snapshot rows overwritten in place
  (`account_snapshot_service.py:194`), which makes "the balance as
  of *t* − period_i" unreproducible after the fact — the same
  defect that already makes Friday-morning reports irreproducible
  (S7 verdict iv; sims closing §3). Seasoning cannot be built on a
  series that rewrites its own past. Append-only per-(account,
  date) balance rows are a hard predecessor, not a nice-to-have.
- **Per-item input vintages.** Member C's detector (§3) runs one
  canonical input set per evaluation. Under 19b there is no single
  input set: each item's seasoned inputs come from a different
  vintage date. The state table must record the vintage *per item*
  (§5 below), or the adversarial-engine review's one-basis warning
  (§10 of that review) multiplies by the number of distinct periods
  on the list.

---

## 2. The decision-18 mapping

The engine adversarial review (§§11–14) established that decision
18 has no representation in the package: no scheduled-withdrawal
input, no gains segment, no trend object, no seasoning state. Does
decision 19 supply the missing pieces?

### 18(i) — accurate recording, scheduled withdrawals, no outlandish balance-driven projections: **PARTLY**

What seasoning supplies: damping. The Grid-B pathology
(`daily_rate = (profit/30) / balance`, `report_data_service.py:78`)
inverts because the projection is re-derived from *today's*
balance every run — a payment lowers the denominator and "income"
rises (S7: a 781,256% derived return). Deriving the projection from
a one-period-old vintage does not remove the inversion, but it
removes its trigger frequency: the balance that feeds the formula
changes only as aged flows mature, so a single payment, deposit, or
bad day can no longer swing the projection at all, and the swings
that remain arrive one period late and one flow at a time. Louis's
stated aim — no negative surprises from balance motion — is
substantially served.

What seasoning does not supply:

- **The formula fix.** A seasoned vintage run through the same
  balance-derived formula is the same disease on a slower clock.
  18(i) says projections key off earnings and scheduled flows, not
  off a balance snapshot's side effects. That is a change to the
  callers' derivation, independent of seasoning, and still owed.
- **Scheduled-withdrawal netting.** Seasoning is backward-looking
  aging; 18(i)'s scheduled-withdrawal clause is forward-looking —
  known upcoming debits netted against the projection. The two are
  complements, not substitutes. (19b narrows the practical gap for
  the item's *own* debit: its seasoned basis matures at that debit,
  so the item is never judged on money that arrived too late to be
  seasoned for it. But other items' scheduled debits are not netted
  against this item's projection by anything in decision 19.)

### 18(ii) — gains-funded covered spending is not erosion: **NOT AT ALL as a mechanism; a blunt approximation of one consequence, at a price**

Seasoning ages dollars; it does not attribute them. A rent payment
made after a winning month and the identical payment made after a
losing month season identically, yet 18(ii) rules the first is the
system working and the second is erosion. Nothing in decision 19
creates the realized-gains ledger (gains accumulated vs. gains
spent) that segmentation requires, and Member C's `basis` enum
remains what the engine review said it is: which waterfall pool an
item was charged against, not the provenance of the dollars.

The honest nuance: withdrawal-side seasoning *behaves like*
18(ii) for one interval. A covered payment, being a withdrawal,
does not erode the other items' seasoned coverage during its
seasoning period — which is the outcome 15b/18(ii) want for that
payment. But it achieves this by sheltering *every* withdrawal for
a period, including genuine erosion, and it attributes nothing.
Member B's payment-adjusted evaluation already achieves the
15b outcome exactly — by attribution, with no lag, and with the
ambiguous-outflow discipline (an outflow that matches nothing
adjusts nothing). Seasoning must therefore ship **alongside** the
adjusted run, never instead of it; where the two overlap, the
adjusted run is the precise instrument and seasoning is the damper
on what remains.

### 18(iii) — insufficiency is a trend over a month or two: **PARTLY**

Seasoning is a persistence gate: a single snapshot, a single bad
day, a single volatile vintage can no longer declare an item
uncovered on the seasoned basis — the drawdown must still be there
when the item's period matures. That is the *shape* of 18(iii)'s
objection to single-snapshot verdicts, and it is real.

But a persistence gate is not a trend judgment. 18(iii) compares
**earnings against expenses** over one to two months; seasoning
compares **balance then against balance now**. The two diverge in
both directions: a user spending down a windfall on covered bills
has a persistently lower balance and adequate earnings — seasoning
eventually calls items uncovered that 18(iii) (with 18(ii)) says
are fine; a user whose earnings have failed but who is spending
principal slowly keeps a seasoned balance that looks acceptable
while the trend verdict should already have spoken. There is also
a timescale mismatch under 19b: the trend floor in 18(iii) is a
month or two, but a biweekly item's seasoning horizon is two
weeks — *shorter* than the minimum window 18(iii) allows for an
insufficiency verdict. Seasoning therefore cannot be the trend
mechanism. The rolling earnings-vs-covered-expenses state the
engine review found missing (§13 of that review) is still owed as
its own object; seasoning reduces how often the question is asked,
it does not answer it.

### 18(iv) — new-expense seasoning (indicated vs. drawable): **WHOLLY, with one correction**

This is the part decision 19 genuinely supplies. 18(iv) needs two
states and a clock: coverage *indicated* by last month's gains,
becoming *drawable* only once support has actually arrived.
Decision 19's addition-side lag, keyed by 19b to the new item's own
billing period, is exactly that clock, generalized from "new
expenses" to "new support." An item added today whose coverage
rests on recent gains shows indicated coverage immediately and
drawable coverage one of its own periods later — which is also,
not coincidentally, the first moment its own debit could come due.
18(iv)'s "about a month" and 19b's "the item's period" coincide
for monthly items, and 19b's form is the better generalization.

The correction: 18(iv) keys the wait to an **event** — the gains
landing in the account and raising the balance. Decision 19 keys
it to **aging** — time since the flow. A deposit of principal (or
borrowed money) seasons identically to landed trading gains under
19, and nothing in 19 can tell them apart (the same missing ledger
as 18(ii)). The committee's judgment: aging is the implementable
proxy, and the difference is acceptable *for the seasoning
purpose* — what the user is promised is "this support has been in
the account, untouched by the coverage math, for a full cycle of
this bill," which aging states truthfully. But the record should
not claim 19 implements 18(iv)'s event semantics; it implements
its protective effect by a different, blunter instrument.

**Mapping summary:** (i) partly — damping yes, formula fix and
scheduled-withdrawal netting still owed. (ii) not at all as
segmentation — a time-based approximation of one consequence, with
false shelter as its price. (iii) partly — a persistence gate, not
the trend verdict, and per-item horizons can be shorter than
18(iii)'s floor. (iv) wholly in effect — indicated/drawable with a
per-item clock; aging substituted for the landing event.

---

## 3. Decision 19 vs. decision 15: both stand, on three bases

Decision 15's non-negotiables: warned (i), automatic de-coverage
when the math fails (ii), notified with cause and items named
(iii), never silent (iv). Decision 19's withdrawal side, read
flatly, says a withdrawal does not count for a period — which is
(ii) delayed by exactly the lag 15 exists to forbid. The conflict
is real only if "coverage" names one number. It names three, and
the architecture that lets both stand assigns seasoning to exactly
one of them:

1. **The live basis — safety. Unseasoned, always.** The trader's
   budget path, the hold subtraction, Member B's clamp
   (`min(H, free)`, `free` floored at 0, the `_shared.py` fallback
   closed) all read real funds. Seasoning never touches this basis;
   decision 19's own recorded tension (ii) already concedes the
   line, and this review makes it absolute: no code that sizes,
   clamps, or gates a trade may read a seasoned figure.

2. **The event basis — decision 15's home. Unseasoned.** Detection,
   cause classification (Member C §4), the audit events, and the
   notification all fire on real observed outflows at sync latency,
   exactly as the package already designs them. The user is told,
   with the cause named, when the withdrawal is seen — not a period
   later. The item's **status of record** flips on this basis:
   nothing is left standing on stale math, and nothing waits. What
   the notice says is specified in §4 below.

3. **The planning basis — report verdicts and hold engagement.
   Seasoned.** The coverage figure the report prints as the item's
   standing, and the covered test at window open (§4), are computed
   on the item's seasoned inputs. This is the basis whose volatility
   produced every false flip in the simulations (S2, S3, S7), and
   it is the basis Louis's proposal is actually about: "additions
   and withdrawals need time to affect things."

Under this split, 15(ii) is honored in the only sense that ever
had operational content: the system never *conceals* a loss and
never leaves a display claiming coverage the current math denies —
the status of record flips at detection and the flip is pushed.
What seasoning changes is which math the *planning* verdict uses,
and that basis is disclosed wherever it prints ("coverage on
seasoned figures — deposits and withdrawals count after one
billing period"). A disclosed, deliberate basis is not stale math;
staleness is a basis you didn't choose pretending to be current.

If that reading is rejected — if 15(ii) binds the planning verdict
too — then the two decisions cannot both stand, and **decision 19
yields on the withdrawal side**: 15 is a settled requirement with
four non-negotiables; 19 is an exploratory proposal Louis sent to
be tested. Addition-side seasoning would survive intact (it
conflicts with nothing in 15), and withdrawal-side damping would
fall back to the instruments the package already has: B's adjusted
run, the thin-margin hysteresis, and Member A's two-evaluation
confirmation gate (15c). That fallback is strictly worse on
Louis's stated aim — it damps payment artifacts precisely but
leaves diffuse drawdowns (trading losses, cardspend erosion)
flipping planning coverage at snapshot speed — which is why the
committee recommends the three-basis reading and puts the choice
to Louis as the one ruling question (§6).

**The shock break (committee recommendation, not a ruling ask).**
Seasoning is a rule for ordinary flows. An interval whose outflows
take an armed item's *unseasoned* coverage to zero, or take free
balance below the sum of engaged holds, is decision 15's emergency
case, and for the affected items the seasoned basis collapses to
the live basis immediately — the loss counts now, in the planning
verdict as well as the record. The natural scale for the trigger
is the item's own covered amount (mirroring B's thin-margin
hysteresis, which already sizes significance by the largest
matched payment): seasoning shelters a flow smaller than what the
item needs; it does not shelter the flow that takes the item's
coverage outright. Without this break, a user could empty the
account and watch the report print "covered" for up to a month —
the single worst negative surprise available in this design
space, and the one Louis's whole line of questioning exists to
prevent.

---

## 4. Interaction with the settled trade-hold design (decisions 1–12-R)

**Window open reads the seasoned basis.** The engagement test —
"covered at window open" (round 1; A §4; C §8) — must use the same
figure the report calls covered, or the app will print one verdict
and act on another. Concretely: an item is eligible to engage if it
is covered on its seasoned basis at window open, with Member B's
payment-adjusted evaluation applied on top (attribution first,
aging second — the adjusted run removes the settled occurrence
from the run regardless of seasoning, because a paid bill is a
fact, not a flow awaiting maturity).

What each choice would have broken:

- **Seasoned at window open (recommended):** decisions 1–12-R
  survive structurally. The strain lands where the design already
  has muscle: an item can engage while its unseasoned funds are
  short (money left inside the seasoning period), so
  `hold_underfunded` events become a normal, expected occurrence
  rather than an anomaly — B's mid-window rule (snapshot frozen,
  `min(H, free)`, automatic re-bind if funds return inside the
  window, never release early on underfunding) absorbs exactly
  this, unchanged. Decision 1's DCA gating will sometimes gate for
  a bill whose unseasoned funds are short; priced under Louis's
  asymmetry (a missed DCA is minor, an arrears is the expensive
  surprise), that is the cheap direction, and the event-basis
  notice has already told the user the position. Decision 2's
  held portion is the *seasoned* covered portion — stable across
  the window by construction, which is what a snapshot at window
  open wants to be.
- **Live at window open (rejected):** every 15b artifact re-enters
  through the hold path at the worst possible moment. A covered
  payment yesterday flips the item unseasoned-uncovered; today's
  window open then skips the hold for the *next* occurrence even
  though the item's seasoned coverage never moved — a false
  non-engagement, invisible unless the user goes looking, and a
  direct violation of 15b where it matters most. Decision 2's
  partial portion would whipsaw between window opens, and 12-R's
  window geometry (calendar-true spans, cluster extension) would
  be guarding holds whose engagement is a coin flip on snapshot
  timing.

**What seasoning does not touch in 1–12-R:** release paths never
read coverage — fixed window end, settlement per 12-R(d) as
narrowed by the exact-signature band, manual release — so the
band's five conditions are unaffected (they key off confirmed
occurrences, expected pull dates, and unique pairing, none of
which is a coverage figure). One amendment to record: Member A's
§4 sentence "the flip applies to the NEXT occurrence's window-open
test" now reads — an *event-basis* flip binds the next window open
only through the seasoned basis; the flip's immediate effects are
the notice, the record, and (via the live basis) the clamp, not
the engagement test.

**Per-item periods and the notification story (19b's mixed
picture).** The shorter lags are *easier* to defend, not harder: a
biweekly item's withdrawal-side lag is two weeks, and crucially
the lag is bounded by the item's own next debit — the question
"was that withdrawal fatal to this bill" resolves at the debit
itself, on real money, no later than the user would find out the
hard way. The monthly item's month of lag is the same shape at a
longer scale, and it is the honest maximum: seasoning never
outlasts one cycle of the bill it protects. What the mixed
picture *does* complicate is copy. One withdrawal lands inside
several items' seasoning windows at once, with different maturity
dates per item; a notice that says only "these items are no
longer covered" would be wrong on every date that matters.
Member C's grouped presentation (one cause, items grouped under
it) absorbs this if — and only if — each item's line carries its
own effective date: "counts against Visible from Jan 2; against
Rent from Feb 1." That is a copy requirement, recorded here so
the build cannot flatten it. The detector cost is likewise real
but bounded: evaluations become per-item input sets (§1), which
the state extensions in §5 are designed to make auditable rather
than implicit.

---

## 5. State model: extend Member C's table; add one series and one aggregate

C's `reporting.expense_coverage_state` survives as the record
(both adversarial reviews concur). Seasoning extends it; it does
not replace it. Minimal additions:

**On `expense_coverage_state` (per item, account):**

| Addition | Why |
|---|---|
| `seasoned_status`, `seasoned_covered_amount` | The planning verdict, beside the existing `status` / `covered_amount`, which become the event-basis status of record. Two statuses per row is the whole three-basis architecture made visible; any design that stores only one will blur them (A §2's warning, now with money behind it). |
| `seasoned_inputs_balance`, `seasoned_inputs_projected_income`, `seasoned_vintage_date` | The seasoned run's exact vintage — *t* − period_i — so a seasoned flip is reproducible and distinguishable from an event-basis flip on the same row. |
| `seasoning_period_days` | The period in force for this item at evaluation time (from configured cadence; changes when an accepted learned cadence lands). A cadence change restarts the item's seasoning clock — the config fingerprint already detects the change; the vintage must be computed under the cadence in force, never retroactively under the new one. |
| `drawable` (bool) + `seasoning_completes_at` (date, nullable) | 18(iv)/19's indicated-vs-drawable distinction, needed for new items and new support: `drawable` false while the support indicating this item's coverage is younger than its period; `seasoning_completes_at` is when it matures. Null once mature. |

**New series (prerequisite, §1):** the daily balance snapshots
become append-only per (account_id, date) — whether by fixing the
existing snapshot writer's in-place overwrite or by a
detector-written `account_balance_daily` series is a build choice;
the requirement is that the balance as of any past date is
retrievable and never rewritten.

**Events:** no new event family. `coverage_lost` /
`coverage_regained` payloads gain a `basis` field
(`event` | `seasoned`); both crossings are recorded, push rules
key off the event basis (decision 15), report/hold verdicts key
off the seasoned basis, and the shock break (§3) is recorded as an
event-basis crossing with `proximate_cause = 'seasoning_collapse'`
so the audit shows why a seasoned verdict moved early.

**Explicitly NOT supplied by this design** (so the synthesis does
not mistake seasoning for them): the realized-gains ledger
(18(ii)), the rolling trend aggregate — one row per account per
month carrying realized gains, covered outflows, and net, the
minimum object an 18(iii) verdict could be computed from
(18(iii)), and the projection-formula change (18(i)). Each is a
separate, named build item; seasoning neither provides nor
blocks any of them.

---

## 6. Verdict and the one ruling question

**Adopt decision 19/19b with these modifications:**

1. Seasoning binds the **planning basis only** — report verdicts,
   the window-open engagement test, indicated/drawable. It never
   touches the live basis (trader clamp, hold subtraction) and
   never delays detection, classification, notification, or the
   audit record (event basis).
2. Per-item periods per 19b; configured cadence governs; learned
   cadence only once accepted; a cadence change restarts that
   item's seasoning clock.
3. The shock break: outflows that zero an armed item's unseasoned
   coverage, or drop free balance below engaged holds, collapse
   the affected items' seasoned basis to live immediately.
4. Seasoning ships **with** B's payment-adjusted evaluation and
   the immutable-vintage fix as predecessors, not as replacements
   for them — and not as a substitute for the 18(i) formula fix,
   the 18(ii) gains ledger, or the 18(iii) trend object, which
   remain separate owed items.
5. Every surface that prints a seasoned verdict discloses the
   basis and, on a flip notice, each item's own effective date.

**The one question for Louis:** Decision 15(ii) says that when
the math no longer supports covered, the system "automatically
stops treating the item as covered." Under the recommended
architecture the system stops *claiming* coverage the moment a
loss is detected — status of record, notice, audit, all immediate
— while the *planning* verdict (what the report projects and what
window open tests) moves to the seasoned basis, so an item can
read "covered (seasoned)" for up to one of its own billing
periods after a withdrawal the user has already been told about.
Is that a faithful reading of your rule — the loss is never
hidden and never silent, but the projection is deliberately
lagged and labeled — or does "stops treating it as covered" bind
everywhere, in which case withdrawal-side seasoning comes out
and only the addition side ships? Everything else in this review
is committee judgment; this one is the owner's sentence, and only
the owner can say what it binds.

---

*Evidence: DECISIONS.md decisions 12 (config-governs, provenance),
12-R, 14/14b, 15 (i)–(iv), 15b, 15c, 15d, 18 (i)–(iv), 19 + 19b;
coverage-loss-member-a.md §§2, 4; coverage-loss-member-b.md §§1.3,
3.3, 5.2, 6; coverage-loss-member-c.md §§2–4, 8;
coverage-loss-adversarial-engine.md §§1, 5, 7, 10–14 and survivors;
coverage-loss-adversarial-user.md Challenges 1–2 and rulings list;
coverage-simulations.md S2, S3, S5b, S7 (verdicts i–iv, overall),
closing segmentation §§1–5.*
