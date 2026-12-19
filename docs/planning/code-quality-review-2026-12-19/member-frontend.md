# ZenithGrid Code Quality Review — Reviewer 3 (Frontend)

- **Scope:** `frontend/` only. Findings-only: no code changes, no test runs, no edits to the repo. Light greps and file reads only.
- **Tree read:** working clone at `canonical clone`. Note on the briefed SHA: local HEAD is `0d84fd7a9` and `origin/main` is `bf04ef75b`; `git diff bf04ef75b HEAD -- frontend/` is empty, so every line number below is identical on `bf04ef75b` (verified).
- **Governing rules applied:** backend (Python) is authoritative for financial math; a TS copy is allowed only as live-edit preview / loading fallback with a TS↔Py parity test; divide-by-zero / not-yet-loaded must render "not computable" and fall back to the authoritative value; cross-account contamination is the hard-rule bug class; ~1,200-line file cap (base cap in `frontend/src/test/fileSizes.test.ts:17` is 1200, `Reports.tsx` ratcheted at 1456); phone width 390px matters.

## Findings count by severity

| Severity | Count |
|---|---|
| Critical | 0 |
| High | 3 |
| Medium | 8 |
| Low | 4 |
| **Total** | **15** |

---

## High

### H1. Reports: report multi-selection survives an account switch — bulk delete can delete the previous account's reports
- **Evidence:** `frontend/src/pages/Reports.tsx:221` (`selectedReportIds` state), `:260-261` (history query is keyed/scoped by `selectedAccount?.id`), `:593` (the only auto-clear is `useEffect(() => { setSelectedReportIds(new Set()) }, [historyPage])` — page change only, **not** account change), `:509-516` (`bulkDeleteReports` mutation sends the raw ID list, no account scoping), `:1059-1072` (bulk bar renders whenever `selectedReportIds.size > 0`, with a working "Delete Selected" button).
- **Why it matters:** Select reports on account A, switch to account B: the bar still says "N selected" over B's history and one click deletes A's reports while the user believes they are acting on what they see. This is the repo's hard-rule cross-account bug class, on a destructive action.
- **Fix direction:** Clear `selectedReportIds` in an effect keyed on `selectedAccount?.id` (and/or scope bulk delete by account server-side).

### H2. Bots page: `keepPreviousData` shows the previous account's bots (and portfolio) as the newly selected account's, with no account guard
- **Evidence:** `frontend/src/pages/bots/hooks/useBotsData.ts:19-24` — query key includes `accountId`, but `placeholderData: keepPreviousData` with the comment "while fetching new timeframe" (the same key also changes on account switch); no filtering of the placeholder by `account_id`. Same pattern unguarded in `frontend/src/hooks/useAccountPortfolio.ts:37-51` (non-live flavor). Contrast `frontend/src/hooks/useAccountValueSummary.ts:21-25`, which does it correctly: `summary = query.data?.account_id === selectedAccount?.id ? query.data : undefined`, with an explicit cross-account-contamination comment. Consumers render the placeholder unguarded, e.g. `frontend/src/pages/Bots.tsx:576-588` ("No bots on {selectedAccount?.name}") and the bot list / rebalancer revision built from `bots` (`Bots.tsx:234-238`).
- **Why it matters:** After an account switch the UI presents account A's bots, budgets and portfolio-derived sizing inputs under account B's name until the refetch lands — and bot start/stop/edit actions are reachable on those rows in that window. The one hook that guards this proves the team knows the rule; these two paths missed it.
- **Fix direction:** Drop `keepPreviousData` for the account dimension (keep it for timeframe-only changes) or apply the `useAccountValueSummary` account_id guard to bots/portfolio data.

### H3. DepthChart (limit-close price picker): stale order book from the previous product can render and be clicked, and overlapping polls can interleave
- **Evidence:** `frontend/src/components/trading/DepthChart.tsx:27-71` — effect keyed only on `productId`; it never clears `bids`/`asks`/`error` on product change, uses no `AbortController`/generation guard (contrast `LimitCloseModal.tsx:87-96`, which does), and polls with `setInterval(fetchOrderBook, 3000)` where `fetchOrderBook` is async with no in-flight guard, so a >3s fetch overlaps the next one and an older response can overwrite a newer one. Clicking a level calls `onPriceClick(ask.price)` (`DepthChart.tsx`, asks/bids render, ~`:120-160`).
- **Why it matters:** This component sits inside `LimitCloseModal` (`frontend/src/components/positions/LimitCloseModal.tsx:835`). Right after a product/position change, the prices on screen — and the limit price a click sets — can belong to the previous product's book.
- **Fix direction:** Clear state + abort/generation-guard on `productId` change, and skip a poll tick while a fetch is in flight (or move to React Query like its neighbours).

