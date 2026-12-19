# Committee Memo — Decision 15 (Coverage Loss on Drawdown), Member C (Data Model & Surfaces)

**Question (Louis, Dec 19 ~00:38 PST, decision 15; extended ~00:40 PST,
decision 15b):** A withdrawal draws the balance down and items previously
shown as covered are covered no longer. Louis requires: a warning that this
can happen, automatic de-coverage when the math fails, notification naming
the cause and the specific items, and never a silent background
recomputation. 15b adds the classification discipline: the drawdown's cause
must be classified before any flip is declared — (a) an outflow matching a
covered item's own payment is the system working, not a coverage warning;
(b) an unmatched/external withdrawal makes flips real and notified;
(c) diffuse drawdown (trading losses, cardspend) is its own class. And
every item's coverage rests on a BASIS — balance or projected income —
which must be recorded; a flip is an event only when the item loses
coverage on its own basis. "Never silent" (15) and "never cry wolf" (15b)
bind together.

**My charge:** state and surfaces, code first. Everything in §1 is verified
against the repo at `v5.0.18-4-ge0280fe54`; the design follows in §2–§9.

---

## Verdict up front

Coverage today is a **pure function evaluated at read time** — there is no
coverage state anywhere in the database, so a "flip" today is not an event;
it is a different number the next time someone opens a page, with no
timestamp, no cause, and no memory. Decision 15 is therefore not a display
change; it requires one new persisted state table, one detector, and a
cause classifier in front of the diff. All three are buildable from parts
the repo already has: the waterfall itself (`compute_expense_coverage`,
one authoritative implementation), the transfer ledger
(`reporting.account_transfers`), the trader scheduler, and the existing
email/Telegram/WebSocket send paths.

The headline rulings of this memo:

- **The ARM toggle never moves.** What flips is the COVERED state, which
  becomes a stored, dated, caused fact. Louis's "unchecked or toggled off"
  intent — no item may stand as covered on stale math — is satisfied by
  killing the covered *claim*, not the user's standing instruction (§6.1).
- **Classification before declaration (15b) is a three-class cause
  assignment on the drawdown, plus a per-item basis test.** Case (a)
  surfaces as a bill paid — a good state — never as a warning (§4).
- **Notification goes out at detection time by email** (the app's existing
  SES/SMTP path, the same transport that already delivers Louis's
  scheduled reports), with Telegram as the opt-in second channel and the
  in-app banner/row state as the persistent record. A WebSocket toast
  alone would fail decision 15 for a user who may not open the app for
  days, and the codebase has **no persistent notification inbox** to fall
  back on (§7).

---

## 1. What the code says today (evidence)

### 1.1 Coverage is computed, never stored

`compute_expense_coverage`
(`backend/app/services/expense_service.py:370`) is a pure function of
(items, period, projected_income, tax_pct, account_annual_return_pct,
account_balance). It returns per-item `status` (`covered` / `partial` /
`uncovered` / `blocked` for expenses; `funded` / `partial` / `blocked` /
`past_due` for savings targets) and `coverage_pct`. **No caller persists
any of it.** The three call sites:

- **Items list** — `GET /goals/{goal_id}/expenses`
  (`reports_generation_router.py:317ff`) runs the waterfall live on every
  request and overlays `waterfall_status` / `waterfall_coverage_pct` onto
  the item dicts the frontend renders (`SortableExpenseRow.tsx` reads
  `item.waterfall_status`). Close the tab and the result ceases to exist.
- **Report generation** — `report_goal_progress.py:360` runs it and bakes
  the outcome into the generated report (`Report.report_data` JSON +
  `html_content`, frozen at generation).
- **Goal snapshots** — `goal_snapshot_service.py` runs it to fill
  `GoalProgressSnapshot`, which is **goal-level only** (current_value,
  target_value, progress_pct, on_track — one row per goal per day). No
  per-item coverage history exists anywhere.

### 1.2 There is no single "coverage" number today — two input vintages

The waterfall's inputs differ by call site:

- Items list: balance = latest `AccountValueSnapshot` (daily snapshot;
  `report_data_service.get_user_trading_metrics`), projected income =
  balance × monthly growth rate derived from 30-day closed-position
  profit.
- Report generation: balance = live account value at generation time,
  projected income = realized profit over the report lookback.

