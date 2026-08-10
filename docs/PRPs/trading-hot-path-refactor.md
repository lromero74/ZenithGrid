# PRP: Trading Hot-Path Structural Refactor (zero behavior change)

## Context & Goal

The 2026-07-09 code-quality sweep (shipped as v3.33.29) flagged the remaining structural debt it deliberately did NOT fix, because it touches the trading hot path and deserves its own isolated release:

| Target | Size | Limit | Risk |
|---|---|---|---|
| `backend/app/multi_bot_monitor.py` | 1332 lines | ~1200/file | Core monitor loop for ALL bots |
| `backend/app/trading_engine/sell_executor.py` | 1238 lines | ~1200/file | Long-close order execution |
| `app/monitor/bull_flag_processor.py::process_bull_flag_bot` | 380 lines | ~50/function | Full bull-flag bot cycle |
| `app/services/expense_service.py::compute_expense_coverage` | 297 lines | ~50/function | Financial waterfall calc |
| `app/position_routers/panic_sell_router.py::_execute_panic_sell` | 291 lines | ~50/function | Emergency liquidation |
| `app/trading_engine/signal_processor/buy_decision.py::_execute_buy_trade` | 278 lines | ~50/function | Buy execution decision |

**Goal**: bring both files under the 1200-line limit and decompose the four god functions into named single-responsibility steps — with **provably zero behavior change**. No new features, no API changes, no DB changes, no logic edits. This is a pure move/extract refactor.

**Who benefits**: internal only (maintainability, reviewability, blast-radius reduction for future fixes). The audit called this "the larger structural risk since it's concentrated exactly where financial correctness matters most."

**Hard rule**: every extraction is a *verbatim move* of existing statements into a named helper/module. If, while extracting, a bug is discovered, do NOT fix it silently in this PRP's branch — note it, keep behavior identical, and fix it in a separate follow-up commit/release.

## Prior Art / Precedent (follow these patterns)

1. **`sell_executor_short.py` extraction** — the model for the file splits. Short-sell functions were extracted from `sell_executor.py` into a sibling module with a one-way import (`sell_executor_short` imports from `sell_executor`, never the reverse). Its module docstring documents the extraction. Do exactly this again.
2. **`app/monitor/` package** — `pair_processor.py`, `bull_flag_processor.py`, `batch_analyzer.py`, `pair_filters.py` were all previously extracted from `multi_bot_monitor.py`. Their convention: **module-level async functions taking `monitor` as the first argument** (e.g. `pair_processor._analyze_signal(monitor, db, bot, ...)`), NOT new classes. New extractions from `MultiBotMonitor` must follow this same shape.
3. **No re-export shims** (CLAUDE.md "Do the Right Thing", enforced again in v3.33.29): when a symbol moves, update every consumer and delete it at the old location. Tests import internals directly — their import lines and `patch()` targets must be updated to the new module paths, while assertions stay untouched.
4. **Phase comments already mark the seams.** `_execute_panic_sell` has explicit `── Phase 1..4 ──` banners; `process_bull_flag_bot` has `# Step 1..5` comments. The decomposition boundaries are already drawn — extract along them.

## Implementation Blueprint

Work in **four independent commits on one dev branch** (`refactor/trading-hot-path`), in this order (lowest risk → highest), running the full test suite after each:

### Commit 1 — `expense_service.compute_expense_coverage` (297 → orchestrator + 4 helpers)

Pure function, no I/O, excellent existing coverage in `tests/services/test_expense_service.py`. Safest start.

In-place decomposition (same module, private helpers above the orchestrator):
- `_normalize_coverage_entries(items, period, income_after_tax) -> list[dict]` — the "Normalise and sort all items" pass that builds `all_entries` (expense amount-mode/percent resolution + savings placeholders).
- `_apply_savings_target_entry(entry, state) -> dict` — the savings-target branch of the waterfall loop (calls the existing `_build_savings_target_entry`).
- `_apply_expense_entry(entry, state) -> dict` — the expense branch (income consumption, partial coverage math).
- `_summarize_coverage(state, ...) -> Dict[str, Any]` — the final totals/summary dict assembly.

