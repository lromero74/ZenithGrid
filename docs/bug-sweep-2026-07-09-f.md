# Bug Sweep Report — Latent / Assumed-Working Issues (pass F)

**Date:** 2026-07-09  
**Baseline:** `v3.33.7`  
**Scope:** Fresh scan after pass E remediations (bull-flag live API, force-market exits, stopped-bot gate, rebalancer util, automation sell count). Focus on **start-path parity**, **fill reconciliation gaps**, **seasonality completeness**, and **background close bookkeeping**.  
**Method:** Code review of telegram start/stop, automation start/stop, seasonality mode check, bull-flag entry fill path, perps bracket close, buy_executor reconcile comparison.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| High | 1 | Telegram/automation start bypasses seasonality |
| Medium | 4 | Bull-flag no fill reconcile/Trade; seasonality never re-enables; automation stop skips runtime; perps bracket close no Trade |
| Low | 2 | Seasonality docs vs behavior; CHANGELOG historical gaps |
| Warning | 1 | Bull-flag entry may book requested size if fill fields empty |

**Still healthy after v3.33.7:** Bull-flag uses `create_market_order`; exits force-market via engine; stopped bull-flag no new entries; rebalancer util via `get_reserved_balance`; protective SL/TSL/TTP; multi-pair delist cancel; HTTP stop/start seasonality on HTTP only; panic/force-close cancel.

---

## High

### BUG-1 — Telegram `/start` and automation `start_bot` ignore seasonality

**Files:**  
- `backend/app/services/telegram_service.py` `_cmd_start_bot` (~350–370)  
- `backend/app/automation/__init__.py` `execute_start_bot` (~342–367)  
- Contrast: `bot_control_router.start_bot` calls `check_seasonality_allows_bot` (~77–83)

**Assumed:** With seasonality enabled, restricted bot types cannot be started (HTTP returns 403).

**Actual:**

```python
# Telegram — no seasonality check
bot.is_active = True
bot.last_started_at = utcnow()
await db.commit()

# Automation — same
bot.is_active = True
bot.last_started_at = utcnow()
```

**Impact:** Seasonality is a false sense of safety. Risk-off mode can be defeated by Telegram `/start MyBTCBot` or an automation rule, while the UI start button correctly refuses. Bots then trade against the intended cycle policy until something else stops them.

**Fix:** Call the same `check_seasonality_allows_bot(db, bot)` (or shared helper) before activating; return a clear Telegram/automation error if blocked. Prefer extracting one `activate_bot(db, bot)` used by HTTP, Telegram, and automation.

---

## Medium

### BUG-2 — Bull-flag entry still does not reconcile fill or record a Trade

**File:** `backend/app/monitor/bull_flag_processor.py` (~375–416)

After `create_market_order(BUY, funds=…)`:

1. Success is inferred from response shape (`success` / `success_response` / top-level `order_id`).  
2. Fill size/price come from optional response fields, else **fallback to requested** `quantity` / `usd_amount` / mark price.  
3. Position is written with those amounts.  
4. **No** `get_order` / `reconcile_order_fill` (unlike `buy_executor`).  
5. **No** `Trade` row for the base entry.

**Assumed:** Live bull-flag entries match other strategies’ accounting (actual fill, fees, trade history).

**Actual:** IOC market orders often need a follow-up `get_order` poll to get final filled size. Booking requested funds as filled base can overstate inventory; missing Trade rows break fee summaries, deal history, and some P&L trails.

**Impact:** DB position ≠ exchange inventory after partial/unconfirmed fills; reports miss bull-flag entries.

**Fix:** After order accept, reconcile via shared `reconcile_order_fill` / trading_client `get_order`; refuse to open position if fill size ≤ 0; create base Trade via `_create_buy_trade_record` (or full buy_executor path).

---

### BUG-3 — Seasonality mode transitions only **disable** bots; never re-enable

**Files:**  
- `seasonality_service.auto_manage_bots` — only sets `is_active = False`  
- `run_seasonality_mode_check` — runs that on mode flip  

