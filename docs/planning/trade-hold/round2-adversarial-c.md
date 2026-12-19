# Trade Hold Committee — Round 2, ADVERSARIAL Memo, Member C (Data Model & Surfaces)

**Mandate:** attack Members A and B where they are weak, wrong, internally
inconsistent, unimplementable against the real schema, or in conflict with
decisions 4, 8, 9, 10, 11, 11b. State where their memos force revisions to my
own position. No consensus-softening; unresolved conflicts are flagged for
the synthesis.

**Code re-checked for this round:** grep confirms **zero** occurrences of
`holiday` / `business_day` in `backend/app` and `backend-rs/src` (B's "no
calendar exists" claim stands); `expense_schedule.py` has `_get_upcoming_items`,
`_next_biweekly_date`, `_next_every_n_days_date`, and **no** `next_occurrence`
anywhere in either stack (B's claim stands); `ExpenseItem` carries `goal_id`
only, no `account_id` (both memos' shared premise stands). What follows is
what does not stand.

---

## 1. Challenges to Member B (engine)

### B-1. The union rule is arithmetically empty for shift, and a perpetual capital tax for everything else

B §5's "non-negotiable" union rule widens hold windows around unaccepted
predictions so a predicted pull "cannot fall outside the window." Run the
numbers against B's own hypothesis space (§2: prior business day / on the
day / next business day) and decision 3's window (±3 business days):

- A shift, when it happens at all, displaces the pull by **exactly one
  business day** in business-day terms. Nominal Saturday → prior business
  day is Friday (1 bd); nominal on a Monday holiday → prior is Friday
  (1 bd); nominal Saturday with Friday a bank-observed holiday → prior is
  Thursday, still exactly 1 bd, because business-day counting steps over
  the holiday. There is no member of B's 3-element hypothesis space that
  displaces a pull by 2 or more business days.
- The config window therefore already contains **every** pull date any
  shift hypothesis can produce, with 2 business days to spare on each side.
  For shift learning, the union rule adds zero coverage. Its entire effect
  is extra idle days: for a Tier-1 monthly item with a predicted prior-day
  shift, the union starts the hold 1 business day earlier **every cycle,
  indefinitely** — Tier 1 persists until Tier 2's extra condition (an
  upcoming occurrence within ~60 days whose date changes) fires, and under
  A's §2.3, which B does not dispute, a user may leave a proposal
  unanswered forever at no cost to themselves. B has designed a permanent
  capital levy collected on an inference the user never endorsed.
- B §9's catastrophe — "a learned window misses a real pull that the dumb
  window would have caught" — defends against a design nobody proposed.
  A window misses a pull only if the window is *moved* (anchored solely to
  a wrong prediction). B's own construction never moves it; A's never moves
  it pre-acceptance; mine never moves it. The only path to B's catastrophe
  is an *accepted* proposal that turns out wrong — and then the window
  behaves exactly as a wrong manual config behaves today under decision 4,
  whose default is itself a guess. That risk is real, but it is A's
  autopilot-accept risk (§4.1), governed by evidence bars and reversibility
  — not a window-mechanics risk, and the union rule does nothing against
  it, because after acceptance B's union "collapses" (§5) and the wrong
  rule anchors alone.
- Cadence is the only case where a pull can genuinely walk out of the
  config window, and there B's own timescales defeat the urgency: drift is
  ~5–6 days per *year* (A §1.3), the window absorbs ~3 business days of it,
  and B's Tier-2 bar (3 consistent intervals) is reachable at ~4 months —
  before escape in the typical case. The union rule is a hard condition
  priced for a fire that the existing window already contains.

And the union rule conflicts with settled law, not just arithmetic:
decision 11b states the boundary in terms — tolerance "widens what gets
OFFERED as a hint, never what gets ASSUMED." A widened hold is not an
offer; it is the system acting on inference, gating real trades (decision
1) for longer, on the strength of a hypothesis the user has not seen, let
alone answered. Decision 9's audit question — "why didn't my bot trade on
the 12th?" — acquires the answer A §3.1 warned about: "because we
predicted, and we hadn't asked you yet." B §5 calls rejection "a silent
override wearing a prediction's clothes"; the union rule is the same
override worn *before* the user has spoken at all.

### B-2. §7's demotion rule is unimplementable as written, and §8 contradicts §4

Two internal failures in B's mechanics:

- **The demotion trigger cannot see its own writes.** §7: acceptance writes
  the shift field "through the same path as a manual edit," *and* "if the
  user manually edits the shift rule itself, standing learned hypotheses
  for shift are demoted to Tier 0." If the write path is literally the
  same, the demotion logic cannot distinguish a proposal-acceptance write
  from a manual edit — so the system demotes to Tier 0 the very hypothesis
  the user just accepted, at the moment of acceptance, and thereafter
  cannot tell whether the config value it is reading is user intent or a
  ratified inference. That distinction is exactly A's provenance condition
  (§3.2) and my §5 provenance column. B's engine silently depends on
  provenance machinery B never specifies; without it, §7 is not a design,
  it is a wish. (With it, B has adopted A's condition 5 — B should say so.)
- **§8's regime-change arithmetic contradicts §4's tiers.** §4: Tier 1 is
  ≥2 agreeing observations; Tier 2 is ≥2 agreeing *plus* an upcoming
  occurrence the rule changes. §8: two consecutive contradictions "count
  as its first 2 agreeing ones — a genuine regime change can thus reach
  Tier 1 immediately and Tier 2 on the next agreeing observation." If the
  two contradictions count as two agreeing observations, the Tier-2
  *count* is already met at the second contradiction; §8's staged story
  (Tier 1 now, Tier 2 after one more) is false under §4's definitions.
  Either contradictions count as evidence (Tier 2 immediately, subject to
  the occurrence condition) or they don't (new hypothesis starts at 0,
  not Tier 1). B asserts both, one section apart.

### B-3. §2's "noise cannot corrupt" claim is defeated by B's own posting-lag observation

§2 promises that the explainability filter makes learning corruption-proof:
an actual date no calendar rule predicts "casts no vote." But §2 and §6
also establish that the cardspend timestamp is a **posting** date that "can
lag the merchant's pull by a day on weekends." Posting lag is not random
noise; it is systematic and calendar-correlated — it fires precisely on
weekends, the exact condition class shift learning studies. A merchant who
pulls on the nominal Saturday itself, whose card posts Monday, produces an
observation that the next-business-day rule predicts *exactly*: it passes
the explainability filter and votes, confidently and wrongly, for
"next business day." The feed carries one timestamp (decision 10e: eight
fields, no pull/posting distinction), so no filter implementable on this
data can separate the merchant's act from the rail's echo. B will
systematically learn "next business day" for on-the-day merchants with
Monday posting — which, per A §4.4, may still anchor holds correctly
(money is actually gone Monday; decision 6 cares about account exit), but
it falsifies §2's framing twice over: the learner is learning the rail,
not the merchant (§6's clean separation claims cardspend "records the
*merchant's* behavior" — it records the posting pipeline's), and noise of
the most common kind *can* corrupt the merchant-rule inference while
passing every gate B built. Compounding it, §8 never restates the
explainability gate for contradictions: two consecutive Monday postings
of Saturday pulls read as "2 consecutive contradictions pointing the same
new way" and **retire a correct on-the-day hypothesis** in favor of the
posting artifact. B's crude contradiction rule plus B's own noise source
equals a mechanism for unlearning true rules on schedule.

### B-4. Cadence inference has an unstated circular dependency and an unhandled clamped-monthly case

- **Circularity.** §3 requires de-shifting actual dates through "the
  standing shift hypothesis" before measuring intervals. On B's own
  timescales (§9: a shift rule needs ~6–12 months to earn a proposal;
  Tier 1 needs 2 informative observations), cadence inference — which
  needs only 4 observations, ~4 months — must run for months *before* any
  learned shift hypothesis exists. What de-shifts in the meantime? The
  only candidate is config's shift rule: decision 4's default, a recorded
  guess. If the merchant actually pulls prior-day and the default says
  next-day, every weekend-adjacent pull is de-shifted to a nominal date
  ~2 business days off its true one, injecting exactly the interval jitter
  §3 says de-shifting exists to remove — jitter that correlates with
  month length and can convict or acquit a cadence on artifact. §3's
  "shift learning is robust first; cadence consumes its output" is a
  ordering the calendar does not permit: cadence evidence accrues *faster*
  than shift evidence. B never specifies the interim de-shift source or
  bounds the error.
- **Clamped monthly breaks the discriminator.** §3's test is "whichever
  series has ~zero variance": day-of-month for calendar-monthly, interval
  for fixed-cycle. For a monthly item with `due_day` 31 (or −1, last
  day — both in the schema as read), the de-shifted day-of-month series
  runs 31, 28, 31, 30… and the interval series runs 31, 28, 31, 30… —
  **neither** is stable, so B's discriminator returns no answer for a
  perfectly ordinary item, and B specifies no third outcome. A §4.4 saw
  this and required the day-of-month *migration* signature for month-end
  items; B §1 even notes the code's month-end clamping, then §3 forgets
  it. Relatedly, §3 lists semi-monthly among the cadence hypotheses and
  provides no test that can identify it (intervals alternate ~13–18 days;
  day-of-month takes two values; neither series is constant). A
  hypothesis space with members the discriminator cannot select is
  decoration.

### B-5. B's observation record cannot recompute what B claims it can, and stores a lossy date on an invented timezone

- §1's observation stores `nominal_date` and `actual_amount` but **no
  expected amount**. Decision 11b's amount ratchet — which §8 waves at
  ("amounts already have their rule in 11b") — is a comparison of
  expected vs. actual at hint time. B's log cannot recompute the amount
  facet, so B's headline claim ("learned state… can be recomputed from
  the log at any time") fails for one of the three facets on day one.
  My §2 stores `expected_amount` and amount snapshots for exactly this
  reason.
- §1 normalizes `actual_date` to "the account's timezone
  (America/Los_Angeles)" **at write time** and stores the date, not the
  instant. Two problems. First, nothing in the schema gives an account a
  timezone — `ExpenseItem` and the goal carry none; the parenthetical is
  Louis's home timezone promoted to a schema fact. The user is a trucker;
  the frame that classifies a pull as "Friday vs. Saturday" for
  business-day purposes is a banking-frame convention, and B never argues
  for whose. Second, storing the derived date makes the choice
  irreversible: if the convention is ever revisited, B's log cannot be
  re-derived, because the instant was thrown away. My §2 stores the raw
  timestamp snapshot *and* the FK; normalization belongs at read time,
  where policy can change. B has baked an unargued policy into evidence —
  the one place policy must never be baked.
- Finally, §1 calls learned state "a small derived record… nothing about
  it is a state machine," while §4's anti-nag rule ("not re-offered until
  at least 2 *new* agreeing observations arrive" after a dismissal)
  requires remembering the dismissal and the observation count at
  dismissal — proposal-lifecycle state that lives nowhere in B's design.
  B's engine has gating rules and no data model for them. (My §4's
  proposals table and `evidence_watermark` exist precisely to hold this
  state; B is welcome to it, but then "pure function of the log" is no
  longer the architecture — there is a queue with memory, and it needs a
  table.)

