# Committee Memo — Round 2, ADVERSARIAL Round, Member A (Money Principles + Product Semantics)

**Task this round:** attack Members B and C where they are weak, wrong,
internally inconsistent, or in conflict with the settled decisions — and state
plainly where their memos force revisions to my own position. Disagreements
are flagged as conflicts, not smoothed over.

**The headline:** Member B's union rule and my §3.1 are in direct, unresolvable
conflict, and B's memo knows it ("Pre-acceptance prediction is the one place
learned state affects behavior before the user approves"). One of us is wrong
about what decisions 10, 11, and 11b settled. I argue it is B. Member C's memo
is the strongest of the three on evidence integrity — and then spends that
credibility on a backfill design that violates its own first principle.

---

## Challenge 1 — B's union rule acts on inference alone. Decisions 10, 11, and 11b forbid exactly this. (CONFLICT — unresolved)

B §5: while a learned hypothesis is unanswered (Tier 1, or Tier 2 pending),
hold windows widen to the union of the config window and the predicted
window. B calls this "err wide before asking; obey after being told." It is
presented as protection. It is, in fact, the system changing trading behavior
on the strength of an inference the user has never endorsed — and in Tier 1,
possibly before any proposal has even been generated, since Tier 1 requires
no qualifying upcoming occurrence. The user is never asked anything. The
window just moves.

Run the settled decisions against this:

- **Decision 10:** "the system never releases on inference alone" — the rule
  was stated for release, but its logic is general: inference is not a basis
  for action; attestation is.
- **Decision 11:** a confirmed payment is "a legitimate early-release trigger:
  it is the decision-10 manual release **with evidence attached**." The user's
  confirmation is what converts inference into authority. B's union rule
  skips the conversion step and acts on the raw inference.
- **Decision 11b, verbatim in substance:** "tolerance widens what gets
  **OFFERED**, never what gets **ASSUMED**." A widened hold window is an
  assumption with consequences: decision 1 gates DCA/safety orders inside
  windows, decision 9 logs turned-away trades, decision 9b badges the gated
  deals. Under the union rule, a bot can be turned away on a day the user
  never armed, for a payment date the user never agreed the bill has, and the
  audit log's answer to "why didn't my bot trade on the 12th?" becomes
  "because we predicted." That answer is not in the user's config, was never
  in a proposal they saw, and cannot be reverted from any surface B describes.

B's defense is asymmetry: widening only adds protection, never removes it.
Two answers. First, widening is not free — round 1 established idle capital
as the core cost of every hold, and a union window spends it without consent.
Second, widening is not even reliably protective in the direction B claims:
the widened days gate DCA orders (decision 1), so the user experiences the
union rule as *missed buys*, not as safety. Concrete scenario: two early
Visible pulls — both, as B §2 itself admits, possibly Coinbase cardspend
*posting* artifacts rather than merchant behavior — put the item at Tier 1.
No proposal is generated (no qualifying occurrence inside 60 days). For
months, the hold engages a day early, every cycle, silently. The user checks
their config: it says exactly what they set. Nothing anywhere tells them the
system is running on a hypothesis. That is the precise failure my round-2
memo's §3.1 and §4.1 were written to prevent, and B has designed it in as a
feature.

**B's rejection clause concedes my principle and then violates it in the
other direction.** B §5: on rejection, windows follow config only — good —
"until the anti-nag threshold (2 new agreeing observations) re-opens the
question," at which point union windows resume. So a user's explicit "no"
has a shelf life the user never agreed to. Decision 11's reject semantics
are permanent for the pairing; my dismissal rule binds the evidence set. B
imports a weaker reject into a higher-stakes domain: the user declines a
hypothesis, and the system quietly starts acting on it again once two more
data points arrive — data points the user experiences only as more hints to
confirm, with no notice that their earlier no has expired. Silence is not
consent anywhere in decisions 10–12; under B's rule, an old "no" decaying
into silence is treated as consent.

