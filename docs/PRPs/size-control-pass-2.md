# PRP: Size Control Pass 2 — Remaining File & Function Decomposition

## Context & Goal

Follow-up to the v3.33.30 hot-path refactor (docs/PRPs/trading-hot-path-refactor.md), extending the same verbatim-decomposition playbook to the remaining oversized files and worst >100-line functions found by the 2026-07-10 sweep. Backend has **no file over the 1200 cap** today, but five sit within ~150 lines of it with clean seams; frontend has two core trading-UI files at/over the cap; and 139 backend functions exceed 100 lines (top offenders 200–270).

Covers sweep findings: **#8, #9, #17, #18** (+ the game/data files noted as exempt — no action).

**Zero behavior change.** Same rules as the v3.33.30 PRP: verbatim moves, no shims, full suite green per commit, bugs found get noted not fixed.

## Work Items

### A. Backend file splits (HIGH — the five near-cap files)

| File | Lines | Split (from audit; confirm seams by reading before cutting) |
|---|---|---|
| `services/report_generator_service/pdf_generator.py` | 1196 | → `pdf_sections_summary.py` (header/metadata/metrics/goals), `pdf_sections_expenses.py` (coverage/deposit-hints/schedule/projections/savings), `pdf_sections_capital.py` (capital-movement/comparison/ai); `pdf_generator.py` keeps orchestration |
| `services/report_data_service.py` | 1187 | → `report_data_gathering.py` (gather_report_data + `_gather_*`) and `report_goal_progress.py` (compute_goal_progress + `_compute_*`) |
| `app/main.py` | 1143 | → extract the 3 background monitor-loop runners (`run_limit_order_monitor`, `run_order_reconciliation_monitor`, `run_missing_order_detector`) + `_wire_event_bus_subscribers` into `app/startup_tasks.py`; main.py keeps FastAPI wiring/middleware/lifespan |
| `services/chat_service.py` | 1058 | → `chat_service.py` (channels/membership: get_or_create_dm, create_group, create_channel) and `chat_message_service.py` (message CRUD + reactions) |
| `services/portfolio_service.py` | 1056 | → `portfolio_fetch_service.py` (per-exchange: get_cex/dex/generic_cex_portfolio) and `portfolio_aggregate_service.py` (balances/merge/aggregate). ⚠️ portfolio_service holds account-scoping-critical code (rule 12 guards) — moved verbatim, and the scoping regression tests (`TestGetCoinbaseFromDbAccountScoping`) must pass untouched |
| `services/limit_order_monitor.py` | 1024 | → extract `sweep_orphaned_pending_orders` + pre-class snapshot helpers into `limit_order_snapshot.py`; the `LimitOrderMonitor` class stays |

Not split (audited, deliberate): `models/trading.py` (1033 — declarative models, low churn), `exchange_clients/paper_trading_client.py` (1007 — one cohesive class per interface), `strategies/indicator_based.py` (1096 — single class; revisit only if it grows), `news_data/debt_ceiling_data.py` (pure data).

**Coordinate with the package-reorganization PRP**: if that PRP runs first, these files will be under `services/reports/`, `services/chat/` etc. — split them at their new homes. If this runs first, the reorg moves the split pieces. Either order works; don't interleave the two branches.

### B. Backend god-function decomposition (HIGH — top of the 139)

Same validate→compute→execute→persist extraction style as v3.33.30, in priority order (trading path first):

| Function | Lines | Notes |
|---|---|---|
| `services/rebalance_monitor.py:151` `_process_account` | 239 | live rebalancing — highest financial sensitivity in this list |
| `services/rebalance_monitor.py:391` `_execute_trade` | 188 | same module, same pass |
| `trading_engine/signal_processor/sell_decision.py:242` `_decide_and_execute_sell` | 195 | hot path; mirror buy_decision's new helper structure |
| `monitor/bot_runner.py:48` `process_bot` | 193 | already-known; extract the rebalancer-utilization block (which the dedup PRP turns into `compute_budget_utilization`) + batch-vs-sequential dispatch |
| `services/exchange_service.py:112` `get_exchange_client_for_account` | 213 | credential decrypt + client construction per exchange type — split per-exchange builders |
| `services/order_reconciliation_monitor.py:188` `check_for_missing_orders` | 210 | |
| `position_routers/position_query_router.py:90` `get_positions` | 231 | router — extract filter-building + enrichment into the service layer |
| `strategies/bull_flag_scanner.py:202/522` `detect_bull_flag_pattern` / `scan_for_bull_flag_opportunities` | 261/248 | pattern math: decompose along its phase comments; heavy `pytest.approx` coverage exists |
| `services/delisted_pair_monitor.py:446` `check_and_sync_pairs` | 240 | |
| `app/scheduler.py:40` `register_jobs` | 260 | mostly linear job registrations — split into `_register_<domain>_jobs` groups; trivial |
| `services/article_content_service.py:177` `fetch_article_content` | 269 | non-financial; lowest risk, good warm-up |

