# ZenithGrid Full Code Quality Review — Findings (Synthesis)

- **Date:** 2026-12-19 · **Commissioned by:** Louis ("queue a full code quality review for ZenithGrid as well")
- **Type:** FINDINGS ONLY. No code was changed, no PRs opened, no test suites run. Read-only review (greps and file reads) at `origin/main` tip `bf04ef75b`.
- **Reviewer memos (full evidence):** `member-python.md` (Python backend), `member-rust.md` (Rust backend), `member-frontend.md` (Frontend) — same folder as this file. Every finding below cites its memo ID; file:line evidence lives in the memo and is not repeated in full here.
- **Status:** awaiting Louis's review. No fix work is authorized by this document.

## Counts

| Area | Critical | High | Medium | Low | Total |
|---|---|---|---|---|---|
| Python backend (`member-python.md`) | 2 | 4 | 4 | 2 | 12 |
| Rust backend (`member-rust.md`) | 2 | 2 | 3 | 5 | 12 |
| Frontend (`member-frontend.md`) | 0 | 3 | 8 | 4 | 15 |
| **Total** | **4** | **9** | **15** | **11** | **39** |

No duplicates were found across memos; several findings are two sides of one defect and are cross-linked where that is the case.

---

## Critical

### 1. Rust coverage waterfall was never re-ported after Python's F1–F7 fixes — live route returns wrong verdicts (Rust R-1, R-2, R-3, R-4; Low R-8)
The Rust port in `backend-rs/src/routes/reports.rs` predates the Phase 1 waterfall fixes (Python commit `d9bd35db8`) and diverges on the **production Rust-served** route `GET /api/reports/goals/{goal_id}/expenses`:
- **R-1:** expenses below a gapped savings target are forced to "blocked"/0.0% (`reports.rs:1076, 1142-1153`); Python's F2 makes the gate a marker only and still computes the real verdict (`expense_service.py:722-727`).
- **R-2:** projected income is `account_balance × monthly_growth_rate` (`reports.rs:4741-4745`) — the exact formula Python's F4 abolished in favour of a realized-profit run-rate (`reports_generation_router.py:344-355`). Every coverage number on the page derives from it.
- **R-3 (High):** a savings target's reservation is zeroed whenever an expense above is uncovered or a prior gap exists (`reports.rs:1017-1021`); Python treats the reservation as a balance-basis fact clamped at ≥ 0 (`expense_service.py:599-612`).
- **R-4 (High):** no "no balance context" state — `account_balance` is a bare `f64` branching on `> 0.0` (`reports.rs:1183-1192`), where Python's `Optional[float]` distinguishes `None` from `0`; a zero-balance goal gets different status vocabulary from each backend.
- **R-8 (Low):** partial-coverage percentages uncapped (can display "partial, 100.0%") where Python caps at 99.9.
- **R-5 (Medium, latent):** F3 settled-payments handling is entirely absent from the Rust waterfall. No Python caller passes `settled_payments` yet, so it is not user-visible today — but Phase 0's append-only vintages are designed to feed exactly that parameter, and the Rust route will silently ignore settled payments when a caller lands.

### 2. Reserved-balance fallback silently gives an unconfigured bot 100% of the portfolio as its budget (Python C2)
`backend/app/trading_engine/signal_processor/_shared.py:506-509`: whenever `bot.get_reserved_balance(...)` returns ≤ 0 (budget never configured, or legitimately zero), the buy path falls back to `trading_client.get_quote_balance(product_id)` — the bot's entire portfolio quote balance — as its available budget. Fail-open on the live buy path, in direct breach of the budget-scoping hard rule.

### 3. `calculate_market_budget` caches a degraded, balance-only budget as authoritative (Python C1)
`backend/app/coinbase_api/account_balance_api.py:803-818`: a positions-query failure is swallowed ("Continuing with balance only"), execution falls through, and the understated total is written to the per-account cache for the full TTL and returned as the complete budget. Every bot budget decision in that window consumes the poisoned value.

