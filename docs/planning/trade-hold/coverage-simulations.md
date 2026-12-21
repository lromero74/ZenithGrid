# Coverage Simulations — Empirical Stress Test of `compute_expense_coverage`

**Commissioned by:** Louis, Dec 19, 2026 (DECISIONS.md decisions 15, 15b, 16; S7 added by decision 15d).
**Subject code:** `backend/app/services/expense_service.py` — `compute_expense_coverage` (line 370), run as-is from the canonical checkout. No production changes, no code fixes, no design proposals; this is execution + evidence.
**Harness:** `run_sims.py` (S0–S6) and `run_sims_s7.py` (S7), run in a scratch venv against the real module; items are plain attribute objects carrying exactly the fields the service reads (same approach as `backend/tests/services/test_expense_service.py`). Raw outputs: `run_output.txt`, `results.json`, `run_output_s7.txt`, `results_s7.json` in the scratch dir. Run date Dec 19, 2026; savings target dates are relative to the run date (+30d = 2027-01-18), so present-value figures are date-sensitive at the cent level.
**Never** run against the production database; the function is pure and was fed synthetic inputs only.

## Headline verdicts

- **Suspicion (i) — "adding funds helps cover no expenses": TRUE in its strong form.** With an expense-only list, a +$5,000 deposit changed *nothing* except `free_balance` (S1c). In a mixed list, deposits improve coverage only indirectly, by diluting the savings earmark ratio and unblocking a lower savings target (S1a/S1b). The headline `coverage_pct` and `shortfall` did not move in *any* deposit, payment, or withdrawal run (S0–S5 all print 4.3% / $2,525.35) because both are computed from income and expenses only.
- **Suspicion (ii) — "paying a covered expense makes coverage look lost, including in the next report": TRUE, and worse than stated.** Paying an $8.70 covered bill halved the next item's coverage (S2a). Paying the $2,500 covered rent flipped two more items (Internet covered → partial, Groceries partial → uncovered) with projected income *unchanged* — the entire loss flows through the savings-earmark ratio, not through money being gone (S3). The paid item itself still shows "covered" next period; the damage lands on its neighbours.
- **Worst single behaviour:** the blocked cascade at the reservation boundary. A balance **one cent** below a savings target's required capital flips every item below it to `blocked` at 0% — while the target itself still displays **100.0%** coverage (S5b). A $130 withdrawal from baseline flips two covered items and relabels the entire rest of the list (S5c).

## How the function actually works (mechanics the scenarios exercise)

From `expense_service.py`:

1. **Expenses are paid only out of projected income.** `_apply_expense_entry` (lines 637–664) consults only `state.current_income` and `state.blocked`. The account balance is never offered to an expense.
2. **Savings targets reserve from the balance** — `dynamic_reserved = min(capital_required, remaining_balance)` (line 555) — but only if no expense above them is uncovered/partial (`has_uncovered_expense_above`, set at lines 660/664, zeroes the reservation at line 553).
3. **Each reservation also earmarks income:** `income_earmarked = dynamic_reserved × income_rate` (line 562), where `income_rate = income_after_tax / account_balance` (line 401). This ratio is the coupling that drives most surprises below: when the balance falls, the *same* reservation is charged *more* income.
4. **Blocked cascade:** a savings target with `capital_gap > 0` while `account_balance > 0` sets `state.blocked = True` (lines 601–610); every later item is stamped `blocked`, coverage 0 (line 644). At `account_balance <= 0` a different fallback branch runs and `blocked` is never set — identical economics, different labels.
5. **Summary metrics ignore the balance:** `coverage_pct` is income ÷ total expenses (line 684ff); `shortfall` likewise. Balance changes cannot move them.
6. **The three production callers feed the function differently** (itself a finding):
   - Generated report (`report_goal_progress.py:360`): `projected_income` = realized closed-position profit ÷ lookback days × period days (history-based); `account_balance` = snapshot account value (see S7); `account_annual_return_pct` re-derived as `((1 + daily_income/account_value)^365 − 1) × 100` (lines 352–358).
   - Live expenses endpoint (`reports_generation_router.py:353`): `projected_monthly = account_balance × compute_monthly_growth_rate(annual_return_pct)` — income *proportional to the snapshot balance* (`report_data_service.py:56–85` supplies both from the latest `AccountValueSnapshot`).
   - Goal snapshots (`goal_snapshot_service.py:263` and `:584`): called with **no** `account_balance`/`account_annual_return_pct` (both default 0) — savings targets there never reserve or block.

Unless a scenario says otherwise, runs below use **report-caller semantics**: `projected_income` held fixed across balance variants (a deposit or payment today does not rewrite realized-profit history), `account_annual_return_pct` held fixed at a stated value to isolate the balance channel. The return-derivation channel is measured separately in S6d; the live-endpoint coupling in S6c and S7 Grid B.

---

## S0 — Baseline (modeled on Louis's real Dec-18 report)

