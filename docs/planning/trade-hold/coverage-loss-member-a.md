# Coverage Loss on Drawdown — Member A (Principles / UX Semantics)

**Item:** Decision 15 (coverage loss on drawdown) + 15b (the mirror
case: a withdrawal that IS a covered expense being paid).
**Lens:** user-facing semantics — warning, flip behavior, selection,
notification, re-coverage.
**Method:** code first (all claims below verified in the repo,
Dec 19), then design. No code changed.

---

## 1. What the code actually says (verified)

1. **Coverage is computed, never stored.**
   `compute_expense_coverage`
   (`backend/app/services/expense_service.py:370`) is a pure function:
   items + period + projected income + tax % + account balance →
   per-item status (`covered` 100% / `partial` with shortfall /
   `uncovered` 0% / `blocked` behind an underfunded savings target /
   `funded` for savings targets). Nothing persists a coverage state,
   nothing diffs two computations, nothing notifies. "Covered" exists
   only as the output of the latest run. A Rust port of the same
   waterfall exists (`backend-rs/src/routes/reports.rs:756`), so any
   persisted coverage state must be written by one side and read by
   both, per the standing parity doctrine.
2. **The items list runs it live, in the user's priority order.**
   `GET /goals/{goal_id}/expenses`
   (`reports_generation_router.py:328`) calls it with
   `sort_mode="custom"` — `sort_order` order, i.e. the order the user
   drags items into in the list (`SortableExpenseRow.tsx`, position
   badge `#n/total`) IS the waterfall priority. The endpoint overlays
   `waterfall_status` / `waterfall_coverage_pct` per item; the row
   already renders status language (e.g. "Blocked — need $X").
