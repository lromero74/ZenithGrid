# Bug Sweep Report — Latent / Assumed-Working Issues

**Date:** 2026-07-08  
**Baseline:** `v3.33.0` (`main` @ `9d2011aa`)  
**Scope:** Independent audit of issues that look correct by design or were assumed fixed, but are incomplete, inconsistent, or unsafe under real usage. Focus on post–wide-sweep surface area (v3.31.8 → v3.33.0) plus long-lived control paths (stop/cancel/panic/reset).  
**Method:** Manual code review against `account_purge` single-source-of-truth rules, trading-engine sell paths, recent feature diffs, and multi-user isolation.

**Prior sweeps today (already fixed or addressed):**
- `docs/bug-sweep-2026-07-08.md` (blacklist / delist) → fixed in v3.31.4
- `docs/bug-sweep-2026-07-08-wide.md` (grace SO, categories, etc.) → fixed in v3.31.8

This report does **not** re-list those fixed items.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| High | 3 | Reset Trade History incomplete; live exchange orders orphaned; panic-sell double-sell race |
| Medium | 5 | Market-sell clamp/response; bidirectional reserved not cleared; stop/cancel leave resting orders; seasonality cross-user default; dust threshold drift |
| Low | 5 | Dynamic allocation no-op; price 0.0; short limit close TODO; security headers on 500; CHANGELOG lag |
| Process | 1 | 14 tagged releases missing from CHANGELOG |

---

## High

### BUG-1 — Reset Trade History reimplements purge and is incomplete
**Files:**  
- `backend/app/routers/accounts_mutation_router.py` (`reset_trade_history`, ~790–970)  
- `backend/app/services/account_purge.py` (authoritative purge — **not used**)

**What was assumed:**  
`account_purge.py` is documented as the single source of truth for wiping an account’s trading history (“any reset/purge — CLI, endpoint, or test — goes through `purge_account_history`”). v3.33.0 shipped a polished UI + MFA endpoint that looks complete.

**What is actually wrong:**  
The endpoint **duplicates** purge logic and diverges:

| Concern | `purge_account_history` | `reset_trade_history` |
|---------|-------------------------|------------------------|
| Zero `reserved_btc_balance` / `reserved_usd_balance` | Yes | **No** |
| Zero `reserved_usd_for_longs` / `reserved_btc_for_shorts` | **No** (also missing) | **No** |
| `OrderHistory` by bot **or** position | Yes | bot_id only |
| `AIOpinionLog` by account / bot / position | Yes | account_id only |
| Deactivate bots / clear runtime stats | No | Yes (intentional extra) |
| Cancel live exchange orders | No (CLI docs say liquidate first) | No — and UI implies a clean slate |

**Impact:** After reset, portfolio “reserved by bots” can still subtract capital from free balance (`portfolio_service` sums bot reserved fields). Bidirectional bots keep long/short reservations. Residual order-history / AI-log rows can remain. Tests pass because they never assert reserved balances or exchange cancel.

**Fix direction:** Route the endpoint through `purge_account_history` (or a shared core that both call), extend the core to zero **all** reservation fields, then apply bot deactivation / stat reset as a deliberate second step. Align tests with the authoritative helper.

---

### BUG-2 — Reset / cancel paths orphan live exchange orders
**Files:**  
- `accounts_mutation_router.py` reset path (deletes `PendingOrder` rows only)  
- `bot_control_router.py` `stop_bot` / `cancel_all_positions`  
- `position_routers/panic_sell_router.py` cancel branch  
- Contrast: `automation/__init__.py` `cancel_open_orders` **does** call `exchange.cancel_order`

**What was assumed:** Stopping bots, cancelling deals, or resetting history leaves the account and exchange aligned.

**What is actually wrong:**
1. **Reset** deletes DB `pending_orders` without cancelling Coinbase (or other) resting orders. Limit / post-only entry & exit orders keep working on the exchange.
2. **`stop_bot`** only flips `is_active=False` — no cancel of pending limits.
3. **`cancel_all_positions` / panic cancel** mark positions `cancelled` in DB without selling **and** without cancelling resting exchange orders. UI correctly says “without selling” for cancel-all, but does not warn about live maker orders.

**Impact:** After reset or stop, capital can still be committed on the exchange; fills become “missing orders” noise in `order_reconciliation_monitor` and can leave untracked inventory. Especially dangerous for post-only bots (v3.27+).

**Fix direction:** Before deleting or marking cancelled: list pending orders for the account/bot, best-effort `cancel_order` on the exchange, then update DB. Optionally hard-block reset while open positions or pending exchange orders exist (force panic-sell / cancel-orders first).

---

### BUG-3 — Panic “Sell All at Market” can race a resting limit close (double-sell)
**File:** `backend/app/position_routers/panic_sell_router.py` ~414–419  

```python
if position.closing_via_limit:
    position.closing_via_limit = False
    position.limit_close_order_id = None
# ... then force_market sell
```

**What was assumed:** Clearing the DB flags is enough so `execute_sell` won’t early-return on `closing_via_limit`.

**What is actually wrong:** The **exchange** limit/post-only close is never cancelled. Panic then places a market sell. If the resting limit fills (or partially fills) in the same window, the wallet can be short, market sell fails or oversells, and fills desync from the position.

**Impact:** Real-money risk on any position mid limit-close or post-only exit.

**Fix direction:** Capture `limit_close_order_id`, cancel on exchange (best-effort with verification), then clear flags and market-sell; re-read available balance (same clamp as `sell_executor._resolve_real_close_amount`).

---

## Medium

### BUG-4 — Market sell clamps size but reports the unclamped request
**File:** `backend/app/routers/trading_router.py` ~108–165  