A detector that diffs must therefore pick **one canonical input set** and
diff only against its own prior runs (§3), or input-vintage changes will
manufacture flips that never happened in the world.

### 1.3 The waterfall already has two bases inside it — 15b's distinction is real in the math

- **Expense items draw on the income pool.** An expense is covered iff
  `current_income` (post-tax projected income, consumed in sort order)
  reaches it (`_apply_expense_entry`). Its basis is **projected income**.
- **Savings targets draw on the balance pool.** A target reserves
  `dynamic_reserved = min(capital_required, remaining_balance)`
  (`_apply_savings_target_entry`); its basis is **balance**. A savings
  target with a capital gap sets `state.blocked`, forcing every item
  below it to `blocked` regardless of income — so one item's flip can
  cascade, and the cascade's proximate cause (the savings gate) differs
  from its root cause (the drawdown). Both must be recorded (§4.3).
- Percent-of-income items (decision 7) are income-basis by construction;
  their *amount* floats with projected income by design, so for them only
  a **status** change is a flip, never an amount change.

Note the trap in the items-list input set: projected income there is
*balance-derived* (balance × rate), so a balance dip mechanically lowers
"income" on that surface. The basis test in §4.2 is what keeps that
arithmetic reshuffle from being misread as two independent failures.

### 1.4 The drawdown's paper trail

`reporting.account_transfers` (`AccountTransfer`,
`models/reporting.py:396`) is the ledger: `transfer_type`
(deposit/withdrawal), `amount`, `amount_usd`, `currency`, `occurred_at`,
`source` (`coinbase_api` / `manual`), `original_type` (Coinbase txn type —
`fiat_withdrawal`, `cardspend`, …), `external_id` with a per-account
unique constraint. Written by `transfer_sync_service.sync_transfers`
(Coinbase sync, upserts in place) and by manual entry
(`transfers_router.py:163`). Cadence, from `monitor/scheduler.py`: the
scheduled transfer sync runs **every 24h** (first run 20 min after
startup); the account snapshot job is also 24h. A manual sync endpoint
and manual transfer creation exist.

Consequences for attribution:

- An external withdrawal (case b) is a **row**: amount, date, type — a
  cause that can be pointed at by ID.
- Cardspend (part of case c) is **many rows**, each small, all
  `original_type='cardspend'`, spending from the same balance (decision
  10d). Attributable in aggregate, never as one row.
- Trading losses are **not transfers at all**. They appear only as a
  lower `AccountValueSnapshot.total_value_usd` and lower trailing profit
  (hence lower projected income). Diffuse is not a rhetorical category;
  it is the residual after the transfer ledger explains what it can.

### 1.5 Notification machinery that actually exists in THIS app

- **Email — real and in production use.** `email_service.py` sends via
  Amazon SES or SMTP (provider can be `none` on local-only installs):
  verification, password reset, MFA, invitations, and
  `send_report_email` — scheduled reports are already emailed to
  `ReportSchedule.recipients`. This is a ZenithGrid fact, verified in
  this repo, not imported from any other app.
- **Telegram — real, opt-in.** `TelegramSettings` per user +
  `telegram_service.send_telegram_message` / `_notify_user`, already
  used for order-filled / position-opened / bot events.
- **WebSocket toast — real but ephemeral.** `alert_rules_service._fire`
  pushes `{type: "risk_alert"}` via `ws_manager.send_to_user`. If the
  user is not connected, it is gone. **There is no notifications table
  and no in-app inbox anywhere in the models.**
- **A dead flag to not build on:** `AlertRule.notify_email` is stored
  and exposed in the router, but `_fire` never sends email — nothing
  consumes the flag. The alert evaluator (10-min cadence) is
  threshold-driven; coverage flips are state-diff-driven. The coverage
  notice is its own send, not an alert rule.

---

## 2. The state model: one row per (item, account), events in the existing log

### 2.1 `reporting.expense_coverage_state` (new table, one row per item per account)

`ExpenseItem` has **no `account_id`** (only `user_id` / `goal_id`;
`models/reporting.py:196`), and coverage is meaningless without the
account whose balance and income fund it — round 1 already ruled the
hold must record the account the report ran against, and goals with no
bound account (`ReportGoal.account_id` nullable) are ineligible. The
state row is therefore keyed per **(item_id, account_id)**, with the
account resolved exactly as the items-list endpoint resolves it
(`goal.account_id`, else the goal is out of scope for coverage state,
same as for holds).

