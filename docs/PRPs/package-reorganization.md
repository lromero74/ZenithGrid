# PRP: Package Reorganization & Import-Graph Cleanup

## Context & Goal

The 2026-07-10 sweep found the codebase's layering is clean (0 hard circular imports, 0 upward violations across 359 modules) but its *packaging* has fallen behind its growth: `backend/app/services/` is a flat 91-file directory, `backend/app/` root holds 31 loose modules mixing bootstrap with domain logic, and the account routers never got the sub-package treatment `bot_routers/`/`position_routers/`/`auth_routers/` received. Separately, five deferred-import cycles exist — one spanning 18 modules on the hot trading path — held together only by function-local imports.

Covers sweep findings: **#6, #7, #10, #11, #19, #20, #22**.

**Zero behavior change. Zero re-export shims** (CLAUDE.md: when a module moves, every consumer updates and the old path dies). This is almost entirely `git mv` + import rewrites + test patch-target updates.

## Why this is riskier than it looks (read before starting)

- Moving a module changes every `patch("app.old.path.X")` in tests — grep each moved module's dotted path across `tests/` AND `app/` (f-strings, log strings, dynamic imports) before and after.
- `update.py`/`setup.py`/`deployment/*`/`scripts/*`/`backend/migrations/*` may reference dotted paths outside `app/` — grep the whole repo, not just `backend/app`.
- `docs/architecture/backend.json` and `docs/symbol_registry.json` encode paths — regenerate both.
- Alembic-less migrations don't care, but **`app.models` import paths are string-referenced in SQLAlchemy relationships** in places — grep `"app.models` in strings.
- Do NOT move `app/models*`, `app/database.py`, `app/config.py`, `app/main.py` — foundational, highest fan-in (157/102/31/– imports), no benefit.

## Work Items

### A. Sub-package `backend/app/services/` (HIGH — 91 files → ~6 domains + core)