Clamps with `sell_size = min(request.size, coinbase_available)` but response returns `"size": request.size`. Also:
- No `force_fresh=True` (60s balance cache) — the fix in v3.32.3 can still read stale available.
- No `SELL_BALANCE_HAIRCUT` (0.999) used by `sell_executor.clamp_sell_base_amount`.

**Impact:** UI/API lies about size sold; intermittent INSUFFICIENT_FUND when cache is stale or hold rounding bites.

**Fix:** Return `sell_size`; use `get_balance(..., force_fresh=True)`; apply the same haircut helper as sell_executor.

---

### BUG-5 — Bidirectional reserved capital not cleared by purge (or reset)
**Files:** `account_purge.py`, reset endpoint  

Purge zeros only `reserved_btc_balance` / `reserved_usd_balance`. Bidirectional fields `reserved_usd_for_longs` / `reserved_btc_for_shorts` remain. Reset zeros none of them.

**Impact:** After a “clean slate,” bidirectional bots still believe capital is reserved; free balance / budget math stays wrong until manual bot edit.

**Fix:** Zero all four reservation fields (and any other bot runtime capital fields) in the authoritative purge path.

---

### BUG-6 — Seasonality enable defaults to all users’ bots
**File:** `backend/app/routers/seasonality_router.py` ~138–153  

`scope` query defaults to `"all"`. Any user with `settings:write` who enables seasonality disables restricted bot types for **every** user unless they know to pass `scope=own`.

**Impact:** Multi-tenant footgun — one admin toggle can stop other users’ bots.

**Fix:** Default to `"own"`; require superuser (or explicit platform admin) for `scope=all`. Add a test.

---

### BUG-7 — Dust threshold product inconsistency ($0.10 UI vs $1.00 aggregate)
**Files:**  
- Frontend: `Portfolio.tsx` `DUST_THRESHOLD_USD = 0.10` (v3.32.4)  
- Backend: `constants.MIN_USD_BALANCE_FOR_AGGREGATE = 1.0` used in aggregate BTC/USD value paths

**Impact:** Holdings between $0.10 and $1.00 are visible/sellable in Portfolio but still skipped in some aggregate portfolio value calculations — totals can understate capital.

**Fix:** Single constant (or shared config) and align aggregate skip threshold with product intent.

---

### BUG-8 — Soft-ceiling helper not used on one sizing path (consistency trap)
**File:** `buy_decision.py` ~364–368  

Uses `strategy_config.get("enable_soft_ceiling")` instead of `is_soft_ceiling_enabled(bot)`. Today production only stores the flag in `strategy_config` (no DB column), so behavior is OK **if** that remains true. Tests and comments imply a first-class column path; any future column would re-break bidirectional sizing silently.

**Fix:** Always use `is_soft_ceiling_enabled(bot)` (and if a column is intended, add model + migration + keep strategy_config in sync).

---

## Low

### BUG-9 — `enable_dynamic_allocation` is user-visible but not implemented
**Files:** `indicator_params.py`, `indicator_based.py`  

Toggle exists; runtime logs a warning and does nothing.

**Fix:** Hide/remove from UI until implemented, or implement. Do not leave a no-op control.

---

### BUG-10 — `get_current_price` can return `0.0`
**File:** `coinbase_api/market_data_api.py` ~92–110  

Missing bid/ask/trades → `0.0`. Some callers guard (`book_depth_guard`, trailing stops); not all profit / size paths may.

**Fix:** Raise or return `None` and force callers to handle missing price (fail closed).

---

### BUG-11 — Short close limit orders still market-only
**File:** `buy_executor.py` ~1035  

TODO + warning; shorts with `take_profit_order_type=limit` always market-close. Known incomplete; post-only/fee assumptions for shorts are false.

**Fix:** Implement short limit close or reject config at bot validation for short/bidirectional.

---

### BUG-12 — Security headers missing on unhandled 500s
**File:** `backend/tests/test_security_headers.py` documents known limitation of BaseHTTPMiddleware.

**Fix:** Custom exception handler or pure ASGI middleware that always attaches headers.

---

### PROC-1 — CHANGELOG missing 14 releases (v3.31.2 … v3.33.0)
**File:** `CHANGELOG.md` tops out at `v3.31.1` while git tags reach `v3.33.0`.

**Impact:** Violates project release rules; operators cannot reconstruct what shipped; agents/debugging assume CHANGELOG is truth.

**Fix:** Backfill user-facing entries from tag messages / commit subjects for v3.31.2–v3.33.0 before the next ship.

---

## Verified still healthy (spot checks)

| Area | Result |
|------|--------|
| Prior wide-sweep grace SO fix | Present (`effective_max_safety_orders` in `_check_dca_conditions`) |
| `allowed_categories` validation | Present on bot create/update |
| Delist / NULL-reason blacklist guards | Present in coin review + classifier |
| Cross-account position/bot queries in trading paths | Generally filter by `account_id` / bot ownership |
| Trading leader lease fail-closed | Present |
| Portfolio market-sell balance clamp (concept) | Present; incomplete (BUG-4) |

---

## Recommended priority order

1. **BUG-3** panic double-sell race (real money, immediate)  
2. **BUG-2** + **BUG-1** reset/stop/cancel exchange alignment + purge SSOT  
3. **BUG-5** bidirectional reserved clear (fold into purge)  
4. **BUG-4** market-sell clamp/response/haircut  
5. **BUG-6** seasonality scope default  
6. **BUG-7** dust threshold alignment  
7. Lows + CHANGELOG backfill  

Implementation plan: `docs/PRPs/latent-bugs-remediation.md`