### B-6. The withdrawal series is largely unobservable under the matcher B inherits

§6 builds a second evidence series — withdrawal observations teaching
Louis's transfer habits — and predicts "most bank-paid items will have
only the withdrawal series." But observations are born only from decision
11 hints, and decision 11's matcher offers a hint when an outflow matches
**the item's amount** on or near the scheduled date. Bank-paid bills under
decision 6 are typically covered by a *lump* withdrawal spanning several
bills (the user moves a paycheck-sized sum, then pays rent, utilities,
and insurance from the bank). A lump matches no item's amount, so no hint
fires, no verdict exists, and the withdrawal series for those items is
empty — not sparse, empty, by construction of the settled matcher. B's
series exists only for the minority habit of withdrawing exactly one
bill's amount per transfer. §6's prediction of account-exit dates for
bank-paid items therefore rests on evidence the system, as decided, will
mostly never collect. If Louis wants that series, the matcher needs a
different offer rule for withdrawals (date-proximity plus user allocation
of a lump across items) — which is homework-shaped and collides with
decision 11's governing principle. B should either scope §6 to
single-bill withdrawals or flag the matcher change as a Louis decision;
presenting the series as a going concern overstates the design.

---

## 2. Challenges to Member A (principles)

### A-1. §1.3's materiality bar, read literally, abolishes the shift proposal §1.1 just authorized