Move by name-cluster (verify each file's actual content before assigning — a couple will surprise):

| New package | Files (from audit; re-verify with `ls`) |
|---|---|
| `services/monitors/` | the 13 `*_monitor.py`: auto_buy, ban, debt_ceiling, delisted_pair, order_reconciliation, perps, prop_guard, rebalance, safety_order, speculative_calibration, limit_order (+ their private helper modules like `limit_order_snapshot` if created by the size PRP) |
| `services/reports/` | `report_*.py` (~10) — merge with the existing `report_generator_service/` package: make `services/reports/` the home and move `report_generator_service/` under it (or vice-versa; pick ONE, no half-migration) |
| `services/account/` | `account_*.py` (~9): access, cache, purge, responses, sharing_service, snapshot_service, value..., etc. |
| `services/rebalance/` | `rebalance_*.py` + `rebalancer_gates.py` (~5) — note `rebalance_monitor.py` could live here OR in monitors/; put ALL rebalance files together (cohesion beats the monitors naming rule) |
| `services/speculative/` | `speculative_*.py` (~6) |
| `services/chat/` | `chat_*.py`, `game_*.py` (~4) |
| `services/` (stays) | everything else (~40 — acceptable; re-evaluate later) |

Mechanics per package: `git mv`, then a scripted repo-wide import rewrite (`from app.services.rebalance_monitor import` → `from app.services.rebalance.rebalance_monitor import`), then pyflakes + full suite. **One commit per package** so each is independently revertible. Keep module names unchanged inside the new packages (only the package path changes) to keep the rewrite mechanical.

### B. De-clutter `backend/app/` root (HIGH — 31 → ~15 modules)

Relocate domain modules into their matching packages (verify each move target makes sense by reading the module header first):

| Move | To |
|---|---|
| `multi_bot_monitor.py`, `scheduler.py`, `trading_engine_v2.py` | `app/monitor/` (multi_bot_monitor joins its own mixins) / `app/trading_engine/` for trading_engine_v2 |
| `conditions.py`, `phase_conditions.py`, `indicator_calculator.py`, `indicators.py` | `app/indicators/` (watch for name collision: `app/indicators.py` vs existing `app/indicators/` package — if BOTH exist today, that's its own bug; resolve by merging into the package) |
| `coinbase_unified_client.py`, `trading_client.py` | `app/exchange_clients/` |
| `cleanup_jobs.py`, `ai_service.py`, `order_validation.py` | `app/services/` (cleanup_jobs: consider splitting by domain per the import-audit's god-importer note — 19 imports — but only if the split is obvious; otherwise just move) |

Keep at root: `main.py`, `config.py`, `database.py`, `constants.py`, `models/`, `paths.py`, `exceptions.py`, `event_bus.py`, `registry.py`, `performance_metrics.py`, `product_precision.py`, `currency_utils.py`, `licensing.py`, `encryption.py` (cross-cutting utils are fine at root; a future `app/utils/` consolidation is out of scope).

**High-caution moves**: `multi_bot_monitor.py` (module-level `_active_monitor_instance` + `clear_monitor_exchange_cache` imported elsewhere; heavy test patching) and `trading_client.py` (imported by every executor). Do these two LAST, each as its own commit.

### C. `accounts_routers/` sub-package (MEDIUM — finding #19)

Move `routers/accounts_query_router.py`, `accounts_mutation_router.py`, `account_router.py`, `account_value_router.py`, `account_sharing_router.py` into `app/accounts_routers/` with an aggregator, exactly mirroring `bot_routers/`. Update `main.py` registration. (Optional, same pattern, finding #22: `news_router.py` + `news_metrics_router.py` + `news_tts_router.py` → `news_routers/` — include only if C goes smoothly.)

### D. Deferred-cycle reduction (MEDIUM — findings #10, #11)

**Do not attempt to fully break the 18-module trading-loop cycle in this PRP** — that needs its own design work. Scope here:
1. **Document every cycle-closing local import** with a standard comment (`# local import: breaks cycle with app.monitor.* — do NOT lift to top-level`) at each site the audit listed: `monitor/bull_flag_processor.py:303`, `services/pending_order_cancel.py:292`, `services/bot_lifecycle.py:49,130,142`, `services/delisted_pair_monitor.py:501,599,614`, `exchange_clients/paper_trading_client.py:619`, `multi_bot_monitor.py:196` (re-locate line numbers after moves).
2. **Add a CI guard**: a test (`backend/tests/test_import_graph.py`) that ASTs `app/`, asserts 0 top-level cycles and 0 upward layering violations, and pins the current deferred-cycle SCC membership so *growth* of the tangle fails the test. Reuse the audit script's logic (Tarjan SCC over top-level imports).
3. **Break the two small cycles** where the fix is mechanical: `grid_trading_service ↔ ai_grid_optimizer` (extract shared primitives to `services/grid_rebalance_ops.py` or invert one call to a callback — read both call sites at `grid_trading_service.py:738` / `ai_grid_optimizer.py:322` first) and `auth_routers/rate_limit_backend ↔ rate_limiters` (extract the shared type/enum to a leaf module).
4. Leave alone (working as designed): `ai_providers.base ↔ providers` factory, `database ↔ seeds` bootstrap.

## Sequencing (one dev branch, ~10 commits)

1. D2 (import-graph CI guard FIRST — it then protects every subsequent move)
2. A, one commit per services sub-package (monitors → reports → account → rebalance → speculative → chat)
3. B, low-risk moves first; `multi_bot_monitor.py` and `trading_client.py` last, each solo
4. C (accounts_routers)
5. D1 + D3 (cycle comments + two small cycle breaks)

Full suite green after EVERY commit. Run `architecture-sync` at the end (backend.json will change substantially).

## Validation Gates

```bash
cd backend
./venv/bin/python3 -m pytest tests/ -q                                   # zero failures/warnings, every commit
./venv/bin/python3 -m pytest tests/test_import_graph.py -q               # new guard
./venv/bin/python3 -m flake8 --max-line-length=120 app/ tests/
grep -rn "app\.services\.\(rebalance_monitor\|account_access\|...\)" app/ tests/ ../scripts ../deployment update.py setup.py  # no stale dotted paths (per moved module)
./venv/bin/python3 ../scripts/symbol_registry.py --write                 # snapshot regenerated
ls backend/app/*.py | wc -l                                              # root ≤ ~16 files
```
Prod smoke after deploy: `/api/health`, monitor loop running (`journalctl` shows bot cycles), one paper-bot force-run.

## Commercialization Check
- [x] Multi-user: no query/scoping changes.
- [x] Credentials: no handling changes (files move, contents don't).
- [ ] Monetizable: no — developer velocity.

## Rollback Plan
No schema changes. Each move is an isolated commit — revert individually. Because this touches import paths broadly, deploy at a quiet time and keep the previous tag ready using the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

## Quality Score: 7/10
The moves are mechanical and the CI guard de-risks the future, but this PRP touches more files than any other (100+ import-rewrite sites) and the audit's file-to-package assignments need per-file verification at implementation time. The 18-module cycle is deliberately only contained, not solved — a follow-up PRP should redesign `exchange_service`/`bot_lifecycle`/`pending_order_cancel` boundaries.
