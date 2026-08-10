# PRP: Trading-Engine Deduplication & Scoping Correctness

## Context & Goal

The 2026-07-10 dedup/organization sweep found that ZenithGrid's highest-risk debt is **duplicated financial logic that has already drifted between copies** (CLAUDE.md rule 13: one source of truth for every financial calculation). This PRP consolidates every duplication finding — including one genuine correctness/scoping bug — into a single release.

Covers sweep findings: **#1, #2, #3, #4, #5, #12, #13, #14, #15, #16, #21** (all duplication findings + the router-business-logic extraction + the close-short file split that overlaps them).

**This PRP contains one behavior-CHANGING fix (item A) — everything else must be behavior-preserving consolidation.** Item A must be its own commit with its own tests so it is separately revertible.

## Findings → Work Items

### A. `get_coinbase` triple divergence (HIGH — correctness fix, not just hygiene)

Three independent implementations of "resolve the user's Coinbase client", already drifted:

| Site | Excludes paper? | Includes shared accounts? |
|---|---|---|
| `backend/app/position_routers/dependencies.py:19` | ✅ (`is_paper_trading.is_not(True)`) | ❌ (owner only) |
| `backend/app/routers/settings_router.py:34` | ❌ | ❌ |
| `backend/app/routers/system_router.py:440` | ❌ | ✅ (`accessible_accounts_filter`) |

