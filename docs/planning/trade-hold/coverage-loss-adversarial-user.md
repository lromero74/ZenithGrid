# Adversarial Review — Coverage-Loss Package, User/Semantics Side

**Charge:** hold the decision-15/15b package (Member A semantics memo,
Member C data/surfaces memo, simulation evidence) against Louis's own
recorded words in DECISIONS.md and try to break it. No praise except
where a challenge failed to land; those are listed at the end.

**Verdict in one line:** the state machinery is sound, but the package
as written would (1) systematically suppress the exact losses Louis
commissioned the simulations to expose, (2) let "never silent" degrade
to "in the audit log, eventually, if you open the app," and (3) present
Louis with two unreconciled notification designs while calling the
package settled. Three items need his ruling before this is
coder-ready; they are flagged per challenge.

---

## Challenge 1 — The 15b "never push" rule is built on a waterfall the simulations just proved false

**Verdict: BETRAYS the requirement as written. Needs Louis's ruling
on the interim rule, and a sequencing precondition the package omits.**

Member C's classification table (§4.3) is unconditional: cause class
`item_payment` → event recorded as `coverage_reshuffle` → **pushed as
a coverage-loss notice: Never.** Member A §7 Rule 2 agrees in shape:
a withdrawal matching a covered occurrence "is a payment, not a
drawdown," and "no coverage-loss notice is generated for effects
downstream of that payment that Rule 1 says are not losses."