---

## Medium

### M1. Dashboard headline P&L and win rate are summed client-side from a silently capped 1,000-position fetch
- **Evidence:** `frontend/src/pages/Dashboard.tsx:105-108` (`positionsApi.getAll('closed', 1000, selectedAccount?.id)`, comment "high limit to get all"), `:190-205` (client loop computing `totalProfitUSD`, `totalProfitBTC`, `winRate`, `profitableCount`), rendered as headline totals at `:320-343`. No truncation signal is shown if the account has >1,000 closed positions.
- **Why it matters:** The UI presents a number the backend never computed, and beyond the cap it is silently wrong (understated total, wrong win-rate denominator) — exactly the "UI must never silently show a number the backend didn't compute" rule.
- **Fix direction:** Take totals/win rate from a backend aggregate endpoint; if the cap is ever hit, surface "showing first 1,000" instead of a clean total.

### M2. SpeculativeBucketCard: speculative P&L is a client-side sum over the same capped fetch, while the rest of the card is backend-computed
- **Evidence:** `frontend/src/components/dashboard/SpeculativeBucketCard.tsx:41-59` (fetches `getAll('closed', 1000, …)`, filters by a client-side re-derivation of "is speculative" from `strategy_config_snapshot.is_speculative`, sums `profit_usd`), rendered as the card's P&L at `:78-79`. The bucket size/deployed/available figures on the same card (`:84-110`) come from the backend `speculativeBucketApi`.
- **Why it matters:** Two provenances on one card: the backend figures are authoritative, the headline P&L is a capped, client-filtered sum that can silently diverge from the backend's own speculative accounting (flag representation, cap).
- **Fix direction:** Return speculative realized P&L from the speculative-bucket endpoint and render it; drop the 1,000-row client sum.

### M3. PnLChart discards the backend's `by_pair` / `most_profitable_bot` and recomputes them client-side for filtered ranges
- **Evidence:** `frontend/src/components/trading/PnLChart.tsx:53-62` (payload type includes backend `by_pair` and `most_profitable_bot`), `:395-396` (client totals), `:399-419` (client `filteredByPair` from `summary`), `:424-444` (client `filteredMostProfitableBot`), rendered at `:874-935`. The recomputation also re-implements rounding (`Math.round(x*100)/100`, `*1e8/1e8` at `:414-415`, `:438-439`).
- **Why it matters:** Filtered-range stats are numbers the backend never computed, produced by a second implementation of aggregation + rounding that can drift from the backend's all-time figures shown in other ranges, with no parity test found for this aggregation (grep of the test tree for `PnLChart` stats parity: none).
- **Fix direction:** Have the backend accept the range and return the aggregates, or label these as client-derived estimates and pin the aggregation/rounding with fixture tests against backend output.

### M4. PropGuardStatus invents default drawdown limits (4.5% / 9.0%) when the backend omits them, and its poll has no race guard
- **Evidence:** `frontend/src/components/shared/PropGuardStatus.tsx:195-198` — `dailyLimit = state.daily_drawdown_limit || 4.5`, `totalLimit = state.total_drawdown_limit || 9.0`; the fabricated limits are then displayed as real ("{dailyPct}% / {dailyLimit}%", `:315`, `:342`) and drive the bar widths and color thresholds (`:202-208`, `:321`). Fetching (`:62-91`) is a manual `authFetch` + 30s `setInterval` with no abort/generation guard, so overlapping responses can land out of order. (Mitigating fact, verified: the component is rendered per account card keyed by `account.id` in `AccountsManagement.tsx:360/733`, so the selected-account leak pattern of H1/H2 does not apply here.)
- **Why it matters:** PropGuard is a kill-switch safety widget; showing a plausible-looking but invented limit — and a drawdown bar scaled to it — is a silently wrong safety number.
- **Fix direction:** Render "limit not loaded" when the backend omits a limit (never substitute a default), and add a generation/abort guard to the poll.