3. **Expenses are covered on an income basis, savings on a balance
   basis.** Expense coverage consumes `current_income` =
   projected income after tax, where the items-list path derives
   projected monthly income as `account_balance × monthly_rate`
   (rate from the account's trailing returns). Savings targets
   reserve from `remaining_balance` directly. Consequence for 15b:
   the balance is an INPUT to the income projection, so a balance
   dip mechanically moves the projection even when the earnings
   pattern behind it did not change. Any flip detector that diffs
   raw outputs without asking "did the item's own coverage basis
   actually fail?" will cry wolf exactly as 15b fears.
4. **There is no in-app withdrawal path for real accounts.**
   Verified: the Coinbase side is read-only
   (`coinbase_api/account_balance_api.py:18` — "Read-only GET —
   never moves funds"; `transaction_api.py` fetches history only).
   The only withdraw endpoint in the app is paper accounts
   (`paper_trading_router.py:279`, `POST /withdraw`). Real-money
   withdrawals are initiated at Coinbase and only OBSERVED here:
   `transfer_sync_service.py` imports them into
   `reporting.account_transfers` (`transfer_type='withdrawal'`,
   `original_type` e.g. `fiat_withdrawal`, `cardspend`), deduplicated
   per account, **completed transfers only — pending transfers are
   not imported**. Cadence: a scheduler job every 24h
   (`monitor/scheduler.py:119`, first run 20 min after startup) plus
   a user-triggered sync (`transfers_router.py:77`). Manual transfer
   entry also exists (`source='manual'`).
5. **The balance that feeds coverage is a daily snapshot.**
   `get_user_trading_metrics` (`report_data_service.py:25`) reads the
   latest `AccountValueSnapshot`; snapshots are captured on a 24h
   scheduler cycle (`account_snapshot_service.py`). Goal snapshots
   are also daily but store only aggregate (income, total expenses)
   for expense goals — no per-item coverage history exists anywhere.
   **Detection latency is therefore up to ~24h stacked twice**
   (withdrawal completes → next transfer sync; balance snapshot is
   its own daily clock), and the honest copy must never imply
   real-time detection.
6. **No notification inbox exists.** No notifications model in the
   backend; the surfaces that exist are the items list, the
   generated budget report (plus the decision-8 live frame around
   it), and email (`email_service.py`, incl. scheduled report
   email). A persistent in-app notice is a new, small surface, not
   an existing channel to plug into.

**Design consequence of 1+5:** decision 15's "automatically stops
being treated as covered" is already true at every recomputation —
the math cannot stand stale. What does not exist, and what 15
actually commissions, is (a) a persisted last-known coverage state
per (item, account) to diff against, (b) a transition record in the
decision-9 audit log, and (c) a user-visible acknowledgment surface.
The flip is free; the *witnessing* of the flip is the build.

---

## 2. State model: three words the UI must never blur

Round 1 settled armed vs. holding. Decision 15 adds the third state,
and most of the UX risk is vocabulary:

- **Armed** — the user's standing instruction ("hold for this bill").
  User-owned config. Nothing automatic ever touches it (round 2's
  provenance doctrine). A coverage flip NEVER disarms an item.
  Louis's "unchecked/toggled off in effect" (decision 15) is honored
  in the *coverage* display, not by flipping his switch: the toggle
  stays as he set it; the item's status stops saying "covered."
- **Covered** — a computed fact about the next occurrence, as of the
  latest evaluation, on the item's own coverage basis (§1.3). This
  is the thing that flips, in both directions, without asking.
- **Holding** — inside the window, covered at window open, hold
  engaged for the snapshotted amount (round 1). 

Copy rule that follows: the item row carries all three independently
("Hold on · Not covered right now · $0 held this window"), so no
single badge ever has to lie about one state to report another.

---

## 3. The warning (Louis's (i)): where it can honestly live

There is no withdrawal form to warn inside of — for real accounts
the withdrawal happens at Coinbase, where we cannot speak. The
warning therefore lives at the three moments we DO own, plus one
standing reminder:

- **At arm time (primary).** Arming a hold is the moment the user
  forms the expectation "this bill is taken care of," so that is
  where the condition attaches. One short statement alongside the
  decision-14 disclosure (same surface, same moment — the two are
  siblings: 14 says leave the covered funds alone; 15 says what
  happens if the account can't keep the promise):
  > "Covered is checked against your account as it stands. If you
  > withdraw money — for an emergency or anything else — an item
  > can stop being covered. If that happens we'll tell you which
  > items changed. Paying a covered bill itself never counts
  > against you: that's the feature working."
  The last sentence is 15b's requirement placed at the expectation-
  forming moment, not saved for the flip.
- **At the paper-withdraw confirm (the one real in-app path).**
  Paper accounts have an actual withdraw form; it gets the live
  version: before confirming, if the waterfall says the withdrawal
  drops any armed item's coverage, name them inline ("This
  withdrawal leaves Rent and Visible uncovered"). This is the only
  place a *pre*-withdrawal warning can exist, and it proves the
  pattern for any future real-money path.
- **At manual transfer entry.** A user recording a withdrawal by
  hand is telling us it happened; the entry flow can show the same
  consequence line after saving. No blocking, just the fact.
- **Standing short form on armed rows.** While an item is armed, its
  row carries the short reminder next to the toggle: "Covered while
  the account supports it." Not a warning banner — a property label,
  so the flip, if it comes, is the working of a stated rule and not
  a betrayal of one.

What the warning must never promise: instant detection. Given §1.5,
arm-time copy says "we'll tell you" without a clock on it; the flip
notice itself carries the honest timestamps (§5).

---

## 4. The flip (Louis's (ii)): automatic, partial-aware, arm survives

- **Flip = a persisted transition, not a vibe.** On each evaluation
  (hooks that exist today: transfer-sync completion, the daily
  account snapshot, and any items-list/report load), the freshly
  computed per-(item, account) coverage is compared to the persisted
  last-known state. A change writes an audit-log event
  (decision 9: `coverage_lost` / `coverage_regained`, with the
  evaluation inputs snapshotted — balance, projected income, the
  transfer rows in evidence) and updates last-known state. The
  waterfall itself is untouched; this is a witness layer beside it.
- **Partial is a real landing spot, not a rounding error.** Decision
  2 already holds the covered portion. So the flip ladder is
  covered → partial → uncovered, and each step down is its own
  transition with its own notice line ("Rent is partly covered now —
  $1,900 of $2,500"). Because the waterfall degrades the
  lowest-priority item to partial before anything goes fully
  uncovered, most drawdowns produce exactly one partial, not a
  cascade of losses — the notice should say so (§5).
- **An actively engaged hold is not retroactively un-held.** Round 1:
  the hold amount is snapshotted at window open and binds new risk
  for that window. A mid-window drawdown does not rewrite the
  current window's hold (the money may already be gone — that is
  what the hold was racing); the flip applies to the NEXT
  occurrence's window-open test. If the drawn-down balance means
  the held amount is no longer actually there, the hold remains
  what round 1 honestly said it is on a mostly-deployed account —
  a sizing lock, not a vault — and the notice (§5) says the bill
  may not be fully payable from the account, in those words.
  *Flagged extension of round 1:* round 1 settled "uncovered at
  window open = no hold that occurrence; arm survives." The
  mid-window case was not addressed; this memo's reading (snapshot
  governs the live window, flips bind from the next window open) is
  the conservative extension and is flagged for the synthesis to
  confirm.
- **Savings targets flip too, on their own basis.** A drawdown can
  shrink `dynamic_reserved` and open a capital gap, which *blocks*
  every expense below the target (§1.1). The notice must name that
  shape honestly: "Emergency Fund fell behind its target, which
  also pauses coverage for the items below it" — one cause, two
  effects, stated once, not two alarming notices.

---

## 5. The notification (Louis's (iii) + (iv)): witnessed, named, dismissible

**Trigger discipline — where 15's "never silent" and 15b's "never
cry wolf" are reconciled.** The audit log records EVERY transition
immediately (that is the never-silent ledger; nothing is ever only
in the log, see surfaces below). The user-facing notice fires on a
**confirmed** flip: the new state persists across two consecutive
evaluations, or is still in effect at the next daily snapshot.
Reason: the coverage inputs are volatile by construction (trailing
30-day return rate; daily balance snapshots; a pending transfer
invisible until it completes). A same-day dip-and-recover — a trade
settling, a deposit landing — must not generate an alarm the user
learns to ignore; alarm fatigue is how the real flip gets missed,
which is 15b's exact harm. A flip that is real is still in effect
tomorrow and loses nothing by being announced confirmed; a flip
that reversed itself is reported in the item's history as exactly
that ("dipped below coverage on Tuesday, covered again Wednesday —
no action needed"), visible but never alarming.

**Cause attribution — only what the evidence carries.** Louis's
required sentence is "because of this withdrawal, these items…".
The system may write that sentence only when a withdrawal row in
`account_transfers` (new since the last evaluation, on that
account) plausibly explains the flip. When the flip came from a
return-rate move or market drawdown with no withdrawal in evidence,
the copy says "your account balance changed" and does not invent a
withdrawal. Naming a cause we didn't observe would be the
merchant-name mistake all over again (decisions 10/10e): never
present inference as observation.

**Content (bill-first, per the standing copy rule).** One notice per
flip event, naming the bill(s) before any mechanics:

> **Rent is no longer covered.**
> A withdrawal of $2,500 on Dec 18 left this account short of what
> Rent needs. Rent's hold is still on — it just won't hold on
> Jan 1 unless the account recovers. Visible is partly covered
> now ($19 of $25). Everything above them in your list is
> unchanged.

Anatomy: (1) the affected bill, in the headline; (2) the cause,
with amount and date, when evidenced; (3) what it means for the
hold, in one clause (armed survives, next window won't engage);
(4) partials stated with both numbers; (5) reassurance scoped to
what is true (items above in priority are unchanged — the waterfall
guarantees this, so we may say it).

**Surfaces.** (a) A persistent notice block at the top of the
goal's items list — the surface where coverage lives — until
dismissed. (b) The same notice in the decision-8 report frame,
aligned with the affected rows, which also carry their flipped
status. (c) The item rows themselves show the new status from the
first evaluation (the state is never hidden pending the notice).
(d) The audit log entry (decision 9) is the permanent record.
Email is NOT a primary surface: the app already emails scheduled
reports, and a coverage flip inside the next scheduled report is a
fine secondary echo — but an immediate standalone email trains the
same ignore-reflex as a crying-wolf banner, and Louis asked for
acknowledged visibility, not inbox pressure.

**"Acknowledged" — what Louis's word should mean.** The notice
persists until the user dismisses it (one tap: "Got it"). Dismissal
records `seen` in the audit log. That is the whole obligation:
**nothing waits on the dismissal.** The coverage state is already
correct, holds already behave per the new state, trading is never
gated, no queue of unacknowledged notices can pile up into a
homework list (repeat flips while a notice stands append their
lines to the standing notice rather than spawning new ones). This
is the decision-11 line applied to bad news: the system does the
homework; the user's only act is noticing, when they next show up,
on a surface they already visit. A dismissal requirement that
blocked anything would convert information into homework — the
exact failure Louis ruled out in the release discussion.

---

## 6. Louis's alternative — user selects which items lose coverage

**Evaluated against the waterfall, it dissolves into something
better that already exists — with one honest remainder.**

- **The priority order is already the user's selection.** In
  `custom` sort mode the waterfall consumes coverage in list order;
  the user arranges that order by dragging, in calm times, on the
  surface built for it. "Which items lose coverage first when money
  gets tight" and "which items are at the bottom of my list" are
  the same decision stated twice. A flip-time selection would ask
  the user to re-make, mid-emergency, a decision they already made
  at leisure — and worse, it cannot be acted on until they make it:
  between the withdrawal and their answer, the system must either
  keep treating items as covered on math that no longer supports it
  (violates 15(ii) outright) or pick a default anyway (the
  waterfall, wearing a false moustache). A pending choice that
  lingers in a bad state is homework with interest — precisely the
  pattern Louis rejected for releases ("does it come off hold
  automatically?").
- **Partial coverage already softens the cliff the selection was
  meant to manage.** The selection idea imagines a binary: protect
  this one, sacrifice that one. The waterfall's actual behavior is
  gentler — the boundary item goes partial first (decision 2 holds
  the covered portion). The user's real lever over outcomes is
  order + the partial rule, both already theirs.
- **The honest remainder, offered back as a pre-commitment, not a
  flip-time question:** if Louis wants a stronger expression than
  list order, the place for it is a calm-time setting on the item —
  e.g. a "protect first" pin that floats an item's coverage claim
  above list order — set at arm time, changeable any time, never
  demanded during a drawdown. My recommendation: **do not build
  even this in v1.** List order + partial already express every
  preference the selection would, and a second priority mechanism
  creates two sources of truth for one decision (the round-2
  provenance lesson). Record the alternative as considered and
  answered by the existing order, and let Louis overrule if he
  wants the pin as a named feature.

**Recommendation: waterfall order decides, because the user
decided the waterfall order.** The flip notice (§5) names what the
order produced; if the user disagrees with the outcome, the fix is
reordering the list — one drag, effective at the next evaluation,
no dialog.

---

## 7. The mirror case (15b): a covered bill being paid is the feature working

This is the case that breaks naive implementations, so it gets its
own semantics, stated as rules:

- **Rule 1 — judge every item on the basis it was covered on.**
  An expense covered by projected income is not "uncovered because
  the balance dipped." The flip test is: under the same coverage
  model, does the item's NEXT occurrence still clear? A covered
  payment consumes the resources it claimed — the waterfall
  re-derives, the paid item's next occurrence takes its place in
  line, and if every upcoming occurrence still clears, **nothing
  flipped**, whatever the balance did. The numbers on the report
  move (projection reshuffles); the coverage states do not. A
  reshuffle is presented as updated numbers, never as an event.
- **Rule 2 — a withdrawal that matches a covered occurrence is a
  payment, not a drawdown.** The decision-11 machinery already
  matches outflows to occurrences by amount + date. When an
  observed withdrawal matches an armed, covered item's occurrence
  in its window, the evaluation classifies it as that item paying
  — and the presentation is the success path: the item shows its
  paid state (hint to confirm, per decision 11; the state does not
  wait on the tap), and no coverage-loss notice is generated for
  effects downstream of that payment that Rule 1 says are not
  losses. Louis's example, end to end: the $2,500 rent withdrawal
  lands; Rent shows paid; the remaining items are re-checked for
  their upcoming occurrences; they are covered, due in their time;
  the user sees a paid bill and a quiet list. **That silence is not
  decision 15's forbidden silence** — nothing was lost, so there is
  nothing to witness. 15's "never silent" governs losses; 15b's
  "never cry wolf" governs non-losses; the classifier between them
  is Rules 1+2, and where classification is genuinely uncertain
  (an unmatched withdrawal near a due date), the system presents
  the neutral fact ("a withdrawal of $2,500 posted Dec 18; Rent
  was due about now — if that was Rent, tap to confirm") through
  the existing hint, not through an alarm.
- **Rule 3 — when a covered payment genuinely uncovers something
  else, say which half happened.** It can occur: rent is paid, and
  the account that remains truly cannot also carry the item below
  it. Then the notice fires — but its first line is the success:
  > "Rent was paid — that's the $2,500 withdrawal. It leaves
  > Visible uncovered for Jan 1."
  The user is never left to reconstruct that the scary notice and
  the bill they paid are the same event. Alarm attaches only to
  the actual loss, and the cause named is the payment, proudly,
  not a mystery withdrawal.

---

## 8. Re-coverage: the reverse direction

- **Automatic and symmetric in state, asymmetric in volume.**
  When funds return (deposit observed, or the projection recovers)
  and an item's next occurrence clears again, its coverage state
  flips back at the same evaluation, with a `coverage_regained`
  audit entry. The user-facing word is quiet and positive, batched
  into the standing notice area rather than a fresh interruption:
  "Visible is covered again." If a coverage-loss notice for that
  item is still standing undismissed, the regain line appends to
  it and the notice can be dismissed as resolved — the user who
  shows up a week later sees the whole arc in one place, not two
  contradictory alarms.
- **A hold that missed its window while uncovered behaves exactly
  as round 1 settled.** The arm survived; that occurrence simply
  had no hold ("uncovered at window open = no hold that
  occurrence"). The item's history shows it plainly ("Jan 1: not
  covered, so nothing was held") — visible in the record, never
  dressed up. The next occurrence, if covered at its window open,
  holds normally; no re-arming, no catch-up hold, no user action.
  Re-coverage does not resurrect a window that has already opened
  uncovered — window-open is the test, once, per round 1 — but a
  re-coverage that lands BEFORE window open restores the hold for
  that occurrence in full. The boundary is the rule the user
  already knows, applied evenly in both directions.

---

## 9. Summary of recommended semantics

- **Warning:** at arm time (primary, beside the decision-14
  disclosure, including "paying a covered bill never counts against
  you"), live-named at the paper-withdraw confirm, echoed at manual
  transfer entry, and as a standing property label on armed rows.
  Never at a real withdrawal — we are not there; we say so by
  putting the warning where our moments actually are.
- **Flip:** computed state flips automatically at every evaluation
  (it cannot do otherwise); a witness layer persists last-known
  state per (item, account), diffs, and writes decision-9 audit
  events. Arm never flips. Partial is a first-class landing.
  Mid-window snapshots govern the live window; flips bind from the
  next window open (flagged extension of round 1).
- **Selection:** rejected as a flip-time interaction (homework at
  the worst moment + an unanswerable interim state, violating
  15(ii) while it waits). The user's selection already exists: it
  is the list order, made in calm times, plus decision 2's partial
  rule. No second priority mechanism in v1.
- **Notification:** fires on confirmed (persistent) flips only;
  names the bill first, the evidenced cause second ("because of
  this withdrawal" only when a withdrawal is in evidence), the
  hold consequence in one clause; persists on the items list and
  in the report frame until one-tap dismissed; dismissal records
  `seen` and gates nothing. Every transition, confirmed or
  transient, is in the audit log and the item history — never
  silent in the record, never crying wolf on the surface.
- **Mirror case (15b):** judge on the item's own coverage basis; a
  withdrawal matching a covered occurrence is classified and
  presented as that bill being paid — the feature working, quietly;
  a projection reshuffle with no occurrence losing coverage is
  updated numbers, not an event; when a payment genuinely uncovers
  a lower item, the notice leads with the payment's success and
  attaches the alarm only to the real loss.
- **Re-coverage:** automatic, audit-logged, announced quietly and
  appended to any standing notice; missed windows stay missed per
  round 1, arms never need re-arming.

**Open items handed to the synthesis:** (a) the mid-window snapshot
extension in §4 needs round-1 confirmation; (b) the two-evaluation
confirmation threshold is a UX-side proposal — Member B should
check it against the actual evaluation cadence the engine can
guarantee (if evaluations can be a day apart, "two consecutive" may
mean two days of standing loss before the notice fires, and the
balance against 15's promptness needs pricing); (c) cause
attribution when multiple transfers land between evaluations is an
evidence question for Member C's data model (the audit snapshot
must carry enough to defend the sentence the copy writes).