Docstring/router text implies “auto-enable/disable” / “automatically managed.”

**Assumed:** When mode flips from risk_off → risk_on, previously auto-disabled BTC bots come back; reverse for USD.

**Actual:** Mode flip only turns restricted active bots **off**. Bots that were correctly disabled earlier stay stopped forever unless the user starts them manually (and Telegram can still start them — BUG-1).

**Impact:** Users who enable seasonality expect hands-off cycle rotation; they only get “kill half the fleet on transition,” not rotation.

**Fix (product choice):**  
- **A (recommended):** On mode flip, optionally auto-restart bots that were last stopped *by seasonality* (track `stopped_by=seasonality` or settings flag per bot).  
- **B:** Document as disable-only and never claim enable; keep manual start + seasonality gate (with BUG-1 fixed).

---

### BUG-4 — Automation stop does not accumulate `total_running_seconds`

**File:** `automation/__init__.py` `execute_stop_trading` / `execute_stop_strategies` (~300–336)

Only `bot.is_active = False`. HTTP/Telegram stop:

```python
if bot.last_started_at is not None:
    elapsed = (now - bot.last_started_at).total_seconds()
    bot.total_running_seconds = (bot.total_running_seconds or 0.0) + elapsed
    bot.last_started_at = None
```

**Impact:** Active-days / running-time stats undercount when bots are stopped by automation (panic stop phase may have same gap — verify).

**Fix:** Shared `deactivate_bot(bot, now=…)` that accumulates runtime + cancel pending; use from HTTP, Telegram, automation, panic stop, seasonality.

---

### BUG-5 — Perps bracket auto-close updates position but creates no Trade

**File:** `backend/app/services/perps_monitor.py` (~201–229)

When TP/SL bracket is `FILLED`, position is marked closed with PnL fields and event bus, but **no `Trade` row** (unlike `perps_executor` open/close paths that create trades).

**Impact:** Trade history / fee / some portfolio aggregations that sum trades miss exchange-closed perps exits (position-level PnL may still show).

**Fix:** Insert closing Trade (mirror perps_executor close record) when booking bracket fill.

---

## Low

### BUG-6 / DOC — Seasonality service claims enable + disable

`auto_manage_bots` docstring: “enable/disable bots based on market cycle mode” — implementation is disable-only. Align docs with BUG-3 decision.

### BUG-7 / PROC — CHANGELOG missing intermediate tags

Still missing Keep-a-Changelog sections for tags such as `v3.31.2`–`v3.31.9`, `v3.32.x`, `v3.33.0` (v3.33.1–v3.33.7 present). Optional backfill.

---

## Warning

### WARN-1 — Bull-flag `_fill_from_order` fallback books phantom size

If the exchange returns success without `filled_size` / `filled_value`, fallback uses pre-trade estimates. Combined with BUG-2, prefer **fail closed** (retry reconcile) over inventing a fill.

---

## Verified still healthy (spot-check)

| Area | Status |
|------|--------|
| HTTP start + seasonality | OK |
| HTTP/Telegram stop + cancel pending | OK |
| Bull-flag entry uses `create_market_order` | OK (v3.33.7) |
| Bull-flag exit force_market via engine | OK |
| Stopped bull-flag exits only | OK |
| Rebalancer util from get_reserved_balance | OK |
| Protective exits mark-gate skip | OK |
| Multi-pair delist cancel + empty deactivate | OK |
| Portfolio dust threshold shared constant | OK |
| Safety order fill → trade records | OK |

---

## Priority

1. **BUG-1** seasonality on all start paths (Telegram + automation)  
2. **BUG-2 + WARN-1** bull-flag fill reconcile + Trade  
3. **BUG-3** seasonality re-enable policy (or honest docs)  
4. **BUG-4** shared deactivate with runtime accumulation  
5. **BUG-5** perps Trade on bracket close  
6. **BUG-6/7** polish  

Plan: `docs/PRPs/latent-bugs-2026-07-09-f.md`