### M5. Two independent TS copies of the backend DCA multiplier, plus a third budget implementation with no backend parity test
- **Evidence:** `frontend/src/components/bots/botUtils.ts:340-375` (`getDCAMultiplier`, parity-pinned at `botUtils.test.ts:239`) and `frontend/src/components/trading/DCABudgetConfigForm.helpers.ts:86-102` (`calculateDCABudget` re-derives the same coefficient ladder inline instead of calling `getDCAMultiplier`; separately parity-pinned at `DCABudgetConfigForm.helpers.test.ts:9`). `frontend/src/components/bots/botUtils.ts:196-335` (`computeEffectiveAggregateValues` — deployable/reserve allocation math) has unit tests (`StrategyConfigSection.test.ts:43ff`) but no TS↔Py parity assertion was found for it (grep: UNVERIFIED whether a backend counterpart test exists outside the frontend tree).
- **Why it matters:** The June-2026 incident class in the repo rules was exactly this: divergent copies of multiplier/sizing math. Two separately-pinned copies stay equal only until one pin is updated without the other.
- **Fix direction:** Make `calculateDCABudget` call `getDCAMultiplier` (one TS copy), and add a parity fixture for `computeEffectiveAggregateValues` or have the backend return the effective values.

### M6. ExpenseItemsEditor duplicates SortableExpenseRow's display logic inline — in the same file that imports the component
- **Evidence:** `frontend/src/components/reports/ExpenseItemsEditor.tsx:22` imports `SortableExpenseRow` (used at `:859`), but `:757ff` (`readOnlyRow`, ~100 lines through `:850`) re-implements the same savings/expense row rendering (spend/gross-target/reserved/gap/%-saved block, cf. `frontend/src/components/reports/SortableExpenseRow.tsx:90-130`). The copies have already drifted in small guard details.
- **Why it matters:** Goal/expense figures (reserved, gap, % saved) can render differently in read-only vs editable views of the same goal — a display-integrity bug waiting for the next edit to one copy.
- **Fix direction:** Render `SortableExpenseRow` (or a shared presentational row) for the read-only path too.

### M7. BotBudgetRebalancer: unguarded division by `max_total_pct` — 0 produces Infinity/NaN bar widths
- **Evidence:** `frontend/src/components/account/BotBudgetRebalancer.tsx:665` (`(total / group.max_total_pct) * 100`, wrapped only in `Math.min(100, …)`, so `x/0 → Infinity → 100%` full bar) and `:887-889` (`livePct / group.max_total_pct`, where `0/0 → NaN` propagates through `Math.min/Math.max` into an invalid style). No `max_total_pct > 0` guard at either site; the value comes from the API payload (`botRebalancerApi.ts` / group mapping at `BotBudgetRebalancer.tsx:128-135`).
- **Why it matters:** A zero-ceiling group (new/unconfigured) would show a full "over budget" bar or a broken marker instead of "not computable" — the exact x/0 failure mode the repo rules call out. (This component is otherwise exemplary: its fetch has a generation + scope guard at `:107-175` — see Checked and clean.)
- **Fix direction:** Guard `max_total_pct > 0` and render an em dash / zero-width bar otherwise, as `calculateSoftCeiling` does with its null return.

### M8. Mobile-width accessibility: primary icon actions on the phone layouts are ~28px, several with no accessible name
- **Evidence:** Reports mobile cards (the 390px layout): `frontend/src/pages/Reports.tsx:1159ff` — view (`Eye`) and download (`Download`) buttons at ~`:1183-1199` are `p-1.5` around a `w-4 h-4` icon (≈28px) with **no `title` and no `aria-label`** (the delete button next to them has `title="Delete"`); pagination chevrons at `:1217-1230` are the same size. Also `frontend/src/components/shared/PropGuardStatus.tsx:251-258` (refresh: `p-1.5` + `w-3.5` icon ≈ 26px, `title` only) and `frontend/src/components/cards/USDebtCard.tsx:56` (history button fixed `w-5 h-5` = 20px).
- **Why it matters:** The app is used at phone width; sub-44px targets on view/download/delete/refresh invite mis-taps (including on a destructive delete), and icon-only buttons without an accessible name are invisible to screen readers.
- **Fix direction:** Pad these to ≥40px hit areas and add `aria-label`s to every icon-only button.

---

## Low

