# Committee Memo — Member B (Trading-Engine Mechanics)

**Feature:** a checkbox on a "covered" budget item that reserves the covered amount
from being traded, in a window of N business days before AND after the item's
scheduled date. No schedule on the item → no reservation possible. The checkbox
*arms* the reservation; the lock itself is **windowed**, not continuous (Louis,
Dec 18 2026: reserving all month for an end-of-month bill would idle a month of
covered costs).

**Scope of this memo:** design only. Read-only investigation.
**Code read at:** `origin/main` `e0280fe54a261d32ff340643157f2efc8b6a41b5`
(PR #89 merge, Dec 18 2026). House rules applied throughout: everything scoped
per `account_id`; ONE authoritative implementation for financial math; paths
owned by both the Python engine and the Rust strangler change in both, with
parity tests.

---

## Phase 1 — Principles first (written before opening the engine code)

### 1.1 What "reserve $X from trading" can mechanically mean

An account's quote currency (USD, BTC) exists in three states, and a checkbox
can only reach one of them:

1. **Free quote balance** — cash sitting uncommitted. This is the only thing a
   reservation can actually lock.
2. **Capital inside open positions** — already traded. A reservation cannot
   un-trade it. Any design that pretends otherwise is lying in the UI.
3. **Capital encumbered by resting/pending orders** — committed but not yet
   filled. On Coinbase this is already excluded from the exchange's
   *available* balance, so it is not free either.

So the honest definition: **a reservation is a floor under free quote balance.
While the floor is active, the engine may not deploy free balance below it.**
It is a constraint on *future deployment decisions*, never a claim on positions
that already exist.

### 1.2 What the lock may and may not gate

- **New position opens: yes, this is the lock's whole job.**
- **DCA / safety-order adds to existing positions: genuinely contested.** An
  add is a new deployment of free cash, so mechanically it belongs under the
  lock. But a DCA deal is a *ladder*: its risk profile assumes the adds fire.
  Blocking adds mid-ladder strands the deal in a state its strategy never
  planned for. This is a policy decision, not an engineering one (see Phase 3,
  open questions).
- **Rebalances / budget-percentage shuffles between bots:** these move
  *permissions*, not cash. If the lock is applied at the account level (below
  the per-bot split), rebalances cannot bypass it and need no gating of their
  own. If the lock were applied per-bot, a rebalance could route around it —
  one more reason the lock belongs at account level.
- **Pending-order placement:** a resting buy order encumbers free balance the
  moment it is placed, so placement must respect the floor exactly like a
  market buy. Placement paths that bypass the normal buy funnel are holes.
- **Sells, exits, stop-loss, take-profit, protective/risk-off actions: NEVER.**
  A reservation that can delay an exit converts a budgeting convenience into a
  loss amplifier. Sells also *replenish* free balance, so gating them would be
  self-defeating. This must be a structural property of the implementation
  (the sell path never consults the reservation), not a flag someone can flip.

### 1.3 The underfunded window is the normal case, not an edge case

On Louis's real account, free balance at any moment is usually far below the
sum of covered items — most capital is deployed. So at window start, the
typical state is `free < reserved`. Two candidate semantics:

- **Subtractive-only (recommended):** the lock simply forbids new deployments
  that would take free balance below the floor. If free is already below the
  floor, the effect is "no new buys until sells/maturing deals replenish free
  balance back up to the floor." The engine never sells anything to fund the
  reserve. The reserve may end the window underfunded; the UI must show that
  honestly ("reserved $500, only $212 actually held back") rather than pretend
  the checkbox guaranteed the cash.
- **Active freeing:** the engine sells positions to reach the floor. This is
  a hard no from the engine seat: it realizes losses on a schedule, fights
  every strategy's exit logic, and turns a budgeting feature into an
  unsupervised liquidation program.

### 1.4 The window (per Louis's steer)

- **Arming is continuous; locking is windowed.** Outside the window the
  reservation must have *zero* effect on trading — Louis's objection to a
  month-long lock is the entire point of the window.
- **Stateless derivation, not a state machine.** Window active or not should be
  a pure function of (now, item schedule, N business days) recomputed at every
  budget evaluation. A stored "locked/unlocked" flag can get stuck after a
  crash, a missed job, or a clock change; a pure function cannot. Entry and
  exit then need no scheduler, no cron, no cleanup.
- **Positions opened just before the window:** untouched, full stop (1.1). A
  deal opened the day before the window may run for weeks inside it; its adds
  are the DCA question in 1.2, but the position itself is never at risk from
  the lock.
- **Exit is automatic and unconditional:** at scheduled date + N business days
  the floor drops, whether or not the bill was actually paid. The app has no
  visibility into Louis's bank; the reservation is a planning device, not a
  payment ledger, and the design must not pretend otherwise.
- **Window size has physical limits.** Because the lock is subtractive-only,
  the pre-window is really "time for the engine to stop deploying and let cash
  accumulate." If the account is fully deployed, no window length guarantees
  funding — but a 1-business-day window on a fully deployed account is nearly
  decorative, while sells settling into quote currency are effectively instant
  on spot fills, so replenishment is as fast as deals close. N is Louis's
  choice; the engine only asks that the UI not promise what physics can't do.
- **"Business days" is a payments concept, not a market concept.** Crypto
  trades 24/7. The calendar exists because bills, banks, and ACH run on
  business days. Someone must define it: Mon–Fri only, or Mon–Fri minus US
  federal holidays? (Open question.)

### 1.5 Races are inherent; design for erosion, not perfection

Every bot evaluates independently, many times per day, per account. Two bots
can both observe "free − floor = $40 headroom" in the same cycle and both
deploy. Unless deployment decisions are serialized through a claim mechanism,
any floor is *approximate under concurrency*. A sizing-level lock (budgets
shrink) tolerates this gracefully — the floor erodes by at most a deal or two
of overlap. A hard admission-level floor needs an explicit claim/ledger, which
is a much bigger build. Phase 3 recommends being honest about which one v1 is.

### 1.6 Scoping

The reservation is a property of **one account and one quote currency**. A
user-level or cross-account reservation would repeat the exact contamination
bug class this repo's hard rules exist to prevent (a paper account's budget
once summed a live account's positions). Per-account, per-quote bucket —
matching how budgets themselves are bucketed.

---

## Phase 2 — What the code actually does today

### 2.1 The buy funnel (Python)

Every buy decision — new deal or DCA safety order — passes through one funnel
per signal evaluation:

- `backend/app/trading_engine/signal_processor/__init__.py` (steps 3–4):
  computes the soft ceiling, then calls `_calculate_budget(...)`, then
  `_decide_buy(...)`.
- `backend/app/trading_engine/signal_processor/_shared.py:331`
  `_calculate_budget(ctx, position, quote_currency, aggregate_value, ...)`
  returns the `quote_balance` a buy may spend:
  - `aggregate = await exchange.calculate_market_budget(quote_currency,
    bypass_cache=True)` (fresh read every evaluation),
  - `reserved_balance = bot.get_reserved_balance(aggregate)`
    (`backend/app/models/trading.py:300`: `budget_percentage% × aggregate`, or
    a legacy fixed per-quote balance when no percentage is set),
  - SPLIT mode: per-deal share = reserved / effective max deals; FULL mode:
    pair pool minus siblings' deployment,
  - existing position (DCA): `quote_balance = position.max_quote_allowed −
    deployed_quote(position)`, with just-in-time grace safety-order expansion.
- The soft ceiling itself is derived from the same aggregate
  (`calculate_soft_ceiling`, `_shared.py:521`; `dynamic_ceiling.py`), so
  shrinking the aggregate also shrinks the *number* of deals, not just sizes.
- **Sells never touch any of this:** `sell_decision.py` contains no budget
  calculation at all. The Phase-1 "never gate sells" rule is satisfied
  structurally if the reservation lives in the budget path — there is nothing
  to accidentally flip on the sell side.
- **Fallback hole:** when `reserved_balance == 0`, `_calculate_budget` falls
  back to `trading_client.get_quote_balance(product_id)` — the raw portfolio
  balance, no budget math at all (`_shared.py`, end of `_calculate_budget`).
  A reservation applied only inside the percentage path leaks straight
  through this branch.
- The rebalancer (`backend/app/services/rebalance/adaptive_budgets.py`) only
  rewrites `Bot.budget_percentage`; it places no orders. An account-level
  reservation is automatically rebalance-proof; a per-bot one would not be.

### 2.2 The market budget — where free balance is read

`calculate_market_budget(quote_currency)` is the single concept every engine
path funnels through:

- Abstract: `backend/app/exchange_clients/base.py:153`.
- Coinbase: `backend/app/coinbase_api/account_balance_api.py:646` —
  **free balance + liquidation value of open positions in that quote market**,
  account-scoped, and it *fails closed* (raises) when `account_id` is None.
  The free component is `get_currency_balance` (same file, :311), which reads
  Coinbase's `available_balance` — i.e., funds already exclude amounts held
  for open orders. The aggregate is cached (`aggregate_quote_{cur}_{account_id}`),
  though the buy funnel bypasses the cache.
- Paper: `backend/app/exchange_clients/paper_trading_client.py:840` — its own
  mirror implementation (virtual balance + DB positions value).
- Adapters delegate (`coinbase_adapter.py:121`); PropGuard wraps and passes
  through (`prop_guard.py:634`) — PropGuard is the existing precedent that a
  policy layer can sit on this interface without the engine knowing.
- Rust display mirror: `backend-rs/src/routes/accounts.rs:1097`
  (`market_budget`, "mirrors calculate_market_budget").

**Critical composition fact:** the aggregate *mixes* free cash with the value
of open positions. Louis's reservation is a claim on the free component only.
Subtracting the reservation from the aggregate would (a) mislabel deployed
capital as reservable, and (b) scale the lock by each bot's
`budget_percentage` — a bot at 15% would only "feel" 15% of the reservation.
The subtraction has to happen against the free-balance component, inside or
immediately beside `calculate_market_budget`, before the two components are
summed — in **both** implementations (Coinbase + paper), or factored so one
authoritative adjustment applies to both (house rule: one source of truth).

### 2.3 The Rust strangler

- The pure budget math is ported verbatim and golden-tested:
  `backend-rs/src/engine/signal/buy_budget.rs` (`allocate_budget` — the
  SPLIT/FULL/grace math), `soft_ceiling.rs`, `buy_preflight.rs`,
  `buy_ceiling.rs` (the per-bot slot-claim registry — the existing in-process
  answer to the Phase-1.5 race, for deal slots), `post_admission_checks.rs`,
  `sizing.rs`.
- Per `backend-rs/src/engine/signal/mod.rs`, `calculate_market_budget` is
  explicitly **left at the Python boundary**: the aggregate and
  `reserved_balance` *arrive in Rust as input data*. That is good news — a
  reservation applied where the aggregate is produced (Python side) reaches
  the Rust execution path without touching Rust's pure math or its golden
  tests. A reservation applied inside `_calculate_budget`'s Python body
  instead would *not* automatically reach Rust and would force a parity port.
  **Where the subtraction lives decides whether this is a one-stack or
  two-stack change.**
- Budget/coverage reporting also has Rust parity today:
  `compute_expense_coverage` exists in Python
  (`backend/app/services/expense_service.py`) **and** in Rust
  (`backend-rs/src/routes/reports.rs:1183`). The "covered amount" the checkbox
  arms therefore has two implementations that must agree, or the armed amount
  depends on which backend served the report.

### 2.4 The budget side — items, schedules, and a scoping gap

- `ExpenseItem` (`backend/app/models/reporting.py:196`) carries real schedule
  data: `frequency` (daily/weekly/biweekly/every_n_days/monthly/quarterly/
  yearly), `due_day` (1–31, −1 = last day), `due_month`, `frequency_anchor`,
  `frequency_n`. Next-occurrence computation is feasible for most items;
  items whose schedule can't resolve to a concrete date are exactly Louis's
  "no schedule → can't reserve" case.
- `amount_mode = 'percent_of_income'` exists (e.g., tithes at 10% post-tax):
  the covered amount is *derived from projected income*, so it moves. A
  windowed lock on a moving target needs a rule for which value is locked
  (Phase 3, open questions).
- **Scoping gap:** `ExpenseItem` has `user_id` and `goal_id` — **no
  `account_id`**. Trading is per-account; Louis runs a live Coinbase account
  plus paper accounts. The coverage report runs against one account's balance
  (`compute_expense_coverage` takes `account_balance`), and goal↔account
  linkage exists in the reporting layer (`backend-rs/src/routes/reports/
  goal_links.rs`), but the reservation record itself must carry an explicit
  `account_id` + quote currency, taken from the account the report ran
  against — never inferred from `user_id`. Getting this wrong is the
  cross-account contamination bug class, verbatim.

### 2.5 Evaluation cadence and pending orders

- Budget math runs **per signal evaluation** (stream-driven, many times a
  day per bot), always with a fresh aggregate (`bypass_cache=True`). A
  stateless window check therefore takes effect at the next evaluation after
  window entry — no scheduler needed, and exit is equally automatic.
- Resting limit orders are managed by
  `backend/app/services/monitors/limit_order_monitor.py`; their funds are
  already excluded from `available_balance`, so the free-balance read is
  honest about encumbrances. Orders placed *before* window entry keep their
  encumbrance inside the window — the floor math sees them as already-spent,
  which is correct.

---

## Phase 3 — Recommendation

### 3.1 Verdict

**Feasible, moderate size, and the codebase is unusually kind to it:** there
is one buy funnel, one market-budget concept, a sell path that structurally
cannot be touched by budget code, and the Rust strangler consumes the
aggregate as data. The dangers are not in the plumbing; they are in the
semantics (DCA adds, percent-of-income amounts, account mapping) — which is
why those are Louis's calls below, not engineering defaults.

### 3.2 The smallest honest mechanism

1. **One authoritative function** (Python, beside `expense_service`):
   `active_trading_reservation(account_id, quote_currency, now) -> amount` —
   sums the covered amounts of armed items whose window
   `[scheduled − N business days, scheduled + N business days]` contains
   `now`. Pure function of stored item data + clock; no locked-state rows.
2. **Subtract from the free component inside `calculate_market_budget`** —
   `effective_free = max(0, free − active_reservation)` — in the Coinbase
   implementation and the paper mirror (or one shared post-adjustment both
   call). Every downstream consumer (per-bot budgets, soft ceiling, Rust
   inputs, UI budget displays) inherits the lock with no formula duplication.
   Cache note: the adjustment must be applied after cache retrieval or the
   reservation state must join the cache key, or a cached aggregate will
   smuggle pre-window numbers into the window.
3. **Close the fallback hole:** the `reserved_balance == 0 →
   get_quote_balance` branch gets the same floor
   (`min(raw_balance, ...)` is wrong — it must be
   `max(0, raw_balance − reservation)`).
4. **Label it honestly in the UI:** v1 is a *sizing lock* — budgets shrink by
   the reserved amount; under concurrent evaluation the floor is approximate
   (Phase 1.5), and if free balance never reaches the floor during the window
   the reserve was underfunded, which the report should show. Do not call it
   a guarantee.
5. **Optional phase 2 (only if Louis wants a hard floor):** an admission
   check at buy preflight / post-admission (both stacks, golden-tested):
   reject a buy whose size exceeds *current free − active reservation*,
   re-read at placement time. This is the version that survives races; it is
   also the version that can refuse a DCA add at the worst moment, which is
   why it is not the default recommendation.

### 3.3 What it must never do

- Never gate, delay, or size any sell, exit, stop, or protective action.
- Never sell or close a position to fund a reserve.
- Never apply across accounts or quote currencies; never infer the account
  from the user.
- Never lock outside the window (arming ≠ locking).
- Never silently fail *closed* on a data error in a way that halts all
  buying account-wide without a visible alarm — and never fail *open*
  silently either. (Recommended default: fail open with a loud log + UI
  badge, because a budgeting aid must not become an availability incident.
  Louis may overrule.)

### 3.4 Top risks

1. **DCA stranding** — if adds are gated, deals mid-ladder sit in unplanned
   risk states for the whole window; if adds are exempt, a single active
   deal's ladder can lawfully consume the entire reserve. There is no
   middle setting that avoids both horns; Louis picks which failure he
   prefers.
2. **Account mapping error** — `ExpenseItem` has no `account_id`. Arming a
   reservation against the wrong account (e.g., reserving live-account cash
   for a bill the report computed against a paper balance) is the
   contamination bug class this repo has already been bitten by.
3. **Moving amounts** — percent-of-income items and coverage recomputation
   (two implementations, Python + Rust) mean the "covered amount" can drift
   between arming and window entry, and can differ by which backend served
   the report. The lock needs one pinned rule for which number it uses.
4. **Concurrency erosion + cache staleness** — parallel bot evaluations and
   the cached aggregate both soften the floor; acceptable for a sizing lock,
   disqualifying if anyone later describes v1 as a guarantee.
5. **Underfunded-window disappointment** — on a mostly-deployed account the
   common outcome is "window passed, reserve never filled." If the UI
   doesn't surface funded-vs-target during the window, the feature will feel
   broken when it is working exactly as designed.

### 3.5 Open questions only Louis can decide

1. **DCA / safety-order adds during a window:** gated like new opens, or
   exempt? (Risk 1 — the single biggest policy call.)
2. **Business-day calendar:** Mon–Fri only, or minus US federal holidays?
   And whose timezone anchors the scheduled date (account/exchange vs
   America/Los_Angeles)?
3. **Which number locks:** the covered amount as computed at window entry
   (live, moves with income/coverage), or a snapshot pinned when the report
   was generated / the box was checked?
4. **Which account funds an item** when a goal's items were reported against
   one account but he holds several — per-item account choice in the UI, or
   the reservation always binds to the account the report ran on?
5. **Percent-of-income items** (tithes, the new Buffer % mode): reservable at
   all, given their amount is income-derived and they are often paid from the
   same income event the window surrounds?
6. **Failure posture:** fail open (trading continues, alarm shown) or fail
   closed (buys pause) if the reservation computation errors?
7. **Savings targets vs expenses:** the checkbox as described targets covered
   *expenses*; does he also want it for savings targets, whose "reservation"
   today is only the reporting earmark he asked about earlier tonight?

---

*Member B — trading-engine mechanics. No code was changed; findings verified
against origin/main e0280fe54.*