**B is also internally inconsistent about deference.** B §7: a manual edit
of the shift rule demotes learned hypotheses to Tier 0 — maximal respect for
a value the user typed. B §5: an explicit rejection of a proposal gets only
a temporary reprieve. In B's world, typing a value outranks answering "no"
to a direct question about that value. That ordering is backwards, and B
offers no argument for it.

**The withdrawal series makes it worse (B §6).** B would let withdrawal
observations — records of *Louis's own transfer timing* — drive union-window
prediction pre-acceptance. That is a feedback loop with the user inside it:
the window anchors to his predicted exit; he sees the hold and transfers
earlier; the earlier transfer is recorded as a confirming observation; the
prediction moves earlier still. The system learns its own influence and
calls it the user's pattern. My §4.5 warned about self-confirming evidence
bases; B has built one. (Separately: B's withdrawal-series *proposals* —
"you usually move this money 2 business days before the due date, anchor
the window there?" — reintroduce the transfer-date anchor that decision 6
explicitly declined. Decision 6: "No separate transfer-date concept; the
due date stays the anchor (transfer time is what the before-window is
for)." Anchoring the window to the learned transfer date and then applying
the before-window on top of it double-counts the transfer time. B flags
this as an open question for Louis; it should have been flagged as a
conflict with a settled decision.)

**My position stands:** prediction is display-only until acceptance
(§3.1). If the committee wants union windows, it must take the question to
Louis as what it is — a request to amend the never-act-on-inference rule —
not smuggle it in as an engineering safety margin.

## Challenge 2 — B's noise filter makes the hypothesis space unfalsifiable, and B's cadence engine consumes its own unsettled output

B §2: an observation whose actual date is not exactly what some calendar
rule predicts "casts no vote" — it is noise. This sounds like hygiene. It is
survivorship machinery. The hypothesis can only ever be contradicted by
evidence that fits a *rival* rule; evidence that the rule-space itself is
wrong is discarded by construction. Concrete case: a merchant migrates to a
billing platform that pulls **two business days** before a weekend due date.
No member of B's 3-rule space predicts that date. Every observation is
classified noise, forever. No votes, no proposal, no annotation — silence,
while the money reliably leaves earlier than any rule the system holds. My
§1.1 zero-contradiction bar and §4.5 full-record rule at least force the
system to *look* at unexplained observations; B's filter deletes them from
the evidentiary record before anyone — user included — can see the pattern
the filter couldn't explain.