---

## High

### 4. Report selection survives an account switch — bulk delete can delete the previous account's reports (Frontend H1)
`Reports.tsx:593` clears `selectedReportIds` only on page change, not on account change; the bulk bar (`:1059-1072`) stays live over the new account's history and `bulkDeleteReports` (`:509-516`) sends raw IDs unscoped. The repo's hard-rule cross-account bug class, on a destructive action.

### 5. Global (account-less) goals pool ALL of a user's accounts, paper included (Python H1)
`goal_snapshot_service.py:67-105` sums account values and closed-position profit by `user_id` only (code comment: "includes ALL accounts — real and paper") and assigns the totals to goals with no `account_id` (`:150-157`). Goal progress silently mixes real and paper money across accounts.

### 6. Live coverage path feeds a cross-account balance sum into the waterfall (Python H2)
`reports_generation_router.py:340-360` passes the balance from `get_user_trading_metrics` into `compute_expense_coverage`; when the goal has no `account_id`, that balance is a `user_id`-only sum across accounts at the latest snapshot date (`report_data_service.py:115-137`). The sibling `get_annual_return_pct` (`:163-199`) has no `account_id` parameter at all. Note the pairing with Critical #1: coverage verdicts are compromised on **both** backends, for different reasons — Rust's formulas drifted, Python's caller feeds blended capital.

### 7. Previous account's bots/portfolio render as the newly selected account's (Frontend H2)
`useBotsData.ts:19-24` uses `placeholderData: keepPreviousData` across account switches with no `account_id` guard (same in `useAccountPortfolio.ts:37-51` non-live flavor). Account A's bots, budgets, and sizing inputs appear under account B's name, with start/stop/edit reachable, until refetch lands. The correct guard exists in the codebase (`useAccountValueSummary.ts:21-25`) — these two paths missed it.

### 8. Stale order book from the previous product can be clicked into a limit order (Frontend H3)
`DepthChart.tsx:27-71` (inside `LimitCloseModal`): book state is never cleared on product change, there is no abort/generation guard, and the 3s poll has no in-flight guard, so responses can interleave. Prices on screen — and the limit price a click sets — can belong to the previous product.

### 9. Bot stats endpoint fails open: budget errors report "not insufficient funds, 0% utilised" (Python H3)
`bot_crud_router.py:1056-1073`: any budget-calculation exception is replaced with `{"insufficient_funds": False, "budget_utilization_percentage": 0.0}`. Precisely when the budget machinery is broken, the API affirmatively reports a healthy, unused budget.

### 10. Aggregate-portfolio endpoint converts every failing financial sub-call to 0.0 (Python H4)
`account_router.py:78-84` (`_safe_call`) applies a silent 0.0 fallback to `calculate_market_budget` for every quote bucket (`:99-110`), with no error/partial marker in the response: "zero" and "unknown" are indistinguishable. Cross-area note: the Rust reviewer verified Rust's aggregate route **deliberately mirrors this Python behaviour** for parity (`accounts.rs:1230-1245`) — fixing H4 changes the parity target, so the two sides must move together.

---

## Medium

