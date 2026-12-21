# Committee Memo — Member A (Money Principles + Product Semantics)

**Feature under review (Louis, Dec 18, 2026):** "If items are 'covered' I think I want to offer a checkbox here to manage reserving that 'covered' amount from being able to be traded n-business-days before AND after the scheduled date for that item (and if no schedule associated with the item then it can't be reserved like that)."

**Steer added Dec 18, 23:14 PST:** the checkbox *arms* the reservation once the item is covered, but the lock itself is **windowed** around the scheduled date, never continuous. "Why reserve very early at the beginning of the month for something that is paid for at the end of the month. We'd end up having a whole month's worth of covered costs not working for us."

**Repo state read:** `canonical clone`, origin/main `e0280fe54a261d32ff340643157f2efc8b6a41b5` (Merge PR #89, Dec 18 22:54 PST), fetched fresh for this memo. Design only; no code was changed.

---

# Phase 1 — Principles First

## 1.1 What problem does this actually solve?

Three distinct problems are bundled in the request, and they are not equally real:

1. **Liquidity at the due date (the real one).** "Covered" in the budget report is a *forecast*: projected income covers the item on paper. But the cash backing that forecast sits in a trading account, deployed into open positions. On the day a bill actually pulls, the question is not "did the plan cover it?" but "is there free quote currency that can leave the exchange today?" A position that is open, underwater, or mid-DCA ladder cannot be summoned as cash without crystallizing whatever state it is in. The reservation converts a paper promise into a cash fact, briefly, at the one moment the promise comes due. This is the feature's true semantic: **it makes "covered" temporarily true in the only place and time it matters.**

2. **Payment-rail settlement lag (real, and it is what the windows are really about).** The money's journey is: trading account → bank (ACH out of the exchange) → payee's debit posts. Every leg of that journey runs on the banking system, not on crypto time. A reservation that ends the morning of the due date protects nothing if the ACH leg takes two business days. The before-window is mostly rail time; the after-window is mostly posting/retry time (see 1.4).

3. **Behavioral commitment device (real but secondary).** A lock stops the system (and the user, via the bots he tuned aggressively) from quietly re-spending earmarked money during a good-signal week. This is the envelope method with an enforcement arm. It matters, but it should not be allowed to inflate the design: the lock's job is to be boring and predictable, not to be a second budgeting system.

In real-world terms this is a **sinking fund with a time-boxed cash sweep**, closest cousin to corporate treasury practice: companies fund a payroll/disbursement account a couple of days before payday and leave the funds untouched until debits clear. It is restricted cash around a disbursement date. It is *not* an investment strategy and should never be tuned like one.

## 1.2 The idle-capital vs liquidity-safety tension (Louis's steer, treated as first-class)

Louis's objection to a continuous lock is correct and quantifiable. A monthly item locked continuously idles its covered amount ~100% of the time. The same item locked for a window of W business days idles it roughly W/21 of the month (~29% at W=6) — and only the *covered* amount, only for items the user opted in, only in the USD bucket. Windowing is not a compromise between safety and yield; it is most of the safety at a third of the cost, because the hazard is not spread evenly across the month. The hazard is concentrated in a few days around the due date: the days when cash must move across rails and when a failed debit gets retried. Outside that band, deployed capital is not at risk of "missing" the payment in any way that a lock would fix — a position can be exited any day of the month, so the only thing early locking buys is protection against the user forgetting, which the arming checkbox plus the window already provides.

Two refinements follow from this:

- **The lock should bind new commitments, not existing positions.** The before-window does not need to *liquidate* anything. It needs to stop the bots from opening *new* deals (and new base orders) that would consume the free cash the payment is counting on, early enough that natural deal turnover plus existing free cash covers the amount by the due date. Forcing exits to satisfy a budget reservation would be the tail wagging the dog: it converts a planning tool into a source of realized losses.
- **Idle cost scales with the amount; hazard does not.** ACH timing is the same for $8.70 as for $500. So a single global N is defensible, but the *consequence* of a too-narrow window is wildly asymmetric across Louis's list: a missed OSGLI premium is a nuisance; a missed debt-settlement payment can void a negotiated settlement, and a missed alimony payment carries legal exposure. That argues for a sane global default with a per-item override, not for a formula that scales N with amount.

## 1.3 Sizing N on principle instead of guessing

N decomposes into mechanisms, each independently estimable:

**Before-window** = rail-out time + commitment lead time + margin.
- Rail out: exchange → bank by ACH is typically 1–3 business days (instant withdrawal exists, at a fee, and is a manual act — the plan should not assume it).
- Commitment lead: time for the "no new deals" stance to actually free the amount. This is the soft term. It depends on deal cycle length and free-cash level, and cannot be derived exactly — which is an argument for expressing the before-window generously in *business days* and for the lock amount being the covered amount (usually small) rather than the account.
- Derived value: **3 business days before** covers the ACH leg with a day of slack.

**After-window** = posting lag + one retry cycle + notice time.
- The payee's debit may post 0–1 business days after the scheduled date (weekends, batch processing).
- A failed ACH debit is commonly re-presented once, a few business days later. If the cash was released and re-deployed the morning after the due date, the retry hits an empty shelf and the payment fails *twice* — the second failure is the expensive one (fees, settlement jeopardy).
- Louis needs a beat to notice a failure and intervene manually.
- Derived value: **2–3 business days after.** 

So a derived default of **3 before / 3 after business days** is not a guess; it is the sum of named mechanisms, and each side can be argued down only by naming which mechanism one is willing to drop. The two sides should **not** be assumed equal: they protect against different things (outbound rail time vs inbound retry behavior). They happen to land near each other here; the UI should still expose them as separate numbers.

**Business days, not calendar days — and this is not pedantry.** Both hazards live on the US banking calendar. Crypto trading 24/7 is precisely why calendar days mislead: a 3-calendar-day after-window opening on a Friday contains exactly one business day (Monday) of actual protection. A window stated in business days delivers the same protection regardless of where the due date falls in the week; a window stated in calendar days delivers protection that varies by weekday and silently collapses around federal holidays. The due dates are Louis's (America/Los_Angeles), the rails are US federal — the calendar should be US business days.

## 1.4 What exactly gets locked

- **The covered amount, not the item amount.** The feature's promise is "protect what the plan says you have." Locking the full item amount for a partially covered item protects money the plan itself says is not there. For Claude at 9.6% of $20, the honest lock is $1.92, not $20. (Whether a $1.92 lock is worth the machinery is a product question — see open questions — but the *semantics* should be covered-amount.)
- **Snapshotted at window open, fixed through the window.** Covered amounts float: they are computed from projected income, and percent-of-income items (Tithes, 10% post-tax) float twice over. A lock whose size breathes during the window is unauditable and can shrink below the payment mid-window. At window open, take the covered amount from the most recent coverage computation, freeze it, and hold it until the window closes. Re-derive next cycle. This also gives a clean audit line: "Reserved $X for <item>, <date> to <date>, per coverage computed <when>."
- **USD bucket only.** The obligations are USD. A reservation must reduce only the free USD quote available to USD-pair bots. It must never touch BTC buckets (per the domain rule that budgets are per quote-currency bucket and not pooled — `docs/DOMAIN_KNOWLEDGE.md`), and it must reduce the *free-cash* input, not the value attributed to open positions.
- **Stacking is the dangerous case, and it needs a cap rule, not hope.** Windows overlap. On Louis's real list, the first of the month stacks alimony ($500), debt settlement, and loan items; with 3+3 business-day windows those locks coincide almost exactly. The sum of active reservations must be capped — my recommendation: reservations are honored in the waterfall's priority order (`sort_order`, the same order coverage already uses), and total locked cash can never exceed free USD minus a floor the user sets. A reservation that cannot be fully honored arms at what is available and *reports the shortfall* rather than silently over-locking or silently doing nothing. Feature or footgun? Stacking is a feature when it reflects a genuinely heavy week (that week really does need the cash); it becomes a footgun only if the locks can collectively starve the account below the level where trading generates the income that makes next month's coverage real. The cap plus priority is what keeps it on the feature side of that line.

## 1.5 What the lock must never do

- **Never block sells, exits, stop-losses, or take-profits.** A budgeting feature that can prevent a stop-loss converts itself into a loss amplifier. Risk-reducing trades always pass.
- **Safety orders on positions opened before the window: allow.** The engine already treats a deal's full worst-case cost (base + all safety orders, the `total_multiplier` math in `docs/DOMAIN_KNOWLEDGE.md`) as committed at entry. A deal opened last week made its claim then; starving its safety orders mid-ladder because a bill window opened would strand positions in exactly the state DCA exists to manage. The reservation binds *discretionary new risk*: new deals and new base orders. (Flagged as a Louis decision below, because it does mean an in-flight ladder can consume reserved cash — honesty requires naming that.)
- **Never lock on stale data.** Coverage is a computation, not a fact. If the coverage inputs are older than a defined freshness bound when a window opens, the reservation should fail open (no lock) and say so, rather than lock a number nobody currently believes.
- **Never be invisible.** Every active reservation needs a visible surface ("$63.69 reserved for Zoho Mail until Dec 22") and a one-click manual release. A lock the user cannot see or lift will eventually be experienced as "the bots stopped working," which is how features like this get ripped out.

## 1.6 The failure mode where the lock itself causes harm

The deepest risk is a **self-defeating loop on a small account**: coverage is computed from projected income; projected income comes from trading profit; locking cash reduces trading; reduced trading reduces future projected income; reduced income un-covers items. On a large account the locked amounts are rounding errors. On Louis's account — little free cash, most items already uncovered — a badly capped reservation system could measurably eat the income it exists to protect. This is the single strongest argument for the cap, the floor, covered-amount (not item-amount) locks, and windows instead of continuous reservation. Secondary harms: a stale schedule (bill paid early from another source, due day changed at the payee) idles cash for nothing; and a reservation for a bill that is *not actually paid out of this account* double-protects — the money sits idle in Coinbase while the debit hits a bank account that was never protected. The opt-in checkbox is the user's declaration "this bill is paid from here"; the UI copy must say exactly that, or the feature will be armed on the wrong items.

---

# Phase 2 — Code Reality Check

All citations from origin/main `e0280fe54`.

## 2.1 Which of Louis's item types even carry a usable schedule

`ExpenseItem` (`backend/app/models/reporting.py:196–243`): `frequency` (daily/weekly/biweekly/every_n_days/monthly/quarterly/yearly per the model comment at :215; the schedule code also handles semi_annual), `frequency_n` (:216), `frequency_anchor` (:217), `due_day` nullable (:221, 1–31, −1 = last day), `due_month` nullable (:222), `amount_mode` fixed/percent_of_income (:224–226). Schedule fields are independent of `amount_mode`, so any item *can* carry a schedule; the question is which combinations yield a concrete next date. The existing date math lives in `backend/app/services/reports/report_generator_service/expense_schedule.py`:

| Item shape | Concrete next date? | Evidence |
|---|---|---|
| monthly + due_day | Yes | `expense_schedule.py:273–282` (resolves −1 and month-end clamping) |
| quarterly / semi_annual / yearly + due_day + due_month | Yes, in due months | `expense_schedule.py:164–176`, `:239–251` |
| every_n_days + frequency_anchor + frequency_n | Yes, no due_day needed | `_next_every_n_days_date`, `expense_schedule.py:75–93` |
| weekly + due_day | Yes — but due_day is **repurposed as day-of-week (0–6)** | `expense_schedule.py:139–145` (`(dd - today_dow) % 7`) |
| biweekly + due_day + anchor | Yes, anchor-aware parity | `_next_biweekly_date`, `expense_schedule.py:49–72` |
| biweekly + due_day, **no anchor** | Ambiguous — falls back to weekly math, parity is a coin flip | `expense_schedule.py:139–145` |
| daily | No distinct date (due every day; the helpers effectively skip it) | falls through `_get_upcoming_items` |
| due_day NULL (and not every_n_days) | **No — skipped everywhere** (`if dd is None: continue`) | `expense_schedule.py:118–119`, `:205–206` |

Louis's rule "no schedule → can't be reserved" therefore has a precise technical meaning, and it excludes more than he may expect: any item with `due_day` unset, daily items, and (if we are honest) anchor-less biweekly items. Whether Louis's own Tithes row carries a `due_day` cannot be settled from code — it is data, not schema.

Two gaps in the existing math matter for this feature:
- `_get_upcoming_items` (`expense_schedule.py:96–180`) is **display-scoped to the current month**: monthly items whose due day already passed this month are dropped (`resolved >= today_day`, :178–179), and occurrences outside the current month are excluded. A reservation engine needs a general "next occurrence on/after today" function. The primitives exist (`_next_every_n_days_date`, `_next_biweekly_date`, month-end resolution) but the general function does not; it would have to be built and tested as new surface.
- `due_day` is **overloaded**: day-of-month for monthly-ish frequencies, day-of-week for weekly/biweekly. Any reservation code must branch on frequency exactly as the schedule helpers do, or weekly items will be "reserved" on the wrong dates.

## 2.2 Percent-of-income items

Coverage normalizes percent items at computation time: amount = `percent_of_income` × (projected income or post-tax income, per `percent_basis`) (`expense_service.py`, `_normalize_coverage_entries`, ~:478–490). Nothing about their *schedule* is special — but their *amount* does not exist until a coverage run produces it, and it changes whenever projected income changes. This settles the Phase 1 snapshot question from the code side: there is no stored amount to lock; a snapshot at window open is the only coherent option.

## 2.3 Is "covered" knowable at the times that matter?

Coverage is **computed, never stored per item**. `compute_expense_coverage` (`backend/app/services/expense_service.py:370`) is called from:
- `backend/app/routers/reports_generation_router.py:328–353` — on demand, when a report/goal view is requested;
- `backend/app/services/goal_snapshot_service.py:223, 480, 584` — during the **daily** account snapshot cycle (`capture_goal_snapshots`, "Called during the daily account snapshot cycle," :36–41). Note the snapshot path stores only goal-level aggregates (`income_after_tax`, `total_expenses` — `_get_expense_snapshot_values`, :214–268), **not per-item coverage status**;
- `backend/app/services/reports/report_goal_progress.py:310–360` — report rendering.

Its key input, `projected_income`, is itself derived in the snapshot path from *realized* closed-position profit: `daily_income = total_profit / days_elapsed; projected_income = daily_income × period_days` (`goal_snapshot_service.py:236–257`). So "covered" rests on a trailing average of realized trading profit — a number that moves, sometimes sharply, after a good or bad week.

Consequences for the feature:
- At window open, the freshest available coverage is at best the last daily snapshot computation, at worst the last time Louis opened the report. The design needs a defined freshness rule (Phase 1.5) and almost certainly a fresh coverage computation at window open rather than trusting whatever a report last rendered.
- There is today **no per-item coverage record to arm from**. The feature needs a small persisted reservation record (item, window, snapshotted amount, state) — new state, owned by the Python/reporting side.

## 2.4 Where enforcement would have to live (the cross-stack problem)

Coverage and schedules are Python (`expense_service`, reporting schema). The trading budget enforcement is the Rust engine, ported from Python's signal processor with Python declared authoritative (`backend-rs/src/engine/signal/buy_budget.rs:1–19`). The budget inputs arrive as data at that boundary: `exchange.calculate_market_budget` (the per-quote aggregate: free quote + open-position value, per `docs/DOMAIN_KNOWLEDGE.md`), `bot.get_reserved_balance(aggregate)`, and the `trading_client.get_quote_balance` fallback (`buy_budget.rs:13–18`).

So a reservation is inherently **cross-stack**: Python computes and persists it; the free-quote figure feeding the budget math must be reduced by active reservations in *both* the Python authoritative path and the Rust port — a pair of implementations pinned to each other by golden parity tests (`tests/golden_signal_buy.rs`, per `buy_budget.rs:8–10`). The same file's header records that this budget math has already produced a live production bug from a sibling deal's deployment being subtracted from a new deal's share ("prod bot 50: −14.938 USD"). That is not an argument against the feature; it is an argument that the reservation must enter as a single, named input at the aggregate/free-balance boundary — never as an ad-hoc subtraction inside per-deal math — and that parity tests are part of the cost of building it.

One more scoping note: savings targets already have a plan-side reservation concept (`dynamic_reserved`, capital earmarks in `compute_expense_coverage`) that is explicitly *not* trading-enforced (verified tonight: the earmark code appears nowhere in the trading path). Louis's checkbox request was made over the report's expense items. Extending trading locks to savings targets would conflate two different promises (a target date years out vs a bill due Friday) and is out of scope for this feature as asked.

---

# Phase 3 — Recommendation

## Verdict: **Build, with modifications.** 

The core idea is sound and Louis's windowed steer fixes its worst property. As literally specified ("n business days," checkbox, covered items with schedules) it is buildable, but only with the semantics below; without them it is a footgun on a small account.

## Modifications (the conditions of my yes)

1. **Windowed only** (per Louis's steer): lock active from (due date − N_before business days) through (due date + N_after business days). US business-day calendar. Defaults **3 before / 3 after**, derived in Phase 1.3, exposed as two separate per-item-overridable numbers, not one N.
2. **Lock amount = covered amount, snapshotted at window open** from a fresh coverage computation; frozen for the window; the snapshot and its timestamp are shown to the user.
3. **Lock binds new risk only:** new deals and new base orders are sized against (free USD − active reservations). Sells, exits, stop-losses, take-profits always pass. Safety orders on positions opened before the window are honored (their worst case was committed at entry).
4. **USD bucket only;** reservations reduce the free-quote input at the market-budget boundary in both the Python path and the Rust port, with parity tests extended to cover the new input.
5. **Stacking cap with priority:** total active reservations ≤ free USD − user-set floor; when windows overlap and cash is short, reservations are honored in coverage waterfall order (`sort_order`); a short reservation arms partially and reports its shortfall visibly.
6. **Eligibility is mechanical:** item must yield a concrete next due date under the Phase 2.1 table (monthly/quarterly/semi_annual/yearly with due_day [+ due_month], every_n_days with anchor, weekly with DOW, biweekly with anchor). due_day-less, daily, and anchor-less biweekly items show the checkbox disabled with the reason — exactly Louis's "no schedule, no reservation," made precise.
7. **Checkbox copy carries the declaration:** checking it asserts "this bill is paid out of this trading account." Default unchecked for every item, including covered ones.
8. **Fail open on stale data:** if coverage cannot be computed fresh at window open, no lock arms, and the item shows why.
9. **Visible and reversible:** an "active reservations" surface (item, amount, window end) and a one-click release per reservation. Release is logged.
10. **Scope guard:** expense items only. Savings targets keep their existing plan-side earmark; no trading lock for them under this feature.

## Top risks

1. **Self-defeating income loop on a small account** (Phase 1.6): locks reduce trading, trading produces the projected income, projected income produces coverage. Mitigated, not eliminated, by the cap/floor and covered-amount locks.
2. **Stacked windows in heavy weeks:** Louis's first-of-month cluster (alimony + settlement + loans) can coincide almost perfectly; without the priority/cap rule the account can be locked to near-zero free cash for a week at a time.
3. **Cross-stack parity drift:** the reservation input must land identically in the Python authoritative budget path and the Rust port; this budget code has a documented history of a live subtraction bug, and a missed spot means bots in one stack honor locks the other ignores.
4. **Coverage volatility:** an item covered at window open can be uncovered by its due date (trailing-profit projections move), meaning the lock protected a promise the plan had already withdrawn — and the reverse, an item that becomes covered mid-window never arms. Acceptable, but Louis should hear it plainly.
5. **Wrong-item arming:** a reservation for a bill actually paid from a bank account idles trading cash and protects nothing (mitigated only by the checkbox copy in modification 7).

## Open questions only Louis can decide

1. **Partial coverage:** does an item at 9.6% coverage arm a lock for its covered $1.92 (my semantic recommendation), or should the checkbox only arm at 100% coverage? At some point a tiny lock is machinery without benefit — is there a minimum (e.g., arm only if covered amount ≥ some floor)?
2. **Safety orders:** confirm the Phase 1.5 call — safety orders on pre-existing positions may consume reserved cash during a window. The alternative (block them) strands open DCA ladders. I recommend allowing them; it is his risk call.
3. **Defaults:** 3 business days before / 3 after — accept as the derived default, or does he want different numbers for big-ticket items (alimony, debt settlement) vs small ones? Per-item override exists either way; the question is the starting values.
4. **The floor:** what minimum free-cash floor should reservations never eat into (a dollar figure, or a % of account value)? This is the number that keeps the income loop in Phase 1.6 from biting.
5. **Which items are actually paid from this account?** If the honest answer is "most of these are paid from my bank; the trading account tops the bank up," the feature's center of gravity shifts — the reservation would really be protecting a *transfer* date, not a due date, and the windows should hang off the transfer. Worth one answer before anyone builds.
6. **Fixed windows vs early release:** the after-window currently ends on schedule regardless. Detecting "the payment posted" automatically would need payment tracking the system does not have; is a fixed window plus manual release acceptable?
7. **Percent-of-income items:** Tithes' amount floats with projected income until the window opens and snapshots it. Is he comfortable that the locked figure is "10% of what the projection said on window-open day," not 10% of any final number?

*— Member A, money principles + product semantics*