Thread the waterfall's mutable running values (`current_income`, `dynamic_balance`, earmarks, gap flags) through an explicit small `dict` or dataclass `_WaterfallState` local to the module. The orchestrator becomes: normalize → loop entries dispatching to the two `_apply_*` helpers → summarize.

**Behavior lock**: `tests/services/test_expense_service.py` must pass unmodified (it calls only the public function). Do not change any rounding, ordering, or key names in the returned dict.

### Commit 2 — `panic_sell_router._execute_panic_sell` (291 → orchestrator + 4 phase helpers)

Extract along the existing phase banners into private module functions (same file — the file itself is only 530 lines):
- `_phase_stop_bots(db, task_id, account_id, errors) -> int` (Phase 1, returns `bots_stopped`; includes the `cancel_pending_for_bots` call)
- `_phase_disable_automation(db, task_id, account_id, flags..., errors)` (Phase 2: rebalancers, auto-buy, zero-min-balances)
- `_phase_close_positions(db, task_id, account_id, action, errors) -> tuple` (Phase 3: cancel-or-sell loop; keep the `force_market=True` call and its comment verbatim)
- `_phase_trigger_conversion(db, task_id, account_id, target_currency, user_id, errors)` (Phase 4)

`_execute_panic_sell` keeps: `set_subsystem("panic_sell")`, the `errors` list, phase sequencing, and the final `_update_task(... complete ...)`. Pass `errors` in and mutate it (matches current accumulate-and-continue semantics).

**Behavior lock**: `tests/routers/test_panic_sell_router.py` passes; any `patch()` targets inside the module keep working because helpers stay in the same module namespace.

### Commit 3 — `sell_executor.py` split (1238 → ~640) + `_execute_buy_trade` + `process_bull_flag_bot`

**3a. File split** — create two new sibling modules (mirroring `sell_executor_short.py`):

- **`app/trading_engine/sell_executor_limit.py`** (~260 lines): move `execute_limit_sell`, `_try_limit_sell`, `_validate_market_fallback`. Imports FROM `sell_executor` (one-way).
- **`app/trading_engine/sell_bookkeeping.py`** (~420 lines): move `_create_sell_trade_record`, `_post_sell_operations`, `_close_sell_position_as_dust`, `_handle_unconfirmed_close`. This is the post-trade persistence/notification layer; `sell_executor` and `sell_executor_limit` import from it. **Dependency direction: `sell_bookkeeping` must not import from `sell_executor`** — if a moved function needs something still in `sell_executor` (e.g. a constant), move that symbol into `sell_bookkeeping` (or a shared spot) and update importers.
- `sell_executor.py` keeps the market-close path: `execute_sell`, `_prepare_market_sell_amount`, `_submit_sell_market_order`, `_reconcile_sell_fill`, `_resolve_real_close_amount`, `clamp_sell_base_amount`, `sell_fill_is_complete`, `SELL_BALANCE_HAIRCUT`.

External consumers to update (verified complete list as of v3.33.29):
- `app/trading_engine_v2.py:184` → `sell_executor_limit.execute_limit_sell`
- `app/trading_engine/sell_executor_short.py` — imports `sell_fill_is_complete` (stays in `sell_executor`, no change) but check whether the internal `_try_limit_sell`/market-fallback comments reference moved names; also `execute_sell` internal calls to moved bookkeeping functions get new imports.
- `app/routers/trading_router.py:112` (`clamp_sell_base_amount`) — stays, no change.
- `app/services/rebalance_monitor.py:32` (`SELL_BALANCE_HAIRCUT`) — stays, no change.
- `tests/trading_engine/test_sell_executor.py` — update the header import block (`execute_limit_sell`, `_close_sell_position_as_dust` move) and every `patch("app.trading_engine.sell_executor.X")` whose `X` moved; the autouse `_patch_externals` fixture must also patch the same externals (`broadcast_backend`, `log_order_to_history`, `shutdown_manager`, `get_base_precision`) in the two NEW module namespaces, exactly as it already does for `sell_executor_short`. Consider splitting the limit/bookkeeping test classes into `test_sell_executor_limit.py` / `test_sell_bookkeeping.py` mirroring the source split.

