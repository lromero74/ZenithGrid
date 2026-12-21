# Trade Hold Committee — Round 3, Member C (Data Model & Surfaces)

**Mandate:** Louis reopened U-1 with two arguments — (1) an
earlier-rescheduled pull means "we need to reserve those funds sooner";
(2) a later pull "may not reconcile right away," so reconciliation
windows matter. He then clarified (Dec 19 ~00:18 PST) that this is a
brain dump, not a decision: the committee is to consider it wisely and
may tell him he is wrong. He also stated a settled priority principle:
a covered, hold-tagged expense outranks every competing use of the
funds; a bill in arrears with fees is the expensive error, a missed
DCA opportunity is minor. **Criterion (Louis's): shipped behavior must
match what a reasonable user expects — no "that's not how I expected
this to work," in either direction.**

**My charge:** attack my own round-2 B-1 in posting terms. B-1 measured
the merchant's ACT against a CORRECT anchor. Both halves of that frame
were wrong, and I knew the second half was wrong when I wrote it — B-3
established that the feed's single timestamp is a posting date, and the
account experiences postings, not acts. This memo recomputes. Where
Louis's argument fails on the data, §2 and §7 say so plainly. Where it
succeeds, it succeeds against my own arithmetic, and §3–§5 say that
just as plainly.

All weekdays/holidays below verified against the calendar. "bd" =
business days under decision 4's US-holiday-aware calendar.

---

## 1. The recomputation setup

Four dates per occurrence:

- **N** — the nominal due date (what config says).
- **A** — the anchor: N shifted by the item's configured decision-4
  shift rule. The window is [A − 3bd, A + 3bd] (decision 3).
- **C** — the merchant's charge/pull date (the act). Unobservable.
- **P** — the observed outflow date: when the debit posts and the
  balance actually drops. This is the only date the system ever sees
  (decision 10e: the feed carries one timestamp, a posting date) and
  the only date the account experiences.

B-1 computed C − N and assumed A was correct. The hold does not
protect against C; it protects the balance against P. And A is not
correct by default: decision 4's shift rule is, per decision 12's own
premise, a guess the user makes at setup, and it stays a guess until a
learned rule is proposed and accepted — a process round 2 itself
timed at months.

Two arithmetic facts drive everything below:

- **Prior-bd and next-bd of any nominal are exactly 1bd apart.**
  Business-day counting steps over weekends and holidays, so the two
  candidate shifted dates are always adjacent members of the
  business-day sequence — even inside a cluster. (Nominal Sat Dec 26,
  2026, with Fri Dec 25 a holiday: prior bd = Thu Dec 24, next bd =
  Mon Dec 28, and Thu Dec 24 + 1bd = Mon Dec 28.) Maximum possible
  disagreement between the configured shift rule and the merchant's
  actual rule is therefore **1bd**, in either direction.
- **Posting lag is one-directional and ≥ 0.** A posting never precedes
  the act. Measured in bd it is usually 0 (same-day settlement) or
  +1bd (weekend initiation settling next business day; after-cutoff
  origination; standard ACH effective dating). This asymmetry is the
  whole story: lag can only push P later than C, never earlier.

## 2. The before side: Louis's claim (1) fails in posting terms

Louis: a pull rescheduled a day earlier for a weekend/holiday means
"we need to reserve those funds sooner since it will be withdrawn
sooner." True of the pull relative to N. Not true of the pull relative
to the hold, and the hold is the thing being designed.

The earliest observable outflow in the entire modeled space:

- Merchant pulls prior-bd (the earliest rule there is): C = N − 1bd.
- Posting lag ≥ 0, so P ≥ C = N − 1bd. **No mechanism in the data
  moves money out before the merchant's earliest possible act.**
- Worst anchor error on this side: config says next-bd (A = N + 1bd)
  while the merchant pulls prior-bd (P = N − 1bd). Window opens at
  A − 3bd = N − 2bd. The money leaves at N − 1bd — **one full
  business day after the hold engages.**
- With a correct anchor (A = N − 1bd), the window opens at N − 4bd:
  3bd of slack.

Minimum before-side slack across every combination of configured
rule, merchant rule, and posting behavior: **1 business day.** The
funds are, by construction, already reserved sooner than any
rescheduled pull can arrive. Widening the before side on unaccepted
predictions (B's union rule) would buy coverage against a case the
recomputation shows cannot occur, at the price round 2 already
established: idle capital levied on inference, every cycle,
indefinitely — which is itself an expectation failure in the cheap
direction ("why is my money parked three extra days every month for a
bill that never comes early?"). On claim (1), Louis is wrong, and
round 2's rejection stands — strengthened, because posting terms make
the before side *more* contained than act terms did, not less.

One honest caveat, so the record is complete: this containment covers
every shift rule in the hypothesis space (prior / on-the-day / next)
and even a hypothetical 2bd-early merchant rule. A merchant who
habitually pulls 4+ business days before the nominal date would escape
— but that is not a shift behavior, it is a wrong nominal date in
config, and no window geometry fixes a wrong N. Learning (decision 12)
and the user's own edit fix N.

## 3. The after side: B-1's slack figure was wrong, and the real exposure is settlement, not shift

### 3.1 Posting lag alone manufactures observed displacement

B-1's hypothesis space described merchant rules. In posting terms, a
merchant with **no shift at all** produces a displaced observation:

- Nominal Sat Dec 26, 2026. Merchant charges on the day (Saturday).
  The charge settles the next business day: P = Mon Dec 28.
  **Observed displacement: +1bd, merchant shift: zero.**
- Nominal Sat Jan 16, 2027. Merchant charges on the day. Mon Jan 18
  is MLK Day; the charge posts Tue Jan 19. Observed displacement is
  still +1bd — business-day counting absorbs the cluster — but the
  money was observably gone **three calendar days** after the charge,
  and a user watching their balance over that weekend sees exactly
  the "hasn't reconciled yet" state Louis described.

This is B-3's point turned from a learning problem into a window
problem: the learner learns the posting pattern (which round 2
accepted, because per decision 6 the account-exit pattern is what the
hold cares about). The window must survive the posting pattern too.
B-1 never checked.

### 3.2 The corrected worst case: 1bd of slack, not 2 — and a tie one settlement day further

Stack the adverse elements, each individually ordinary, all relative
to the anchor (the only frame the window knows):

| Element | Cost |
|---|---|
| Config/merchant shift disagreement (max, §1) | +1bd |
| Merchant shift itself, correctly configured | +0bd (inside A) |
| Posting lag (standard: weekend/cutoff/ACH effective dating) | +1bd |

Concrete calendar, Christmas 2026. Item nominal **Sat Dec 26, 2026**.
The user's setup guess (decision 4) is "prior business day," so
A = **Thu Dec 24**; window = [Mon Dec 21, **Wed Dec 30**]. The
merchant actually pulls next-bd: C = **Mon Dec 28**. Standard
settlement posts it **Tue Dec 29** = A + 2bd. **Slack before release:
1 business day** — half what B-1 advertised. B-1 got 2bd because it
compared the merchant's act to a correct anchor and charged nothing
for posting; neither assumption survives contact with the system's
actual state (anchors are guesses; balances move at posting).

One further settlement day — the charge submitted after Monday's
cutoff and settling Wednesday, a T+2bd posting, uncommon on
Coinbase's card rail but unremarkable across rails generally — puts
P = **Wed Dec 30 = the release date itself**. At the boundary, the
outcome depends on intraday ordering: if the hold releases at the
start of Dec 30 and the trader commits the funds before the posting
lands, the bill pulls against money that is no longer there. That is
the expensive error under Louis's priority principle, produced by a
stack of three individually common events. "Things happen" is, on
this side, arithmetically fair.

Strict escape (P strictly beyond A + 3bd) requires a ≥2bd settlement
lag stacked on maximal rule disagreement, or merchant slippage (a
biller whose batch runs late — behavior no shift rule models). I
found no standard-rail case that escapes outright. **So B-1's
headline — "the window contains every case" — survives only in the
narrowest technical sense, with its margin halved and its frame
corrected, and containment was never the right question.** The right
question is §4's.

### 3.3 What no window arithmetic covers

Two after-side realities sit outside shift geometry entirely:

- **Re-presentment.** If a pull fails (e.g., a partially covered item
  under decision 2 whose uncovered remainder was traded), ACH rules
  permit re-presentment days later, far outside any ±window. No
  widening fixes this without holding the full amount, which decision
  2 declined. Recorded as a known boundary, not a design defect —
  but it is a second sense in which "100% covered" was never a true
  sentence, and Louis's skepticism toward it was warranted.
- **Bank-side reconciliation.** Per decision 6, many bills are paid
  by the user withdrawing to a bank. Once the withdrawal leaves the
  account, a hold inside the account has nothing left to act on —
  whether the bank credits it Tuesday or Thursday is outside this
  system's reach, and holding *other* funds does not reconcile it.
  Louis's reconciliation point has force only where the money has
  not yet left: direct pulls against the account, and the
  not-yet-withdrawn case. I scope §5's mechanism accordingly and do
  not pretend otherwise.

## 4. The decision-10 problem: the fixed end predates the observation machinery

The deeper flaw in round 2's after-side position is not arithmetic.
Decision 10 chose a fixed window end in a world where the alternative
was amount-only guessing: "matching a withdrawal to a specific bill
by amount alone would be guesswork that releases holds wrongly."
Decisions 11, 11b, and 11c then built the machinery that replaced
guessing with attestation — hints, one-tap verdicts, a real
confidence metric. The synthesis already drew the early-side
consequence: a confirmed payment is a legitimate **early**-release
trigger. Round 2 (me included) never drew the symmetric late-side
consequence:

**At the configured window end, "the calendar reached the date" and
"the payment settled" are now two distinguishable states, and the
system can tell them apart.** If no confirmed payment exists for the
occurrence and no matching outflow has been observed, the system has
positive information — not a guess — that as far as its only
observation channel can see, the money has not left. Releasing on
schedule in that state is a choice to prefer the calendar over the
evidence, in the direction Louis's priority principle prices as
expensive. A user whose $25 Visible hold released on the 30th while
the pull was still in the rail, and whose bot then committed the
funds, experiences precisely the failure Louis named as the worst
one: the bill in arrears, fees on top, and a feature that did the
opposite of what it was for. That is the "that's not how I expected
this to work" outcome, in its most costly form.

Does deferring release violate decision 10's "never release on
inference alone"? No — it is the principle's other face. The
prohibited act is *releasing* on inference (surrendering protection
on a guess). Extension never releases on inference; it declines to
release on the calendar while settlement is unobserved. Under the
rule proposed in §5, every release still happens on exactly the
grounds decision 10 sanctions: **attestation** (a confirmed payment),
**the user's own hand** (manual release), or **a fixed bound** (the
cap — the same species of rule as decision 10's fixed end, relocated
for unsettled occurrences). This is nonetheless an *amendment* to
decision 10's rule text ("the hold releases when the after-window
ends"), and it should be taken as one, openly — not smuggled in as a
reinterpretation.

Note also what this mechanism is not: it is **not B's union rule**,
and adopting it does not rehabilitate the union rule. Union widening
acts on a *prediction about dates*; it is blind to whether this
occurrence's money actually moved; it taxes every cycle of every
item forever; and it is absent exactly when the risk is highest — an
item's first cycles, when no learned hypothesis exists to widen with
(the §3.2 stack needs no learning to occur; it needs only a setup
guess and a slow rail). Settlement-aware release acts on *this
occurrence's observed state*, costs extra days only for occurrences
whose payment has not been seen — the ones actually at risk — and
works from an item's first occurrence, before any learning exists.
Louis's instinct (do not trust the fixed end) is right. B's
instrument for it was wrong. The instrument that matches the failure
is evidence, not prediction.

## 5. Recommended rule (exact wording)

**Amendment to decision 10 — settlement-aware release:**

> A hold releases at the configured window end **if the occurrence
> is settled by then**. An occurrence is settled when a payment hint
> for it has been confirmed (decision 11) or the user has released
> the hold manually. **If the window end arrives with the occurrence
> unsettled — no confirmed payment — the hold does not release on the
> calendar.** It extends one business day at a time, re-evaluated
> each business day, until the first of:
>
> (a) a payment hint for the occurrence is confirmed — release, per
> decision 11;
> (b) the user releases manually — always available, always logged;
> (c) a hard cap of **3 additional business days** past the
> configured window end — release unconditionally, logged and
> surfaced as "released without a confirmed payment."
>
> An observed outflow with an **unanswered** hint does not end the
> extension; the user's verdict does (confirm releases; reject
> continues the extension toward the cap). Extension applies only to
> holds that engaged (covered at window open, decision 2), never
> changes the held amount, and is independent of learned state — it
> depends only on the occurrence's own settlement state, so it
> protects an item's first occurrence exactly as it protects its
> fiftieth.

**Before side — no change, stated for the record:**

> No amendment to window opening. In posting terms the earliest
> observable outflow for any shift rule in the modeled space is
> 1 business day before the anchor under the worst configuration
> error; the window opens 3 business days before the anchor.
> Pre-acceptance widening of the before side (the union rule) is
> rejected again, on corrected arithmetic.

**Cap sizing, under the asymmetry:** +3bd doubles the after-side in
the worst case (6bd total). It covers the §3.2 standard stack (A+2bd)
with a full business day to spare, absorbs one further day of
merchant slippage, and bounds the cost of the truly vanished payment
(a skipped cycle, a bill quietly paid elsewhere with the hint
ignored) at three extra days of one item's covered amount. A +2bd
cap would merely re-create the boundary tie one day later. Under
Louis's weighting — arrears and fees versus a few days of idle
covered funds — erring long is the cheap direction; +3bd it is. Like
decision 3's numbers, it is a global default, tunable by Louis; not
per-item in v1.

**Interaction notes:** extension days overlap the next occurrence's
window for short-cycle items; decision 5's sum rule already governs
overlapping holds, no special handling. DCA/safety gating (decisions
1, 9b) continues during extension — that is the point — and the badge
must attribute those gated days to the unsettled occurrence (§6).
Percent-of-income items (decision 7) extend on their snapshotted
amount unchanged.

## 6. Data and surface consequences

**What gets recorded.** Round 1 kept window state derived (config +
clock, no state machine). Settlement state is not derivable from
config + clock — it depends on observations and verdicts — so the
feature acquires one stateful record it did not have:

- **One occurrence row per engaged hold** (new table, keyed
  `(item_id, account_id)`, occurrence identity = nominal date):
  nominal date, anchor date, window start/end as computed at
  engagement, snapshotted held amount (decision 2/7), settlement
  state, matched `transfer_id` (nullable, SET NULL per repo FK
  doctrine), extension days used, `released_at`, and `release_reason`
  ∈ {`confirmed_payment`, `manual`, `window_end`, `cap_unsettled`}.
  Created at window open by the same single Python evaluator that
  computes hold state; read as plain data by the Rust report path —
  the round-2 parity doctrine (one writer, many readers) applied to
  facts, not statistics.
- **Audit log (decision 9) gains:** `hold_extended_unsettled` (one
  event per extension business day, snapshotting item name, expected
  amount, anchor, days extended so far, and the fact "no confirmed
  payment observed"), `hold_released_cap` (the loud one: released
  with no confirmed payment), and release events now carry
  `release_reason` — decision 9's "why didn't my bot trade on the
  12th?" must be answerable as "the Visible hold was in extension
  because its payment had not been seen," not merely "window."
- **Learning hygiene:** an occurrence that reaches the cap is an
  audit fact, **never** an observation — it must not teach the
  matcher an amount or a date (nothing was confirmed). Conversely,
  an outflow observed during extension, once confirmed, is an
  ordinary observation whose posting date teaches the shift facet —
  correctly, since the posting pattern is the account-experienced
  pattern the hold exists to survive (§3.1).

**What the surfaces show.** Copy follows Louis's priority principle:
the hold exists so the bill gets paid, full stop; no surface ever
frames holding as the problem.

- **Item row, at window open (extensible items):** the hold state
  copy states the full rule up front — "Holding $25.00 for Visible,
  Dec 21–30; holds until the payment lands, up to 3 extra business
  days" — so an extension is never a surprise when it happens.
- **Item row, during extension:** "Still holding $25.00 for Visible —
  the payment hasn't landed yet. Holding up to Wed Jan 6 so the bill
  gets paid." If a hint is pending: the hint sits in its decision-11
  place with its decision-11c confidence, and the row says answering
  it ends the hold either way ("Confirm it and the hold releases;
  reject it and we keep holding").
- **Cap release:** a visible notice, not just a log line — "Released
  Jan 6: we never saw the $25.00 Visible payment. If it left another
  account, nothing to do; if it hasn't been paid, check this bill."
  This is the expectation criterion applied to the failure direction:
  the system says what it does not know, at the moment it stops
  protecting.
- **Budget view / occurrence surfaces:** settlement state rides the
  same per-item enrichment channel as hints: `paid ✓ (confirmed)` /
  `payment seen — confirm?` / `not seen yet — still holding` /
  `released — no payment seen`. One story, one place: hint,
  confidence, hold state.
- **Report (baked):** an occurrence in extension bakes that state and
  its reason into the item's hold line; a cap-released occurrence
  bakes "released without a confirmed payment." No controls —
  consistent with round 2's ruling that decision 8's alignment rule
  governs toggles, not state display.
- **Decision-9b badge during extension:** gated deals attribute to
  the unsettled occurrence ("held for Visible — payment not yet
  seen"), preserving the audit chain from a gated DCA to its true
  cause.

## 7. Where Louis is wrong — plainly, as instructed

1. **Claim (1), the before side, does not survive the recomputation**
   (§2). The reserve already engages sooner than any rescheduled
   pull can observably arrive; the margin is ≥1bd in the worst
   configuration and 3bd in the aligned one. "Reserve sooner" is a
   property the design already has.
2. **Reconciliation at the bank is out of this system's reach**
   (§3.3). Once a withdrawal leaves the account, no hold inside the
   account reconciles anything. The reconciliation concern is real
   only pre-exit, and §5 is scoped to exactly that.
3. **The remedy his argument first pointed at — widening windows on
   predictions — remains the wrong instrument** (§4): blind to this
   occurrence's settlement, a perpetual tax, and absent at cold
   start when the §3.2 stack is most likely. What his argument
   actually justifies is narrower and stronger: distrust the fixed
   end when settlement is unobserved.

And where he is right, against my own round-2 text: "100% covered"
was false comfort. B-1's 2bd of after-side slack is really 1bd under
the standard stack; the tie at the release date is one ordinary
settlement day away; and decision 10's fixed end was designed before
the system could observe settlement at all. The committee priced the
calendar as evidence. It isn't. The balance is.

## 8. Verdict

**Round 2 upheld in part, amended in part.**

- **Upheld:** config governs until acceptance; predictions stay
  display-only; the union rule stays rejected — now on corrected
  arithmetic and on wrong-instrument grounds. The before side needs
  no change of any kind.
- **Amended:** decision 10 gains settlement-aware release (§5's exact
  wording), with the occurrence record, audit events, and surface
  copy specified in §6. This is the reconciliation window Louis
  asked the committee to take into consideration — implemented as
  evidence-gated extension with a hard cap, not as a wider guess.
- **Net effect on U-1:** closed, but not as either side originally
  framed it. Windows never wrap predictions. Windows do stop
  pretending that a date passing is the same thing as a bill being
  paid.

*— Member C, data model & surfaces. Round 3.*
