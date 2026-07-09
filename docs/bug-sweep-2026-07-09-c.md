# Bug Sweep Report — Latent / Assumed-Working Issues (pass C)

**Date:** 2026-07-09  
**Baseline:** `v3.33.4`  
**Scope:** Fresh scan after v3.33.1–v3.33.4 remediations (panic/reset/sell-all/force-close/cancel/telegram/automation). Focus on **remaining deactivate/stop paths** and engine failsafe assumptions.  
**Method:** Manual review of seasonality, delist monitor, panic stop phase, AI failsafe, position detail queries.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| Medium | 4 | Seasonality stop; delist deactivate; failsafe blocked by limit; panic stop phase |
| Low | 3 | Pending count misses partial fills; dynamic allocation no-op; CHANGELOG gaps |
| Warning | 1 | Rebalancer gate fails open when budget util missing |

**No new High** — user-initiated force-close / sell-all / panic sell paths look aligned after v3.33.4.

---

## Medium

### BUG-1 — Seasonality auto-disable leaves resting exchange orders
**Files:**  
- `backend/app/services/seasonality_service.py` (`auto_manage_bots`, ~46–56)  
- Callers: `seasonality_router` enable + any scheduled mode transitions that use this helper  

**Assumed:** Turning off seasonality-restricted bots is like Stop (no new trades **and** no live maker orders).

**Actual:** Only sets `bot.is_active = False`. Does **not** call `cancel_pending_orders_on_exchange`.

**Impact:** Risk-on/risk-off flips can leave limit/post-only entry and exit orders live on Coinbase while the bot is “off.” Capital can still be committed or filled with no active bot management until something else cancels.

**Fix:** After deciding to disable a bot, resolve exchange for `bot.account_id` and cancel pending (best-effort). Batch by account_id to avoid N client builds.

---

### BUG-2 — Delisted single-pair bot deactivation does not cancel exchange orders
**File:** `backend/app/services/delisted_pair_monitor.py` (~484–499)

When legacy `product_id` is delisted: clears pair, `is_active = False`. No exchange cancel.

**Impact:** Bot stopped for delist safety, but any resting orders for that product (or stale pending rows) may remain live.

**Fix:** On deactivate, cancel pending for that `bot_id` (and ideally cancel by product if multi-pair later).

---

### BUG-3 — AI failsafe skips entirely when a limit close is already pending
**File:** `backend/app/trading_engine/signal_processor/_shared.py` (`_handle_ai_failsafe`, ~242–251)

When failsafe should protect profit, if `closing_via_limit` is already True the path **returns without acting**. Failsafe also places a **limit** sell (not market) when it does run (~253–268), so “urgent” protection can rest as a passive order.

**Assumed:** Failsafe is a hard safety net when AI analysis fails and profit should be locked.

**Actual:** A stale or far-from-market limit close can block failsafe forever; failsafe itself prefers limit over market.

**Fix (choose one, document product intent):**  
- **A (recommended):** On failsafe trigger, cancel existing limit-close + pending, then `force_market=True`.  
- **B:** If limit already pending, leave it but reprice/chase more aggressively (weaker).  

---

### BUG-4 — Panic sell “stop bots” phase does not cancel exchange orders
**File:** `backend/app/position_routers/panic_sell_router.py` (~258–278)

Phase 1 only deactivates bots. Phase 3 later cancels for **open positions** on sell/cancel paths.

**Gap:** Between phase 1 and 3 (or if sell fails early / conversion-only path), bots are stopped with resting orders still live. Also any pending not tied to remaining open positions is not cancelled by stop phase.

**Fix:** In stop_bots phase, for each deactivated bot call `cancel_pending_orders_on_exchange(bot_id=...)`. Idempotent with later position-level cancels.

---

## Low

### BUG-5 — Position detail pending-order count ignores `partially_filled`
**File:** `position_query_router.py` ~823  

```python
PendingOrder.status == "pending"
```

List views use `("pending", "partially_filled")` in places; detail count does not → undercount live book exposure.

**Fix:** Count both open statuses (same as list).

---

### BUG-6 — `enable_dynamic_allocation` still a no-op if set in JSON
**Files:** `indicator_based.py`, hidden from `indicator_params`  

Legacy/JSON configs can still set the flag; strategy only logs a warning. User may believe allocation is dynamic.

**Fix:** Ignore silently is OK if documented; better: strip on bot update or reject with validation if set.

---

### BUG-7 / PROC — CHANGELOG still missing older tags
Tags such as `v3.31.2`, `v3.32.0`, `v3.33.0` lack Keep-a-Changelog sections (v3.33.1–v3.33.4 present).

---

## Warning (monitor)

### WARN-1 — Bot rebalancer overweight gate defaults to “not overweight” when util missing
**File:** `multi_bot_monitor.py` ~576  

`_monitor_budget_utilization` defaults to `0.0` → gate never blocks until data is fresh. Intentional fail-open; can open deals while truly overweight during cold start.

**Fix (optional):** Fail closed for one cycle if rebalancer enabled and util is None/unavailable.

---

## Verified still healthy

| Area | Status |
|------|--------|
| Panic sell positions: cancel + force_market | OK |
| Force-close / single cancel / sell-all | OK (v3.33.3–4) |
| Telegram stop cancel | OK (v3.33.4) |
| Automation cancel + account-scoped start/stop | OK |
| Public + auth price fail-closed | OK |
| Debt milestones collision + rate 0 | OK |
| Seasonality scope default own | OK |

---

## Priority

1. **BUG-1** seasonality disable + cancel (scheduled, multi-bot blast radius)  
2. **BUG-4** panic stop phase cancel (before sells)  
3. **BUG-3** failsafe force-market / cancel stuck limit  
4. **BUG-2** delist deactivate cancel  
5. **BUG-5–7**, WARN-1  

Plan: `docs/PRPs/latent-bugs-2026-07-09-c.md`