11. **Indicator strategy re-derives the bot budget instead of using `Bot.get_reserved_balance`** (Python M1) — `indicator_based.py:446-449` reads `budget_percentage` from strategy config with a hard-coded 10.0 default; a second partial re-derivation at `rebalancer_gates.py:165-175`. Two sources of truth for the bot's budget.
12. **Indicator-calculation failure silently substitutes neutral values and trading continues** (Python M2) — `_shared.py:201-208` fabricates `bb_percent = 50.0`, bands = current price, and returns them to the signal pipeline as if real.
13. **Reports-router expense tests mock away both units under test** (Python M3) — `test_reports_router.py:705-746, 756-800` patch both `_get_user_trading_metrics` and `compute_expense_coverage` and assert only envelope shape. The High #6 path has no effective regression coverage (decision-17 masking class).
14. **Dashboard headline P&L / win rate summed client-side from a silently capped 1,000-position fetch** (Frontend M1) — `Dashboard.tsx:105-108, 190-205`; beyond the cap the totals are silently understated with no truncation signal.
15. **SpeculativeBucketCard P&L is a capped client-side sum while the rest of the card is backend-computed** (Frontend M2) — `SpeculativeBucketCard.tsx:41-59` re-derives "is speculative" client-side and sums over the same 1,000-row cap.
16. **PnLChart discards backend `by_pair` / `most_profitable_bot` and recomputes them client-side** (Frontend M3) — `PnLChart.tsx:395-444`, with its own rounding re-implementation and no parity test.
17. **PropGuardStatus invents default drawdown limits (4.5% / 9.0%) when the backend omits them** (Frontend M4) — `PropGuardStatus.tsx:195-198`; the fabricated limits are displayed as real and scale the drawdown bars of a kill-switch safety widget. Its 30s poll also has no race guard.
18. **Two independent TS copies of the DCA multiplier, plus a third budget implementation** (Frontend M5) — `botUtils.ts:340-375` vs `DCABudgetConfigForm.helpers.ts:86-102`, each separately parity-pinned; `computeEffectiveAggregateValues` (`botUtils.ts:196-335`) has unit tests but no TS↔Py parity assertion found (backend-side parity UNVERIFIED).
19. **ExpenseItemsEditor duplicates SortableExpenseRow's display logic inline** (Frontend M6) — `ExpenseItemsEditor.tsx:757ff` re-implements the row the same file imports at `:22`; the copies have already drifted in guard details, so read-only and editable views of the same goal can render different figures.
20. **Unguarded division by `max_total_pct` in BotBudgetRebalancer** (Frontend M7) — `BotBudgetRebalancer.tsx:665, 887-889`: 0 produces Infinity→full "over budget" bar or NaN marker instead of "not computable".
21. **Hand-probed Rust JSON catalogs with no generator or freshness test** (Rust R-6) — `bots.rs:155-160` (`bot_strategy_data.json`) and `templates.rs:93` (`template_strategy_defaults.json`). This is the pre-#84 news-catalog pattern, still open; whether contents have already drifted is UNVERIFIED.
22. **Rust file-size ratchet: 17 files over the ~1,200-line cap** (Rust R-7) — worst: `routes/reports.rs` 6,125 lines (5.1×), `routes/bots.rs` 4,953, `routes/accounts.rs` 4,196, `routes/positions.rs` 4,164. The drift in Critical #1 hid inside the 6,125-line file.
23. **729 Python functions exceed the ~50-line guideline, concentrated in trading/reporting paths** (Python M4) — worst: `buy_executor.py` `execute_buy` 220 lines, `pair_processor.py` `process_bot_pair` 220, `main.py` `startup_event` 219, `_compute_expenses_goal_progress` 218, `tradingview_webhook` 207.
24. **Phone-width tap targets ~28px, several icon buttons with no accessible name** (Frontend M8) — Reports mobile cards (`Reports.tsx:1183-1199, 1217-1230`), `PropGuardStatus.tsx:251-258`, `USDebtCard.tsx:56` (20px). Sub-44px targets on view/download/delete/refresh at the width the app is actually used.

## Low