The remaining ~120 functions in the 100–150 band (router CRUD handlers, report section builders) are **out of scope** — burn them down opportunistically when each file is next touched. Add the top-20 list from the sweep as a tracking appendix.

### C. Frontend splits (HIGH: the two core-UI cap breakers; MEDIUM: the rest)

| File | Lines | Split |
|---|---|---|
| `pages/bots/components/BotFormModal.tsx` | 1252 | → step/section subcomponents (basic info / strategy+DCA config / conditions / advanced+budget), state stays in the modal, sections take props. ⚠️ contains the soft-ceiling preview math that must keep deferring to backend values (rule 13) — move verbatim |
| `components/trading/PhaseConditionSelector.tsx` | 1199 | → per-condition-group subcomponents |
| `services/api.ts` | 1511 | → split by domain into `services/api/{bots,positions,accounts,reports,...}.ts` with `api.ts` re-assembling the same exported surface (index module assembling a public API is composition, not a shim). `api.test.ts` splits alongside |
| `components/account/PortfolioManagement.tsx` (1165), `pages/Settings.tsx` (1137 — tab subcomponents), `components/trading/DCABudgetConfigForm.tsx` (1125), `components/trading/PnLChart.tsx` (1096) | | opportunistic; include as time allows, each its own commit |

Games files (`dinoRunnerEngine.ts` 1693, `songFactory.ts` 1587, etc.): **exempt** — out of core trading scope, self-contained; only revisit if a games feature is next planned.

### D. Guardrail (LOW, do first)

Add `backend/tests/test_file_sizes.py`: asserts no `.py` under `app/` exceeds 1200 lines (exempt list for data modules), and no function exceeds 300 lines (AST). Set thresholds AT the current worst offenders so the test passes today and only catches regressions; ratchet down as B progresses.

## Sequencing (one dev branch per phase — this PRP is 2–3 releases, not one)

- **Release 1**: D (guardrail) + A (file splits — mechanical, mirrors v3.33.30 commits 3/4; one commit per file; test patch-targets updated per split)
- **Release 2**: B trading-path functions (`rebalance_monitor`, `sell_decision`, `process_bot`, `exchange_service`) — one commit per module
- **Release 3**: B remainder + C frontend
Full suite per commit; `regression-check` agent before each `/shipit`; frontend changes verified with `npx tsc --noEmit` + `npm test` + a `./bot.sh build` smoke.

## Validation Gates

```bash
cd backend
./venv/bin/python3 -m pytest tests/ -q                          # zero failures/warnings
./venv/bin/python3 -m pytest tests/test_file_sizes.py -q        # new ratchet
./venv/bin/python3 -m flake8 --max-line-length=120 app/ tests/
./venv/bin/python3 ../scripts/symbol_registry.py --write
cd ../frontend && npx tsc --noEmit && npm test -- --run 2>/dev/null || npm test
```

## Commercialization Check
- [x] Multi-user: portfolio/report splits move scoped queries verbatim; scoping regression tests must stay green.
- [x] Credentials: `get_exchange_client_for_account` decomposition keeps decrypt logic in one (smaller) place.
- [ ] Monetizable: no — maintainability.

## Rollback Plan
No schema changes; every split is an isolated, revertible commit; standard previous-tag redeploy if prod misbehaves.

## Quality Score: 7/10
File-split seams are audit-verified with function inventories, and the playbook is proven (v3.33.30). Docked points: the B-list functions were size-verified but not read line-by-line — each needs its seams confirmed at implementation time — and the C frontend splits touch the highest-churn UI, where prop-threading mistakes are easy; TDD + tsc catch most but visual smoke-testing (`/setdev`, exercise the bot form) is required.