**3b. `buy_decision._execute_buy_trade` (278)** — in-place decomposition into validate → compute → execute → persist:
- Read the function first and cut along its existing comment banners (it already has distinct sections for preflight/blacklist/sizing/execution/logging).
- Expected shape: `_validate_buy_preconditions(...)`, `_compute_buy_amounts(...)` (sizing/multiplier/quote-override), `_place_and_book_buy(...)` (the `execute_buy`/`execute_limit_buy` dispatch), `_record_buy_outcome(...)` (signal/log/websocket bookkeeping). Keep all early-return/exception semantics identical — each helper returns the same values the inline block produced, and the orchestrator preserves the exact ordering of DB commits vs. exchange calls (this ordering is cancel-safety-critical; see the v3.33.28 money tests).

**3c. `bull_flag_processor.process_bull_flag_bot` (380)** — extract along the existing `# Step 1..5` comments into module-level helpers taking `(monitor, db, bot, ...)`:
- `_get_bot_open_positions` (Step 1), `_check_trailing_stops` (Step 2), `_can_open_new_positions` (Step 3), `_scan_bull_flag_opportunities` (Step 4), `_enter_bull_flag_positions` (Step 5 — uses existing `_execute_bull_flag_exit`/`_resolve_entry_usd_amount` siblings).
- `tests/monitor/test_bull_flag_processor.py` patch targets stay valid (same module).

### Commit 4 — `multi_bot_monitor.py` split (1332 → ~650)

Follow the established `app/monitor/` extraction pattern (module functions taking `monitor`):

- **`app/monitor/candle_cache.py`** (~150 lines): move `get_candles_cached`, `_cached_candles_if_fresh`, `_fetch_candles` as `async def get_candles_cached(monitor, ...)` etc. Callers inside `process_bot`/`pair_processor` update to `candle_cache.get_candles_cached(monitor, ...)`. **Check `tests/test_multi_bot_monitor.py` and `tests/monitor/*` for patch targets / direct method calls on these three names and update them.** If external code calls `monitor.get_candles_cached(...)` as a method (grep first!), update those call sites too — do not leave a delegating method behind.
- **`app/monitor/scannable_pairs.py`** (~220 lines): move `_resolve_scannable_pairs` (158) and `_slice_new_entry_pairs` (48) the same way. These read monitor caches and bot config; pure move.
- **`app/monitor/bot_runner.py`** (~340 lines): move `process_bot` (193), `_process_single_bot` (67), `log_ai_decision` (54), `execute_trading_logic` (10). `monitor_loop` calls become `bot_runner.process_bot(monitor, ...)`.
- **`monitor_loop` (253) decomposed in place** into private methods on `MultiBotMonitor` (it is genuinely stateful loop control): `_collect_due_bots`, `_dispatch_bot_wave`, `_await_wave_results`, `_handle_loop_error` — cut along its existing structure after reading it. Keep the `asyncio.CancelledError` shutdown path byte-identical.
- `MultiBotMonitor` retains: `__init__`, `cleanup_caches`, `get_exchange_for_bot`, `exchange` property, `get_active_bots`, the decomposed `monitor_loop`, `start`, `start_async`, `stop`, `get_status`, plus `clear_monitor_exchange_cache`.

**Consumers**: grep for `multi_bot_monitor import` and `monitor.process_bot` / `.get_candles_cached` / `._resolve_scannable_pairs` across `app/` and `tests/` before moving; `main.py`, `scheduler.py`, `bot_control_router.py` are likely touchpoints. `tests/test_multi_bot_monitor.py` will need import/patch-path updates only.

### Files created / modified (summary)