**Inputs:** period monthly, sort custom, tax 37%, projected_income $179.38 (after-tax $113.01), annual return 24%, balance **$900**. Items in priority order: Tithes $4.66 · Buffer savings target $500 by +30d (grosses up at 37% tax to $793.65 — the real report's shape) · OSGLI $8.70 · Claude $20.00 · Zoho Mail savings target $40 by +30d · Rent $1,500 · Groceries $600 · Utilities $180 · Insurance $240 · Phone $85.

| Item | Result |
|---|---|
| Tithes $4.66 | covered 100% |
| Buffer (savings) | capital_required $778.31, reserved $778.31, gap $0, income_earmarked $97.73, **funded** |
| OSGLI $8.70 | covered 100% |
| Claude $20.00 | **partial 9.6%** (shortfall $18.08) |
| Zoho Mail (savings) | capital_required $62.26, reserved $0, gap $62.26, monthly_contribution $64.43, **blocked** |
| Rent / Groceries / Utilities / Insurance / Phone | uncovered 0% |

Summary: covered_count 2/8, free_balance $121.69, coverage_pct 4.3%, shortfall $2,525.35, partial_item = Claude, next_uncovered = Rent.

The shape reproduces the real report closely (Claude at 9.6%, Buffer reserved and on track, Zoho blocked needing ~$64/mo — the real figures were 9.6% and $63.69; this is a model, not a replica).

**Verdict:** Baseline established; note already at baseline that Buffer's reservation consumes $97.73 of the $113.01 after-tax income (86%), leaving $15.28 for everything below it.

## S1 — Deposit (suspicion i)

Same list; balance $1,900 (+$1,000) and $5,900 (+$5,000). Income and return held fixed.

**S1a (+$1,000):** Claude partial 9.6% → **covered**; Rent uncovered → partial 2.0%; Zoho **blocked → funded** (reserved $62.26); Buffer earmark $97.73 → $46.29; covered_count 2 → 3; free_balance $1,059.43. coverage_pct still 4.3%, shortfall still $2,525.35.
**S1b (+$5,000):** identical statuses to S1a; only Rent's partial improves 2.0% → 4.2%; earmarks shrink to $14.91 / $1.19. The extra $4,000 bought almost nothing beyond the first $1,000.
**S1c (expenses only, savings targets removed):** balance $900 vs $5,900 — the diff is exactly one line: `free_balance 900 → 5900`. Every status, coverage %, and the shortfall are byte-identical.

**Mechanism:** a deposit never enters the income pool expenses draw from. In the mixed list it helped only through two side channels: (a) earmark dilution — `income_rate` falls as balance rises, so Buffer's unchanged $778.31 reservation is charged less income ($97.73 → $46.29), freeing income that covers Claude; (b) Claude becoming covered clears `has_uncovered_expense_above`, which is what allows Zoho to reserve at all.

**Verdict:** Suspicion (i) confirmed in strong form for expenses (S1c: zero effect), and confirmed in spirit overall — deposits help only as a side effect of the savings-earmark ratio, with sharply diminishing returns, and never move the headline coverage % or shortfall.

## S2 — Pay a covered expense (the "next monthly report" view)

From S0, subtract exactly one covered item's amount from the balance and recompute. Income unchanged (the payment is a transfer, not a change in realized-profit history).

**S2a — paid OSGLI $8.70 (balance $891.30):** no status flips. But Buffer's earmark rises $97.73 → $98.68, and **Claude's coverage halves: 9.6% → 4.8%** (shortfall $18.08 → $19.03). OSGLI itself still shows covered.
**S2b — paid Tithes $4.66 (balance $895.34):** Claude 9.6% → 7.1%; earmark $98.24.

**Mechanism:** the payment lowers the balance → `income_rate` (line 401) rises → the unchanged Buffer reservation is charged more income (line 562) → less income remains for the first partial item below it. The paid bill's own next occurrence is unaffected; its neighbour pays.

**Verdict:** Suspicion (ii) confirmed at small scale: paying a covered bill degrades other items' reported coverage in the next report, through the earmark ratio alone. No money is "missing" — income is identical; the ratio re-prices the reservation.

## S3 — Pay the BIG covered expense (rent $2,500)

**Inputs:** tax 0%, return 12%, projected_income $3,200 (fixed), items: Rent $2,500 · Buffer2 savings $500 by +30d (capital_required $495.12) · Utilities $180 · Internet $75 · Groceries $600 · Insurance $240 · Phone $85.

**Baseline (balance $6,000):** Rent, Utilities, Internet covered; Groceries partial 30.2%; Insurance, Phone uncovered; Buffer2 funded, earmark $264.06; covered_count 3/6; free_balance $5,504.88.
**After paying rent (balance $3,500):** Rent still covered (income unchanged). **Internet covered → partial 89.8%. Groceries partial 30.2% → uncovered 0.0%.** covered_count 3 → 2. Buffer2 still funded, but its earmark jumps $264.06 → **$452.68 (+$188.62)**.

**Attribution:** projected income is $3,200 in both runs — not one cent of income was lost. The entire degradation is the earmark: `income_rate` rose 0.5333 → 0.9143, so the same $495.12 reservation was charged $188.62/mo more income. The flips are attributable *purely* to the reservation being re-priced against a smaller balance — the exact false "coverage lost by paying a covered bill" pattern of decision 15b, produced by the current code with no malfunction.

**Verdict:** Suspicion (ii) confirmed at scale. Paying the largest covered bill makes two other items lose coverage in the next report, and the mechanism guarantees this for *any* payment whenever a funded savings target sits above the affected items.

## S4 — Emergency withdrawal (−$2,000 specified; also −$700)

**S4a — −$700 (balance $200), S0 list:** Tithes stays covered. Buffer: reserved $200, gap $578.31, status partial 25.7%, and its earmark becomes **$113.01 — 100% of after-tax income**. **OSGLI covered → blocked; Claude partial → blocked; Rent, Groceries, Utilities, Insurance, Phone uncovered → blocked.** Zoho blocked. covered_count 2 → 1. Coaching fields fire: first_gap_savings = Buffer ($578.31), first_blocked_after_savings = OSGLI.
**S4b — −$2,000 (balance −$1,100):** the negative-balance edge. Buffer's `dynamic_reserved` is **−$1,100.00** (a negative reservation; `min()` at line 555 is not clamped at zero), capital_gap $1,878.31, monthly_contribution $1,943.54, status partial 5.6% via the income-fallback branch. Below it, items are labelled **uncovered, not blocked** — the fallback branch (balance ≤ 0) never sets `blocked`, so the same shortfall that produced `blocked` labels at balance $200 produces `uncovered` labels at −$1,100. total_claims balloons to $4,646.33.

**Flip order:** *not* bottom-up. The waterfall does not peel items from the bottom of the list; it detonates at the savings target's position. Everything above Buffer is untouched (Tithes stays covered even in S4b); everything below it goes to zero at once, regardless of size — the $8.70 covered OSGLI is treated identically to the $1,500 uncovered Rent.

**Verdict:** Withdrawal damage is positional, not proportional: one gapped savings target zeroes the whole list below it, and the labels are inconsistent across the zero-balance boundary.

## S5 — Reservation break (boundary hunt)

Buffer's capital_required at S0 is $778.31.

**S5a — balance exactly $778.31:** Buffer funded, reserved $778.31 — but its earmark is **$113.01, i.e. 100% of after-tax income**, so OSGLI and Claude are *uncovered* — **worse expense coverage than at balance $900**, where they were covered/partial. As the balance falls toward the requirement, the earmark grows hyperbolically toward the entire income.
**S5b — balance $778.30 (one cent less):** Buffer gap = $0.01, monthly_contribution $0.01, status partial — **displayed coverage_pct: 100.0%** — and OSGLI, Claude, Rent, Groceries, Utilities, Insurance, Phone all flip to **blocked**. One cent changes seven items' status while the target itself still reads 100.0%.
**S5c — balance $770 (a $130 withdrawal from S0):** Buffer partial 98.9%, gap $8.31; OSGLI covered → blocked; Claude partial → blocked; everything below blocked; covered_count 2 → 1.

**Verdict:** The reservation boundary is a cliff, not a slope: a $0.01 gap blocks the entire list below the target, and just above the boundary the target silently consumes all income. There is no balance at which the region near the requirement behaves proportionally.

## S6 — Edges

**S6a — zero balance (S0 list):** the fallback branch runs. Buffer partial 13.5% (contribution $805.34), reserved $0, earmark $0; OSGLI/Claude **uncovered** (not blocked); Tithes covered; covered_count 1.
**S6b — balance $1.00:** Buffer reserves the $1, earmark = $113.01 (all income), and **everything below is blocked**. One dollar of balance flips seven items from `uncovered` to `blocked` and moves the earmark from $0 to the entire income — a pure branch discontinuity at `account_balance > 0` (line 601).
**S6e — zero income, balance $900:** **every expense uncovered**, including the $4.66 Tithes, while $900 sits idle. Buffer is *blocked with reserved $0.00* even though the balance ($900) exceeds its capital_required ($778.31): because Tithes above it is uncovered, `has_uncovered_expense_above` zeroes the reservation (line 553). free_balance remains the full $900. The two pools never substitute for each other in either direction.
**S6c — percent-of-income items under a balance change:** items TithesPct 10% pre-tax, BufferPct 5% post-tax, Rent $1,500; balance $900 → $5,900. Under report-caller semantics (income fixed): outputs **byte-identical** (amounts $17.94 / $5.65; Rent partial 6.0% both) — percent items are pure functions of projected_income. Under live-endpoint semantics (income = balance × growth rate): the same deposit scales the items' dollar amounts ~6.5× (TithesPct $1.63 → $10.67; BufferPct $0.51 → $3.36; Rent coverage 0.5% → 3.5%). The same user's percent-of-income bills are different dollars depending on which surface renders them.
**S6d — derived-return deposit paradox (report caller's own formula):** one savings target, $10,000 due in 365 days; projected_income fixed $1,500; return re-derived per `report_goal_progress.py:352–358`. Balance $25,000 → derived return 107.36%, capital_required **$3,578.91**. Deposit +$25,000 → balance $50,000 → derived return 44.03%, capital_required **$6,491.63 (+$2,912.72, +81%)**. Depositing money makes the stated savings requirement grow by 81%, because a larger balance dilutes the derived return and the target is discounted less. (No status flip in this pair — the balance dwarfs the requirement both times — but the requirement and reserved figures a user watches move *against* them when they deposit.)

---

## Weakness list — where a user simply paying covered bills gets negatively surprised

1. **Paying any covered bill degrades neighbours' coverage.** Payment → balance ↓ → `income_rate` ↑ (`expense_service.py:401`) → unchanged reservation charged more income (`:562`) → items below lose coverage. $8.70 payment halved Claude (S2a); $2,500 rent payment flipped two items (S3). Income never changed in either case.
2. **Deposits don't visibly help.** Expenses draw only on income (`:637–664`); with no savings targets present a deposit changes literally nothing but `free_balance` (S1c). With targets present, help arrives only as earmark dilution and saturates fast (S1a vs S1b).
3. **The headline numbers never move.** `coverage_pct` and `shortfall` are income-only (`:684ff`): 4.3% / $2,525.35 across every S0–S5 run — deposits, payments, and a $2,000 overdraft all invisible in the summary a user watches.
4. **One-cent cliff at the reservation boundary.** Any `capital_gap > 0` with balance > 0 blocks the entire list below at 0% (`:601–610`), and the gapped target can simultaneously display 100.0% coverage (S5b). A $130 withdrawal flips two covered items and relabels five more (S5c).
5. **Approaching the boundary from above is also bad.** A fully funded target near the boundary earmarks up to 100% of income (S5a), silently uncovering items that were covered at a higher balance — coverage is non-monotonic in balance.
6. **A savings target below any uncovered expense can never reserve** (`:553`), even when the balance plainly covers it (S6e: $900 balance, $778.31 requirement, reserved $0). Priority order silently vetoes the balance.
7. **Labels lie at the zero boundary.** Balance $0 → items below a gapped target are `uncovered`; balance $1 → `blocked`; balance −$1,100 → `uncovered` again, plus a **negative reservation** of −$1,100 and a $1,943.54 "monthly contribution" (S4b, S6a, S6b). Same economics, three vocabularies.
8. **Three callers, three answers.** Report (history income + derived return), live endpoint (income ∝ snapshot balance), goal snapshots (no balance at all) render the same items with different coverage — percent-of-income items even change dollar amounts between surfaces (S6c). A user comparing the expenses page to the monthly report is comparing two different functions' inputs.
9. **Depositing can raise a savings target's stated requirement** through the report caller's derived return (S6d: +81%). "How much do I need?" moves the wrong way when the user saves.
10. **Coverage carries no vintage.** The balance input is a snapshot scalar with no as-of timestamp reaching the function or its output — see S7 for what that costs across a week.

---

## S7 — Week-in-the-life drift sequence (decision 15d)

**Question:** a user runs the report Mon–Fri and again Friday, with transactions landing all week. Do successive daily vintages compound or misalign so later reports report falsely, or holds get calculated falsely?

### The three clocks (verified in code)

| Clock | Cadence | What it actually is |
|---|---|---|
| Balance snapshot | every 24h, first fire startup+5min (`app/monitor/scheduler.py:130–141`) | `capture_account_snapshot` reads the **live** portfolio at capture time (`app/services/account/account_snapshot_service.py:40ff`) but stamps the row `snapshot_date` = capture day **00:00 UTC** (`:182`). A same-day re-capture **updates the row in place** (`:184–202`); manual trigger at `app/accounts_routers/account_value_router.py:113`. Reports read "latest snapshot on or before period end" (`report_data_gathering.py:30, 444ff`) and the live endpoint reads the max-date snapshot (`report_data_service.py:56–73`). |
| Transfer sync | every 24h, first fire startup+20min (`scheduler.py:119–127`) — **15 minutes offset** from the snapshot tick | Syncs Coinbase deposits/withdrawals into `account_transfers`, deduped by (account_id, external_id) (`transfer_sync_service.py:5`); stored amounts are **updated in place** if Coinbase revises them (`:73–85`); incremental syncs re-scan 14 days back (`:36`); **pending transfers are not imported at all** (`:107`). The coverage waterfall never reads this table. |
| Trader live balance | 60-second cache | `app/coinbase_api/account_balance_api.py` via `api_cache`, `BALANCE_CACHE_TTL = 60` (`app/constants.py:124`); the trading engine sizes bot budgets from this live aggregate (`app/trading_engine/signal_processor/_shared.py:338–357`). It never reads coverage output. |

Note the codebase already knows the snapshot's nominal date and its real capture time disagree: the report's accounting section aligns its transfer window to `snapshot_created_at` for exactly this reason (`report_data_gathering.py:51–54, 235`). The coverage call receives no such alignment — only the scalar balance.

### Fixture

S3 items (Rent $2,500 · Buffer2 savings $500 @+30d · Utilities $180 · Internet $75 · Groceries $600 · Insurance $240 · Phone $85), tax 0%. Real balance starts Monday at $6,000.

- **Tue 10:00** deposit +$1,000 → real $7,000
- **Wed 08:00** rent −$2,500 pays → real $4,500
- **Thu 12:00** cardspend −$180 → real $4,320
- **Fri 06:10** unmatched withdrawal −$700 → real $3,620 (lands *between* the 06:05 snapshot tick and the 06:20 sync tick)

Snapshot captures (value = real balance at capture): Mon $6,000 · Tue $6,000 · Wed $7,000 · Thu $4,500 · Fri 06:05 $4,320 · **Fri 15:00 manual re-capture updates Friday's row in place to $3,620.** Reports run 09:00 daily; Friday run 2 at 16:00.

**Grid A** — generated-report coupling: projected_income $3,200 fixed all week (transfers are not trading profit), return 12% fixed to isolate the balance clock.
**Grid B** — live-endpoint coupling: 30-day closed-position profit held at $2,700 all week (trading history never changes), with annual return and projected income re-derived from each vintage's snapshot balance using the callers' own formulas (`report_data_service.py:76–85`, `reports_generation_router.py:344–352`, `compute_monthly_growth_rate` imported from the repo).

### Grid A results (report coupling)

| Vintage | Snapshot bal | Real bal at run | Δ | Changed vs prior vintage |
|---|---|---|---|---|
| Mon 09:00 | $6,000 | $6,000 | 0 | baseline: covered 3/6, Groceries partial 30.2%, free_balance $5,504.88 |
| Tue 09:00 | $6,000 | $6,000 | 0 | **identical to Mon** (deposit lands 10:00, after the run) |
| Wed 09:00 | $7,000 | $4,500 | **+$2,500** | Groceries 30.2% → **36.4%**; earmark $264.06 → $226.34; free_balance $6,504.88 |
| Thu 09:00 | $4,500 | $4,500 | 0 | Groceries 36.4% → 15.5%; earmark → $352.09; free_balance $4,004.88 |
| Fri run 1 09:00 | $4,320 | $3,620 | **+$700** | Groceries → 13.0%; earmark → $366.76 |
| Fri run 2 16:00 | $3,620 | $3,620 | 0 | Groceries 13.0% → **1.2%**; earmark → $437.68; free_balance $3,124.88 |

Headline `coverage_pct` is 87.0% in **all six** vintages; covered_count never changes. All movement is inside Groceries' partial % and the earmark.

### Grid B results (live-endpoint coupling — the same week, the other surface)

30-day profit is $2,700 at every vintage. Only the snapshot balance denominator moves.

| Vintage | Snapshot bal | Derived annual return | Derived projected income | Changed vs prior vintage |
|---|---|---|---|---|
| Mon | $6,000 | 22,814% | $3,436.84 | covered 4/6; Groceries covered; Insurance partial 27.9% |
| Tue | $6,000 | 22,814% | $3,436.84 | identical |
| Wed | $7,000 | 10,495% | **$3,324.18 (−$112.66)** | **Groceries covered → partial 90.7%; Insurance partial → uncovered; covered 4 → 3** |
| Thu | $4,500 | 137,641% | **$3,718.66 (+$394.48)** | **everything flips to covered; covered 3 → 6; shortfall $355.82 → $0** |
| Fri run 1 | $4,320 | 185,474% | $3,768.36 | all covered (unchanged statuses) |
| Fri run 2 | $3,620 | 781,256% | **$4,020.34 (+$251.98)** | all covered; Buffer2 capital_required collapses $3.46 → **$0.84** |

### Verdict (i) — Three clocks: snapshot-vintage coverage vs the trader's live balance

**Yes, they diverge, by the full amount of whatever landed between the snapshot capture and now.** In this fixture: Wednesday's report is computed on a $7,000 balance while the trader's live read is $4,500 — a **$2,500 divergence, 55.6% of the live balance**, and the report's `free_balance` ($6,504.88) overstates the live balance itself by $2,004.88. Friday run 1 diverges by $700 (19.3% of live). Tuesday evening the divergence runs the other way (−$1,000: snapshot $6,000, live $7,000). The window is up to 24h (the capture cadence), the size is bounded only by transaction size, and the coverage output carries **no as-of timestamp** for its balance input, so a reader cannot tell which vintage a number is. In current code no trading hold consumes coverage output (verified: the only callers are the report, the live endpoint, and goal snapshots), so today the error lands on reports and on the user's own decisions. **Any hold sized from snapshot-vintage coverage inherits the full snapshot-vs-live delta at sizing time** — in the dangerous direction (snapshot > live) it would be sized on money already spent.

### Verdict (ii) — Ordering skew, and the add-back hazard

**Current code: the skew cannot move coverage at all — and that is itself the finding.** No caller passes transfer data to `compute_expense_coverage`; its only money inputs are the snapshot balance scalar and the income figure. Whether the sync or the snapshot learns of a transaction first is invisible to the waterfall. (The report's *accounting* section does consume transfers and already compensates for snapshot misalignment, `report_data_gathering.py:51–54` — coverage gets no such compensation.)

**Add-back hazard (design input for the committee — flagged, not built).** A payment-adjusted evaluation of the kind Member B proposes must combine payment records (sync clock) with a balance (snapshot clock). The two orderings both occur in this fixture's week, and each breaks the add-back differently:

- **Sync-first** (payment recorded, snapshot still pre-payment — the Fri 06:10/06:20 pattern: any transaction landing in the 15-minute window between the ticks, or between a sync tick and the next snapshot tick): the add-back adds the payment to a balance that still contains it → **double-count**. Quantified illustration, run through the real function: Wednesday's stale $7,000 snapshot plus a $2,500 rent add-back evaluates at **$9,500 — a balance that never existed** — reporting free_balance $9,004.88 against a real $4,500, Groceries at 46.4%.
- **Snapshot-first** (snapshot reflects the payment, sync hasn't recorded it — the rent's actual path: Thu 06:05 snapshot, Thu 06:20 sync): the add-back can't fire, so evaluation runs on the post-payment balance and the S3 false loss appears *despite the fix*. The window is 15 minutes in this fixture's alignment, but for a payment landing just after the sync tick it stretches to ~24h.
- **Retroactive wrinkle:** the sync updates stored transfer amounts in place when Coinbase revises them and re-scans 14 days (`transfer_sync_service.py:73–85, 36`), and pending transfers are absent entirely (`:107`). A payment record an add-back relied on Monday can change amount — or not exist yet — by Friday, with no new transaction by the user.

Any add-back is therefore only sound if it is keyed to a payment identity and applied against a balance vintage known to pre- or post-date that payment. With independent 24h clocks, that precondition is not currently knowable from the data the waterfall receives.

### Verdict (iii) — Projection compounding: flips with no real change in position

**Yes — named cases, Grid B.** The user's trading history (30-day profit $2,700) and item list never change all week; every flip below is a pure vintage artifact of deriving income from the balance (`daily_rate = (profit/30) / balance`, `report_data_service.py:78`):

1. **Wednesday (deposit vintage):** the +$1,000 deposit *lowers* derived projected income ($3,436.84 → $3,324.18) because the same profit is divided by a larger balance. Groceries flips covered → partial and Insurance partial → uncovered. **A deposit made coverage worse.**
2. **Thursday (rent-paid vintage):** the −$2,500 rent payment *raises* derived income to $3,718.66; every item flips to covered and the shortfall goes to $0. **Paying the biggest bill made the report claim perfect coverage.**
3. **Friday run 2 (withdrawal vintage):** derived income rises again, to $4,020.34, after a $700 withdrawal, and Buffer2's capital_required collapses to $0.84 because the derived annual return explodes to 781,256%.

Grid A shows the milder report-coupling version of the same disease: Wednesday's vintage reports coverage *improving* (Groceries 30.2% → 36.4%) on the morning after rent was paid, and Thursday's "deterioration" to 15.5% is mostly the snapshot catching up with Tuesday/Wednesday reality — the two vintages cannot both be honest descriptions of their days. The annualization formula compounds the sensitivity: at these profit/balance scales the derived return swings 10,495% → 781,256% across one week of ordinary transactions.

### Verdict (iv) — Friday-again: two runs, one withdrawal between them

Grid A run 1 (09:00, snapshot $4,320) vs run 2 (16:00, Friday's snapshot row re-captured in place to $3,620): the only input change is the balance; Groceries falls 13.0% → 1.2%, earmark rises $366.76 → $437.68, free_balance falls $700. **The direction is truthful** — $700 really left — **but the mechanism is not:** the entire Groceries delta is produced by the earmark ratio re-pricing Buffer2's unchanged reservation (+$70.92 of income), not by the $700 itself, which was never in the income pool. And because the re-capture **overwrites Friday's snapshot row in place** (`account_snapshot_service.py:194`), run 1's vintage is destroyed: both runs wear the same date label, and Friday morning's report can never be reproduced or audited after 15:00. In Grid B the same pair of runs additionally reports projected income *rising* $251.98 after the withdrawal — so the two sanctioned surfaces tell opposite income stories about the same Friday reality.

### S7 overall verdict — stale vs false vs inherited

- **Merely STALE (old but honest):** Grid A Monday, Tuesday, and Thursday vintages, and Friday run 1's *balance* — each was true at its capture instant. Their harm is presentational: the row is labelled midnight, the value is from capture time, and coverage output carries no as-of, so "stale" is indistinguishable from "current" to the reader.
- **Actually FALSE (same reality, wrong answer):** Grid A Wednesday (coverage improves the morning after rent was paid; the $7,000 balance never coexisted with Wednesday 09:00 reality, and the trader simultaneously saw $4,500). Every Grid B income figure (income was never $3,324.18 on Wednesday or $4,020.34 on Friday — the user's income never changed; only a denominator did), with status flips to match on Wednesday and Thursday. The S6d derived-return channel gives the report coupling the same disease in its savings figures.
- **Where holds inherit the error:** any hold or reservation sized from coverage output inherits (a) the snapshot-vs-live delta at sizing time — fixture maximum **$2,500, 55.6% of the live balance** — and (b) the earmark-ratio re-pricing, which moves income allocations by up to $188.62/mo (S3) / $70.92 (Fri) on transactions the allocation was never about. Today no hold consumes coverage, so the inheritance is prospective — but it is mechanical and total the moment holds are wired to these outputs, which is precisely the committee's project.

---

## Closing — what "segmenting the flows" would have to mean mechanically

This section is evidence framing only; the design belongs to the committee. For the reporting to stay accurate, the runs above imply the evaluation would have to:

1. **Keep at least three flows distinct instead of collapsing them into two scalars.** Today everything is squeezed into one balance number and one income number, each assembled from a different clock (snapshot balance; positions-history income; balance-derived income on the live surface). A payment, a deposit, trading profit, and a balance snapshot are different kinds of events with different timestamps; the inaccuracies in S2/S3/S7 all appear at the points where one flow is made to impersonate another (a payment re-entering as a balance drop that re-prices reservations; a balance change re-entering as an income change).
2. **Debit a payment to its own item's allocation.** When a covered expense is paid, the money movement belongs to that expense's flow. If it instead re-enters the evaluation as an undifferentiated balance reduction, the `income_rate` ratio (line 401/562) mechanically re-prices every savings reservation and taxes every item below it — that is the whole of S2/S3. Accurate reporting requires the payment to be invisible to the other items' evaluations, which requires the flows to be segmented at the data level, not patched at the display level.
3. **Carry a vintage (as-of) per input, and make vintages immutable.** A report assembled from a Tuesday snapshot, Wednesday positions, and a Friday transfer record is a state that never existed (S7 Grid A Wednesday; Grid B throughout). Each input needs its capture time attached, and a snapshot row for a date must not be overwritable in place (`account_snapshot_service.py:194`) if a report built on it is to remain reproducible.
4. **Key any payment adjustment to a payment identity, applied exactly once, against a balance vintage known to straddle it.** The S7(ii) double-count exists precisely because the payment record and the balance have independent clocks and no shared key or ordering. Segmenting the flows means a payment event carries its own identity and timestamp, the balance flow carries its vintage, and the adjustment is defined only when their order is known — otherwise the same dollars are counted twice (sync-first) or the false loss persists (snapshot-first).
5. **Derive projections from the flow they project.** Projected income derived from a balance denominator (live endpoint) or a return derived from balance (report caller) makes income a function of deposits and payments — flows it has nothing to do with — producing the S6c/S6d/S7-Grid-B artifacts. A projection segmented by flow would be computed from the income flow's own history and would not move when the balance flow moves.

Until the flows are segmented in roughly this mechanical sense, the evidence says the reporting will keep producing the same family of surprises: deposits that don't help (S1), payments that look like losses (S2/S3), one-cent cliffs (S5), and week-over-week drift in which the report disagrees with itself about a reality that never changed (S7).

---

## S8 — Symmetric seasoning, per item's own period (decisions 19 / 19b)

**Commissioned by:** Louis, Dec 19, 2026 (decision 19, refined by 19b before the runs started). **Hypothesis under test:** additions to the account do not count toward coverage until they have aged, and withdrawals do not count either — and per 19b the aging period is **each item's own billing period** (a biweekly item seasons over 14 days, a monthly item over 30), because deposits and withdrawals need time to affect things before that item's next debit is due. Louis's hope: this damps the drift and false flips S7 exposed.
**Harness:** `run_sims_s8.py`; raw outputs `run_output_s8.txt`, `results_s8.json`. Same real function, unmodified; seasoning is an input transformation only. No flat-30 runs were performed except where the per-item rule *is* flat-30 (the all-monthly S8a list) and the free comparison inside S8e (the biweekly item read on the 30-day run).

**The aging rule, exactly as implemented.** A *flow* is a dated, signed balance event (deposit +, withdrawal/payment −, realized gain +), recorded in a per-scenario ledger; day 0 is the scenario start. For horizon H (days), a flow **counts** toward the seasoned basis at evaluation day t iff `flow_day ≤ t` and `(t − flow_day) ≥ H` — it enters the basis on the day its age reaches one full period. `seasoned_balance(H, t) = pre-scenario balance + Σ counted flows`. Uncounted additions are excluded; uncounted withdrawals are added back — symmetric, per decision 19. H comes from the item's configured frequency: daily 1, weekly 7, biweekly 14, semi_monthly 15, monthly 30, quarterly 91, semi_annual 182, yearly 365, every_n_days = n. Savings targets season on their contribution period (monthly in every fixture here). **Per-item reading:** the function runs the whole waterfall on one balance, so the harness runs it once per distinct horizon in the list and reads each item's seasoned result from the run at its own horizon. Pools inside a run are shared at that run's horizon — this is a per-horizon waterfall, not surgery inside the function, and cross-horizon pool interactions are an approximation (stated, not hidden). **Income:** report semantics as S0–S7 — projected income is a trailing realized-profit run-rate held at each scenario's stated constant (its tranches are aged by construction of a trailing average, and transfers do not rewrite it), so income seasoning is a no-op in the Grid A / S8b–S8e fixtures. Grid B is the exception by construction: its income is *derived from the balance*, so its seasoned variant derives from the seasoned balance with S7's own formulas (P30 fixed at $2,700).

### S8a — The S7 week replayed on the seasoned basis

S3 items — **all monthly, so every H = 30 and the per-item rule and the flat-30 rule are the same run here by construction.** Pre-week balance constant $6,000 for ≥30 days. Flows verbatim from S7: Tue(1) +$1,000 deposit · Wed(2) −$2,500 rent · Thu(3) −$180 cardspend · Fri(4) −$700 withdrawal. No flow is 30 days old at any in-week evaluation, so the seasoned basis is $6,000 at all six vintages.

**Grid A** (income $3,200 fixed, return 12%) — Groceries % / Buffer2 earmark / free_balance:

| Vintage | Unseasoned (S7 rerun) | Seasoned (H=30) |
|---|---|---|
| Mon 09:00 | 30.2% / $264.06 / $5,504.88 | 30.2% / $264.06 / $5,504.88 |
| Tue 09:00 | 30.2% / $264.06 / $5,504.88 | identical |
| Wed 09:00 | **36.4%** / $226.34 / $6,504.88 | 30.2% / $264.06 / $5,504.88 |
| Thu 09:00 | **15.5%** / $352.09 / $4,004.88 | identical |
| Fri run 1 | **13.0%** / $366.76 / $3,824.88 | identical |
| Fri run 2 | **1.2%** / $437.68 / $3,124.88 | identical |
| **Day 31** (deposit ages in) | — | **36.4%** / $226.34 / $6,504.88 |
| **Day 32** (rent ages in) | — | **15.5%** / $352.09 / $4,004.88 |
| **Day 33** (cardspend ages in) | — | **13.0%** / $366.76 / $3,824.88 |
| **Day 34** (withdrawal ages in) | — | **1.2%** / $437.68 / $3,124.88 |

**Grid B** (income derived from balance, P30 $2,700) — derived income / covered_count: unseasoned swings $3,436.84/4 → $3,324.18/3 (Wed) → $3,718.66/6 (Thu) → $3,768.36/6 → $4,020.34/6 (Fri run 2, Buffer2 capital_required $0.84, derived return 781,256%). Seasoned holds Monday's exact output ($3,436.84, 4/6, Insurance partial 27.9%) at all six vintages — then on days 31–34 replays the unseasoned sequence **digit for digit**: income $3,324.18 and covered 4→3 on day 31, $3,718.66 and 6/6 with shortfall $0 on day 32, $3,768.36 on day 33, $4,020.34 with capital_required collapsed to $0.84 on day 34.

**Verdict S8a:** Inside the week, seasoning is a perfect damper — every S7 artifact (the Wednesday "improvement," the Friday re-pricing, both Grid B inversion flips, the Friday-again divergence) is gone, and Fri run 1 = Fri run 2. But the drift is **deferred, not destroyed**: on days 31–34 the seasoned basis walks through S7's four vintage outputs in the same order, one flow per day — including the projection inversions — a month after the events, in a week where nothing visibly happened to explain them. Every real signal is delayed by exactly one period: the −$700 withdrawal (real money gone) does not touch coverage for 30 days; the +$1,000 deposit does not help for 30 days.

### S8b — Two-month erosion (decision 18(iii)): does the truth still surface?

**Inputs:** all-monthly list — Rent $2,500 · Buffer3 savings $5,000 @+365d (capital_required $4,437.61) · Utilities $180 · Groceries $600 · Phone $85. Gains +$3,400/mo land, outflows −$4,000/mo leave (net −$600/mo). Month-end balances: M1 $5,400 · M2 $4,800 · M3 $4,200 · M4 $3,600 · M5 $3,600 (drawdown stops). Income input $3,400 throughout. Monthly evaluations.

| Eval | Unseasoned (basis = real) | Seasoned H=30 (basis = prior month-end) |
|---|---|---|
| M1 (d30) | Buffer3 funded; free_balance $962.39 | funded; basis $6,000, free_balance $1,562.39 |
| M2 (d60) | Buffer3 funded; free_balance $362.39 | funded (basis $5,400 — unseasoned M1's numbers) |
| M3 (d90) | **Buffer3 partial 94.6%, gap $237.61; Utilities/Groceries/Phone blocked** | **still funded** (basis $4,800); small items uncovered, not blocked |
| M4 (d120) | partial 81.1%, gap $837.61; below blocked | **partial 94.6%, gap $237.61; below blocked** (= unseasoned M3, verbatim) |
| M5 (d150) | partial 81.1%, gap $837.61 | **identical to unseasoned, byte for byte** (basis caught up: $3,600) |

**Verdict S8b:** True insufficiency still surfaces — exactly **one period (30 days) late**, and nothing is permanently masked: once the drawdown stops, the seasoned basis converges to the unseasoned truth and stays there (M5 identical). The trend verdict 18(iii) frames as "a month or two of consistent drawdown" is declared at month 4 of erosion instead of month 3. Two honest qualifiers: (1) seasoning delays only the *balance-side* verdict — the income-side picture (Buffer3's earmark of $2,514–$3,400 starving the three small expenses, uncovered from M1) is identical in both bases at every eval, and the headline `coverage_pct` prints 100.0 in all ten runs while items sit uncovered/blocked; (2) the delay is exactly one period per item, so on a mixed list the erosion verdict would arrive on each item's own clock (see S8e).

### S8c — The emergency case (decision 15): the hypothesis's hardest case, priced

**Inputs:** S3 items, report semantics (income $3,200, return 12%). Day 0 balance $6,000 (steady ≥30d). **Day 1: unmatched withdrawal −$5,400 → real balance $600, never refilled.**

| Eval | Unseasoned (real $600) | Seasoned H=30 |
|---|---|---|
| Days 2, 7, 15, 29 | covered **1/6**; everything below Rent uncovered; Buffer2 earmark $2,640.64; free_balance $104.88 | **the healthy baseline, unchanged**: covered 3/6, Rent/Utilities/Internet covered, Groceries partial 30.2%, **free_balance $5,504.88** |
| Day 31 | (unchanged) | **one-step collapse** to the unseasoned day-2 picture, verbatim |
| Day 45 | (unchanged) | converged; identical to unseasoned |

**What the user is told vs what is true, for 29 days:** the coverage surface asserts the pre-emergency picture — Rent covered, free_balance $5,504.88 — against an account actually holding **$600**, i.e. the printed free_balance overstates the real balance by **$4,904.88**, and the next $2,500 rent debit is "covered" against $600. The de-coverage decision 15 requires to be automatic and never silent arrives on day 31, a month after the money left. (The unseasoned picture at $600 is itself imperfect — Rent still shows covered from the income pool and Buffer2 still "funded" — but it is *loud* the next day: covered_count 3→1.) This is the direct cost of the withdrawal side of symmetric seasoning, and it falls on exactly the scenario decision 15 was written for. Per decision 19(ii)'s open line: in these runs seasoning binds only the coverage/projection basis fed to the function — nothing here touches the trader's live balance — and S8c is the demonstration of why the live-funds side must never season: for up to a month, the seasoned coverage basis can overstate the account by ~$4,900.

**Refill variant (S8cR):** same withdrawal day 1, **refilled +$5,400 on day 10** (real balance whole from day 10). Unseasoned: degraded on day 2, fully recovered by day 15. Seasoned: healthy on days 2–15 (it never flinched — and is ultimately right that the account is whole) — then on **days 31–39 it displays the emergency picture** (basis $600, covered 1/6, free_balance $104.88) against a real $6,000 that has been back for three weeks, because the withdrawal ages in on day 31 while the refill does not age in until day 40; day 41 is healthy again. **Verdict S8cR:** when the money comes back quickly, seasoning does not reduce the total time the display disagrees with reality (~9 days unseasoned vs ~9 days seasoned) — it *moves* the disagreement to a month later, describing an emergency the user already fixed and has likely forgotten.

### S8d — A deposit that stays

**Inputs:** S3 items; day 0 balance $3,500 (the S3 post-rent degraded state: Internet partial 89.8%, Groceries uncovered, covered 2/6, earmark $452.68). Day 1: deposit +$2,500 → real $6,000; no further flows.

| Eval | Unseasoned | Seasoned H=30 |
|---|---|---|
| Days 1, 15, 30 | full baseline from day 1 (Internet covered, Groceries partial 30.2%, covered 3/6) | degraded picture unchanged (basis $3,500; Internet 89.8%, Groceries uncovered, covered 2/6) |
| Day 31 | baseline | **deposit ages in: single step to the full baseline** |
| Day 45 | baseline | baseline, identical — no further movement |

**Verdict S8d:** The improvement is delayed by exactly one period (it lands on day 31, the day the deposit's age reaches 30 — not day 30), arrives as one clean step, and then **holds perfectly steady**: no re-pricing whiplash on any later evaluation. This is seasoning's best case and it is real — the gain is not smoothness within the period (S8a shows the same flatness on the way down) but that an improvement, once admitted, is never subsequently re-litigated by vintages. The cost is 30 days of *understated* coverage — the conservative direction under Louis's loss asymmetry, but still a month in which a user asking "can I afford this yet?" is shown the old, worse answer.

### S8e — Mixed cadence (19b measured, not assumed): biweekly and monthly side by side

**Inputs:** Rent $2,500 monthly · Buffer2 savings $500 @+30d (monthly) · **Daycare $400 biweekly** (normalizes to $866.67/mo) · Groceries $600 monthly. Income $3,200, tax 0%, return 12%. Balance $4,500 steady ≥30d before day 0. **Day 1: withdrawal −$1,500 → real $3,000. Day 20: deposit +$1,500 → real $4,500 restored.** Snapshot lag deliberately abstracted away (unseasoned = real balance) so the only clock under test is seasoning. Daycare is read from the H=14 run, the monthly items from the H=30 run; Daycare's flat-30 reading is shown for comparison.

| Eval | Real bal | Daycare seasoned (H=14) | Daycare on flat-30 | Monthly items' basis (H=30) |
|---|---|---|---|---|
| Day 7 | $3,000 | 40.1% (basis $4,500 — withdrawal not yet aged) | 40.1% | $4,500 (Buffer2 earmark $352.09) |
| Day 15 | $3,000 | **19.8%** (basis $3,000 — withdrawal aged in on its own clock) | 40.1% (still blind) | $4,500 (earmark $352.09 — still blind) |
| Day 21 | $4,500 | 19.8% (deposit not aged until day 34) | 40.1% | $4,500 (right number, wrong reason: it never registered the withdrawal) |
| Day 31 | $4,500 | 19.8% | **19.8%** (withdrawal finally ages in) | **$3,000** (earmark $528.13 — damage appears 11 days after the money returned) |
| Day 35 | $4,500 | **40.1%** (deposit aged in; recovered) | 19.8% (still damaged) | $3,000 (still damaged) |
| Day 50 | $4,500 | 40.1% | 40.1% | $4,500 (deposit aged in; all bases agree for the first time since day 7) |

(Unseasoned Daycare: 19.8% from day 7, back to 40.1% at day 21 — it tracks reality throughout, with S7's vintage caveats abstracted away here.)

**Verdict S8e:** The mixed-horizon behaviour is real and two-sided. From day 15 the biweekly item judges on the post-withdrawal truth while the monthly items still judge on the pre-withdrawal basis — **the same account simultaneously reports two different balances**, and the seam is visible in the numbers (Buffer2's earmark is $352.09 on the monthly clock while Daycare is already priced off $3,000). From day 31 to day 34 the mirror image holds: the monthly items display damage from a withdrawal whose money returned on day 20, while the biweekly item has already recovered by day 35 — the fast item reads healthy while the slow items read damaged, then they swap. Per-item seasoning **strictly dominates flat-30 for sub-monthly items**: Daycare's staleness per flow is 14 days instead of 30 (it sees the withdrawal 16 days sooner and recovers 15 days sooner), and for monthly items the two rules are identical (S8a). Nothing in any run supports a calendar-month definition over a fixed day count.

### S8 closing — does symmetric per-item seasoning kill the drift?

**What it kills, completely:** intra-period drift. On the seasoned basis a report re-run at any moment inside a period is the same report (S8a: six vintages, two couplings, one output) — Louis's "too many times" question (decision 15c) is fully answered, the Friday-again divergence cannot occur, and the snapshot's in-place overwrite stops mattering to coverage because the seasoned basis is built from the flow ledger, not the snapshot scalar. (One inheritance to flag: in production that ledger is the transfer sync, which revises stored amounts in place and skips pending transfers — S7(ii). A seasoned basis built on it inherits retroactive revision of already-aged tranches unless tranches are frozen when they age in.)

**What it does not kill:** the underlying math. Seasoning changes *when* the basis moves, never *how the function behaves when it moves*. Every flow still lands all at once on its aging day, so the earmark re-pricing (S2/S3), the derived-income inversion and the 781,256% return (S7 iii) all recur — deferred by one period and replayed in sequence at the aging boundary (S8a days 31–34), in a later week where no visible event explains them. A user watching coverage deteriorate on day 32 is watching last month's rent payment; the surprise is not removed, it is **time-shifted and detached from its cause**.

**What it costs, priced by the runs:**
- **Emergency blindness (the expensive direction):** up to one full period per item — 30 days monthly, 14 biweekly — of asserted coverage against an account that no longer holds the money (S8c: 29 days, printed free_balance overstated by $4,904.88, decision 15's notice arriving on day 31). Any carve-out for very large withdrawals (decision 19's open tension iv) would have to be a deliberate exception to symmetry, not a detail.
- **Slower truth on trends:** genuine insufficiency is declared one period later (S8b: month 4 instead of month 3 of an erosion), stretching decision 18(iii)'s "month or two" to two-to-three. Nothing is permanently masked — a persistent trend always arrives, and the bases converge exactly once flows stop.
- **Phantom events:** a quickly-repaired emergency reappears as a phantom emergency a month later (S8cR: days 31–39), and mixed lists carry stretches where different items are priced off different months of the account's life (S8e: days 15–49 in the fixture, in alternating directions).
- **Conservative understatement:** genuine improvements are invisible for one period (S8d: 30 days) — the cheap direction under Louis's asymmetry, and the one place seasoning is unambiguously well-behaved: the improvement lands once and holds.

**The definition of "a month" the runs support:** each item's own configured period, in whole days (monthly = 30, biweekly = 14), age measured from the flow's date, counting on the day the age reaches the period. Per-item-period seasoning is the version worth considering: it is identical to flat-30 for monthly items and roughly halves staleness for sub-monthly ones. But the honest summary for the committee is that seasoning — flat or per-item — is a **latency trade, not a correctness fix**: it buys intra-period stability and reproducibility by paying one period of blindness on every real signal, in both directions, and it leaves every mechanism S0–S7 indicted (earmark re-pricing, balance-derived income, the one-cent cliff, the blocked cascade) exactly as it found them, merely postponed.

---

## S9 — The least-negative-surprise comparison (decision 21)

**Harness:** `run_sims_s9.py`; raw outputs `run_output_s9.txt`, `results_s9.json`. Same real function, unmodified. Every candidate is a documented transformation over it (the S8 method); the F1–F7 fixes are **modeled** as input transforms / post-processing where a candidate includes them, and flagged as modeled — no fix was executed inside the function.

**Louis's criterion (decision 21):** the winning configuration gives the user the *least negative surprise* — fully informed, no undue flips for items that will be covered when they come due, no confusion, no smoke: if the report says covered, it IS covered; if it says not covered, it is NOT covered. Accuracy over comfort.

### The metric, defined before running

**Truth.** An item's actual coverage on a day is candidate B's evaluation — the fixed waterfall (F1–F7 modeled) with Member B's payment-adjusted evaluation — run on the **true end-of-day ledger state**. "Covered" in decision 21's sense means: covered for its upcoming occurrence as the honest math judges it on today's real state, with matched covered payments backed out so a paid bill never taxes its neighbours. B therefore scores 0 on (a), (b) and (d) **by construction** — that is the definition of accuracy in decision 21, stated openly rather than hidden: every other candidate is scored by its deviation from the honest live verdict over time, and the empirical content of the round is *how far, in which direction, and at what delay* each alternative deviates.

**Components** (per scenario, summed over items and evaluation days; exposure integrals use the function's own `coverage_pct`, flips use its status strings):

- **(a) FC — false-covered exposure:** Σ max(0, printed − truth)/100, in item-days. Printed coverage the real funds don't support.
- **(b) FU — false-uncovered exposure:** Σ max(0, truth − printed)/100, item-days. Real coverage the print denies.
- **(c) UF — undue flips:** printed status changes on a day the truth status did not change (vintage artifacts, re-pricing, aging-boundary replays, vocabulary flips).
- **(d) TD — truth delay:** for each truth status change, days until the print first reaches the new status (print delay; for E, notice delay is scored separately — its event basis *is* the truth series, so E's notice delay is 0 everywhere by design).
- **(e) CL — confusion load** = 2·REV + 0.1·DB + 0.1·SURF, where REV = printed-vs-truth status disagreement spans that later resolve while truth stood still (phantom episodes — a notice that reverses); DB = item-days presenting more than one distinct per-item basis balance on the same day; SURF (E only) = item-days where the printed status disagrees with the status of record the user was already given.

**Weights: TNS = 5·FC + 1·FU + 0.5·UF + 0.25·TD + CL.** Defense, against decision 21's wording: false-covered is weighted five times false-uncovered because Louis's standing asymmetry prices the two directions differently — a bill the user believes is covered and isn't goes into arrears with fees (the expensive surprise, the one that makes a user quit), while a bill wrongly shown uncovered costs vigilance and a missed opportunity, real but cheap. Undue flips are half a point each: individually small, they are the trust tax decision 21 names ("things don't flip unduly"). Truth delay is weighted low at 0.25 because delay already accrues inside (a)/(b) as exposure; it is kept in the total because Louis's criterion also cares about the wait itself, and a candidate can be briefly wrong in print without ever being wrong at a due date. Inside (e), a reversed notice is 2 points — a notice that unsays itself teaches the user to ignore notices, which decision 15's never-silent design cannot afford — while dual balances and surface splits are ambient confusion at 0.1 per item-day: always present, individually minor, corrosive in aggregate. Because the two ambient terms are the only weights a skeptic could call judgment calls, the verdict below is reported **with and without them**; the ranking does not change.

**Candidates.** A: current code, live basis (snapshot vintages where the scenario has them — S7 — else real balance; raw function). B: fixed waterfall only (F1–F7 + payment-adjusted evaluation), live, no gate, no seasoning. C: B + Member A's two-evaluation confirmation gate. D: per-item seasoning (19b), raw, on the unfixed waterfall (S8's D). E: the FINAL-SYNTHESIS position — B underneath, per-item seasoning on the planning print only, event basis immediate, tightened shock break, flow netting within 30 days. (Shock-break modeling decision, flagged: the trigger counts **unmatched** outflows only. The synthesis text says "any outflow"; a matched covered payment larger than a small item's amount — rent $2,500 vs. Phone $85 — would collapse every small item every month, repealing seasoning by exception. Matched payments are the system working, not a shock.) F: B + addition-side seasoning only, per item.

**Modeled-fix notes.** F2 is modeled as: a gapped target still reserves and still earmarks; the rerun scales its target so capital_required equals what it actually reserved, and blocked items are read from that run. (An earlier draft of this model deleted the target from the rerun — which also deleted its earmark and manufactured coverage in S5b, OSGLI jumping uncovered→covered on a one-cent drop. Caught in verification, corrected, all runs redone.) F4 is report-semantics income (the trailing run-rate constant) everywhere; the Grid-B balance-derived coupling appears only as an A addendum under S7. F5/F6/F7 are not exercised by these fixtures (no zero-boundary crossing, no zero-income veto case, F7 is the trader path, not a print) — flagged, not dropped silently.

### Results by scenario

**S7x — the drift week, extended to day 36** (deposit Tue, rent Wed, cardspend Thu, −$700 Fri; truth: the adjusted evaluation is flat all week — nothing real ever changed any item's status):

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0.000 | 9.977 | 0 | 0 | 0 | 0.00 | 9.977 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| D | 0.054 | 1.621 | 0 | 0 | 0 | 0.00 | 1.891 |
| E | 0.000 | 0.176 | 0 | 0 | 0 | 0.00 | 0.176 |
| F | 0.000 | 2.458 | 0 | 0 | 0 | 0.00 | 2.458 |

All of A's 9.977 is Groceries: the raw function's snapshot vintages misjudge one item for ten item-days in a week where nothing real happened to it. D's seasoning holds the print near-flat (its residual is the same item, at the aging boundary). E is nearest to B — the adjusted math underneath does the work. *Grid-B addendum (A only, from S7's documented runs, not in totals): on the live-endpoint coupling the same week is worse — Tuesday's deposit lowers derived income and flips Groceries covered→partial and Insurance partial→uncovered; Wednesday's rent payment raises derived income and flips everything back to covered. B–F are defined on report semantics and have no Grid-B form; this is a second surface of the current code only, and it is the single worst flip behaviour in the whole round.*

**S3 — paying the covered rent ($2,500):**

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0.000 | 0.404 | 2 | 0 | 0 | 0.00 | 1.404 |
| B–F | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

The current code taxes Internet (0.102) and Groceries (0.302) for the rent payment, with a status flip each — the S3 false alarm, priced. Every fixed candidate is clean; seasoning is also clean here only because a one-day-old payment hasn't aged into D/E's basis yet (its cost arrives in S8c/S8cR's geometry, not this one).

**S5b — the one-cent cliff** (three days: $900 → $778.31 = Buffer's capital_required → $778.30):

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0.000 | 0.000 | 7 | 0 | 0 | 0.00 | 3.500 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 1.096 | 0.000 | 2 | 2 | 0 | 0.00 | 6.980 |
| D | 2.192 | 0.000 | 0 | 2 | 0 | 0.00 | 11.460 |
| E | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| F | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

At this list's income ($179.38) the cliff's coverage values were already ~0 below Buffer, so A's damage is pure vocabulary: seven items flip to `blocked` on the cent while their truth statuses never move (UF 7), and Buffer prints `partial` at 100.0% over a real gap. The surprise in the other direction belongs to the dampers: on day 1's real drop (900 → 778.31), C's gate holds the old figures one evaluation too long and D's seasoned basis holds them for the whole window — both print coverage the funds no longer support (FC 1.096 and 2.192, the expensive direction, on the smallest scenario in the round). E escapes only because the day-1 withdrawal ($121.69) exceeds the small items' own amounts and trips the shock break.

**S8b — two-month erosion** (monthly evaluations, months 1–5):

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0.000 | 0.432 | 4 | 0 | 0 | 0.00 | 2.432 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| D | 0.000 | 0.243 | 4 | 0 | 0 | 0.00 | 2.243 |
| E | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| F | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

Genuine insufficiency, honestly come by: A and D both mislabel the small items' statuses as the balance crosses Buffer3's requirement (UF 4 each — the cascade vocabulary, again), while the adjusted candidates print the erosion as it happens. No candidate delays the trend verdict at monthly evaluation granularity; S8's "one period late" for D does not appear here because the evaluations themselves are monthly.

**S8c — the emergency** (−$5,400 on day 1, real balance $600, 45 days):

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| D | 69.060 | 0.000 | 3 | 0 | 0 | 0.00 | 346.800 |
| E | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| F | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

The round's clearest result. Raw seasoning (D) prints the healthy baseline against $600 of real money for a month: FC 69.06 item-days (Utilities and Internet at a full 100-point gap for 30 days each, Groceries 9.06), TNS 346.8 — one scenario outweighing every other candidate's entire round. The synthesis's wrapping works exactly as designed: E's shock break trips on day 1 (the outflow exceeds every item's own amount) and E is indistinguishable from B for all 45 days. A is also clean — on real balances the current code is loud the next day; its S8c sins in earlier rounds were the snapshot clock's, and on this scenario's daily-real inputs there is nothing to forgive.

**S8cR — emergency, refilled on day 10:**

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 0.000 | 2.302 | 3 | 3 | 0 | 0.00 | 4.552 |
| D | 20.718 | 20.718 | 6 | 0 | 3 | 6.00 | 133.308 |
| E | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| F | 0.000 | 69.060 | 3 | 90 | 0 | 0.00 | 93.060 |

D manufactures the phantom emergency on schedule (FC 20.718 on the way down, FU 20.718 during the phantom, REV 3 — three items' notices reverse). E's netting pairs the refill with the withdrawal and E never deviates at all — the second synthesis mechanism, also validated in full. The round's mirror image is F: addition-side seasoning cannot tell a refill from new money, so it hides the restored $5,400 for a month (FU 69.060, TD 90) — precisely D's S8c exposure, in the cheap direction, at the same size. C's gate simply lags both real changes by one evaluation (FU 2.302, TD 3).

**S8d — a deposit that stays** (+$2,500 on day 1, 45 days):

| Cand | FC | FU | UF | TD | REV | CL | TNS |
|---|---|---|---|---|---|---|---|
| A | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 0.000 | 0.404 | 2 | 2 | 0 | 0.00 | 1.904 |
| D | 0.000 | 12.120 | 2 | 60 | 0 | 0.00 | 28.120 |
| E | 0.000 | 12.120 | 2 | 60 | 0 | 6.00 | 34.120 |
| F | 0.000 | 12.120 | 2 | 60 | 0 | 0.00 | 28.120 |

(D's CL is 0.00 in the final run — its disagreement spans open on the deposit's own truth change and are delay, not phantoms.) Seasoning's best case from S8 is priced: 12.12 item-days of understated coverage and a 30-day wait (TD 60 across two items) for an improvement that was real on day 1 — the cheap direction, but a month of telling the user "not yet" when the true answer was "yes." E pays an extra 6.00 of surface-split confusion (SURF 60: for 30 days the record says covered while the print says not yet — the three-basis architecture's standing cost, made visible). B and A both print the improvement the day it lands; the gate (C) costs one day of it.

**S90 — ninety days of mixed life** (monthly + biweekly items, gains landing monthly, bills paying on schedule, one unplanned −$1,800 on day 50, one deposit that stays on day 55):

| Cand | FC | FU | UF | TD | REV | DB | CL | TNS |
|---|---|---|---|---|---|---|---|---|
| A | 0.000 | 29.255 | 2 | 0 | 1 | 0 | 2.00 | 32.255 |
| B | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| C | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| D | 0.210 | 23.234 | 2 | 0 | 1 | 444 | 46.40 | 71.684 |
| E | 0.491 | 1.822 | 0 | 0 | 0 | 444 | 44.40 | 48.677 |
| F | 0.000 | 2.824 | 0 | 0 | 0 | 222 | 22.20 | 25.024 |

Ordinary life is where the current code does its quiet damage: all of A's 29.255 is Daycare — the raw waterfall re-prices the biweekly item against its own payment cycle for a cumulative month of item-days, including one full phantom episode (REV 1). D inherits the same disease at one remove (FU 23.234). E's adjusted math nearly cures it (FU 1.822) and its shock break holds exactly through the unplanned withdrawal (days 50–63 print = truth, no deviation at all); E's only false-covered exposure anywhere in the round is here — FC 0.491, all of it *partial-percentage* drift on Daycare (prints of 79.6 vs. a true 78.3, etc., never a status, never more than 9 points) as its seasoned vintage trails the earmark ratio. The dominant term for both seasoned candidates is ambient: DB 444 item-days of two-balances-on-one-screen, the direct price of 19b's mixed horizons.

### Totals and ranking

| Rank | Cand | FC | FU | UF | TD | REV | DB | SURF | TNS |
|---|---|---|---|---|---|---|---|---|---|
| 1 | **B** | 0.000 | 0.000 | 0 | 0 | 0 | 0 | 0 | **0.000** |
| 2 | C | 1.096 | 2.706 | 7 | 7 | 0 | 0 | 0 | 13.436 |
| 3 | A | 0.000 | 40.068 | 15 | 0 | 1 | 0 | 0 | 49.568 |
| 4 | E | 0.491 | 14.118 | 2 | 60 | 0 | 444 | 60 | 82.973 |
| 5 | F | 0.000 | 86.462 | 5 | 150 | 0 | 222 | 0 | 148.662 |
| 6 | D | 92.234 | 57.936 | 17 | 62 | 4 | 444 | 0 | 595.506 |

Sensitivity, so no one has to take the weights on faith: **excluding the ambient confusion terms (DB/SURF)** the totals are B 0, C 13.4, E 32.6, A 49.6, F 126.5, D 551.1 — E and A swap places, nothing else moves. **On the FC axis alone** (Louis's asymmetry taken to its limit): B = A = F at 0, E 0.491, C 1.096, D 92.234. **On flips alone (UF):** B 0, E 2, F 5, C 7, A 15, D 17.

### Verdict

**B wins, and it is not close.** The fixed waterfall with the payment-adjusted evaluation, printed live — no confirmation gate, no seasoning in either direction — is the least-negative-surprise configuration on every component, in every scenario, under every weighting tried. Its zero is by construction (truth is defined as B's evaluation), so the substantive findings are the deviations: every stability device tested *adds* measured surprise, because in these fixtures the truth's changes are real and durable, and damping real news is just delay with better manners. Specifically:

- **The gate (C) never earns its keep.** No fixture contains a truth blip shorter than two evaluations, so the gate never suppresses a phantom — it only delays genuine news (S8cR, S8d) and, worst, manufactures the round's second-worst false-covered exposure on S5b (FC 1.096) by holding yesterday's figures over a real drop. It loses to B by 13.436, all of it self-inflicted lag. Member A's confirmation gate should not ship; the synthesis's narrower pending-attribution hold (which delays only flips a pending transfer could still explain) is a different, smaller mechanism and is not what was scored here.
- **Raw seasoning (D) is disqualified, not merely beaten.** FC 92.234 — thirty days of asserted coverage against an emptied account (S8c), a phantom emergency a month after the fix (S8cR), the deferred replay (S7x/S5b). It loses to B by 595.506 and to *the current code* by 545.9. Decision 19's hypothesis, unmodified, is the most surprising configuration tested.
- **The synthesis's wrapping of seasoning (E) works — and still loses.** The shock break and netting do exactly what FINAL-SYNTHESIS §2 claimed: D's FC 92.234 collapses to 0.491 (a 99.5% reduction; the residue is partial-percentage drift, never a wrong status), S8c and S8cR score a perfect 0, and the phantom notices vanish (REV 0). But E pays for its stability in the cheap direction and in confusion: FU 14.118 (a month of "not yet" on S8d's real deposit), TD 60, and the standing two-basis presentation (DB 444, SURF 60). E loses to B by 82.973 as weighted, 32.6 excluding ambient terms — and on the FC axis E is *worse* than B (0.491 vs 0), so there is no weighting consistent with decision 21 under which E wins: B dominates it component by component except UF (2 vs 0 — B is still better) — in fact B weakly dominates **every** candidate on every component simultaneously. E finishes behind even the current code (A, 49.568) under the stated weights, ahead of it (32.6 vs 49.6) without the ambient terms.
- **Addition-side seasoning (F) is the worst cheap-direction offender.** FC 0 — it never overstates — but FU 86.462 and TD 150: it cannot distinguish a refill from new money (S8cR: FU 69.060), and it taxes every genuine improvement a full period (S8d). It loses to B by 148.662. Decision 18(iv)'s indicated/drawable distinction, if it is ever wanted for new items, should be a *display* state ("counted from \<date\>") on top of B's live verdict — not a change to the verdict itself, which is what F models and what the metric punishes.
- **The current code (A) is a false-alarm machine, not a false-promise one.** FC 0.000 across all eight scenarios on report semantics — today's waterfall never overstates coverage in these fixtures; its surprises are FU 40.068 (a month of Daycare mispricing in ordinary life, ten days of Groceries in one drift week), UF 15 (the cliff vocabulary, the cascade labels), and one phantom episode. That is a real, fixable bill of indictment — and B is exactly its fix. (The Grid-B surface is the exception: there A *does* flip items in both directions on no real change. F4 kills that coupling; it is not a print any candidate here defends.)

**Forbidden-surprise check on the winner.** Decision 21 forbids: a print of "covered" for an item that isn't, an undue flip on an item that will be covered at its due date, and confusion that obscures either. B produces none of these in any scenario — by construction of the truth definition, and substantively because B's prints *are* the fixed, adjusted evaluation the whole program already settled on. The honest boundary of that claim: S9 scores evaluation designs against true end-of-day ledger state. In production, B's inputs arrive on the snapshot/sync clocks (S7 verdict i), adding a staleness layer common to B, C, E and F alike; Phase 0's vintage guard is what keeps that layer from becoming a *falsehood* layer, and it is already in the plan. No scenario in the round shows the winner producing a surprise Louis's criterion forbids; the scenarios where a *named alternative* does are S8c/S8cR/S5b for D, S5b for C, S8cR/S8d for F, and S7x/S90 (plus Grid-B) for A.

**Disposition of the FINAL-SYNTHESIS seasoning position.** Decision 21's own terms govern: the wrapped-seasoning position "stands only if it wins that comparison; if a simpler configuration wins, the synthesis is amended to match." A simpler configuration won. **E does not survive as the planning basis, and the synthesis should be amended: Phase 6 (seasoning as the planning verdict) does not ship.** What survives of §2, validated by measurement rather than argument: the shock break and flow netting are proven FC-killers (92.234 → 0.491) and are the required wrapping if any future ruling reinstates a seasoned *display*; the three-basis split's event basis is already Phase 5's design and is untouched by this verdict; and 18(iv)'s indicated/drawable survives, if Louis wants it, as a display annotation on B's live verdict, never as the verdict. The plan that ships is B: Phases 0–5 and 7 as synthesized, with Phase 6 struck and the gate (Member A's two-evaluation confirmation, in its blanket form) struck with it.
