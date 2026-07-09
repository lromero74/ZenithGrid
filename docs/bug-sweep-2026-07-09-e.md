# Bug Sweep Report — Latent / Assumed-Working Issues (pass E)

**Date:** 2026-07-09  
**Baseline:** `v3.33.6`  
**Scope:** Fresh scan after pass D remediations (protective exits, multi-pair delist, empty pairs, delete_bot cancel, rebalancer fail-closed, continuous seasonality). Focus on **bull-flag trading path**, rebalancer util correctness, and other strategies that bypass the shared sell/buy executors.  
**Method:** Code review of `bull_flag_processor`, exchange client surface, `multi_bot_monitor` active/inactive loading, rebalancer util wiring, clone/webhook/automation spot checks.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| High | 2 | Bull-flag entry uses non-existent API; exit bypasses sell pipeline |
| Medium | 3 | Stopped bull-flag still opens deals; rebalancer util wrong for %-budget bots; bull-flag position missing user_id / trades |
| Low | 2 | Bull-flag budget config keys; CHANGELOG historical gaps |
| Warning | 1 | Automation sell counts attempt, not fill |

**Still healthy after v3.33.6:** HTTP/Telegram stop+cancel, force-close, panic, failsafe force-market, protective mark-profit bypass, multi-pair delist cancel+empty deactivate, empty `get_trading_pairs`, delete_bot cancel, seasonality hourly mode check.

---

## High

### BUG-1 — Bull-flag **entry** calls `create_market_buy_order` (does not exist)

**File:** `backend/app/monitor/bull_flag_processor.py` (~231–234)

```python
order = await monitor.exchange.create_market_buy_order(
    product_id=product_id,
    quantity=quantity
)
```

**Assumed:** Bull-flag bots can open positions on Coinbase / paper / adapters.

**Actual:** `ExchangeClient` (and Coinbase/paper/Bybit/DEX adapters) only define `create_market_order(product_id, side, size=..., funds=...)`. There is **no** `create_market_buy_order` on the production interface.

The same class of bug previously broke **exits** (`create_market_sell_order`); exits were fixed to `create_market_order(side="SELL")`. **Entries were never fixed.**

Tests mock `create_market_buy_order` on a MagicMock (`test_bull_flag_processor.py`), so CI stays green while production entries raise `AttributeError` (caught → logged as error → no position).

**Impact:** Bull-flag strategy cannot open live deals. Feature appears configured and scanning but never enters.

**Fix:** Use `create_market_order(product_id, side="BUY", funds=str(...))` or `size=...`, then reconcile fill. Prefer routing through `buy_executor` / trading engine like other strategies. Update tests to assert the real API surface (no invented methods).

---

### BUG-2 — Bull-flag **exit** bypasses sell executor (no clamp, no Trade, no limit cancel)

**File:** `bull_flag_processor.py` (~91–102)

```python
order = await monitor.exchange.create_market_order(
    product_id=position.product_id,
    side="SELL",
    size=str(position.total_base_acquired),
)
if order and (order.get("success") or order.get("success_response")):
    position.status = "closed"
    ...
```

**Assumed:** TSL/TTP exits are full market closes with the same safety as force-close / signal sells.

**Actual vs shared `execute_sell`:**

| Concern | Shared executor | Bull-flag exit |
|---------|-----------------|----------------|
| Balance clamp / hold haircut | Yes | No — uses DB `total_base_acquired` |
| Trade row + fees | Yes | **No Trade created** |
| Cancel resting limits | Yes (protective path) | No (usually none, but incomplete) |
| Fill reconciliation | Yes | Marks closed on “success” without filled size/price |
| PnL from actual fill | Yes | Approximates from mark × DB size |

**Impact:** Rejected or partial sells can still close the position in DB (desync); inventory left on exchange; portfolio PnL missing sell trades; possible oversize sell failures with no recovery path.

**Fix:** Route exits through `StrategyTradingEngine.execute_sell(..., force_market=True)` (or sell_executor) after cancel pending/limit-close. Require fill reconciliation before `status=closed`.

---

## Medium

### BUG-3 — Stopped bull-flag bots with open positions still open **new** deals

**Files:**  
- `multi_bot_monitor.get_active_bots` — includes inactive bots that have open positions (by design)  
- `process_bot` — bull_flag branch **skips** `_resolve_scannable_pairs` stopped-bot filter  
- `bull_flag_processor` — never checks `bot.is_active` before entry scan (Step 4–5)

**Assumed:** Stopped bot = manage exits only, no new entries (same as DCA/grid via pair filter).

**Actual:** A stopped bull-flag bot that still has open positions is loaded every cycle and continues scanning + buying.