§1.3 argues a one-day shift "is already inside that tolerance" of the
±3-business-day window, and sets the bar: no proposal "whose acceptance
changes nothing material." §1.1 then sets an evidence bar for shift
proposals and §4.3 uses the *same* absorption argument to justify silence
on mixed behavior. A cannot have absorption do both jobs. If being inside
the window makes a pattern immaterial, consistent shift patterns are as
immaterial as mixed ones — both are covered — and decision 12's headline
example ("this merchant actually pulls the business day before when the
date lands on a weekend — adjust this item?") should never be shown. If
consistent patterns *are* worth proposing despite coverage, the
materiality bar must rest on something other than coverage. There is a
real something, and A's memo never names it: **the anchor sets the
release and the gate, not just the coverage.** Decision 10 releases at
fixed window *end*; decision 1 gates DCA from window *start*. A
systematically late anchor (nominal date, merchant pulls prior-day)
releases funds ~4 business days after the money actually left, every
cycle — idle capital on a schedule, which is the precise harm Louis's
windowed design (his Dec 18 steer, and decision 12's "windows should wrap
the PREDICTED actual pull date") exists to prevent. Shift proposals
matter because anchors compound small errors forever, not because
coverage fails. A's conditions should be amended: strike the absorption
rationale from §1.3 (keep the compounding-drift rationale, which is
sound) before it is quoted back at the first shift proposal as a reason
to suppress it.

### A-2. A's cadence evidence bar is mis-specified: individual intervals cannot be "inconsistent with monthly"

§1.1 requires, for a cadence proposal, 3 consistent intervals "with at
least 2 of them inconsistent with the configured cadence." A 30-day
interval is *not* inconsistent with a monthly cadence — monthly items
legitimately produce 30-day intervals (Sep 15 → Oct 15). Take Louis's
canonical case, a true 30-day cycle pulling Mar 15, Apr 14, May 14,
Jun 13: intervals 30, 30, 30 — every one of them individually consistent
with monthly. What convicts the monthly config is the cumulative
day-of-month walk (15 → 14 → 14 → 13), a property of the *series*, not
of any interval. A's bar, applied as written, either never fires (strict
reading: no interval is ever "inconsistent") or fires on an implementer's
private reinterpretation (loose reading: intervals "feel" wrong) — and a
bar that depends on reinterpretation is not a bar. A's own §4.4 knows
the right test (the migration signature) but confines it to month-end
items, where in fact it is the *general* cadence signal; B's stability
discriminator (§3), for all the faults in B-4 above, is closer to a
testable rule. A's §1.1 cadence clause should be rewritten in series
terms or struck in favor of the discriminator-plus-migration test.

### A-3. A's shift bar pools calendar condition classes that B correctly separates

§1.1 certifies a shift rule on "2 relevant events that shifted the same
direction, zero contradicting." It does not require the events to be the
same *kind* of non-business day. One weekend event plus one holiday event
pointing the same way satisfies A's bar — but a merchant can genuinely
run two rules: weekend due dates pulled Friday (their batch runs Friday)
and holiday due dates pulled the next business day (their offices are
closed on the holiday itself). Decision 4's field holds exactly one rule
per item, so cross-class coincidence manufactures a single rule out of
two different behaviors, and the first holiday that follows the learned
weekend rule (or vice versa) mis-anchors. B §2's requirement — same
calendar condition class, same signed offset — is the correct constraint,
and A should adopt it; as written, A's bar is weaker than B's on the
facet where A claims the higher ground of prudence. (This also interacts
with A's §1.1 provenance asymmetry: a cross-class false rule accepted
against a *user-set* value does double damage, and A's raised bar of +1
observation does not fix a class-pooling error — three pooled events are
as wrong as two.)

### A-4. A places proposals on the report surface without reckoning with what the report is — and without any staleness mechanism

§2.1 puts proposals "on the items list/editor row and the report
surfaces, in the same enrichment channel decisions 8 and 11 already use."
Three problems, in ascending order:

1. **The report is a snapshot.** Per the round-1 record, the report
   document is generated HTML for an "as of" range, displayed in a modal;
   the only live surface is the modal's chrome, which decision 8 built
   for *binary toggles* under a hard acceptance criterion — exact
   horizontal alignment with exactly one item. A proposal is a
   three-action, evidence-bearing config rewrite. Which control aligns?
   All three? A never says, and A's own §4.1 conditions (proposals must
   look different from hints, evidence inline, the accept control
   restating the consequence) cannot be satisfied by baked snapshot HTML
   at all, and are unaddressed for the chrome. A has assigned proposals
   to a surface whose constraints A's own memo makes unsatisfiable.