### L1. The single-source USD formatter exists but is bypassed by most money rendering
- **Evidence:** `frontend/src/utils/numberFormat.ts:1-11` declares `formatUsd` the "single source of truth for USD currency display", but grep counts only ~15 `formatUsd` uses vs ~67 ad-hoc `` `$${x.toFixed(2)}` `` sites in non-test TSX (e.g. `frontend/src/components/trading/PnLChart.tsx:874-935`, `frontend/src/components/settings/AICostDashboard.tsx:32`, plus per-file local formatters at `PropGuardStatus.tsx:211`, `GoalTrendChart.tsx:21`). Ad-hoc sites render negatives as `$-123.45` where `formatUsd` renders `-$123.45`, and several lack thousands grouping.
- **Why it matters:** Cosmetic but user-visible inconsistency in money display across screens; each new ad-hoc site is another chance to diverge.
- **Fix direction:** Route money rendering through `formatUsd` (keeping the BTC/quote-precision formatters in `positionUtils.ts`, which are a separate, legitimate domain).

### L2. `calculateDCABudget` itself has no zero-budget guard (currently unreachable, unlike its sibling)
- **Evidence:** `frontend/src/components/trading/DCABudgetConfigForm.helpers.ts:141` — `budgetUtilization = (totalCapitalPerDeal / budgetPerDeal) * 100` with `budgetPerDeal` possibly 0, yielding `Infinity`, which the render prints via `toFixed(1)` as "Infinity%" (`DCABudgetConfigForm.tsx:~1000`). Contrast `calculateSoftCeiling` (`botUtils.ts:381-402`), which returns `null` for exactly this case. Verified mitigating fact: both current callers gate on a truthy aggregate value and positive budget (`DCABudgetConfigForm.tsx:193` and the render gate at `:933`), so no live path was found that reaches it today.
- **Why it matters:** The helper's contract is weaker than the repo rule; the next caller that forgets the gate ships an "Infinity%" sizing preview that also feeds auto-calculated order sizes (`DCABudgetConfigForm.tsx:206-235`).
- **Fix direction:** Return `null` (or a `notComputable` flag) from `calculateDCABudget` when `budgetPerDeal <= 0`, mirroring `calculateSoftCeiling`.

### L4. Dead exports verified by an exhaustive unused-export scan — including a whole dead duplicate implementation of a live feature
- **Evidence:** A scan of every exported `function`/`const` in non-test `src/` against all other files (tests included) found 42 exports with zero external references. Most are harmless (used only inside their own file, e.g. `positionUtils.ts` `resolveFeeRate`/`STABLE_QUOTE_CURRENCIES`, or games utilities), but three are genuinely dead weight: (1) `frontend/src/hooks/useBlacklistLiquidationSettings.ts:1-54` — an entire React Query hook module (`useBlacklistLiquidationSettings`, `useUpdateBlacklistLiquidationSettings`, `blacklistLiquidationKeys`) with **no importer anywhere**, while the same per-account blacklist-liquidation feature is implemented a second way, manually, in `frontend/src/components/account/usePortfolioManagement.ts:64,178-198,576-603` and consumed by `PortfolioManagement.tsx:175-176`; (2) `frontend/src/components/shared/coinIdMap.ts:7` — a 105-line `COIN_ID_MAP` data table, header-commented "Exported for potential future use", imported by nothing (and no second copy exists — it is simply unused bundle data); (3) `frontend/src/components/trading/advancedConditionHelpers.ts:48,66` — `convertLegacyConditions` and `flattenExpression`, exported helpers with no caller in code or tests.
- **Why it matters:** The dead hook is the risky one: two implementations of a safety-relevant setting (auto-liquidate blacklisted coins) exist, only one is live, and a future editor can easily patch the dead one and believe the feature changed.
- **Fix direction:** Delete the dead hook module, `coinIdMap.ts`, and the two dead condition helpers (or wire the hook in and delete the manual copy — one implementation either way).

### L3. File-size pressure: four files sit within 27 lines of the 1,200 cap
- **Evidence:** `frontend/src/test/fileSizes.test.ts:17,27-29` (cap 1200; `pages/Reports.tsx` ratcheted at 1456 — known/tracked in `docs/TECH_DEBT.md`). Measured at this tree: `components/trading/PnLChart.tsx` 1200 (exactly at cap), `pages/Settings.tsx` 1193, `components/positions/DealChart.tsx` 1182, `contexts/ArticleReaderContext.tsx` 1173. Any net addition to PnLChart fails the ratchet test.
- **Why it matters:** Not a defect today, but PnLChart (see M3) cannot accept even its fix without a split first; worth planning the split before it blocks urgent work.
- **Fix direction:** Queue a PnLChart split (stats computation out first) in TECH_DEBT alongside the Reports split.

