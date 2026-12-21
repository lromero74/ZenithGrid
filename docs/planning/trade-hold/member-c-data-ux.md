# Trading Reservation Committee — Member C Memo (Data Model, Report Coherence, UX Surface)

**Feature under design (Louis, Dec 18 2026, with 23:14 PST steer):** on a budget item that is
"covered," offer a checkbox that *arms* a reservation of the covered amount from trading.
The lock itself is **windowed**: it engages only N business days before through N business
days after the item's scheduled date — not continuously. Items with no schedule cannot be armed.

**Lens:** data model, report coherence, user comprehension. Design only; no code was changed.
**Repo state read:** `origin/main` at `e0280fe54` (merge of PR #89, Dec 18 22:54 PST), fetched
before inspection. File/line citations below are against that SHA.

---

## Phase 1 — Principles first (written before opening the code)

### 1.1 The product would have two "reserves." Only one of them may keep the word.

Savings targets already display "Reserved: $766.15" for a purely notional planning earmark
that never restricts trading. Louis needed three exchanges tonight to pin down that the
reserved slice *does* trade and only its projected income is earmarked on paper. If the new,
real, trading-restricting feature is also called a "reservation," users will merge the two
concepts in exactly the wrong direction: they will either believe savings reservations lock
capital (they don't) or believe the new lock is notional (it isn't). That is the single
biggest comprehension risk in this feature.

Principle: **the word "reserve/reserved/reservation" belongs to the existing notional
concept and must not appear in the new feature's user-facing copy at all.** The new concept
needs a verb a non-expert already understands from banking: money that cannot be touched is
"on hold." Recommended vocabulary:

- Feature name / checkbox: **"Hold from trading"** — "Hold this amount from trading around its due date"
- Active state: **"Held from trading"**
- Internal code names: `trade_lock_*` / `trade_hold_*` — lexically distant from the existing
  `dynamic_reserved`, so the two concepts never share a prefix in code review either.

The savings copy stays as-is (renaming shipped copy has its own confusion cost), but the
editor should carry one disambiguating line where the two concepts coexist: *"Savings
reservations are planning estimates and never restrict trading. A trade hold does."*

### 1.2 "Armed" and "locked" are different states, and the UI must never blur them.

With Louis's windowed design, the checkbox is a standing instruction (armed), and the lock
is a time-boxed event (actively holding). A user who checks the box on Dec 19 for a bill due
Dec 31 should see, immediately, that nothing is being held *yet*. If the UI shows the same
badge for "armed, locks in 9 days" and "holding $25 right now," the user cannot answer the
basic question "is my money working today?" — the exact question Louis raised in the steer.

Principle: **every surface renders one of a small set of named states, each with its dates
attached.** A state without dates is a bug in comprehension, not a simplification. The
canonical state strings (Phase 3) all carry either the next window or the release date.

### 1.3 Coverage is a forecast; the due date is a fact. The lock should key on the fact.

"Covered" is recomputed from projected income on every report run; it moves. The scheduled
date does not move. So the design should treat coverage as the *gate at a moment in time*,
not as a continuously tracked quantity the lock floats with. A lock whose size changes
mid-window because a projection moved is unauditable ("why was $18 held on Tuesday and $11
on Thursday?") and defeats the purpose: the bill is still due in full.

Principle: **decide once, at window open, from the coverage computed at that moment; hold
that amount flat until the window closes.** The window bounds the staleness: a wrong
decision can persist for at most (before + after) business days, never indefinitely. This is
what makes Louis's windowed design strictly better than a continuous lock — it converts an
unbounded volatility problem into a bounded one.

### 1.4 N is really two numbers wearing a trench coat.

"Days before" protects against the money being mid-trade when the debit lands (settlement /
exit risk). "Days after" protects against late posting and clearing. Those are different
risks with different natural sizes, so the data model should store before and after
separately. But the common case is "a few days either side," so the UI should present one
default and let the two values diverge only when the user asks. Principle: **two fields in
the schema, one decision in the default path.**

### 1.5 Any feature that silently changes bot behavior owes the user a "why."

The first time a bot skips a trade because of a hold, the user's question is "why didn't my
bot trade on the 12th?" The design owes two answers: prospective ("what is held right now,
and until when" — answerable from state) and retrospective ("what was held on the 12th" —
answerable only from a record). A purely derived state can answer the first; only an
append-only event record answers the second. Principle: **if we cannot explain a past
non-trade, we have built a feature users will turn off in distrust.**

### 1.6 One sentence test.

The whole feature should be explainable in one sentence a non-expert can repeat back:
*"When a bill is covered, ZenithGrid can keep that much money out of trading for a few days
around the day the bill is due, so the money is there when the bill lands."* Any design
element that can't survive that sentence (floating amounts, continuous locks, shared
vocabulary with the notional reserve) is cut.