(`market_data_router.py:47`'s `get_coinbase` is a different, system-level function — out of scope, do not touch.)

**Work**: Make `position_routers/dependencies.py` the single implementation:
`async def get_coinbase_for_user(db, current_user, *, include_shared: bool, exclude_paper: bool) -> CoinbaseClient`.
Before writing code, READ each of the three call-site endpoints and decide, per endpoint, the *correct* flags (document the decision in the docstring):
- Position operations (dependencies.py consumers): almost certainly `exclude_paper=True`; decide shared-account access by what the endpoints do (mutating → manager semantics).
- settings_router / system_router consumers: determine from endpoint semantics whether paper accounts were *intentionally* included (unlikely — flag as the bug being fixed) and whether shared access is required (system_router's use suggests yes for read-only status).
Update both routers to import the shared helper and delete their local copies. **Tests (TDD)**: for each consumer endpoint, a test that a paper account is NOT selected when a real account exists, and a shared-member access test matching the chosen flag. Run the `multiuser-security` agent on the diff.

### B. Market-order submit wrapper ×4 (HIGH)

`_submit_sell_market_order` (`sell_executor.py:176-268`), `_submit_short_sell_market_order` (`sell_executor_short.py:255-317`), `_submit_buy_market_order` (`buy_executor.py:289-420`), plus the inline submit block in `execute_buy_close_short._finalize_close_short` (`buy_executor.py:~1079-1141`) all repeat: increment in-flight → place order → PropGuard-block check → success/error extraction → order_id extraction → reconcile → error-path logging → decrement in-flight.

**Work**: Extract `app/trading_engine/order_submit.py::submit_market_order(...)` parameterized by: the placement coroutine (or side + trading_client), the reconciler callable, and the error-message prefix. Each of the four call sites becomes a thin adapter. Keep per-side differences (e.g. `commit_on_error` handling, sell's failure audit-log block) at the call site — do NOT genericize behavior that differs; genericize only what is verbatim-identical. The existing cancel-injection money tests must pass unmodified.

### C. Fill-reconciliation drift (HIGH — already-shipped divergence)

`fill_reconciler.reconcile_order_fill` (authoritative, exponential backoff 0.5s→5s) vs `sell_executor_short._reconcile_short_sell_fill` (own loop, exp backoff) vs `buy_executor._reconcile_close_short_fill` (own loop, **flat 3.0s delay** — the drift).

**Work**: Route both short-side reconcilers through `reconcile_order_fill`. Before doing so, diff the three loops line-by-line for semantic differences beyond backoff: terminal-status handling (`_TERMINAL_ORDER_STATUSES` check exists in the short reconciler — verify `reconcile_order_fill` has the same mid-fill guard from v3.11.6), which client object is polled (`exchange.get_order` vs `trading_client.get_order` — close-short polls the trading_client; check whether `reconcile_order_fill` supports that or needs the caller to pass the pollable), and return-shape (`reconciled` flag vs raise-on-exhaustion). Preserve each caller's current *observable* semantics exactly — this is a transport consolidation, not a behavior change. If `reconcile_order_fill` lacks a needed knob, add the parameter there rather than keeping the fork. Add a test asserting close-short reconciliation now retries with backoff (the drift being fixed IS a behavior change — call it out in the changelog).

### D. Rebalancer-gate utilization drift (HIGH)

`monitor/scannable_pairs.py:158-242` (reads precomputed `bot._monitor_budget_utilization`) vs `monitor/bull_flag_processor.py:287-371` (recomputes inline via `deployed_quote/reserved`). Same gates, two utilization formulas — a bot can be gated on one entry path and not the other.

**Work**: Extract `app/services/rebalancer_gates.py::check_entry_gates(db, bot, open_positions, utilization)` (or a new small module if rebalancer_gates would gain an upward import) holding: account-quote-overweight gate + bot-overweight gate + the gated/overweight mark/clear calls. One authoritative utilization computation — lift the `process_bot` version (`bot_runner.py`, sets `_monitor_budget_utilization`) into a shared `compute_budget_utilization(bot, open_positions, aggregate)` and have bull-flag call it instead of its inline math. Both call sites keep their current skip/commit behavior. Tests: same bot+positions produce the same gate decision on both paths.

### E. `buy_executor.py` close-short split (HIGH — enables B/C)

`buy_executor.py` (1167 lines) contains a distinct close-short domain (`_reconcile_close_short_fill`, `_create_close_short_trade_record`, `_post_close_short_operations`, `execute_buy_close_short`, ~lines 760-1167).

**Work**: Move the close-short block to `app/trading_engine/buy_executor_close_short.py`, mirroring the `sell_executor.py`/`sell_executor_short.py` precedent exactly (one-way import, module docstring documenting the extraction, consumers + test patch-targets updated — grep `execute_buy_close_short` and `_reconcile_close_short_fill` across `app/` and `tests/` first). Do this split BEFORE items B/C so the dedup lands in the new file.

### F. `get_user_by_email` case-sensitivity divergence (MEDIUM — behavioral)

`services/auth_helpers.py:28` (no lowercasing) vs `services/account_sharing_service.py:469` (`email.lower()`).

**Work**: First determine how emails are stored: grep registration/signup for normalization (`auth_core_router` likely lowercases on write — verify). If storage is always-lowercased, make `auth_helpers.get_user_by_email` lowercase its argument (matching account_sharing's defensive behavior), delete `_get_user_by_email` from account_sharing_service, update its callers. Add tests: mixed-case lookup finds the user through both former call paths. If storage is NOT normalized, stop and surface — that's a bigger bug than this PRP.

### G. Unconfirmed-fill bookkeeping skeleton (MEDIUM)

`sell_bookkeeping._handle_unconfirmed_close` (367-447) vs `sell_executor_short._handle_unconfirmed_short` (599-676): identical cancel-best-effort → `last_error_*` → `realmoney_audit.record_event` → order-history log → commit skeleton.

**Work**: Extract `sell_bookkeeping._record_unconfirmed_fill(db, exchange, bot, position, order_id, *, event_name, error_message, audit_fields, log_entry)` used by both. The long path's "leave open + return sentinel" and the short path's "caller raises" behavior stay at the call sites.

### H. Shared formula helpers (MEDIUM)

- `floor_to_precision(amount, precision)` → add to `app/product_precision.py`; migrate the 4+ inline `math.floor(x * 10**p) / 10**p` sites (`sell_executor_short.py:406,532`, `sell_executor.py:534`, `sell_executor_limit.py:200`, `buy_executor.py` equivalents — grep `10 ** precision` to find all).
- `mid_price(ticker) -> Optional[float]` → add to `app/trading_engine/execution_mode.py` (validity guard: both bid/ask > 0, else None); migrate `sell_executor_limit.py:86`, `signal_processor/__init__.py:133`, `signal_processor/sell_decision.py:149`, `strategies/market_making.py:164`, `monitor/pair_processor.py:256`. **Each site's guard differs slightly — read each before migrating; if a site's semantics genuinely differ (e.g. fallback to current_price), keep that at the call site.**
- `_build_pending_order(**common_fields)` shared by `sell_executor_limit.execute_limit_sell`, `sell_executor_short.execute_limit_sell_safety`, `buy_executor.execute_limit_buy` — common fields only; side-specific fields passed through.

### I. Router business logic: `market_sell` (MEDIUM)

`routers/trading_router.py:34` — 160-line handler doing account resolution, balance clamping, direct `exchange.create_market_order`.

**Work**: Extract to `app/services/manual_trade_service.py::execute_market_sell(db, current_user, request) -> dict`; router keeps request validation + HTTP error translation. Write service-level tests (happy/edge/failure) before moving.

### J. Frontend consolidation (MEDIUM/LOW)

- Migrate ~15 hand-rolled `err.response?.data?.detail || fallback` sites to `utils/apiError.ts::getApiErrorMessage` (list in sweep finding #15: `PanicSellModal.tsx:88,108,145`, `AccountsManagement.tsx:497`, `EditPositionSettingsModal.tsx:108`, `ResetTradeHistoryModal.tsx:75,102`, `Positions.tsx:380`, `Portfolio.tsx:107`, `useBotMutations.ts:35,59`, `PositionCard.tsx:133,146,572`, `PortfolioChartModal.tsx:192`). First extend the helper with an optional `err.message` second-tier fallback (several sites rely on it).
- Add `formatShortDate()` ("Nov 16, 2025" style) to `utils/dateFormat.ts`; migrate the heaviest inline `toLocaleDateString` duplicates (finding #21 list). Cosmetic — timebox it.

## Sequencing (one dev branch, commit per letter)

1. **E** (close-short file split — pure move, enables the rest)
2. **A** (get_coinbase fix — the behavior change, own commit + multiuser-security agent)
3. **C** (reconciler consolidation — includes the backoff behavior fix, own commit)
4. **B, D, G, H** (behavior-preserving dedup, can share commits by area)
5. **F, I** (auth helper + manual trade service)
6. **J** (frontend)

Full suite after every commit; `git diff` review per CLAUDE.md rule 1. Regenerate `scripts/symbol_registry.py --write` whenever functions are added/moved.

## Validation Gates

```bash
cd backend
./venv/bin/python3 -m flake8 --max-line-length=120 app/ tests/
./venv/bin/python3 -m pytest tests/ -q                      # zero failures, zero warnings
./venv/bin/python3 -m pytest tests/trading_engine/ tests/monitor/ -q   # money tests explicitly
./venv/bin/python3 ../scripts/symbol_registry.py --duplicates          # dupes list must SHRINK
./venv/bin/python3 ../scripts/symbol_registry.py --write
cd ../frontend && npx tsc --noEmit
```
Plus: `multiuser-security` agent after item A; `regression-check` agent on the branch before `/shipit`.

## Commercialization Check
- [x] Multi-user: item A **improves** tenant/account isolation consistency.
- [x] Credentials: unchanged handling, one fewer decrypt-and-build code path to audit.
- [ ] Directly monetizable: no — de-risks everything monetizable.

## Rollback Plan
No schema changes. Item A and item C are the only behavior changes and are isolated commits — `git revert` either independently. Standard tag rollback: redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

## Quality Score: 8/10
Every finding is verified with file:line evidence from the audit agents. Residual risk: (a) item A requires per-endpoint scoping decisions that need the endpoints read at implementation time; (b) item C's reconciler differences (polled client, terminal-status guard, raise-vs-flag) must be mapped exactly before consolidating — budgeted in the work description.
