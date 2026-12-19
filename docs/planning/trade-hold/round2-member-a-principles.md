# Committee Memo — Round 2, Member A (Money Principles + Product Semantics)

**Question under review (Louis, Dec 19, 2026, ~00:01 PST; DECISIONS.md #12):** confirmed payment hints (decision 11) build a per-item history of actual pull dates and amounts. Should the system (a) learn each merchant's weekend/holiday shift behavior from that history, (b) detect cadence mismatches (configured monthly, reality a 30-day cycle), (c) predict actual pull dates, and (d) propose config corrections the user accepts, edits, or dismisses — nothing changing silently?

**Lens:** principles and user experience. Design only; no code was changed. This memo builds on decisions 3, 4, 10, 11, 11b and the round-1 record.

---

## Verdict up front

**Approve, with conditions.** This is the natural completion of decisions 11 and 11b: the hint system already asks the user to attest to facts the system found; letting those attestations accumulate into a picture of how each bill actually behaves is the same bargain extended over time. It also serves the trade hold directly — decisions 3–4 anchor windows to a scheduled date that today is partly a guess (decision 4's shift rule is a default Louis accepted provisionally, recorded as flippable, not knowledge). Learned shift behavior converts that guess into evidence.

But a proposal is not a hint, and the design must not pretend otherwise. A hint asks the user to confirm something the user knows and the system found. A proposal asks the user to endorse something the *system inferred* and the user probably never noticed. Same yes/no shape, reversed epistemics. Nearly every condition below exists to keep that difference visible.

---

## 1. When is a proposal trustworthy enough to show?

### 1.1 One observation is an anecdote — but count the right denominator

A flat "three observations" rule sounds prudent and is wrong for half of this feature, because the two pattern types accumulate evidence at completely different rates:

- **Cadence** is observable every cycle. A monthly item produces a new interval every month. Evidence accrues on schedule.
- **Shift behavior** is observable only when the nominal date lands on a weekend or holiday. A monthly bill's due date lands on a Saturday or Sunday roughly 2 months in 7, and on a federal holiday far less often. Demanding three shift observations can mean demanding a year or more of calendar time before the system may speak — by which point it has watched the user eat several mis-anchored windows in silence. That is not prudence; it is the system withholding homework it already did.

So the threshold must be stated per pattern type, in terms of *relevant events*, not bills paid:

- **Shift proposal:** at least **2 relevant events** (nominal date on a non-business day) that shifted the **same direction**, and **zero contradicting events** in the item's confirmed history. Two-for-two the same way is a pattern worth one sentence of the user's attention. Two-for-three is mixed behavior (§4.3) and earns no proposal.
- **Cadence proposal:** at least **3 intervals** (4 confirmed pulls) all consistent with the proposed cadence, with at least 2 of them inconsistent with the configured cadence. The bar is higher than for shift, deliberately: a wrong shift rule misplaces a window by a day in some months; a wrong cadence corrupts *every* future predicted date. Error cost sets the evidence bar.
- **The provenance asymmetry:** decision 4's shift value is, for most items, a default the user never touched. Correcting a default is correcting *our guess*, not the user's decision, and the 2-event bar above is calibrated to that. If the user personally set the shift rule or the schedule, the bar rises by one consistent observation, and the proposal copy must name the conflict ("you set *next business day*; the last three pulls all came the business day before"). Overriding a guess takes less proof than overriding a decision. (§3 develops this.)

### 1.2 Convey confidence as evidence, never as a score

No percentages, no "87% confident," no confidence meter. A percentage claims a precision that a sample of three cannot support, and worse, it invites the user to treat the number as a guarantee and stop reading. The honest unit of confidence here is the count, and decision 11b already established the idiom: the hint shows the difference ("$25.40 — 40 cents more than usual") rather than rating itself. Proposals should do the same:

> **Visible — looks like this pulls the business day before when the date lands on a weekend.** Pulled early the last 2 times: Fri Sep 18 and Fri Aug 14, both ahead of a Saturday due date. **[Use prior business day] [Edit] [Dismiss]**

The user can weigh "2 out of 2" for themselves in one glance. The evidence is the confidence display. Anything more processed is the system grading its own homework.

### 1.3 The materiality bar: don't propose what the window already absorbs

Decisions 3–4 give every armed item a window of 3 business days before and after the anchor. A one-day shift in the actual pull date is *already inside that tolerance* in most configurations. A proposal whose acceptance changes nothing material — the predicted date moves a day, the window still covers it comfortably, no hold accuracy is gained — is noise wearing a lab coat, and each one spends user attention that real proposals will later need.

Rule: **a proposal is shown only if accepting it would change a future predicted pull date in a way that matters to the hold** — the shift is systematic and recurring (the item's dates will keep landing on weekends/holidays), or the cadence error compounds (a 30-day cycle drifts ~5–6 days per half-year against a monthly config, which walks the pull clean out of a ±3-business-day window within two quarters). Cadence drift clears the materiality bar easily; a single observed early pull does not, and under §1.1 it never reaches the threshold anyway. This bar is the feature's main defense against becoming a drip of trivia.

---

## 2. Presentation and fatigue

### 2.1 Proposals live on the item, and wait there quietly

A proposal is a property of one item, so it belongs where that item already lives: the items list/editor row and the report surfaces, in the same enrichment channel decisions 8 and 11 already use. It must never be a modal, a push notification, a badge count demanding clearance, or an inbox. The reasoning is decision 11's own principle, applied one level up: the user encounters the proposal *while already looking at the item*, in a moment when the question is relevant. A proposal that interrupts is a nag; a proposal that waits on the row is a hint. The user who never opens the budget screens loses nothing by never seeing proposals — the holds still run on config — so there is no justification for escalation of any kind.

### 2.2 One proposal per item, strongest first

If an item has both a shift pattern and a cadence pattern, show one proposal — the cadence one, since it corrupts more future dates — and let the second surface after the first is answered and new evidence accrues. Stacked proposals on one row recreate the homework pile decision 11 exists to prevent.

### 2.3 Dismiss must mean something durable

This is where suggestion systems go to die. If "Dismiss" means "ask me again next month with the same three data points," the user learns within two cycles that proposals are spam, and the *good* proposals start getting dismissed unread. Rules:

- **Dismissal is recorded against the evidence, not just the proposal.** Dismissed with evidence set E means: do not re-show until the evidence materially changes — a new consistent observation arrives, or behavior changes kind (see §4.2). Same evidence, no re-ask. Ever.
- **An edit is also an answer.** If the user edits the proposal into their own value, or sets the shift rule/schedule manually anywhere, that aspect of the item is answered. Learning stops proposing for it (§3.2). The user must never have to dismiss the same question twice in different costumes.
- **No accept-all, no batch.** Each proposal is one item, one decision. The moment a "apply all suggestions" button exists, the evidence display becomes decoration and §4.1's failure mode becomes the normal path.
- **Ignoring a proposal is free.** It sits on the row, inert, indefinitely. No expiry pressure, no escalation, no summary nag ("you have 3 pending suggestions"). A pending proposal changes nothing about how the item behaves (§3.1), so there is no cost to leaving it unanswered — and the design should say so by its silence.

---

## 3. Configured intent vs. learned evidence: who wins

### 3.1 While a proposal is pending, config wins — completely

This is the sharpest question in the round, because Louis's proposal text says windows "should wrap the PREDICTED actual pull date," and it is tempting to let a strong prediction move the window before the user answers. Resist it. Decisions 10 and 11 rest on one load-bearing rule: **the system never acts on inference alone.** A pending proposal is inference the user has not endorsed. If windows quietly anchor to predicted dates while the proposal sits unanswered, then (a) the user's config no longer describes the system's behavior, (b) the audit log (decision 9) starts recording holds the user cannot explain from anything they set, and (c) "why didn't my bot trade" gains a new, worse answer: "because we predicted." The proposal *is* the mechanism by which a prediction earns authority. Until it does, prediction is display-only: the item may show "expected actual pull: Fri Dec 15" as information — a forecast label, exactly as decision 11 shows hints as information — while the window stays anchored to config. Display is not action, and the line between them is the whole design.

On acceptance, the learned value *becomes* config, and windows anchor to it from the next occurrence. One source of truth for behavior (config), one for information (evidence), never blurred.

### 3.2 Three provenances, and the user can see which is which

Once learning writes into the same fields the user writes into, a value can have three origins, and they are not equal:

1. **User-set** — the user typed or chose it. This is intent. It is *pinned*: learning does not propose against it except under §1.1's raised bar and §4.2's changed-behavior rule, and the proposal must frame itself as contradicting the user's own setting.
2. **Default** — decision 4's next-business-day convention, never touched. This is our guess wearing the config's clothes. Learning may correct it at the normal evidence bar.
3. **Learned-and-accepted** — the user accepted a proposal. This looks like config but is not intent; it is a ratified inference, and it must *remain re-questionable*. If later pulls contradict it, that contradiction is new evidence and generates a fresh proposal (§4.2).

Therefore: **provenance must be stored with the value and shown on the item** ("you set this" / "default" / "learned from your last 4 payments — accepted Dec 19"). This is not metadata for its own sake. It is how the user stays in charge: at any moment they can see which parts of their configuration they wrote and which parts the system wrote with their permission, and a one-tap "clear learned behavior" per item returns the item to config-plus-defaults. A learned value that is laundered into indistinguishable config is a value the user can no longer audit — and a system the user cannot audit is a system the user eventually stops trusting or stops reading, both fatal to this feature (§4.1).

### 3.3 The user's manual override always outranks the learner

Decision 4 gave the user a per-item shift rule precisely so their knowledge ("this biller always takes it the Friday before") beats any default. Proposal 12 must not demote that to a suggestion the system lobbies against. Rule: a manual edit to an item's shift rule or schedule **pins that aspect**; the learner keeps recording observations (they cost nothing and feed hints) but does not propose on the pinned aspect unless new observations *repeatedly contradict the user's own setting* — and then the proposal is framed as exactly that contradiction, with the user's setting quoted. The user can also unpin by clearing their value back to default, which re-opens learning at the normal bar. Authority flows one way: user > accepted learning > default.

---

## 4. Failure modes

### 4.1 The autopilot accept (gravest risk)

Decision 11 deliberately trains a habit: the system shows a hint, the user taps yes, the hint is almost always right, the tap becomes reflexive. That habit is safe for hints because a hint is an attestation about the *past* — worst case, one occurrence is mis-marked. Proposal 12 arrives wearing the same interaction costume, but an accepted proposal rewrites *standing configuration* and steers every future window. Two coincidental early pulls — a bank posting quirk, a one-off merchant batch change — become, after one reflexive tap, a permanent rule that mis-anchors the item indefinitely. And the failure is silent: nothing looks broken; the hold just engages a day early forever, idling capital (round 1's core cost) with no surface announcing it.

Mitigations, all required, none sufficient alone:

- **Proposals must look different from hints.** Different visual weight, evidence inline in the proposal itself (never behind a tap), and the accept control restates the consequence, not just the value: "Use prior business day — future holds will anchor to the predicted date." A user tapping through should have to trip over what the tap *does*.
- **Reversibility in one tap.** Every accepted proposal can be undone from the item ("revert to your setting / the default") without editing fields. An accept that is cheap to reverse is an accept the user can afford to make quickly; an accept that is buried is a trap.
- **The audit log records proposal events** — shown, accepted, edited, dismissed — with the evidence snapshot that prompted them (decision 9's log is the natural home). When a bad accept is discovered, the record answers "why does this item think Visible pulls early?" in one lookup.

### 4.2 The merchant changes its behavior

Merchants change processors, billing platforms, and policies; a rule learned in 2026 can be wrong in 2027 without anything "breaking." Two consequences. First, learning must weight recent observations over old ones and must treat contradiction as information, not embarrassment: two consecutive pulls that violate an *accepted learned* rule generate a new proposal ("Visible's last two pulls landed on the due date itself — drop the prior-business-day rule?"). Second, this is exactly why §3.2's provenance matters: a learned rule carries an implicit confidence that decays; a user-set rule does not, and must not be auto-questioned on the same trigger. If both are stored as undifferentiated config, the system cannot know which rules it is allowed to doubt.

### 4.3 Mixed behavior is a real answer, and the answer is silence

Some billers are genuinely inconsistent — Friday one month, Monday the next, depending on their batch timing. Forcing a binary shift rule onto mixed evidence manufactures a rule that is wrong half the time and *confidently* wrong, which is worse than the honest default. Under §1.1's consistency requirement (zero contradicting events), mixed items simply never generate a shift proposal. What they may generate, at most, is information on the item ("this one lands the day before or the day after — no consistent pattern"), offered once, with no action attached. And note: the ±3-business-day window the user already approved absorbs ±1-day inconsistency by design. Mixed shift behavior is a case the existing windows already handle; the proposal system should leave it alone.

### 4.4 Learning the rail and blaming the merchant

The confirmed-hint history records when money was *observed to move* — a cardspend timestamp, a withdrawal — which is not always when the merchant pulled. Posting lag, weekend settlement on the funding side, and the card-vs-ACH difference (decision 10d/10e: the card feed gives amount and timestamp but no name, matched by inference) all sit between the merchant's act and our observation. The system will sometimes learn the *rail's* behavior and attribute it to the merchant. Two guards: (a) copy must describe observations, not causes — "your payments have actually landed on…" rather than "this merchant pulls…" (Louis's proposal text uses the merchant framing; the shipped copy should not); (b) for the hold's purposes the distinction mostly doesn't matter — the window needs to wrap when money actually leaves, whatever the reason — so this is a copy-and-honesty guard, not a blocker. But cadence inference is more exposed: a consistent one-day posting lag does not change intervals, while a merchant who bills every 30 days *and* a rail that settles variably can produce intervals that mimic drift. The 3-interval consistency bar (§1.1) is the main defense; month-end clamping is the known confounder (a monthly bill on the 31st produces 28–31-day intervals all by itself, and an every-30-days cycle starting Jan 30 clamps too), so cadence proposals for items anchored at month-end need the day-of-month *migration* signature — the pull date steadily walking backward through the month — not merely "intervals averaged 30."

### 4.5 The self-confirming learner

Once anything in the system keys on a prediction, the evidence base can quietly narrow to whatever the current theory expects: hints are offered for spends near the expected date (decision 11's "on or near"), the user confirms those, and the history "confirms" the pattern partly because that is where we looked. Decision 11b's tolerance widens what gets offered, which widens the same risk. The principle to hand Member B: **observations recorded for learning must be all outflows matched to the item, not only those inside the predicted window**, and the evidence shown in a proposal must be the full confirmed record for that item, not the subset that agrees with the proposal. A proposal that shows only supporting evidence is advocacy, not homework.

---

## 5. Does this honor decision 11's principle?

Yes — if it keeps both halves of the bargain:

1. **The system does the homework.** The proposal arrives fully worked: the pattern found, the observations listed, the corrected value pre-computed, the consequence stated. Accepting is one tap; editing means adjusting the proposed value in place (choose prior/next business day; choose the 30-day cycle) — never being dropped into the full item editor to hunt for a field, which would be homework in a trench coat.
2. **The user only answers.** Yes, no, or "this instead." At no point does the system say "your schedule might be wrong, please investigate" — that sentence, in any wording, is a violation. The system's uncertainty is the system's problem; it resolves it by gathering more observations silently until it can make a claim worth a yes/no, or it stays quiet.

The one place proposal 12 stretches the principle is the one flagged in §4.1: decision 11's yes/no attests to the user's own knowledge, while decision 12's yes/no ratifies the system's inference. The principle survives the stretch only if the design keeps the difference legible — evidence in the proposal, consequence in the button, provenance on the value. Strip those, and the feature becomes a machine for converting the user's trust in hints into unexamined config changes. That is the outcome this memo's conditions exist to prevent.

---

## Recommendation

**Approve proposal 12 with these conditions:**

1. **Per-pattern evidence bars:** shift — 2 consistent relevant events, 0 contradictions; cadence — 3 consistent intervals, ≥2 inconsistent with config, day-of-month migration required for month-end items. +1 observation on either bar when the value being corrected was user-set.
2. **Confidence is shown as the evidence itself** (counts and dates), never as a percentage or score.
3. **Materiality bar:** no proposal whose acceptance wouldn't change a future predicted pull date in a way that matters to the hold window.
4. **Config governs until acceptance.** Pending proposals are display-only ("expected actual pull: <date>"); windows never move on inference.
5. **Provenance is stored and displayed** for every learnable value (user-set / default / learned-accepted), with per-item one-tap clear of learned behavior. User-set values are pinned against proposals except on repeated direct contradiction, framed as such.
6. **Dismissal binds the evidence set:** no re-show without materially new evidence; an edit or manual setting is also a final answer for that aspect. No accept-all, no batching, no pending-count nagging, one proposal per item at a time, proposals only on the item's own surfaces.
7. **Accepted proposals are one-tap reversible**, and proposal events (shown/accepted/edited/dismissed, with the evidence snapshot) go in the decision-9 audit log.
8. **Copy describes observations, not merchant intent** ("payments landed on…", not "this merchant pulls…").
9. **Mixed evidence produces no proposal** — at most a one-time informational note with no action attached.

## Strongest objection

If conditions 4 and 5 are cut, I would vote no. The combination is the failure: decision 11 trains the user to tap yes quickly and trustingly; an accepted proposal stored as plain, provenance-free config converts one such tap into a permanent, invisible rewrite of the user's own stated intent — a rewrite the system itself can no longer identify as a guess, and therefore can never re-question when the merchant's behavior changes. The feature would then do the opposite of its purpose: instead of the user's config converging on reality, reality-based guesses would silently harden into config, and the first wrong one the user rubber-stamps teaches them to dismiss all future proposals unread. Provenance and config-governs-until-accepted are not polish; they are what makes the user's yes mean something.

## Questions for Louis

1. When a proposal is pending and unanswered, is display-only prediction ("expected actual pull: Fri") acceptable, with windows staying on your configured date until you accept — or do you want strong predictions to move windows pre-acceptance? (My strong recommendation: display-only.)
2. Should "clear learned behavior" exist per item, or is reverting individual accepted proposals enough?
3. For items where you personally set the shift rule at setup, should the system ever propose against your setting (my position: only on repeated direct contradiction, with your setting quoted back to you)?

*— Member A, money principles + product semantics, round 2*
