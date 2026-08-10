# PRP: Post-Only Limit Execution Mode + Per-Deal Toggle + Partial-Fill Visibility

**Status:** ✅ IMPLEMENTED (2026-07-06, v3.27.0) — on branch
`feature/post-only-execution-mode`, awaiting review + /shipit. Nothing is
switched on; all deals default to market.
**Created:** 2026-07-06
**Author:** drafted with Claude
**Confidence:** 8/10 for one-pass implementation (achieved — full suite green,
security audit clean, 27 new tests)

---

## Context & Goal

**Problem.** Bot 39 ("RSI RUNNING (USD)") and siblings trade on a Coinbase account
whose taker fee is **1.20%** (tier "Intro 1", verified live via
`transaction_summary`). The fee-adjusted take-profit floor is calibrated from the
*entry* fee rate, so a 1.62% net target requires ~4.09% gross — which blocks
otherwise-good BB%-cross exits. The maker rate is **0.60%** (half). A prior
experiment flipping bots to plain `limit` mode was reverted because plain limit
posts at mid/current **without `post_only`** and falls back to the bid (taker) on
timeout — so it's only *best-effort* maker, not guaranteed.

**Goal.** Add a **`post_only_limit`** execution mode that *guarantees* the maker
rate (Coinbase rejects any order that would cross), with passive touch pricing and
a taker-free fallback. Make it togglable **per-deal** (market ↔ post_only_limit) at
the flick of a switch with confirmation. Surface **partial-fill** status on deals
(how Coinbase shows it): filled X of Y, resting on bid/ask, and which order
(Entry / Safety #N / Exit).

**Scope guard — build capability only.** Nothing is switched. All new config
defaults to current behavior (market). The mode is reachable only via the per-deal
toggle (and exists as a future bot-config option). **Live trading money — default
must be a no-op.**

**How leading platforms do it.** 3Commas/Pionex expose maker-only ("post-only")
exit orders and show partial fills with a fill bar. Coinbase's own UI shows
"Filled 0.42 of 1.00 (42%)" with the resting side. We mirror that.

---

## Decisions (locked with user)

1. **Per-deal override storage: dedicated nullable column** `positions.execution_override`
   (`null` = use bot/snapshot config; else `"market"` | `"post_only_limit"`). Keeps
   the frozen `strategy_config_snapshot` semantics intact.
2. **Passive pricing: join the touch** — buy at `best_bid`, sell at `best_ask`
   (still guaranteed maker via `post_only`; fastest-filling maker option).
3. **PRP first** (this doc), then execute.

---

## Background: what already exists (don't rebuild)

| Piece | Location | State |
|---|---|---|
| `post_only` flag | `backend/app/coinbase_api/order_api.py` (~L101, L110, L310) | **hardcoded `False`** in `limit_limit_gtc`/`limit_limit_gtd` — just needs to become a param |
| Execution-type read | `buy_executor.py` (~L513/517/536), `sell_executor.py` (~L913/923 `_try_limit_sell`), `signal_processor/sell_decision.py` (~L243), `services/limit_order_monitor.py` (`_check_bid_fallback`) | all read `config = position.strategy_config_snapshot or {}` |
| Partial-fill data | `models/trading.py` `PendingOrder` (~L669) | already has `status` (incl. `partially_filled`), `side`, `trade_type`, `limit_price`, `filled_base_amount`, `remaining_base_amount`, `filled_quote_amount` |
| Per-position limit orders | `position_routers/position_limit_orders_router.py` | manual limit close + PendingOrder create/cancel precedent |
| Positions schema | `schemas/position.py` (has `pending_orders_count`) + `position_routers/position_query_router.py` | extend to expose pending-order detail |
| Deals UI | `frontend/src/pages/Positions.tsx` + `components/positions/*` | toggle + partial-fill display go here |
| Confirm dialog | `useConfirm` from `contexts/ConfirmContext` | same pattern as `AccountsManagement.tsx` |
| Ticker bid/ask | `get_ticker()` → `best_bid`/`best_ask` (`coinbase_unified_client.py` L290, `base.py` L208) | source for passive price |
| Tick size | `format_quote_amount_for_product` / `product_precision.json` (used in `order_api`) | for price formatting (join-the-touch needs no tick offset) |

---

## Implementation Blueprint

### Part 1 — Post-only execution mode (backend)

**1a. Thread `post_only` through the order stack (default `False` = no-op).**
- `coinbase_api/order_api.py::create_limit_order(..., post_only: bool = False)` — set
  `"post_only": post_only` in both `limit_limit_gtc` and `limit_limit_gtd` configs
  (the 3 hardcoded `False`s). Keep the "market IOC" one (L310) as-is or wire only if it's a limit path.
- `coinbase_unified_client.py::create_limit_order(...)` (~L345) — add `post_only: bool = False`, pass through.
- `exchange_clients/coinbase_adapter.py::create_limit_order(...)` (~L198) — add param, pass through.
- `exchange_clients/base.py::create_limit_order(...)` (~L335, abstract) — add param to the interface.
- `paper_trading_client.py` + `bybit_adapter.py` + `dex_client.py` + `mt5_bridge_client.py` + `prop_guard.py` — add the param (accept + ignore where not meaningful) so the interface stays satisfied. Paper: ignore (fills instantly, treated as market — see Part 4).

**1b. Authoritative passive-price + mode resolver (one source of truth).**
Create `backend/app/trading_engine/execution_mode.py`:
```python
POST_ONLY_LIMIT = "post_only_limit"
LIMIT = "limit"
MARKET = "market"

def resolve_execution_type(position, config: dict, leg: str) -> str:
    """leg in {'base_execution_type','dca_execution_type','take_profit_order_type'}.
    Per-deal override wins; else the frozen snapshot; else 'market'."""
    override = getattr(position, "execution_override", None)
    if override in (MARKET, POST_ONLY_LIMIT):
        # exit uses take_profit_order_type semantics; entry/dca use *_execution_type.
        return override
    return config.get(leg, "market")

def passive_limit_price(side: str, ticker: dict) -> float | None:
    """JOIN THE TOUCH. BUY -> best_bid, SELL -> best_ask. None if unavailable."""
    bid = float(ticker.get("best_bid") or ticker.get("bid") or 0)
    ask = float(ticker.get("best_ask") or ticker.get("ask") or 0)
    if side.upper() == "BUY":
        return bid or None
    return ask or None
```
Unit-test this in isolation (happy/edge/failure).

**1c. Wire post_only_limit into entry (buy_executor).**
Where `base_execution_type == "limit"` / `dca_execution_type == "limit"` today set
`limit_price = current_price`: branch on `resolve_execution_type(...)`:
- `"post_only_limit"` → `limit_price = passive_limit_price("BUY", ticker)` (fetch ticker), call
  `execute_limit_buy(..., post_only=True)`. If touch price unavailable → skip this cycle (don't market-fallback silently; log).
- `"limit"` → unchanged (current_price, post_only=False).
- `"market"` → unchanged.
Thread `post_only` into `execute_limit_buy` → `create_limit_order`.

**1d. Wire post_only_limit into exit (sell_executor `_try_limit_sell` + sell_decision).**
- `_try_limit_sell`: when mode is `post_only_limit`, price = `passive_limit_price("SELL", ticker)` (best_ask), `post_only=True`. When `limit`, keep mid. Persist which mode on the PendingOrder if useful.
- `sell_decision.py` reads `take_profit_order_type` — must go through `resolve_execution_type` so a per-deal override is honored (and `_verify_mark_profit_allows_sell` gate still applies).

**1e. Tuned fallback (post_only never crosses).**
In `limit_order_monitor._check_bid_fallback` (currently: after `limit_order_timeout_seconds`, cancel+replace at **bid** = taker):
- Detect the order's mode (via `position.execution_override == post_only_limit`, or a `PendingOrder.is_post_only` flag added for clarity).
- Post-only branch: on `post_only_timeout_seconds` (default **45**), cancel + re-post at the **new touch** (`best_ask` for sell close). Track a reprice counter (`PendingOrder.reprice_count`, new nullable int col — or reuse an existing counter); after `post_only_max_reprices` (default **5**), **leave it resting** (do not cross to taker). Never fall through to the bid/taker path.
- Plain-limit branch: unchanged.
New bot-config keys (JSON, no migration): `post_only_timeout_seconds`, `post_only_max_reprices`. Defaults live in one constants module.

### Part 2 — Per-deal toggle (dedicated column + endpoint + UI)

**2a. Migration `backend/migrations/099_add_position_execution_override.py`** (pattern: migration 098):
```python
from migrations.db_utils import get_migration_connection, safe_add_column
def run():
    conn = get_migration_connection()
    safe_add_column(conn, "positions", "execution_override VARCHAR(32) DEFAULT NULL")
    # optional companions for the monitor:
    safe_add_column(conn, "pending_orders", "is_post_only BOOLEAN DEFAULT FALSE")
    safe_add_column(conn, "pending_orders", "reprice_count INTEGER DEFAULT 0")
```
Mirror in **`models/trading.py`** (`Position.execution_override`, `PendingOrder.is_post_only`,
`PendingOrder.reprice_count`), **`setup.py`** raw-SQL create, and confirm
`database.py` `create_all` picks them up. No FK, so `test_fk_delete_policies.py`
is unaffected; still run the introspection guards.

**2b. Endpoint** `POST /api/positions/{id}/execution-mode` in `position_query_router.py`
(or a new `position_execution_router.py`), body `{mode: "market"|"post_only_limit"}`:
- Auth `get_current_user`; **scope by account/user** — resolve the position via the
  same accessible-accounts filter used elsewhere; 404 if not owned. (multi-user isolation — MUST test cross-account + cross-user rejection.)
- Set `position.execution_override = mode`.
- If a live pending order exists (`position.limit_close_order_id` or a `PendingOrder`
  with status `pending`/`partially_filled`): **cancel it** (reuse the cancel path in
  `position_limit_orders_router.py`) so the next monitor cycle re-places in the new mode.
  A partially-filled exit: cancel remainder; the filled portion stays realized.
- Return the updated mode + any cancellation result.

**2c. Frontend toggle** in `pages/Positions.tsx` (per open deal row) or a small
`components/positions/ExecutionModeToggle.tsx`:
- A switch showing current mode (Market / Post-Only). On change → `useConfirm({title, message, variant})`
  → on confirm call `positionApi.setExecutionMode(id, mode)` → refetch.
- Copy: "Switch this deal to Post-Only (maker, ~0.60%)? Any resting order will be re-placed passively." / "Switch back to Market (taker, immediate fill)?"

### Part 3 — Partial-fill visibility (surface existing PendingOrder data)

**3a. API.** Extend `schemas/position.py` (already has `pending_orders_count`) with a
`pending_orders: list[PendingOrderSummary]` (or a nested object on the open deal),
populated in `position_query_router.py`. `PendingOrderSummary`:
`{trade_type_label, side, resting_side, status, limit_price, filled_base, remaining_base, fill_pct}` where:
- `trade_type_label`: `initial`→"Entry", `safety_order_N`→"Safety #N", `sell`→"Exit".
- `resting_side`: `BUY`→"bid", `SELL`→"ask".
- `fill_pct`: `filled_base_amount / (filled_base_amount + remaining_base_amount)` guarded for 0.
Keep this mapping in one helper (reused by tests).

**3b. Frontend.** In the deal row / an existing positions sub-component, when a
pending order exists render a compact line + fill bar:
`Exit · resting on ask @ 0.13240 · filled 0.42 of 1.00 (42%)`. Use `partially_filled`
status to show the bar; `pending` shows "resting, 0 filled".

---

## Files created / modified

**Created:** `backend/app/trading_engine/execution_mode.py`,
`backend/migrations/099_add_position_execution_override.py`,
`backend/tests/trading_engine/test_execution_mode.py`,
`backend/tests/routers/test_position_execution_mode.py` (incl. multi-user isolation),
`frontend/src/components/positions/ExecutionModeToggle.tsx`.

**Modified:** `coinbase_api/order_api.py`, `coinbase_unified_client.py`,
`exchange_clients/{coinbase_adapter,base,paper_trading_client,bybit_adapter,dex_client,mt5_bridge_client,prop_guard}.py`,
`trading_engine/{buy_executor,sell_executor}.py`, `trading_engine/signal_processor/sell_decision.py`,
`services/limit_order_monitor.py`, `models/trading.py`, `setup.py`,
`schemas/position.py`, `position_routers/position_query_router.py`,
`frontend/src/pages/Positions.tsx`, `frontend/src/services/api.ts`,
`docs/symbol_registry.json` (regen), `docs/architecture/*.json`, `CHANGELOG.md`.

---

## Validation Gates

```bash
# Backend lint + unit + integration
backend/venv/bin/python3 -m flake8 --max-line-length=120 \
  app/trading_engine/execution_mode.py app/coinbase_api/order_api.py \
  app/trading_engine/buy_executor.py app/trading_engine/sell_executor.py \
  app/services/limit_order_monitor.py app/position_routers/position_query_router.py
backend/venv/bin/python3 -m pytest tests/trading_engine/test_execution_mode.py \
  tests/routers/test_position_execution_mode.py -v
# Import validation
backend/venv/bin/python3 -c "from app.trading_engine.execution_mode import resolve_execution_type, passive_limit_price"
# Symbol registry honesty
backend/venv/bin/python3 scripts/symbol_registry.py --write && \
  backend/venv/bin/python3 -m pytest tests/test_symbol_registry.py -q
# Frontend
cd frontend && npx tsc --noEmit && npx eslint src/components/positions/ExecutionModeToggle.tsx src/pages/Positions.tsx
# Migration idempotency (dev SQLite): run twice, second is a no-op
backend/venv/bin/python3 update.py --yes && backend/venv/bin/python3 update.py --yes
# Full suite (must stay green, zero warnings)
backend/venv/bin/python3 -m pytest tests/ --ignore=tests/test_gui_setup.py -q
```

Proactive agents after implementation: **multiuser-security** (the new endpoint +
any position query), **regression-check** (execution-path changes), **test-auditor**,
**validation-gates**.

## Test matrix (TDD — write first)
- `resolve_execution_type`: override wins / null falls back to snapshot / snapshot missing → market.
- `passive_limit_price`: BUY→bid, SELL→ask, missing bid/ask → None.
- order_api: `post_only=True` sets `limit_limit_gtc.post_only=true`; default stays false.
- endpoint: happy toggle both directions; **cross-account position → 404**; **cross-user → 404**; toggle with a live pending order cancels it; partially-filled exit keeps filled portion.
- fallback: post-only reprices at new touch, stops after max, never crosses; plain limit unchanged.
- partial-fill mapping: trade_type→label, side→resting_side, fill_pct guarded at 0.

## Commercialization Check
- [x] Multi-user: endpoint account/user-scoped; all queries filter by account_id/ownership.
- [x] Credentials: unchanged (uses existing per-account client).
- [x] Would users pay: maker-fee guarantee + per-deal control + fill transparency are premium-tier differentiators.

## Rollback Plan
- Backup before migrating: `pg_dump -Fc` on Fedora inside `zenith-box`; dev: `cp backend/trading.db backend/trading.db.bak.$(date +%s)`.
- The column is additive + nullable and every code path defaults to `market` when
  `execution_override IS NULL`, so shipping is a no-op until a deal is toggled.
- Revert: drop the toggle UI + endpoint; leave the (harmless, nullable) column, or
  `ALTER TABLE positions DROP COLUMN execution_override`. Re-tag prior version, redeploy `--backend`.
- Emergency: set every open position's `execution_override = 'market'` (single UPDATE) to force all deals back to taker/immediate.

## Out of scope (future)
- Exposing `post_only_limit` as a **bot-level** config default in the bot editor UI (the value is already honored if present; this PRP only adds the per-deal path + capability).
- Auto-tuning `post_only_timeout_seconds` from volatility.
- Non-Coinbase exchanges' post-only semantics (params accepted, behavior Coinbase-verified only).