---

## Phase 2 — Code findings (repo at `e0280fe54`)

### 2.1 The item model and its schedules

`ExpenseItem` — `backend/app/models/reporting.py:196–248`, table `reporting.expense_items`.
Scheduling fields that exist today:

| Field | Meaning | Caveat |
|---|---|---|
| `frequency` | daily/weekly/biweekly/every_n_days/monthly/quarterly/yearly (router also accepts semi_monthly, semi_annual — `reports_generation_router.py:47–93`) | — |
| `due_day` | day of month 1–31, `-1` = last day | **dual meaning:** for weekly/biweekly it is a day-of-week 0–6 (see `expense_schedule.py` `_format_due_label`) |
| `due_month` | 1–12, for quarterly/semi_annual/yearly | — |
| `frequency_n` + `frequency_anchor` | every-N-days cycle and its anchor date (string `YYYY-MM-DD`) | schedule exists only if both are set |

Item kinds and their schedule status:

- **Ordinary expenses** with `due_day` set (or a complete every_n_days anchor pair): a next
  occurrence is computable. Eligible in principle.
- **Expenses with `due_day IS NULL`** and no anchor pair: **no schedule exists.** This
  includes the typical **percent-of-income items** (Louis's Tithes, 10% post-tax, and the
  Reinvested Earnings buffer) — they are computed from income, not calendared. Under Louis's
  rule these cannot be armed, and the UI must say why rather than silently omit the control.
  Of Louis's two covered items tonight, Tithes would be ineligible; OSGLI is eligible only
  if its row carries a `due_day`.
- **Savings targets** (`item_type='savings_target'`) do not use `due_day` at all; they carry
  a single concrete `savings_target_date` (`reporting.py:240`). They are also not "covered" —
  they are "On Track / Blocked." Excluded from v1 in my recommendation; flagged as a Louis
  question because they do have a real date.
- **Amount semantics:** `amount` is the per-occurrence amount; coverage works on
  period-normalized amounts (`expense_service.normalize_item_to_period`). The amount a user
  means by "that covered amount" is the per-occurrence `amount` — that is what will actually
  be debited on the due date — not the normalized figure.

### 2.2 Account scoping is indirect, and one gap matters

`expense_items` has **no `account_id`**. Scope flows item → `goal_id` → `ReportGoal.account_id`
(`reporting.py:155`), and that column is **nullable**. A trading hold is inherently
per-account: there must be exactly one account whose tradable capital is reduced. A goal
with `account_id IS NULL` has no single account to hold against. Additionally, items sync
across **linked goals** via `link_group_id` (item field `reporting.py:247`; Rust sync in
`backend-rs/src/routes/reports/sync_to_linked.rs`). If the arm flag were copied by that sync,
arming an item on one account's goal could silently arm its twin on another account — a
cross-account contamination hazard of exactly the kind the repo's AGENTS.md hard rule
exists to prevent. The arm must be excluded from link-group sync, or sync must be made an
explicit per-goal act.

### 2.3 Coverage is computed twice, and the editor already receives it per item

- Python: `backend/app/services/expense_service.py` — `compute_savings_capital_required`
  (:86), `_build_savings_target_entry` (:246), `compute_expense_coverage` (:370, the
  waterfall). File is 780 lines, under the 1,200 cap.
- **Rust parity already exists:** `backend-rs/src/routes/reports.rs` ports
  `savings_capital_required` (:572) and the whole coverage waterfall (:756, explicitly
  labeled "Coverage waterfall (compute_expense_coverage)"). Production routes mapped APIs
  to the Rust web role with Python fallback, so both implementations are live surfaces.
- Callers of the Python waterfall: the items API (`reports_generation_router.py:328,353`)
  and the daily snapshot service (`goal_snapshot_service.py:223,263,480,584`).
- The items API already enriches each item dict with its waterfall result —
  `waterfall_status` is overlaid per item at `reports_generation_router.py:~353–375` — and
  the React editor consumes `coverage_summary` (`ExpenseItemsEditor.tsx:41–47`) and renders
  per-item `waterfall_status` in the row component (`SortableExpenseRow.tsx:97`), next to a
  due-date badge (`SortableExpenseRow.tsx:42`). **This enrichment channel is the natural and
  only coherent place to attach lock state and window dates** — one derivation, consumed by
  every surface, satisfying the repo's one-authoritative-implementation rule.

### 2.4 The report Louis pointed at cannot contain a checkbox

The "Report: Dec 14 — Dec 19, 2026" view is generated HTML rendered in
`frontend/src/components/reports/ReportViewModal.tsx` inside an iframe with
`sandbox="allow-same-origin allow-popups"` (:43–49) — scripts and forms are deliberately
disabled because the HTML is backend-generated. The expense sections are baked by
`backend/app/services/reports/report_generator_service/expense_sections.py` (736 lines).
Consequences:

- **The control cannot live in the report.** It belongs in the React items editor
  (`ExpenseItemsEditor.tsx`, 1,042 lines — under cap but not roomy; its helpers live in
  `ExpenseItemsEditor.helpers.ts`) and/or the item row (`SortableExpenseRow.tsx`, 257 lines).
- The report's role is display: a per-item badge and a summary line, baked at generation
  time. It is a snapshot with an "as of" date range in its title; a hold that engages after
  generation appears only in the next report. Copy must not imply the report is live.

### 2.5 There is no single "next occurrence" function, and no business-day calendar

- `backend/app/services/reports/report_generator_service/expense_schedule.py` has the pieces —
  `_next_every_n_days_date`, `_next_biweekly_date`, `_get_upcoming_items`,
  `_get_lookahead_items` (LOOKAHEAD_DAYS = 15), `_format_due_label` — but
  `_get_upcoming_items` is scoped to the *current month only* and returns sort keys for a
  card layout, not a reusable `next_occurrence(item, from_date) -> date`. Window math needs
  that function; building it means generalizing this module, not duplicating its logic
  elsewhere (repo symbol-registry / single-source rules).
- **No business-day or holiday logic exists anywhere** in `backend/app/` or `frontend/src/`
  (no `business_day`, no holidays library; the only "holiday" hit is a crossword game asset).
  "Business days" must be defined by this feature. Note the domain subtlety: crypto trades
  24/7, so business days here describe the *bill's* payment rails, not market hours — the
  copy should not imply the market is closed on weekends.

### 2.6 Schema-change mechanics (for whichever option is chosen)

Models drive `create_all` (`backend/app/database.py:309`); migrations are idempotent named
scripts under `backend/migrations/`; AGENTS.md requires the `database.py` and `setup.py`
init paths to stay in sync. New columns on `expense_items` follow the exact precedent of the
`savings_*` column block already on this table (`reporting.py:238–245`) — the table is
already the "wide row with kind-specific fields" pattern.

---

## Phase 3 — Recommendation

### 3.1 Naming (the decision everything else hangs on)

- User-facing name: **"Hold from trading"** (noun: "trade hold"). The word *reserve* does
  not appear in any new user copy, tooltip, badge, or report string.
- One disambiguation line in the editor, shown where savings targets and expenses coexist:
  *"Savings reservations are planning estimates and never restrict trading. A trade hold does."*
- Code: columns prefixed `trade_lock_`; never `reserved_*`, never a table named `reservations`.

### 3.2 Data model — smallest coherent addition

Three columns on `reporting.expense_items` (idempotent migration + model + `setup.py` sync):

| Column | Type | Meaning |
|---|---|---|
| `trade_lock_enabled` | Boolean, default false | The arm. Durable user intent; the *only* stored state. |
| `trade_lock_days_before` | Integer, nullable | Business days before the due date the hold engages |
| `trade_lock_days_after` | Integer, nullable | Business days after the due date the hold releases |

Everything else — eligibility, next occurrence, window start/end, current state, held
amount — is **derived at read time** by one authoritative helper, never stored. Stored
windows would drift out of sync with the schedule fields they were derived from; derived
windows cannot. Add the two fields to `ExpenseItemCreate`/`ExpenseItemUpdate`
(`reports_generation_router.py:47,94`) with bounds (0–30 suggested).

Eligibility (derived): `item_type='expense'` AND a computable next occurrence (due_day set,
or complete every_n_days anchor pair) AND parent goal bound to a single account
(`ReportGoal.account_id IS NOT NULL`). Ineligible items render the control disabled with the
reason, never hidden.

### 3.3 Window and state derivation — one helper, both backends

- Add `next_occurrence(item, from_date)` to `expense_schedule.py`, generalized from the
  existing helpers (reusing the `-1` = last-day and month-length clamping already there),
  plus a `business_day_shift(date, n)` that walks Mon–Fri. Port both to
  `backend-rs/src/routes/reports.rs` beside the existing waterfall port, with parity tests,
  per the repo's dual-implementation rule.
- Window = `[business_day_shift(due, -days_before), business_day_shift(due, +days_after)]`,
  computed for the next occurrence on/after today (and the current occurrence if today is
  inside its window).
- Attach the derived result to the existing per-item enrichment in the items API (alongside
  `waterfall_status`), so the editor, the generated report, and any future surface render
  identical state from identical inputs. The generated report
  (`expense_sections.py`) bakes the same strings as static text.

### 3.4 The state machine as the user sees it

Derived per item, rendered in the item row (editor) and as a badge (report):