**New**: `app/trading_engine/sell_executor_limit.py`, `app/trading_engine/sell_bookkeeping.py`, `app/monitor/candle_cache.py`, `app/monitor/scannable_pairs.py`, `app/monitor/bot_runner.py` (+ optional split test files).
**Modified**: the six target files, `app/trading_engine_v2.py`, any `monitor.*` call sites found by grep, affected test files (imports/patch targets only), `docs/symbol_registry.json` (regenerate), `docs/architecture/backend.json` (architecture-sync), `CHANGELOG.md`.
**Database**: none. **Migrations**: none. **setup.py**: no change.

## Validation Gates

After EVERY commit (not just at the end):

```bash
cd /Users/louis/temp/ZenithGrid/backend

# 1. Lint
./venv/bin/python3 -m flake8 --max-line-length=120 app/ tests/

# 2. Import sanity for every new module
./venv/bin/python3 -c "
from app.trading_engine import sell_executor, sell_executor_limit, sell_bookkeeping
from app.monitor import candle_cache, scannable_pairs, bot_runner
import app.multi_bot_monitor"

# 3. FULL suite — zero failures AND zero warnings (CLAUDE.md rule)
./venv/bin/python3 -m pytest tests/ -q

# 4. Money tests explicitly (cancel-safety must survive the moves)
./venv/bin/python3 -m pytest tests/trading_engine/ tests/monitor/ tests/test_multi_bot_monitor.py \
  tests/routers/test_panic_sell_router.py tests/services/test_expense_service.py -q

# 5. Size/duplication checks
wc -l app/multi_bot_monitor.py app/trading_engine/sell_executor.py   # both must be < 1200
./venv/bin/python3 ../scripts/symbol_registry.py --duplicates          # no new dupes
./venv/bin/python3 ../scripts/symbol_registry.py --write               # refresh snapshot

# 6. Behavior-diff guard: the git diff for each commit must show only moves/extractions.
git diff HEAD~1 --stat && git diff HEAD~1   # review: no logic-line edits beyond plumbing
```

Additionally run the `regression-check` agent on the branch before `/shipit` (it exists precisely to flag deleted logic and changed contracts), and `validation-gates` after each commit.

## Commercialization Check
- [x] Works for multiple users — no user-facing or tenant-scoping change (pure refactor; account-scoping code moves verbatim).
- [x] Credentials stored securely — untouched.
- [ ] Would users pay for this? — Not directly; it de-risks every future paid feature in the trading engine.

## Rollback Plan

- No schema changes → no DB backup needed (still cheap insurance on prod deploys; follow the Fedora migration safeguards in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md) if a later release adds one).
- Each commit is independently revertible: `git revert <sha>` restores the previous structure wholesale because nothing else lands in between.
- If prod misbehaves after deploy: redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md) — the standard tag-rollback path.
- Ship as a single patch release (v3.33.30) only after all four commits are green; do NOT deploy intermediate commits.

## Sequencing & Rules Recap

1. Branch `refactor/trading-hot-path` off latest `main`; sync first (`git fetch && git pull --ff-only`).
2. One commit per target group (expense → panic-sell → sell/buy/bull-flag → monitor), full suite green after each.
3. Verbatim moves only; bugs found along the way get noted, not fixed here.
4. No re-export shims; every consumer and test patch-target updated to the new home.
5. `/shipit` at the end: architecture-sync, CHANGELOG (all user-invisible → "Changed: internal restructuring of the trading engine and bot monitor for maintainability; no behavior change"), tag v3.33.30, deploy `--backend`.

## Quality Score: 8/10

All six targets were AST-mapped (exact line ranges above), every external consumer of moved `sell_executor` symbols was grepped and enumerated, the extraction seams already exist as phase/step comments, and strong test suites lock behavior for all four god functions. The two uncertainty points keeping this from 9–10: (a) `monitor_loop` and `_execute_buy_trade` internals were not read line-by-line during PRP research — their in-place decomposition cut-points must be confirmed by reading them at implementation time; (b) test files patch executor/monitor internals extensively, so the patch-target migration is the most likely source of a first-pass test failure (mechanical to fix, but fiddly).