---

## Checked and clean (verified, no finding)

- **Soft-ceiling path is done right:** `calculateSoftCeiling` returns `null` on zero/negative per-deal cost or budget and documents the Infinity-clamp failure it prevents (`botUtils.ts:381-402`); `DCABudgetConfigForm.tsx:176-186` prefers the backend's `soft_ceiling_effective_max` and falls back to the local value only as preview; `dynamicSoftCeiling.ts:4-8` is display/inputs only. Parity tests exist for `getDCAMultiplier` (`botUtils.test.ts:239`), the DCA budget coefficient (`DCABudgetConfigForm.helpers.test.ts:9`), unrealized P&L (`unrealizedPnLParity.test.ts`, `positionUtils.test.ts:611`), and `lockedPlanGraceLevels` (`positionUtils.lockedGrace.test.ts`).
- **Projected-rate math is the model implementation:** `utils/projectedRate.ts` returns `null` ("not computable") for non-positive/missing denominators, never falls back to the other basis, and `Dashboard.tsx:221-270` renders an em dash with `rateUnavailableReason` as the tooltip.
- **BotBudgetRebalancer fetch** has a generation counter + scope ref guard against stale/cross-account responses (`BotBudgetRebalancer.tsx:107-175`) — the pattern H2/H3 lack.
- **Account-value summary hook** explicitly guards cross-account placeholder data (`useAccountValueSummary.ts:21-25`).
- **Most React Query keys are account-scoped** (grep of `queryKey` across `src/`): Dashboard, Positions, ClosedPositions, Portfolio, PnLChart, SpeculativeBucketCard, useBotsData aggregate/rebalance queries all include the account id; `useAccountPortfolio` keys per account and isolates the `live` flavor.
- **Guarded divisions sampled and found safe:** `SortableExpenseRow.tsx:128-130` and `ExpenseItemsEditor.tsx:805-807` (`savings_target_amount > 0` before dividing), `SpeculativeBucketCard.tsx:64-66`, `PositionCard.tsx:119-121` (`max_quote_allowed > 0`), `ExitProgressBlock.tsx:71` / `exitProgressLabel.ts:12` (`total > 0`), `ExpenseItemsEditor.tsx:984-1000` deposit-coaching (`denom > 0` before dividing; the coaching formula itself is a client-derived suggestion — noted, not counted, as it is labelled coaching text rather than a balance figure; UNVERIFIED whether the backend computes an equivalent).
- **CandleSummary** validates finiteness/ordering and renders "Candle details unavailable" instead of a bogus change % (`pages/charts/CandleSummary.tsx:9-14`).
- **Reports history has a real mobile layout** (desktop table `hidden sm:block` + dedicated `sm:hidden` cards, `Reports.tsx:1080,1159`), and the file-size ratchet test exists and is honest (`test/fileSizes.test.ts`); the only ratcheted file is the known `Reports.tsx`.
- **Dead components (pages/components proper):** targeted greps for suspect exports (cards, `GridVisualizer`, `DepthChart`, `DebtCeilingModal`, `ResetTradeHistoryModal`, `MFAEmailVerify`, `PriceBarEffectsSettings`, `CollapseRiskBadge`, `SessionLimitsNotice`, `ThemeToggle`, `DemoLogin`, `Sparkline`, `HouseIndex`) each found a live importer, and the exhaustive unused-export scan (see L4) found no wholly-unused page or component — the dead code it did find is hooks/helpers/data, counted in L4.
- **Large static data is legitimately data, not duplicated logic:** `wordle/validGuesses.ts` (12,979 lines) and `answerList.ts` (2,322) are word lists, explicitly exempted in the ratchet test (`fileSizes.test.ts:20-23`); `pages/bots/data/sampleBots.ts` (1,129) is sample-bot fixtures consumed by `QuickStartBotModal`. No second copy of any of these was found in the bundle source.

## Method / limits

Read-only greps and file reads only; no tests were run and no code was changed, per the brief. Severity reflects user-visible financial-integrity and cross-account risk first. Where a claim could not be settled by a read (backend-side parity for `computeEffectiveAggregateValues`), it is marked UNVERIFIED rather than asserted.