25. **MT5 bridge returns stale equity as a live value on failure** (Python L1) — `mt5_bridge_client.py:220-227, 580-583`, no staleness marker. Side integration, not the primary path.
26. **Python size outliers** (Python L2) — only one app file over cap (`news_sources.py`, 1,329) but test files reach 7,527 lines (`test_supervisor.py`), 4,166, 2,684, 2,267 — effectively unreviewable.
27. **Rust partial-% cap** (Rust R-8) — counted in Critical #1 above.
28. **`expect("validated")` panic-on-invariant is pervasive on Rust request paths** (Rust R-9) — verified sound today (the `Errors::finish` contract holds, `jbody.rs:50-56`), but the safety is an unwritten cross-function contract; one future extractor returning `None` without recording an error turns a 422 into a handler panic.
29. **Bundled-JSON `panic!` in `LazyLock` initializers** (Rust R-10) — `analytics.rs:47-52`, `bots.rs:155-160`, `templates.rs:93-97`; no panic-recovery layer exists, so a corrupt bundled file fails per-request at first use instead of at startup.
30. **Rust trader `/health` router lacks the security-header layer** (Rust R-11 exception) — `trader_runtime.rs:290-297`; loopback-only (`127.0.0.1:8201`, no nginx proxy), so exposure is minimal. See "Notable non-findings" for the main claim.
31. **Rust registers reports handlers production never routes to it** (Rust R-12) — goals/schedules handlers are Python-pinned in the route ledger (`route_ledger.json:3183, 3353`) but maintained as if live in the same file as the drifted waterfall; a maintenance-illusion risk, not a user defect.
32. **The single-source USD formatter is bypassed by most money rendering** (Frontend L1) — ~15 `formatUsd` uses vs ~67 ad-hoc `` `$${x.toFixed(2)}` `` sites; negatives render as `$-123.45` vs `-$123.45`, grouping inconsistent.
33. **`calculateDCABudget` has no zero-budget guard** (Frontend L2) — `DCABudgetConfigForm.helpers.ts:141` can yield `Infinity`, printed as "Infinity%"; currently unreachable (both callers gate), but the helper's contract is weaker than its sibling `calculateSoftCeiling`, which returns `null`.
34. **Dead code, including a whole dead duplicate of a live safety feature** (Frontend L4) — 42 exports with zero external references; the risky one is `useBlacklistLiquidationSettings.ts` (an entire unused hook module) while the same per-account blacklist-liquidation setting is implemented a second way in `usePortfolioManagement.ts`. Also dead: `coinIdMap.ts` (105-line table, imported by nothing) and two helpers in `advancedConditionHelpers.ts`.
35. **Four frontend files within 27 lines of the 1,200 cap** (Frontend L3) — `PnLChart.tsx` exactly at 1200, `Settings.tsx` 1193, `DealChart.tsx` 1182, `ArticleReaderContext.tsx` 1173; PnLChart cannot accept even its Medium #16 fix without a split first.

## Notable non-findings (claims checked and NOT confirmed)