Related slide in B §2: the 2-observation bar is defended "only because the
observations are user-confirmed facts." The user confirmed a *pairing*
(that spend was this item's payment). The user did not confirm, and was
never asked, that the date offset represents a shift rule. The vote is the
system's inference layered on the attested fact — exactly the epistemic gap
my memo's opening draws between hints and proposals. B's engine treats its
own classifications as near-facts at the precise step where the design most
needs to remember they are inferences.

And B §3's order of operations has a hole: cadence inference runs on dates
"de-shifted" through "the standing shift hypothesis." At Tier 0 there is no
standing hypothesis; at Tier 1 it is by definition unsettled. B never says
what de-shifting uses then, or what happens to a cadence proposal built on
a shift hypothesis that is later retired under B §8 — the cadence profile
inherits the error silently. A pipeline whose second stage consumes the
first stage's guesses must carry the first stage's confidence with it; B's
carries only the dates.

## Challenge 3 — C's backfill queue violates C's own attestation principle, and C says so itself without noticing

C §1.2: "A confirmation is an attestation; an unconfirmed match is a rumor."
C §7: at launch, the user is shown groups of months-old candidate pairings —
"6 past pulls look like Visible — $25.00, around the 18th" — and confirms
**per item-group**: one tap attesting to six pairings at once, summarized
by an approximate date, for spends up to a quarter-year old that the user
has no fresh memory of. C §8 then lists as its #1 risk that "a 'confirm all'
button on the backfill queue (one tap attesting to 30 pairings is the
system assuming, with extra steps)." Per-group confirm is that button with
fewer rows. The shape is identical; only the batch size changed. C
diagnosed the failure mode and shipped it anyway, at group scale.

Worse, C §2 declares the laundering official: backfill observations carry
`source='backfill_hint'`, and "evidentiary weight after confirmation does
not differ." So the weakest attestations in the entire system — batch
confirmations of stale, amount-matched, collision-exposed pairings
(decision 10's probe note: amount matching "breaks when amounts collide";
$25.00 is Louis's Visible amount and one of the most common price points
in consumer billing) — become foundation-grade evidence, equal in weight
to a live hint the user confirmed the day the spend posted. Every
downstream consumer (profile, prediction, proposal, and under B's design
the windows themselves) inherits the contamination with no way to discount
it. My §4.1 autopilot-accept scenario is bad when it corrupts one proposal;
C's backfill can corrupt the *evidence base* on day one, before the user
has built any feel for what a hint even is.

Decision 11's hints work because they are fresh: the spend just happened
and the user recognizes it. Backfill inverts every property that makes the
attestation trustworthy — stale, batched, summarized, approximate — and
then assigns the result full weight. If backfill ships at all, the floor
is: per-row confirmation (no group tap), and backfill-sourced observations
cannot by themselves satisfy any proposal threshold — each facet needs at
least one live confirmation corroborating before a proposal may cite
backfill evidence. C's stated alternative — start empty and learn live —
is slower and honest. C should have recommended it.

## Challenge 4 — C's dismissal memory leaks twice, and C's evidence threshold is wrong in both directions at once

**Leak 1: the watermark is denominated in the wrong unit.** C §4: a
dismissed proposal does not regenerate "until the profile's
`confirmed_count` has advanced past `evidence_watermark`." `confirmed_count`
is profile-wide — it advances on *any* confirmation, including amount-only
hints that say nothing about shift or cadence. So: user dismisses a shift
proposal in March; over the spring they confirm six amount hints on the
same item; the watermark is passed; the identical shift proposal regenerates
with **zero new shift evidence**. That is precisely the re-ask-on-same-
evidence my §2.3 forbids ("same evidence, no re-ask. Ever"). The watermark
must be denominated in facet-relevant observations, or it is a nag timer
wearing a watermark's clothes.

**Leak 2: the trailing window resurrects dismissed proposals by calendar,
not by evidence.** C §3: profile statistics compute over a trailing
~13-month window. User dismisses a shift proposal supported 2-for/1-against.
Months pass; the *against* observation ages out of the window; the profile
now reads 2-for/0; the proposal regenerates — not because anything new
happened, but because the denominator shrank. Same evidence, re-sliced by
the calendar, earns a second ask. C's two mechanisms (watermark +
windowing) each independently defeat C's own no-nag rule.

**The threshold itself (C §4):** "no proposal generates on fewer than 3
confirmed observations for the facet, with the pattern holding in a
majority." This is the flat rule my §1.1 argued against, and it manages to
be wrong in both directions simultaneously:

- *Too slow for shift.* The denominator is raw observations, not relevant
  events. Shift behavior is only observable when the nominal date lands on
  a non-business day — by B's own arithmetic, ~3–5 informative events per
  year for a monthly item. C's floor of 3 means most of a year of silence
  while mis-anchored windows recur — the system withholding homework it
  already did.
- *Too lax on consistency.* "Majority" means 2-of-3 fires a proposal on
  **mixed evidence** — the case my §4.3 says must earn silence, because a
  rule fitted to inconsistent behavior is confidently wrong half the time.
  C would propose a shift rule on a record my memo says disqualifies the
  item from having one.

Three members, three thresholds (A: 2 consistent / 0 contradictions for
shift, 3 intervals for cadence; B: 2 agreeing for shift, 3 intervals for
cadence; C: flat 3 + majority for everything). **Flagged as a conflict for
the synthesis** — but note C's is the only one denominated in a unit
(undifferentiated observations) that neither B nor I defend.

## Challenge 5 — C presumes the contested premise, and B and C cannot both be right about what learned state *is*