2. **Staleness.** A proposal rendered from a generated report invites
   acceptance against an item that may have changed since generation —
   and neither A's memo nor B's contains *any* mechanism (compare-and-swap,
   supersede-on-edit) preventing a stale proposal from being applied.
   Concrete failure, against A's own scheme: a "use prior business day"
   proposal sits pending; the user, prompted by it, manually sets *next*
   business day from their own knowledge. A's §2.3 calls the manual edit
   "also an answer" — for future proposals. The pending one, per A's
   §2.3, "sits on the row, inert, indefinitely." A week later the user
   taps its Accept idly. The system overwrites the user's deliberate
   manual setting with the older inference, and A's provenance display
   now reads "learned — accepted," a false history: the record says the
   system persuaded the user, when in fact the user overruled the system
   and the system overruled them back, silently, a week later. A's
   provenance scheme (§3.2) *records* this corruption faithfully and
   calls it transparency. My §4's compare-and-swap plus
   supersede-on-any-config-change exists precisely to make this sequence
   impossible; A needs it or something equal, and currently has nothing.
3. Decision 11 does list report surfaces — for *hints*, a yes/no about
   the past, where staleness costs one occurrence's marking. Extending
   the same channel to config rewrites without re-arguing the difference
   is the exact epistemic slide A's own verdict paragraph warns against
   ("a proposal is not a hint… reversed epistemics"). A's §2.1 commits
   the slide A's introduction condemns.