- **Missing security headers on Rust-served routes — NOT confirmed.** The committee observation is stale for the main API: `backend-rs/src/routes/mod.rs:105, 132-136` sets X-Content-Type-Options / X-Frame-Options / Referrer-Policy identically to Python (`backend/app/main.py:161-166`) across the whole merged router, including 404/405 fallbacks. The only exception is the loopback trader `/health` router (Low #30). Even the 429-short-circuit ordering matches Python exactly — parity, not a gap. (Rust R-11.)
- **News catalog drift — fixed and guarded.** `news_static.rs` is generated (`scripts/gen_news_static.py`) with a byte-identity freshness test (`backend/tests/test_gen_news_static.py`). The pattern survives only in the two hand-probed catalogs of Medium #21.
- **Python core calculators are sound.** `compute_expense_coverage` itself is a pure function with no swallowed exceptions; `calculate_market_budget`'s own scoping fails closed (`ValueError` on `account_id=None`, account-suffixed cache keys). The Python defects are in error handling and in what callers pass in — not in the core math. No string-formatted SQL, no hardcoded secrets, position routers properly auth'd and account-scoped. (Python memo, "Checked and clean".)
- **Frontend exemplars exist.** `calculateSoftCeiling`'s null-return discipline, `projectedRate.ts`'s "not computable" handling, `BotBudgetRebalancer`'s generation guard, and `useAccountValueSummary`'s account guard are all done right — several findings above are places that failed to copy a pattern the codebase already has.

---

## Cross-area themes

1. **Parity is a snapshot, not a mechanism.** The F1–F7 fixes landed in Python and were never re-ported to Rust (Critical #1), and the one place Rust deliberately mirrors a Python behaviour, the mirror target is itself a defect (High #10). Nothing in the current gate forces a Python financial-math change to produce its Rust port in the same batch. The catalog version of the same disease: the news catalog got a generator + freshness test after its incident; two hand-probed JSON catalogs still have neither (Medium #21).
2. **Fail-open is the stack's default failure accent.** Python swallows a positions failure and caches the result (Critical #3), falls back to the whole portfolio when a budget reads zero (Critical #2), reports a broken budget as healthy (High #9) and unknown balances as 0.0 (High #10), and fabricates neutral indicators (Medium #12). The frontend invents drawdown limits (Medium #17) and renders Infinity as a full bar (Medium #20). In every case "unknown" is presented as a safe, concrete number — the opposite of the repo's fail-fast rule and of the "not computable" pattern the codebase already demonstrates elsewhere.
3. **Account scoping holds in the core and leaks at the edges.** The calculators fail closed on `account_id=None`; the leaks are in callers (Python High #5, #6), in the UI's placeholder/selection state (Frontend High #4, #7), and in a price picker that keeps the previous product's book (Frontend High #8). The hard rule is implemented; it is not yet habitual at integration points.
4. **The UI computes numbers the backend should own.** Dashboard totals, speculative P&L, and filtered PnL aggregates are re-derived client-side (Medium #14–16), two of them over a silently capped fetch; duplicated TS math (Medium #18, #19) drifts in guard details even when parity-pinned. This is the June-2026 incident class the repo rules were written against, recurring at the display layer.
5. **Size is where defects hide.** The drifted waterfall lives in a 6,125-line Rust file; 17 Rust files exceed the cap; 729 Python functions exceed the length guideline, concentrated in exactly the trading/reporting paths that are hardest to audit; multi-thousand-line test files blunt the review that would catch masking tests like Medium #13.

---

## Fix order if Louis approves (proposal only — nothing here is authorized)

1. **Rust F1–F7 re-port, one batch** (Critical #1; Rust R-1–R-5, R-8): port the gate-marker, run-rate income, reservation, balance-context, and settled-payments semantics into `reports.rs` with differential parity scenarios pinning each fix. Single root cause, single live route, highest user-visible wrongness.
2. **Fail-closed on the live buy path** (Python C2, then C1): reserved ≤ 0 blocks the deal instead of falling back to total balance; a failed positions leg never gets cached as a complete budget. Small, surgical, money-safety first.
3. **Frontend cross-account guards** (Frontend H1, H2, H3): clear report selection on account switch (plus server-side scoping of bulk delete), apply the existing `account_id` guard pattern to the bots/portfolio hooks, clear + abort-guard DepthChart on product change. All three copy patterns that already exist in the codebase.
4. **Account-scope the goal/coverage callers** (Python H1, H2): require `account_id` for goal snapshot profit/value and coverage balance; add the parameter to `get_annual_return_pct`. Behaviour change for account-less goals needs a product call on what they should show instead.
5. **Fail-open reporting surfaces** (Python H3, H4; Frontend M4): explicit "budget unknown" / per-field partial markers instead of healthy zeros — Python and Rust aggregate routes move together to preserve parity; PropGuard renders "limit not loaded".
6. **Move client-computed aggregates to the backend** (Frontend M1, M2, M3): backend totals for dashboard P&L/win rate, speculative P&L, and ranged PnL aggregates; delete the capped client sums.
7. **Hygiene batch** (everything else): generator + freshness test for the two Rust JSON catalogs (R-6); delete the dead blacklist-liquidation hook and other dead exports (Frontend L4); route the duplicated budget math through the authoritative helpers (Python M1, Frontend M5); un-mask the reports-router tests (Python M3); file splits for `reports.rs` and the other over-cap files (Rust R-7, Python L2/M4, Frontend L3); then the remaining Medium/Low items (Python M2, L1; Frontend M6–M8, L1, L2; Rust R-9–R-12) in severity order as capacity allows.

*End of synthesis. Reviewer memos in this folder carry the full file:line evidence for every item above.*