C §6, on the budget view: "when a window is anchored to a predicted date
rather than the configured date, the hold state copy must say so." Read
carefully: C has assumed, inside a copy requirement, that windows anchor to
predicted dates pre-acceptance — B's position, adopted without argument,
in the memo whose author never had to defend it. A label does not cure the
act-on-inference problem; a *disclosed* behavior change the user never
agreed to is still a behavior change the user never agreed to. C's copy
rule is a good requirement **for the post-acceptance world** (where the
anchor genuinely is a prediction the user ratified) and for display
surfaces. As written, it quietly settles Challenge 1 in B's favor by
assuming the conclusion. Flagged.

Separately, B and C contradict each other on the architecture of learned
state, and the synthesis cannot have both: B §1 — the learner is "a pure
function of (config, observation log, calendar, now)" and learned state is
"a small derived record… recomputed from the log at any time; nothing about
it is a state machine." C §3 — a *stored* profile, written at verdict time
by one authoritative writer, "a deliberate exception" to derivation, read
as data by both stacks. These are opposed designs with different failure
modes (B's risks Python/Rust divergence on recompute; C's risks a stale
stored cache). My provenance condition (§3.2) is directly satisfiable under
C's model — provenance is columns on a stored profile and beside the config
value — and only awkwardly under B's, where "user disposition" must be
injected as an extra input to the pure function from somewhere B never
specifies. I side with C here, and flag the B-vs-C conflict as one the
synthesis must resolve explicitly rather than average.

(B and C also disagree on decay: B §8 rejects time-decay outright in favor
of contradiction handling; C §3 builds a 13-month trailing window. At
n ≈ 3–5 informative observations a year, B is right and C's window mostly
holds stale votes — see Challenge 4, Leak 2 for what else it breaks.)

---

## Concessions — where their memos force revisions to MY position

Adversarial does not mean immovable. Three of my positions do not survive
contact with B and C's memos, and one needs narrowing.

**Concession 1 — the report surface (to C). My §2.1 was wrong.**
I placed proposals "on the item's own surfaces," explicitly including the
report surfaces, in the channel decisions 8 and 11 use. C §6 is right that
this conflates two different objects. Decision 8's alignment rule governs
*toggles* — binary flips against a single live config entry. A proposal is
a config rewrite with evidence and an edit path, and the generated report
is a *snapshot document* whose item may have changed since generation —
exactly the staleness C's compare-and-swap exists to defeat. Hosting
Accept/Edit/Dismiss in the report would route around that discipline at
the surface where the data is stalest. **Revised position:** proposal
*controls* live only in the items list/editor. Report surfaces carry
display-only information — the predicted pull date (my §3.1 already permits
display) and C's baked static "suggestion pending" pointer — with no
interactive element. This is not a retreat from my framework; it is my own
display/action line applied to a surface I had misclassified. Decision 8
is untouched: it was always about toggles, and proposals are not toggles.

**Concession 2 — timezone normalization (to B). My evidence bars were
built on mis-datable events.**
My memo denominates thresholds in "relevant events" without ever
specifying the timezone in which an event's date is determined. B §1 is
right, and this is the cheapest real bug any of us found: Coinbase
timestamps are UTC; a 6 p.m. Pacific pull is the next day in UTC; a
learner (or an evidence display) working from raw timestamps manufactures
phantom +1-day shifts on evening payments — which would then be *shown to
the user as evidence* under my own §1.2 and could earn a proposal under my
own §1.1. **Revised position:** every observation's actual date is
normalized to the account's local timezone (America/Los_Angeles) at write
time, before any counting, classification, or display. B's point is a
precondition for my thresholds to mean anything, and I missed it.