### A-5. §4.5's cure for the self-confirming learner cannot be administered by the system A is designing for

A's diagnosis is correct and important: hints are offered near the
expected date, so confirmed history over-represents agreement with the
current theory. But A's prescribed principle — "observations recorded
for learning must be all outflows matched to the item, not only those
inside the predicted window" — demands data the settled design never
produces. Under decision 11, an outflow becomes an observation only by
being *offered* as a hint and verdicted; offers are scoped to amount
matches "on or near the scheduled date" (11, 11b). An outflow 12 days
early is never offered, never verdicted, and — under B §1 and my §2
alike — never recorded. Recording it anyway means logging *un-offered
candidate matches*: a store of unconfirmed inference, the exact "rumor"
class decisions 10–11 exclude from every durable record, with its own
retention and "why does the system think this grocery run was my rent?"
surface problems. A has found a real bias and prescribed a cure that
requires either widening decision 11's offer window (a Louis decision,
against 11b's careful scoping of what tolerance widens) or building a
candidate log neither A's memo nor the decisions contemplate. As a
principle "to hand Member B," it is unimplementable as stated; the
honest residue is a disclosure duty — proposal evidence should say what
it is ("based on payments spotted near the expected dates") — which
neither A nor B currently requires. Flagged unresolved below.

---