| Column | Notes |
|---|---|
| `id` | PK |
| `item_id` | FK → `expense_items.id`, ON DELETE CASCADE (working state; the audit log is the indestructible copy — round-2 doctrine) |
| `account_id` | FK → `trading.accounts.id`, ON DELETE CASCADE |
| `goal_id`, `user_id` | FKs, denormalized for query |
| `status` | The waterfall status string from the last detector run |
| `coverage_pct` | As computed |
| `covered_amount` | What is actually covered **on the item's basis**: expense → income allocated at its position; savings target → `dynamic_reserved` |
| `claim_amount` | The item's normalized claim the coverage was measured against |
| `basis` | `income` \| `balance_reserve` — per §1.3; percent-of-income items are `income` |
| `inputs_balance`, `inputs_projected_income`, `inputs_annual_return_pct`, `inputs_snapshot_date` | The exact input vintage of the last run — a flip must be reproducible, and input changes must be distinguishable from world changes |
| `config_fingerprint` | Hash of everything config-side that feeds the waterfall for this goal (item fields, sort order, goal tax/period) — §4.4 |
| `computed_at` | Last detector run for this row |
| `last_transition_at` | Last status-boundary crossing |

Unique constraint on `(item_id, account_id)`. The row is **current
state**, updated in place; history lives only in the event log (§5).
This is the minimal record that turns a flip into an event: without a
stored prior, "covered → uncovered" is undetectable as a transition —
it is just today's number.

### 2.2 Writer and readers (parity doctrine)

- **Single writer: Python.** A new `coverage_monitor_service` in the
  trader process (where the scheduler and the sync jobs live) is the
  only writer of state rows and coverage events. It calls the existing
  `compute_expense_coverage` — the one authoritative implementation
  (repo hard rule); it does not re-derive the waterfall.
- **Rust reads, never diffs.** The Rust strangler has its own waterfall
  port (`backend-rs/src/routes/reports.rs:1183`) for the live items-list
  overlay; that stays. But the *state* — status as of the last detector
  run, basis, last transition, cause of last flip — is read by both
  stacks as plain data from the table, exactly as round 2 ruled for
  learned profiles. Two diffing writers would eventually disagree about
  whether a flip happened; one writer makes the event record singular.

### 2.3 What the live computation remains for

Nothing in this memo removes the per-request live waterfall: it is the
freshest display number and the report generator's input. The stored
state answers a different question — *what changed, when, and why* —
and is labeled as of its `computed_at` wherever it is shown next to a
live number. Where the two disagree (live says covered, state says the
flip was recorded an hour ago), the live number wins for "now" and the
state row wins for "what happened"; §6 shows both without blurring them.

---

## 3. The detector: when coverage is recomputed for the record

The detector recomputes coverage with the **canonical input set** — the
items-list inputs (latest snapshot balance + 30-day-profit projected
income), because that is the surface where users watch coverage — and
diffs against §2.1. Triggers, in order of latency:

1. **After each scheduled transfer sync** (the job that learns about
   withdrawals) and **after each account snapshot job** (the job that
   learns about losses). Both are 24h today.
2. **Synchronously on manual transfer creation** and on the manual sync
   endpoint — the two paths where a drawdown enters the system by a
   user's own hand; detection there is immediate and the consequence can
   be shown in the same response (§6.4).
3. **On any config write** to the goal's items (create/update/reorder/
   delete) — so config-driven changes are classified as such (§4.4)
   instead of being discovered later wearing a drawdown's clothes.