**Concession 3 — contradiction lifecycle (to B, in part). My
recency-weighting language was hand-waving; B's machinery is better.**
My §4.2 said learning must "weight recent observations over old ones" —
a gesture, not a mechanism, and at these sample sizes an unprincipled one.
B §8's explicit contradiction handling (1 contradiction suspends the
hypothesis; 2 consecutive contradictions in a new direction retire it and
seed the new one) is crude, auditable, and strictly better than anything I
specified. **Revised position:** B's contradiction machinery governs the
lifecycle of *standing and accepted* hypotheses in place of my weighting
language. **What I do not concede:** the bar for a *first* proposal on an
unaccepted pattern. B's "latest 2 agree" rule (B §8) can fire a proposal on
a record of agree-agree-contradict-agree-agree, presenting a 4-of-5 history
as settled. My bar — no contradiction among the most recent relevant
events, with the *full* record (contradictions included) shown in the
evidence — stands for first proposals. The residual difference between
B's recency rule and my bar is **flagged as an unresolved conflict** for
the synthesis, not averaged away here.

**Concession 4 (narrowing) — cadence materiality (to B).** My §1.3
materiality bar ("matters to the hold window") was the right principle in
vague form. B §3/§4 operationalize it cleanly for cadence: the learned
cadence must predict a next date at least 1 day different from config
inside the lookahead horizon, or no proposal. I adopt B's formulation as
the operational form of my materiality bar for cadence. (For shift, my
recurring-systematic test in §1.3 stands; the two are compatible.)

What I do **not** revise: conditions 4 and 5 of my recommendation —
config governs until acceptance, and provenance is stored and displayed.
Nothing in B's or C's memos answers §4.1 (the autopilot accept converting
a trained yes-tap into an invisible config rewrite), and C's design in
fact *depends* on provenance existing (its §5 provenance column, its §4
audit entries) without ever quite requiring it as a user-visible surface.
The strongest objection in my round-2 memo stands unanswered by either
member.

---

## Unresolved conflicts flagged for the synthesis

1. **Union windows (B §5) vs. config-governs-until-accepted (A §3.1).**
   Head-on. Turns on whether decisions 10/11/11b's never-act-on-inference
   rule binds window *placement* or only config *writes* and hold
   *release*. My reading: it binds all three. If the committee cannot
   settle this, it is a question for Louis, framed as an amendment to
   11b, not an engineering default. (C §6 presumes B's side without
   arguing it.)
2. **Proposal evidence thresholds.** A: per-pattern, relevant-event
   denominated (shift 2/0-contradictions; cadence 3 intervals). B: shift 2
   agreeing; cadence 3 intervals; recency-based contradiction handling.
   C: flat 3 observations + majority. A and B are close on counts and
   apart on contradiction handling (see Concession 3); C is apart from
   both on unit and consistency standard.
3. **Learned-state architecture.** B: pure derived function of the log.
   C: stored profile, single writer. Opposed; synthesis must choose.
   (My provenance condition is native to C's model.)
4. **Decay.** B: contradiction only, no time decay. C: 13-month trailing
   window (which also breaks dismissal memory — Challenge 4). A: B's
   mechanism adopted for lifecycle (Concession 3).
5. **Backfill.** C: launch queue, group confirm, full evidentiary weight.
   A: per-row confirm at most, and backfill evidence cannot alone satisfy
   a proposal threshold — or start empty. B: silent on backfill. Given
   decision 12's stated cold-start problem is real, this needs a decision,
   not a default.
6. **Withdrawal-series proposals.** B: permitted, phrased as the user's
   pattern. A: conflicts with decision 6's no-transfer-date-anchor ruling
   and double-counts the before-window. B itself left this as a Louis
   question; it should reach Louis as a conflict with a settled decision,
   not as an open design choice.

## Bottom line

My verdict is unchanged — **approve proposal 12 under my stated
conditions** — and my conditions 4 and 5 (config governs until acceptance;
provenance stored and shown) are, after this round, the load-bearing
disagreement in the committee: B's engine violates the first, and neither
B nor C has answered the autopilot-accept argument for the second. The
feature B and C have designed is a good inference engine with an honest
data model. What it still lacks is a theory of the user's consent that
survives contact with the habit decision 11 deliberately creates. Until
the union rule is removed or Louis amends 11b to permit it, I vote no on
B §5 and yes on the rest.

*— Member A, money principles + product semantics, round 2 adversarial*