Now run the simulations against that. S3: paying the covered $2,500
rent flips Internet covered → partial (89.8%) and Groceries partial →
uncovered, with projected income *identical* in both runs. S2a: paying
the covered $8.70 OSGLI bill halves Claude's coverage, 9.6% → 4.8%.
Weakness #1 in the sim report: "the mechanism guarantees this for
*any* payment whenever a funded savings target sits above the affected
items." The mechanism is earmark re-pricing — `income_rate =
income_after_tax / account_balance` rises as the balance falls, so the
same savings reservation is charged more income and the items below it
genuinely receive less.

Here is the break: apply the members' own tests honestly to the
current code and the S3 flips are **losses, not reshuffles**. A's
Rule 1 test is "does the item's NEXT occurrence still clear under the
same coverage model?" — under the current model, Internet's next
occurrence does not clear; it went partial. C's basis test (§4.2)
asks whether the item lost coverage *on its own basis* — Internet is
income-basis, and its income allocation fell through a status
boundary, because the earmark consumed more of the income pool. Both
tests say `coverage_lost`. Then C's table looks at the interval class
— `item_payment` — and says never push. The basis test and the class
table contradict each other on exactly the cases Louis cares about,
and the table wins in the build order C specifies (classification
§4.1 runs *before* the diff, §4.2 after).

A's Rule 3 is the honest version: when a covered payment genuinely
uncovers something else, the notice fires and leads with the payment
("Rent was paid — that's the $2,500 withdrawal. It leaves Visible
uncovered for Jan 1"). But Rule 3 only fires if Rule 1 concedes the
loss is real, and neither memo states the condition that decides
which rule governs: **the state of the waterfall itself.** Decision
15b's premise — a covered payment is not a coverage event for the
remaining items — is true of the *segmented* design the simulations
recommend in their closing section ("Debit a payment to its own
item's allocation… the flows [must be] segmented at the data level,
not patched at the display level"). It is false of the code that
exists. The package ships the presentation rule (never push
`item_payment`) without shipping, sequencing, or even naming as a
precondition the math fix that would make the premise true.

Consequence if built as written: the classifier's first production
act, on the most common drawdown there is (a covered bill being
paid), is to file real, basis-test-positive coverage losses as
"reshuffles" and show the user a calm "Recalculated after Rent was
paid" note (C §6.2). That is decision 15b's intent inverted: Louis
wrote 15b to stop *false* alarms; the package uses it to suppress
*true* ones, where "true" means "the system's own math, the same
math that decides whether a hold engages at window open, says this
item is no longer covered." A user whose Internet hold fails to
engage on Jan 1 because of a flip the system recorded and chose not
to mention has been silenced-to in precisely the way 15(iv) forbids —
with a classification label as the silencer.

**What the interim design must say** (until flow segmentation lands
and re-earns the "never" honestly): an `item_payment` interval that
also produces basis-test losses on *other* items is pushed, in A's
Rule-3 shape, leading with the payment and naming the mechanism
without blame in any direction (see Challenge 6): "Rent was paid —
that's the $2,500 withdrawal. Paying it also reduced what Internet
and Groceries show as covered, because the Buffer reservation is
charged against a smaller balance. No money is missing; that's how
the coverage calculation works today." C's table entry must read
"Never — *once flow segmentation ships*; until then, Rule-3 notices,"
and the segmentation work must appear in the plan as a named
predecessor of the classification table, not as an unrelated
simulation follow-up. If Louis prefers shipping the table as-is and
accepting suppressed S3-class notices in the interim, that is his
call to make with eyes open — it is not the committee's to make for
him by omission.

---

## Challenge 2 — "Never silent" vs. the confirmation gate, and the package contains two contradictory notification designs

**Verdict: BETRAYS 15(iv) in the worst case as written by Member A;
the A/C contradiction is unreconciled in the package. Needs Louis's
ruling.**

Louis's words (decision 15(iv)): "NEVER silent or background-only —
the loss of coverage is an acknowledged state change, not a quiet
recomputation."

Member A §5: the audit log records every transition immediately, but
the user-facing notice fires only on a **confirmed** flip — the new
state persists across two consecutive evaluations, or is still in
effect at the next daily snapshot. Evaluations hook to the 24h
transfer sync and the 24h snapshot. Arithmetic A does not do in the
memo: withdrawal posts → up to ~24h until sync sees it → evaluation 1
logs it → up to ~24h more → evaluation 2 confirms → notice exists,
**in the app**, where A also rules email is "NOT a primary surface"
(§5: an immediate standalone email "trains the same ignore-reflex";
the flip's email presence is as an echo inside the next *scheduled
report*). For a user who does not open the app for days — Louis's own
stated case in commissioning C's channel analysis — A's design
delivers the news at detection + up to ~48h + whenever he next opens
the app. A §9(b) flags the cadence problem honestly ("two consecutive
may mean two days of standing loss before the notice fires") and
hands it to the synthesis. The synthesis has not priced it. This
review prices it: **a two-day-old loss, recorded faithfully in a log
the user never reads, announced on a surface the user hasn't visited,
is a quiet recomputation with better bookkeeping.** The audit log is
the system's memory; Louis's requirement is about the *user's*
knowledge. "Never silent in the record" (A §9 summary) is a standard
the package invented; it is not the standard in DECISIONS.md.

The gate's justification is 15b — don't cry wolf over a
dip-and-recover. But the package already owns two cheaper anti-wolf
instruments that don't spend latency: C's cause classification and
the per-item basis test, which filter *artifacts* at detection time
on evidence, rather than filtering *everything* for a day on
suspicion. And Louis has already priced this exact trade, in the
priority principle recorded Dec 19 ~00:20: under-holding (the bill
fails) is far costlier than over-holding (a missed entry); the worst
surprise is the bill in arrears. A gate that delays a true loss
notice by up to a day to avoid a false one spends the expensive
currency to save the cheap one. Where exactly is the line? Here:
**first notice at first detection** (classified, basis-tested,
timestamped with `occurred_at` vs `detected_at` so the lag is itself
visible); let persistence govern *escalation and re-notification*,
not first notice. A flip that reverses before the user ever looks is
then a two-line arc in one notice ("dipped below coverage Tuesday,
covered again Wednesday — no action needed") — which is A's own
history presentation, promoted from the item page to the notice it
always should have been.

**The unreconciled contradiction.** Member C §7 rules the opposite of
A on both axes: email at detection time is **primary**; the detector
events fire on a status-boundary crossing at a detector run — no
two-evaluation gate anywhere in C's design. The package Louis is
being asked to approve contains "email is the primary channel, notice
at detection" and "email is not a primary surface, notice after
confirmation" as simultaneous contents. Either could be defended;
both cannot ship. The synthesis must put the contradiction in front
of Louis as a decision, not average it into a design nobody
recommended.

**Sub-point — Louis's required sentence cannot always be written.**
15(iii) specifies the notice's content: "because of this withdrawal,
these items you had as covered are no longer covered." C §4.1 only
permits that attribution when one transfer row accounts for ≥80% of
the interval's balance delta; below that, the flip is stated as
`diffuse` with a decomposition. C flags this honestly (§9.4) and
prefers an honest decomposition to a confident wrong name — the
right instinct, and consistent with decision 10's
never-present-inference-as-observation rule. But the package should
say to Louis plainly what C's flag implies: **his specified sentence
is conditional in this design**, available only when the evidence
carries it, and the fallback copy is a decomposition he has not seen.
He should rule on the fallback copy, not discover it in production.

---

## Challenge 3 — The arm toggle: a defensible reading, honestly flagged, that still changes what the user sees

**Verdict: DEFENSIBLE — and NEEDS LOUIS'S RULING on presentation
before it ships. Not a quiet overrule; not settled either.**

Louis's words (decision 15(ii)): the item must stop being treated as
covered — "unchecked/toggled off in effect, never left standing on
stale math." Member A §2 and Member C §6.1 both keep the ARM switch
exactly where the user set it and turn off only the *covered claim*:
the row reads "Armed — not covered since Dec 18 — [cause]."

First, the charge of a quiet overrule does not survive the record.
C §6.1 names the move in plain text — "the one place this memo
consciously reads Louis's words by their intent over their letter,
and it is flagged for his review in §9 rather than buried" — and §9
item 1 repeats the flag. A §2 states the reading openly. Whatever
this is, it is not the committee quietly substituting its judgment;
it is a disclosed substitution awaiting the owner's ruling. This
review's job is to make sure the ruling happens with the real stakes
in view, because two things in the memos soften them:

1. **The textual defense is stronger than either memo states.**
   Louis's sentence ends "unchecked or toggled off *or something like
   that*" — he named an effect ("in effect") and explicitly invited
   an equivalent mechanism. The effect he specified is that the item
   not be *treated as covered*; under the committee design the
   treatment follows the covered state everywhere it bites — the
   window-open test, the hold amount, the report. The letter he
   sketched (move the switch) is the one part he flagged as
   approximate. The committee is responsive to his words, not despite
   them.

2. **The substantive defense is also real.** Auto-disarming on a flip
   destroys a standing instruction because of what may be a one-day
   dip; re-coverage then re-arms nothing, and the *next* bill goes
   unheld with no notice at all — a silent loss of protection, which
   is 15(iv)'s forbidden thing in its worst form, plus re-arm
   homework of exactly the kind Louis banned in the release
   discussion ("does it come off hold automatically?" — the whole
   point was that the user's tap is never on the critical path).

What neither memo confronts is **what the user sees at a glance.**
The switch is the object the user touched; it is the visual fact they
will scan for. Under the committee design, a user scanning their list
after a bad week sees every switch still ON, exactly as they left
them, and must read the second line of each row to learn that two of
those switches currently command nothing. A is aware of the general
risk (its three-facts-per-row copy rule), and C offers a concession —
"if Louis wants the switch itself rendered in an 'armed but inactive'
greyed style, that is a styling choice on top of this model." That
concession is buried mid-paragraph and framed as optional. It should
be neither: **the inactive treatment of the arm control is the
minimum visible change that makes "toggled off in effect" true on the
screen**, and Louis should rule on rendered versions of both, not on
descriptions. Ruling requested: (a) committee model + greyed/inactive
arm while uncovered (recommended by this review as the faithful
reading), or (b) literal switch-off with the re-arm consequences
§6.1 lists, chosen knowingly.

One more cost the memos don't state: under the committee model the
word on the switch never changes, so the *only* carriers of the flip
are status text, the banner, and the notice — which makes Challenges
2 and 4 (when and where the user is told) load-bearing for this
decision too. If Louis accepts A's in-app-only, confirmation-gated
notice AND the unmoved switch, the combined system is at its most
silent exactly where he demanded the least silence. The three
decisions interact; he should rule on them as a set.

---

## Challenge 4 — Email as primary: the channel is right, the damping is missing, and decision 12's fatigue doctrine is unaddressed

**Verdict: DEFENSIBLE on channel choice; INCOMPLETE as a design.
Needs reconciliation with A (Challenge 2) and a damping rule Louis
hasn't seen.**

C's channel evidence is solid and this review could not break it:
there is no notification inbox in the codebase; the WebSocket toast
is ephemeral; `AlertRule.notify_email` is a dead flag; email via the
existing SES/SMTP path (the same transport that already delivers
scheduled reports) is the only channel that reaches a user who may
not open the app for days. On reach, C wins and A §5 doesn't engage
the evidence — it argues from fatigue alone.

But C never addresses decision 12's settled fatigue doctrine: "no
inbox/badges beyond the item row" was written for proposals, and its
letter may not bind coverage notices — but its *reason* is a standing
Louis preference about his inbox, expressed in the same design
session, and a package that routes around it owes him one sentence
saying why loss notices are a different class from proposal nudges.
(That sentence exists and is easy: a proposal is the system asking
for attention it hasn't earned; a coverage loss is a fact about the
user's money that already happened. Neither memo writes it.)

The mechanical gap is worse. What stops a volatile week from
producing three loss emails? In C's design: per-batch consolidation
(one email per detector run, not per item) — and nothing else. No
confirmation gate (Challenge 2), no per-item re-notification
cooldown, no "this item has flipped twice this week" damping. Now
feed C's detector the week the simulations actually ran (S7, Grid B
— the live-endpoint coupling, which is the detector's canonical input
set per C §3): Wednesday a deposit flips Groceries and Insurance
(loss email); Thursday the rent payment flips everything back to
covered (regains unpushed, correctly); Friday run 2 raises derived
income again. Each email is individually truthful *to the math* and
the sequence is noise — and C's basis test does not save it, because
Grid B's flips are genuine status crossings on the items' own basis
(the income pool itself moved; the basis test checks the pool, not
the pool's provenance). The classification layer filters
*unexplained* flips; S7's flips are fully explained and still false
in the world. Until the input-vintage problem (15c/15d) and the
derived-income coupling are fixed, an at-detection emailer amplifies
the waterfall's instability into the user's inbox at full volume.
Minimum viable damping, for Louis to rule on: email fires at first
detection for the *first* flip of an item in a rolling window;
repeat flips of the same item inside that window update the in-app
record and append to the standing notice, with a single weekly digest
line if they accumulate — or A's confirmation gate applied to the
email leg only, with the in-app state and audit staying immediate.
Either preserves reach; neither is in the package today.

On re-coverage email, the package is consistent and this review
finds no fault: both members default regains to quiet in-app
announcement appended to the standing notice (A §8, C §8), C flags
the symmetry as a one-flag option for Louis (§9.3). Good news is
available in full where the user already is; it does not interrupt.
That asymmetry — losses interrupt, regains don't — is the correct
reading of Louis's loss weighting, and it survives.

---

## Challenge 5 — The rejected picker: the strong argument is real, the premise underneath it is unverified, and flip-time agency is zero

**Verdict: DEFENSIBLE rejection on the interim-state argument;
premise NEEDS LOUIS'S RULING with the caveat attached.**

Louis's exact framing (decision 15): "Or they need to select what's
no longer covered, but it can't be something that's like just done in
the background silently on them." Read whole, the sentence's
non-negotiable is the second clause — not silent. The picker is one
floated mechanism for honoring it. Both members reject the picker;
their best argument is decisive and this review could not break it:
a flip-time selection **cannot be acted on until it is made**, and
in the interval the system must either keep treating items as
covered on math that no longer supports it — violating 15(ii)
outright — or apply a default anyway, which is the waterfall wearing
a false moustache (A §6). A pending choice that lingers in a bad
state is homework with interest. On that ground the rejection is
responsive to what Louis actually demanded, not a dodge of it.

The weaker leg is the premise both members lean on for comfort:
"the waterfall order IS the user's selection" (A §6, C §9) — the
user arranged `sort_order` in calm times, so the triage is already
theirs. Neither memo examines the default case. A user who has never
dragged a row has an order that is an accident of creation sequence,
not an expressed preference; for that user "you already chose this"
is false, and the flip notice's implicit defense collapses. The
package asserts a fact about user behavior (people curate their
list order as a priority statement) with zero evidence — no check of
how the default order is assigned, no acknowledgment that the
argument's strength varies with whether the user ever touched it.
The rejection survives on the interim-state argument alone; the
package should stop claiming the second leg until it's verified,
and the flip notice for a never-reordered list should not lean on
"your order decided this."

What the rejection costs, stated plainly because neither memo states
it: **at flip time the user has no say at all.** The complete set of
user acts in the shipped design is: dismiss the notice ("Got it"),
and optionally go drag the list so the *next* evaluation triages
differently (A §6: "one drag, effective at the next evaluation, no
dialog"; C §9: the notice links to the list). Both members present
reorder-after-the-fact as the answer to the picker, and it is a real
answer — for monthly items, a reorder after a flip genuinely governs
the remaining occurrences of the same cycle, which may be most of
what Louis wanted. But it is agency *after* the verdict, offered as a
chore adjacent to bad news, not the moment-of-loss choice he
floated. If Louis accepts that trade — most users, most of the time,
will prefer it — the record should say he accepted it, with the
cost named: the notification is a verdict with a settings link, not
a decision point. C's fast-follow candidate (a calm-time "protect
these first" pin) is the honest residue of the idea and should be
recorded as Louis's to call up, not buried as a committee aside.

---

## Challenge 6 — Decision 14/14b interplay: the blame hygiene holds; the disclosure now overpromises

**Verdict: copy discipline DEFENSIBLE throughout; the decision-14
disclosure NEEDS a second clause Louis hasn't been shown.**

Blame audit first, because it passes. A §5 bars the system from
writing "because of this withdrawal" unless a withdrawal row is in
evidence, falling back to "your account balance changed" — decision
10/10e's never-present-inference-as-observation rule, correctly
extended. C's `diffuse` class states a decomposition and "never
invents a single culprit" (§4.1). Neither memo's copy blames Coinbase
for anything, blames the user for the drawdown, or absolves ZenithGrid
of anything it did. The 14b discipline (a fact about the data, blame
in no direction) is intact in every sample string in the package.

The failure is one clause over, in what decision 14 promises.
The 14 disclosure's operative implication is conditional safety:
leave the covered funds untouched and avoid look-alike card spends,
and the covered bill is protected. The simulations show "covered"
is far less stable than that implication — **for a user who does
everything the disclosure asks**:

- S6e: zero projected income leaves *every* expense uncovered,
  including a $4.66 tithe, while $900 sits idle in the account.
- S1c: a deposit changes literally nothing for an expense-only list;
  the user's intuitive remedy for a coverage scare does nothing.
- S5b: one cent below a savings target's required capital blocks
  every item below it while the target displays 100.0% coverage.
- S7 Grid B: a *deposit* makes coverage worse (Wednesday), and
  *paying the largest bill* makes the report claim perfect coverage
  (Thursday) — covered status moving in both directions with no user
  error anywhere in the week.

A's arm-time warning (§3) takes one step toward this — "Covered is
checked against your account as it stands. If you withdraw money… an
item can stop being covered" — and deserves the credit. But its
causal frame is withdrawal-only, and the sims show the flip causes
are wider: return-rate moves, snapshot vintages, other items'
payments re-pricing the earmark, the one-cent cliff. A user who
never withdraws a cent, never touches the debit card, and still
watches items flip covered → uncovered → covered across a week has
met the exact failure Louis has guarded against all night: "that's
not how I expected this to work," followed by quitting. The
disclosure needs its second clause, in the same plain register as
14b's candidate copy: coverage is a current check against the
account's balance and projected income, both of those move —
including when other covered bills are paid — so covered can change
without the user doing anything wrong, and when it does the system
will say what changed and why. Until that clause exists, decision 14
is a promise the coverage engine cannot keep, and every flip notice
the package designs will land as a contradiction of the arm-time
disclosure instead of as its fulfillment. (One boundary on the
interim copy proposed in Challenge 1: naming the re-pricing
mechanism attributes the instability to ZenithGrid's own math.
14b forbids blame-shifting the *Coinbase* limitation; it does not
forbid — and Louis's honesty rules require — owning our own.)

---

## What survives intact

Challenges were attempted against the following and failed to land;
the package may rely on them:

- **The state model itself** — persisted per-(item, account) coverage
  state with basis, input vintage, and config fingerprint; single
  Python writer; Rust reads, never diffs (C §2). No hunt found a
  contradiction in it; it is the precondition for everything Louis
  asked, and the fingerprint alone kills a whole class of
  misattribution (user edits discovered later wearing a drawdown's
  clothes).
- **Classification before declaration** as an architecture (C §4) —
  the failure in Challenge 1 is the `item_payment` row of the table
  applied to unsegmented math, not the classifier's existence.
- **The audit payload** — occurred_at vs detected_at recorded
  separately, prior/new amounts, cause ref, notified flag (C §5).
  The latency is at least never hidden by the record.
- **The baked report is never rewritten**; the decision-8 frame
  carries the live "coverage changed since this report" banner
  (C §6.5). Exactly right under decisions 8 and 15.
- **Mid-window doctrine** — an engaged hold is never resized by a
  drawdown; the snapshot governs the live window (A §4, C §8 agree,
  consistent with round 1); C's one tone escalation — an external
  withdrawal that underfunds an *active* hold — is proportionate and
  honestly framed ("the user's own withdrawal is the one actor that
  can defeat a hold… make that consequence unmissable, not
  physically prevent it").
- **Re-coverage asymmetry** — automatic, audit-logged, quiet,
  appended to the standing notice; missed windows stay missed per
  round 1; nothing re-arms because nothing disarmed (A §8, C §8).
- **Cause-attribution discipline** — the system never names a cause
  it didn't observe (A §5, C §4.1), the same hygiene as decisions
  10/11 and the auto-release band's "match, never payment confirmed."
  The package is consistent with auto-release-confidence.md
  throughout: inference is labeled as inference, attestation is the
  only thing that earns strong words, and nothing in the coverage
  design teaches the matcher or marks anything paid.

## Rulings requested from Louis (consolidated)

1. **Interim `item_payment` rule** (Challenge 1): Rule-3 notices
   (payment-led, mechanism named) for basis-test losses in a payment
   interval, until flow segmentation ships — or accept suppressed
   notices knowingly. Plus: segmentation named as a predecessor in
   the plan.
2. **Notification timing and channel** (Challenges 2 + 4): first
   notice at first detection vs. after two-evaluation confirmation;
   email primary (C) vs. in-app primary (A); the damping rule for
   repeat flips. Rule on these together with Challenge 3 — they
   interact.
3. **The arm switch** (Challenge 3): committee model with
   greyed/inactive arm presentation (recommended), or literal
   switch-off with its re-arm consequences — ruled on rendered
   versions, not descriptions.
4. **The picker's residue** (Challenge 5): accept reorder-after-the-
   fact as the flip-time agency, with the notice linking to it; and
   whether the calm-time "protect first" pin is recorded as a named
   fast-follow.
5. **The diffuse-cause fallback copy** (Challenge 2 sub-point): the
   decomposition wording that replaces "because of this withdrawal"
   when the evidence can't carry that sentence.
6. **The disclosure's second clause** (Challenge 6): the
   coverage-is-a-current-check sentence added to decision 14's
   arm-time statement.

*Evidence: DECISIONS.md decisions 14, 14b, 15 (esp. (ii)–(iv) and the
floated alternative), 15b, 15c, 15d, 12 (settled fatigue rules), and
the Dec 19 ~00:20 priority principle; coverage-loss-member-a.md
§§2–9; coverage-loss-member-c.md §§2–9; coverage-simulations.md
S2a, S3, S5b, S6e, S7 (Grids A/B, verdicts i–iv), weakness list #1,
closing segmentation §2; auto-release-confidence.md §§3–4 (inference
hygiene the package was checked against).*