| State | Condition | Copy |
|---|---|---|
| Not eligible | no schedule / goal not account-bound | checkbox disabled; "Needs a due date to hold from trading" |
| Off | not armed | checkbox only |
| Armed, waiting | armed, item currently partial/uncovered | "Armed — will hold when this item is covered" |
| Armed, window ahead | armed, covered, today before window | "Armed — holds $25.00 from Dec 27 to Jan 3" |
| **Holding** | armed, covered-at-open, today inside window | "Held from trading — $25.00 until Jan 3" |
| Armed, window missed | window opened while item uncovered | no hold this occurrence; "Armed — not covered on Dec 27, no hold this time" until the next window replaces it |

Report header gains one summary line when any hold is active, in the same block as
Surplus/Shortfall and Items Covered: **"Held from trading: $X until \<date\>"** (latest
release date if several). This is the line that answers "why is my tradable capital lower"
from the artifact Louis actually reads.

### 3.5 Volatility rule (recommended)

1. The arm persists across occurrences until the user unchecks it. Coverage dropping never
   disarms.
2. At each window open, coverage is evaluated once (same waterfall, same inputs as the
   report). **Covered → hold engages at the item's per-occurrence amount. Partial → hold
   engages at the covered portion only**, and the state copy shows both numbers
   ("Held $12.30 of $20.00 — coverage partial"). **Uncovered → no hold for that occurrence**;
   the arm survives for the next one.
3. **Once engaged, the held amount is frozen for the whole window.** A mid-window coverage
   drop does not release or shrink it; a mid-window coverage rise does not grow it. The
   next decision point is the next window open.
4. Rationale: the amount is snapshotted from a forecast at the last responsible moment,
   then treated as a commitment — which is how the user experiences a bill. The window
   bounds the error, per §1.3.

### 3.6 N: two stored values, one default gesture

Store before/after separately (§1.4). In the editor, arming an item pre-fills both from a
single "days around the due date" value (suggested default 3 and 3); expanding the item
reveals the two fields for anyone who wants them asymmetric. Whether a *global* default
(one per user/goal, applied to future arms) is worth a fourth and fifth column is a Louis
decision — v1 can ship per-item only, with the pre-fill remembered from the last arm in the
same goal, and lose nothing important.

### 3.7 Audit

- Prospective: the state copy in §3.4 plus the report summary line answer "what is held
  now" everywhere the question can arise.
- Retrospective: recommend a small append-only table in the same migration —
  `reporting.trade_lock_events` (item_id, account_id, window_start, window_end,
  amount_held, transition: engaged/released/skipped_not_covered, created_at) — written when
  the trading side observes a transition. Without it, "why didn't my bot trade on the 12th"
  has no honest answer a week later. If the panel judges this out of v1 scope, it should be
  a named fast-follow, not a silent omission.

### 3.8 Risks (top of the list)

1. **Reserve-word confusion.** The gravest risk, and only mitigated, not eliminated, by
   naming. Louis himself — the product's author — needed three rounds tonight to separate
   the notional reserve from real capital. Every other user gets one tooltip.
2. **Python/Rust divergence.** The waterfall already lives twice; lock state derived from
   it must be added twice, identically, or the editor (one backend) and the report (the
   other) will disagree about whether money is held — a trust-destroying class of bug.
3. **Link-group sync arming another account.** If `trade_lock_*` fields ride the existing
   item sync, a hold can appear on an account the user never armed it on. Must be excluded
   from sync explicitly, with a test.
4. **Snapshot staleness in the generated report.** The report is the surface Louis reads
   most; it will sometimes show "Armed — holds Dec 27" after reality has moved. The "as of"
   framing exists (date-range title) but the badge copy must not read as live status.
5. **Partial-coverage surprise.** Holding only the covered portion of a bill can leave the
   user short on the due date while believing "the hold had it." The dual-number copy in
   §3.4 is the mitigation; an all-or-nothing rule is the alternative (Louis question).

### 3.9 Open questions only Louis can decide

1. **Business days = Mon–Fri only, or US federal holidays too?** No holiday calendar exists
   in the codebase; adding one is a maintained data table, forever. (My lean: Mon–Fri in
   v1, named honestly in copy as "business days (Mon–Fri)".)
2. **Savings targets:** they have a real date (`savings_target_date`) but are not "covered"
   items. Eligible for holds in a later phase, or permanently out?
3. **Partial coverage at window open:** hold the covered portion (my recommendation) or
   all-or-nothing?
4. **Global default for N:** per-item only in v1, or a goal/user-level default up front?
5. **Audit events table:** in v1, or named fast-follow?
6. **Weekend due dates:** if a bill is "due" Saturday, is the window anchored to Saturday
   itself or to the Friday/Monday the payment actually moves? (Affects whether the anchor
   date is business-day-adjusted before the ±N shift.)

---

*Member C — data model, report coherence, UX surface. Companion memos: Member A (trading
engine integration), Member B (risk/safety).*