**Latency, stated honestly:** with today's sync cadence, worst-case
detection of a Coinbase-side withdrawal is ~24h after it posts (plus the
snapshot's own lag). The event record carries both the drawdown's
`occurred_at` and the detector's `detected_at`, so the lag is visible in
the record rather than hidden by it. Tightening the transfer-sync
interval is a one-line scheduler change and a real option, but it is a
load/behavior decision above this memo's pay grade — flagged for Louis
in §9, not smuggled in.

**Materiality:** the state row updates on every run (it is just the
current number). An **event** is written only on a status-boundary
crossing on the item's own basis (§4.2), or a covered-amount change on
its own basis large enough to matter (recommend: crossing a status
boundary is the event; amount-only drift within a status updates the
row silently — that drift is the ordinary breathing of a projection,
and eventing it would flood the log the audit exists to keep readable).

---

## 4. Cause classification (decision 15b) — before any flip is declared

The detector classifies the interval since its last run **first**, then
diffs. A flip is never declared against an unclassified interval.

### 4.1 The classification, in priority order

Inputs for the interval: new/changed `account_transfers` rows since the
last run; the snapshot balance delta; the projected-income delta; the
config fingerprint (§4.4).

1. **`item_payment` (case a).** An outflow in the interval matches a
   covered item's own expected payment — by a decision-11 confirmed hint
   for that occurrence, or by amount (11b tolerance) + date (on/near the
   occurrence's expected pull date) where that item's occurrence was
   settled in the interval. The outflow is attributed to that item. This
   is the system working: the bill was paid from the funds held for it.
2. **`external_withdrawal` (case b).** No item-payment match, and one
   transfer row (or a small set of same-day fiat withdrawals) accounts
   for the bulk of the balance delta (recommend ≥80% as the build's
   threshold; the exact figure is a build detail, the class is not).
   `cause_ref` = the transfer row ID(s): amount, `occurred_at`,
   `original_type` are all on the row. A manual-entry withdrawal is the
   same class with `source='manual'`.
3. **`diffuse` (case c).** Everything else. The cause is stated as a
   decomposition, never as a row: cardspend total in the interval (from
   transfer rows), net other transfers, and the residual (snapshot delta
   minus explained transfers) labeled trading/valuation change. Louis's
   notification copy for this class says "the account's value declined"
   and shows the decomposition — it never invents a single culprit.
4. **`config_change`.** The config fingerprint moved and no drawdown
   explains the flip (the user edited an amount, reordered, changed
   tax %). Recorded, classified, **not** notified as a loss — the user
   did it themselves, in the UI, looking at it. (If a drawdown and a
   config change land in the same interval, the drawdown classes win
   for notification and the config change is noted in the payload.)

### 4.2 The basis test — a flip is an event only on the item's own basis

For each item whose waterfall output changed, the detector asks: did
this item lose coverage **on its basis**?

- Income-basis item: its income-pool result worsened across a status
  boundary (covered → partial/uncovered/blocked, or its allocated
  covered_amount fell through a boundary). If its status is unchanged
  and only the balance pool moved (a savings reservation above it
  reshuffled, its own income allocation intact), **no event** — that is
  15b's projection reshuffle, and presenting it as jeopardy would be
  crying wolf in the exact form Louis named.
- Balance-basis item (savings target): `dynamic_reserved` /
  capital coverage crossed a boundary (funded → partial/blocked, or
  reserved fell below a previously met capital_required).
- Percent-of-income items: status crossings only; amount drift is the
  design working (decision 7).

### 4.3 Reshuffle vs. jeopardy — the presentation rule that binds 15 and 15b

Every basis-test event is recorded. Whether it is **pushed** (§7)
depends on the interval's class:

| Cause class | Event recorded | Pushed as coverage-loss notice |
|---|---|---|
| `item_payment` | Yes — as `coverage_reshuffle` (and the paying item's own surface shows **Paid**, §6.2) | **Never** |
| `external_withdrawal` | Yes — `coverage_lost` | Yes |
| `diffuse` | Yes — `coverage_lost` | Yes, with the decomposition as the stated cause |
| `config_change` | Yes — `coverage_lost` with class noted | No (in-surface state only) |

Cascade rule: when a savings target's flip blocks items below it, the
blocked items' events carry `cause_class` = the interval class **and**
`proximate_cause = 'gated_by_savings_gap'` naming the savings item.
The notification names the root cause once ("the Dec 18 withdrawal of
$1,200") and groups the gated items under the savings target that
blocked them — the user reads one cause, not five alarms.

### 4.4 Why the fingerprint matters

Without it, every user edit that changes coverage would be discovered
by the next sync-triggered run and misattributed to whatever drawdown
was nearest. The fingerprint is cheap (a hash over the goal's item
fields + order + tax/period, recomputed on the config-write trigger)
and it is what lets classes 1–3 be believed.

---

## 5. Audit: events joining the decision-9 log

One log, per decision 9: `reporting.trade_lock_events`. Coverage events
need a payload the round-1 column sketch (item_id, account_id,
window_start/end, amount_held, transition, created_at) doesn't carry;
recommend one nullable `detail` JSON column on that table rather than a
second log — two logs would make "why did my money move" a join across
the feature's own history. Window columns are null for coverage events.

New transitions:

- `coverage_lost` — payload: item_id, account_id, goal_id; prior_status,
  new_status; prior_covered_amount, new_covered_amount; basis;
  cause_class; cause_ref (transfer ID / paying item ID / null);
  proximate_cause where applicable; balance_before, balance_after;
  projected_income_before, projected_income_after; detector batch ID;
  drawdown `occurred_at` vs `detected_at`; notified flag + channels.
- `coverage_regained` — same shape, reversed (see §8 for its quieter
  notification policy).
- `coverage_reshuffle` — case-(a) and other non-pushed basis events;
  same payload, so the record is complete even where the presentation
  is calm.
- `coverage_notice_acknowledged` — the user dismissed the in-app
  banner (§6.3); the state stays factual, the acknowledgment is itself
  a fact (decision 15's "acknowledged state change" made literal).

Item deletion cascades the state row but never the log (round-2
doctrine: audit rows carry item_id as a plain reference, no cascade).

---

## 6. Surfaces

### 6.1 The toggle question — armed stays; covered is what turns off

Louis's words were "unchecked or toggled off or something like that,"
and his stated requirement underneath them is precise: the item must
not be *treated as covered* on stale math, and the change must be
acknowledged, never silent. Round 1 (§1.2 of the round-1 synthesis)
settled that ARMED (the user's standing instruction) and the system's
states are different things that the UI must never blur. Literally
unchecking the arm on a flip would:

- destroy the user's expressed intent because of what may be a
  temporary dip — and when funds return, nothing re-arms, so the
  user's next bill goes unheld until they notice and re-check a box:
  homework, which the no-homework rule forbids, and a *silent loss of
  protection* far worse than the stale-math sin it purports to fix;
- make the audit incoherent ("who disarmed this?" — "the balance did").

**Ruling: three independent facts per row, always separately visible —
ARMED (only the user moves it), COVERED (system state; flips
automatically, with date and cause), HOLDING (window state, per the
existing design).** The moment coverage is lost, the row's state string
becomes **"Armed — not covered"** with the cause line attached:
*"Not covered since Dec 18 — the Dec 18 withdrawal of $1,200 left this
item $340 short."* A state without dates is a comprehension bug
(round-1 doctrine); a state without a cause is decision 15 violated.
If Louis, on review, wants the switch itself rendered in an
"armed but inactive" greyed style, that is a styling choice on top of
this model and loses nothing; the model does not change. This is the
one place this memo consciously reads Louis's words by their intent
over their letter, and it is flagged for his review in §9 rather than
buried.

### 6.2 The paying item's row (case a)

The item whose own payment caused the dip shows **Paid** for that
occurrence (per decision 11's confirmed/settled machinery) — a good
state, in the good-state visual register. It never appears in a
coverage-loss notice, and other items' reshuffle events in the same
interval are shown in-surface as *"Recalculated after Rent was paid"*
— a note, not a warning.

### 6.3 Items list and budget view

- Row: as §6.1, plus the basis in the coverage line ("Covered by
  projected income" / "Reserved from balance") — 15b requires the basis
  to be recorded; showing it is what makes a later flip explainable
  ("your income projection fell" vs. "your balance fell" are different
  sentences a user can act on).
- List-level banner while any flip from the latest batch is
  unacknowledged: *"2 items lost coverage after the Dec 18 withdrawal
  of $1,200."* with a link to the items. Dismissal writes
  `coverage_notice_acknowledged`; the banner is a notice, never a
  gate, and dismissal never edits the factual row states.
- Budget view carries the same state strings and gains one line in the
  coverage summary: *"Changed since <date>: <cause in one line>."*

### 6.4 The warning leg (decision 15(i)) — where a warning can honestly live

Withdrawals are not initiated in this app; they happen at Coinbase and
are observed by sync. A pre-withdrawal warning therefore has exactly
three honest homes:

1. **At arm time**, extending the decision-14 disclosure by one clause:
   *"…and a withdrawal that drops the balance can leave an item
   uncovered — if that happens, you'll be told which items and why."*
2. **On the Transfers page**: a synced withdrawal that caused flips
   carries its consequence on its own row — *"This withdrawal left 2
   items uncovered"* — so the cause Louis named is shown next to the
   cause itself, permanently, not just in a transient notice.
3. **Manual transfer entry** (the one in-app withdrawal path): on
   save, the detector runs synchronously and the response shows the
   consequence before the user leaves the form — *"Recording this
   withdrawal leaves Rent uncovered."* That is a true pre-commit
   warning, available exactly where the architecture allows one, and
   nowhere else is promised.

### 6.5 The report: the baked document is history; the frame is live

`Report.report_data` / `html_content` are frozen at generation. A flip
after generation **must not** rewrite them — silently editing a
generated report is decision 15's sin committed against the record
itself. What can and must move is decision 8's **frame** — the live
chrome around the sandboxed iframe (`ReportViewModal.tsx`, sandbox
`allow-same-origin allow-popups`, no scripts in the document): the
frame renders a live banner from the state table — *"Since this
report was generated on Dec 15, coverage changed: Rent and Utilities
lost coverage after a Dec 18 withdrawal of $1,200. View current
items →"* — while the document inside still truthfully shows Dec 15.
The **next** generated report bakes the new state, and its coverage
section should list the flip events that occurred inside the report
period, with causes — history, properly baked at generation time,
distinguishable from the frame's live banner by being inside the
document.

---

## 7. Notification delivery — the verdict

Requirements: Louis may not open the app for days; the notice must name
the withdrawal and the items; one notice per detection batch, never one
per item (fatigue doctrine).

- **Primary: email at detection time**, via the existing
  `email_service` (SES/SMTP) — the same machinery that already delivers
  his scheduled reports, addressed to the account owner's email.
  Subject names the cause: *"Coverage changed: 2 items no longer
  covered after a $1,200 withdrawal."* Body: the withdrawal (amount,
  date, type), each flipped item with prior → new covered amount and
  its basis, the reshuffle group (if any) stated calmly and separately
  from the losses, and the one action that matters (a link to the
  items list). For the diffuse class, the body carries the
  decomposition instead of a withdrawal line.
- **Secondary: Telegram**, if the user has it configured (existing
  per-user settings and send path) — same content, condensed.
- **Bonus: WebSocket toast** if connected (the `risk_alert` pattern) —
  never the only copy of anything.
- **Persistent record: the in-app banner + row states + Transfers-page
  consequence** (§6), which is what he finds whenever he does return.
- **Degradation, stated honestly:** on a local-only install with the
  email provider set to `none`, out-of-app delivery reduces to
  Telegram-if-configured; the in-app record still satisfies "never
  silent" inside the app, and the audit log holds the full fact either
  way. The design does not pretend a channel exists where the install
  turned it off.

Explicitly **not** the channel: the next scheduled report by itself
(that is the silent-recomputation path decision 15 forbids — it is a
fine *second* record, an unacceptable *only* one), and the
`AlertRule.notify_email` flag (dead in code, §1.5).

---

## 8. The engaged hold, mid-window drawdown; and re-coverage

**Mid-window.** Round-1 doctrine (§1.3) decided this in advance: the
held amount is fixed at window open from the coverage at that moment
and held flat; coverage is a gate at a moment, not a floating quantity
the lock tracks. A mid-window drawdown therefore does **not** shrink,
resize, or release an engaged hold — the funds are already out of
trading, and releasing the lock because the balance fell would spend
the protection at the exact moment it is needed. Two obligations
remain:

- The occurrence record (12-R(f)) notes coverage-at-open vs. current
  state, so the retrospective "why" is answerable.
- The genuinely dangerous sub-case: an **external withdrawal**
  (case b) during an engaged window that takes the account's free
  balance below the held amount. The hold is a sizing lock on a
  mostly-deployed account, not a segregated pot (round-1 honesty), so
  the system cannot claw back deployed funds — and must not pretend
  otherwise. What it does: the flip events fire as usual, the notice
  for this batch is marked as affecting an **active hold** (the one
  escalation in tone this design allows itself), and the occurrence
  carries `hold_underfunded_mid_window` in its record. The hold still
  runs to its normal release (window end / settlement per 12-R); the
  user's own withdrawal is the one actor that can defeat a hold, and
  the design's job is to make that consequence unmissable, not to
  physically prevent it.

**Re-coverage.** Symmetric detection: a deposit or income recovery
that restores an item's coverage on its own basis writes
`coverage_regained`. Presentation is deliberately asymmetric:
regains are **not** pushed out-of-app by default — they appear
in-surface (row returns to Covered with its date; the original loss
banner's thread shows "covered again as of <date>"; the log holds
both events). Pushing every regain would train users to ignore the
channel that has to carry the losses. One exception: if Louis wants
the loss email answered by a regain email, that is a one-flag change;
flagged in §9. Re-coverage never re-arms anything (nothing was ever
disarmed) and never retroactively engages a hold for an occurrence
whose window opened while the item was uncovered — round-1's rule
(uncovered at window open = no hold that occurrence; the arm survives
for the next one) is untouched.

---

## 9. Louis's alternative (user selects which items lose coverage) — evaluated

Louis floated letting the user choose which items drop instead of the
waterfall order deciding. Against it for v1, on the record:

- The waterfall order **is** the user's selection — `sort_order` is
  the priority the user themselves arranged, and the waterfall degrades
  in exactly that order (the marginal item goes partial first, per
  decision 2's graceful degradation, not off a cliff). A flip-time
  picker would ask the user to re-decide, under time pressure and
  after the money is already gone, a priority they already expressed
  in calm conditions.
- A selection UI at flip time cannot change the past: the funds left;
  coverage for *this* cycle is arithmetic, not preference. What a
  picker could legitimately govern is **future** priority — which the
  existing reorder already governs, effective the next computation.
- What the notice should borrow from the idea: it names the items and
  links straight to the list where reordering (and re-checking after a
  deposit) is one drag away. If Louis still wants an explicit
  "protect these first" pin per item, that is a config addition
  (a priority-pin that reorders the waterfall) — a fast-follow
  candidate, not a flip-time flow.

## 10. Flagged for Louis's review (not synthesized away)

1. **§6.1's reading of "toggled off"** — this memo keeps the user's
  switch on and turns off the *covered claim* instead. If Louis wants
  the literal switch moved, the state model survives it, but §6.1's
  homework objection should be answered first.
2. **Sync cadence** — detection latency is bounded by the 24h transfer
  sync + 24h snapshot. Tightening either is his call (load vs.
  freshness); the design is honest at any cadence because both
  timestamps are recorded.
3. **Regain emails** — off by default (§8); one flag if he wants the
  symmetry.
4. **The ≥80% single-withdrawal attribution threshold** (§4.1) — a
  build detail with presentation consequences; below it, a real
  withdrawal's flips are stated as diffuse, which is honest but less
  specific than Louis's "because of this withdrawal" sentence. The
  alternative (attribute to the largest withdrawal row whenever one
  dominates the interval at all) risks naming the wrong cause; this
  memo prefers an honest decomposition to a confident wrong name.

---

*Evidence index (all verified this session): `expense_service.py:370`
(waterfall; two-pool basis at `_apply_expense_entry` /
`_apply_savings_target_entry`); `reports_generation_router.py:317ff`
(live items-list overlay, nothing persisted);
`report_data_service.get_user_trading_metrics` (snapshot-balance input
vintage); `report_goal_progress.py:360` (report-time live-value
vintage, baked into `Report`); `models/reporting.py:196,143,396`
(ExpenseItem has no account_id; ReportGoal.account_id nullable;
AccountTransfer fields); `transfer_sync_service.py` + `monitor/
scheduler.py` (24h sync and snapshot jobs; manual sync/entry paths);
`email_service.py` (SES/SMTP, `send_report_email`);
`telegram_service.py` + `TelegramSettings`; `alert_rules_service._fire`
(WebSocket-only; `AlertRule.notify_email` unconsumed);
`backend-rs/src/routes/reports.rs:1183` (Rust waterfall port — reader,
not writer, of coverage state); `SortableExpenseRow.tsx` /
`ReportViewModal.tsx` (row states; sandboxed iframe + live frame).*