**Impact:** User stops bot expecting risk-off; strategy keeps opening new flags until max concurrent or capital fails.

**Fix:** In `process_bull_flag_bot`, if `not bot.is_active`: only run exit checks (Step 2); skip scan/entry. Mirror other strategies.

---

### BUG-4 — Bot rebalancer util uses only legacy reserved columns (pass D regression)

**File:** `multi_bot_monitor.py` process_bot (~642–658)

```python
reserved = bot.reserved_usd_balance or bot.reserved_btc_balance  # column only
if reserved > 0:
    util = total_spent / reserved * 100
else:
    util = None  # fail closed
```

**Assumed:** After v3.33.6, rebalancer gate uses real utilization.

**Actual:** Most bots size via `budget_percentage` + live `get_reserved_balance(aggregate_value)`. Legacy `reserved_*_balance` columns are often **0**. Then util is always `None` → **fail closed forever** when rebalancer is enabled → new base orders blocked even when under target.

Pass D fixed a dead gate (always 0 → never block) by over-correcting to “unknown → always block” without computing percentage budgets.

**Impact:** Enabling bot rebalancer can freeze all new entries for %-budget bots until reserved columns are manually set.

**Fix:** Compute reserved the same way as the rest of the app: `get_reserved_balance(aggregate)` with account-scoped `calculate_market_budget`, then util = deployed / reserved. Only fail closed if aggregate/reserved truly unavailable. Add a test with `budget_percentage>0`, `reserved_usd_balance=0`, open positions under target → **not** gated.

---

### BUG-5 — Bull-flag positions omit `user_id` and never record entry/exit trades

**File:** `bull_flag_processor.py` Position construction (~238–248)

Creates `Position` with `bot_id`, `account_id`, amounts — **no `user_id`**, no attempt/deal numbers, no `Trade` rows on entry or exit.

Normal path (`position_manager`) sets `user_id`, attempt numbers, freezes budget correctly.

**Impact:** User-scoped deal numbers, portfolio trade history, and some reports miss bull-flag activity; multi-tenant filters on `user_id` undercount.

**Fix:** Set `user_id=bot.user_id` (and deal numbering if applicable); record Trade on entry/exit via shared executors.

---

## Low

### BUG-6 — Bull-flag budget reads strategy_config keys, not bot columns

**File:** `bull_flag_processor.py` (~201–211)

Uses `bot.strategy_config.get("budget_percentage", 5.0)` and `budget_mode` / `fixed_usd_amount` inside strategy_config.

**Assumed:** Same budget as Bot editor (`bot.budget_percentage`, reserved balances).

**Actual:** If only the bot-level budget column is set (UI standard), bull-flag may use default 5% of aggregate while other strategies use the column. Silent size mismatch.

**Fix:** Prefer `bot.budget_percentage` / `get_reserved_balance(aggregate)`; treat strategy_config as override only if explicitly set.

---

### BUG-7 / PROC — CHANGELOG still missing intermediate tags

Tags such as `v3.31.2`–`v3.31.9`, `v3.32.x`, `v3.33.0` lack Keep-a-Changelog sections (v3.33.1–v3.33.6 present). Docs-only backfill optional.

---

## Warning

### WARN-1 — Automation sell-all increments `sold` even if fill fails

**File:** `automation/__init__.py` (~247–248)

```python
await engine.execute_sell(pos, price, force_market=True)
sold += 1  # no check of return trade
```

Usually force_market fills; if not, message overstates success. Prefer counting only when trade is non-None or position closed.

---

## Verified still healthy (spot-check)

| Area | Status |
|------|--------|
| Protective SL/TSL/TTP force_market + mark-gate skip | OK (v3.33.6) |
| Multi-pair delist cancel + empty deactivate | OK |
| `get_trading_pairs()` empty | OK |
| delete_bot cancel | OK |
| Seasonality hourly mode check | OK |
| Non–bull-flag stopped bots (pair filter) | OK |
| Panic / force-close / HTTP stop cancel | OK |
| Webhook → `process_signal` path | OK (uses engine) |
| Clone bot starts stopped, no reserved balances | OK |

---

## Priority

1. **BUG-1** bull-flag entry API (feature dead on live exchanges)  
2. **BUG-2** bull-flag exit via sell executor  
3. **BUG-3** stopped bot no new entries  
4. **BUG-4** rebalancer util for %-budget bots  
5. **BUG-5 / BUG-6** position metadata + budget SSOT  
6. **WARN-1 / BUG-7** polish  

Plan: `docs/PRPs/latent-bugs-2026-07-09-e.md`