## 3. Revisions to my own position (forced by A and B)

**C-R1. My flat evidence threshold is wrong in both directions; I adopt
per-facet bars.** My §4 required "≥3 confirmed observations for the facet,
pattern holding in a majority." A and B independently dismantle this:
for shift, informative events arrive ~3–5 per *year* (B §2), so 3
observations can mean a year of silence (A §1.1); and "majority of 3"
certifies 2-of-3 — mixed behavior, which A §4.3 correctly says must earn
silence, not a proposal. My bar was simultaneously too strict on count
and too lax on consistency. **Revised:** shift proposals require 2
agreeing informative observations, 0 contradictions, same calendar
condition class (B's constraint, which also answers A-3); cadence
proposals require 3 consistent intervals (4 pulls) under a series-level
test (stability discriminator plus the migration signature for
month-end-anchored items, per A §4.4 / B-4). The profile schema survives
unchanged — it stores counts (`shift_for`/`shift_against`, `interval_n`)
precisely so thresholds stay read-time policy; only my §4 policy
paragraph is replaced.

**C-R2. My §6 presupposed prediction-anchored windows; I withdraw that
and side with A §3.1.** My memo wrote "when a hold window anchors to a
predicted pull date the state copy must say so" — quietly assuming
windows *do* anchor to predictions, with disclosure as the safeguard.
That takes B's side against decision 11b's settled boundary (tolerance
widens what is offered, never what is assumed) and against A §3.1's
config-governs rule, without arguing for it. Disclosure does not cure
acting on unendorsed inference; a labeled silent override is still a
silent override. **Revised:** until a proposal is accepted, predictions
are display-only and windows anchor to config; the copy requirement
moves to the prediction label ("expected pull Fri Dec 15 — holds still
use the 16th until you accept the suggestion"). No schema change; the
profile's consumers change. (This leaves proposal 12's sentence "windows
should wrap the PREDICTED actual pull date" in tension with 11b — see
unresolved conflict U-1; my reading is that Louis's sentence describes
the post-acceptance state, but it is Louis's text against Louis's rule
and the synthesis must surface it, not bury it.)

**C-R3. Provenance is a requirement, not a Louis question — and my §7
"no changes to expense_items" claim is withdrawn.** My §5 recommended a
provenance column and then demoted it to a flagged question; §7
advertised that round 2 needs no `expense_items` changes. A §3.2/§4.1
show why that is under-built: the raised evidence bar for user-set
values — which *my own §5* recommends — is unimplementable from my
schema, because nothing in my three tables can distinguish "default,
never touched" from "user-set" (the proposals table records only
system-originated writes; the audit entries I specified cover hint
verdicts and proposal transitions, not manual edits). A value's
provenance must be written by every config write path, at write time.
**Revised:** provenance (user-set / default / learned-accepted) is
stored per learnable field — in practice a companion column beside the
round-1 shift rule and schedule fields, owned by the round-1 migration —
plus the per-item "clear learned behavior" reset A §3.2 requires, which
my surfaces section omitted entirely (in my model it is a profile-row
delete plus facet reset; §1.4's rebuildability makes it safe). I also
adopt A's §2.2 (one open proposal per item, strongest first) as a
generation-time policy; my proposals table permits several open rows per
item and §4 should have said the generator enforces one.

**C-R4 (partial). My facet-basis stale-marking on due_day edits was too
aggressive for the shift facet.** B §7 is right that shift evidence is
nominal-relative — stored as (calendar condition → offset) against the
nominal date *as computed under the config then in force* — so a due_day
edit does not falsify what past observations say about the merchant's
shift behavior. **Revised:** the shift facet's basis snapshot drops
`due_day`/`due_month`; a due_day edit no longer stale-marks shift
learning. I keep stale-marking where B and I agree it belongs: cadence
intervals straddling a frequency/anchor change are discarded (B §7), and
a frequency change stale-marks the cadence facet. Remaining disagreement,
narrowed but real: B says shift observations "survive an epoch change"
without qualification; if the user changes frequency *because the
merchant moved the bill to a new cycle/platform*, old shift evidence
describes the old billing relationship. I would re-base shift counts
(not delete observations) on a frequency change; B would not. Flagged
as U-4.

---

## 4. Unresolved conflicts for the synthesis

- **U-1. Pre-acceptance window behavior.** A: config-only, prediction is
  display-only (§3.1). B: union widening on unaccepted hypotheses (§5).
  Proposal 12's text: windows "should wrap the PREDICTED actual pull
  date." Decisions 11b/10: never act on inference alone. My revised vote
  is with A (C-R2), and B-1 shows the union rule buys no coverage for
  shift in any case — but Louis's own proposal sentence points B's way,
  and this is genuinely his call (it is A's Q1). **Do not synthesize this
  away; put it to Louis.**
- **U-2. Proposals on the report surface.** A §2.1: yes, same channel as
  hints. My §6: baked static pointer only, no controls, decision 8's
  alignment rule does not transfer. B §10 punts (Q3). A-4 states my case;
  A's §4.1 conditions are, in my judgment, unsatisfiable in the report
  chrome. Unresolved.
- **U-3. The biased evidence base.** A §4.5 demands observations beyond
  the offer window; decision 11's matcher cannot produce them (A-5).
  Options are widen-the-offers (Louis, against 11b's scoping), a
  candidate log (new unconfirmed-inference store; I oppose), or accept
  and disclose the bias in proposal evidence copy. Unresolved; needs
  Louis if option 1 is wanted.
- **U-4. Shift-evidence survival across frequency changes.** B §7:
  survives unqualified. My C-R4: re-base counts on frequency change.
  Narrow, but it decides what the profile does on a common edit.
- **U-5. Withdrawal-series scope.** B §6 assumes withdrawal observations
  will exist for most bank-paid items; B-6 shows the settled amount
  matcher makes them rare. Whether to build a lump-allocation offer rule
  for withdrawals is a Louis decision (it strains decision 11's
  no-homework principle); B's §10 Q2 asks a neighboring question but not
  this one. Unresolved.

## 5. What survives

For the record: B's calendar/nominal-generator groundwork (§1, §7's
one-calendar rule), the 3-member hypothesis space, and the
condition-class constraint are sound and I build on them. A's
epistemics — evidence-as-confidence-display (§1.2), dismissal binding
the evidence set (§2.3), provenance (§3.2), the autopilot-accept
analysis (§4.1) — are the strongest parts of either memo, and C-R3
adopts A's provenance condition outright. My two conditions from §9 of
my memo (confirmed-only evidence; learned state outside `ExpenseItem`
and outside sync, per (item, account)) are untouched by anything A or B
wrote, and neither memo's design can be built without violating one of
them — B's engine has no other home for its state, and A's provenance
display has no other source. The synthesis should treat those as load-
bearing.

*— Member C, data model & surfaces. Round 2, adversarial.*
