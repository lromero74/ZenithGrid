# Bug Sweep Report — Latent / Assumed-Working Issues (pass B)

**Date:** 2026-07-09  
**Baseline:** `v3.33.3`  
**Scope:** Fresh scan after v3.33.1–v3.33.3 remediations. Does **not** re-list fixed panic/reset/sell-all/automation-cancel/public-price/debt-milestone issues.  
**Method:** Code review of position routers, bot control siblings, telegram, automation scoping, and remaining price/sell paths.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| High | 1 | Per-position force-close does not force market / cancel limits |
| Medium | 3 | Single cancel orphans exchange orders; telegram stop leaves limits; automation stop_strategies IDOR |
| Low | 3 | force-close success when limit placed; CHANGELOG gaps; dust dual constant in UI |
| Process | 1 | CHANGELOG historical tags |

---

## High

### BUG-1 — Force-close position is not a true market force-close
**File:** `backend/app/position_routers/position_actions_router.py` (`force_close_position`, ~74–153)

**Assumed (API docstring):** “Force close a position at current market price.”

**Actual:**
```python
trade, profit_quote, profit_percentage = await engine.execute_sell(
    position=position, current_price=current_price, signal_data=None
)
# no force_market=True
# no cancel_position_limit_close / cancel_pending_orders
```

Same failure modes as pre-v3.33.3 bot Sell All:
1. `closing_via_limit` → sell_executor **skips** (returns `None, 0, 0`).
2. Limit/post-only TP → may **place another limit** instead of market.
3. Resting entry safety limits not cancelled → race risk.
4. Response always says **“closed successfully”** even when `trade is None` (limit only pending) — **BUG-4**.

Panic sell, bot sell-all, and automation sell-all were fixed; **single-position force-close was not**.

**Fix:** Cancel pending + limit-close, then `execute_sell(..., force_market=True)`; if still `trade is None`, return 409/clear message (do not claim closed).

---

## Medium

### BUG-2 — Single-position “Cancel” does not cancel exchange orders
**File:** `position_actions_router.py` `cancel_position` (~35–66)

Only sets `position.status = "cancelled"`. Does **not**:
- cancel `PendingOrder` rows on the exchange
- cancel `limit_close_order_id` / clear `closing_via_limit`

Bot-level cancel-all and panic cancel now cancel exchange orders; **per-deal Cancel** does not.

**Impact:** User “cancels” a deal in the UI; resting maker orders keep filling; inventory/DB desync.

**Fix:** Resolve exchange for `position.account_id`, call `cancel_pending_orders_on_exchange(position_ids=[id])` + `cancel_position_limit_close`, then mark position cancelled.

---

### BUG-3 — Telegram `/stop` does not cancel resting orders
**File:** `backend/app/services/telegram_service.py` `_cmd_stop_bot` (~375–393)

Only `bot.is_active = False`. HTTP `stop_bot` cancels pending (v3.33.1). Telegram path diverges.

**Fix:** After deactivate, `get_exchange_client_for_account` + `cancel_pending_orders_on_exchange(bot_id=...)`.

---

### BUG-5 — Automation `stop_strategies` / `start_bot` do not scope bots to the rule’s account
**File:** `backend/app/automation/__init__.py` (`execute_stop_strategies`, `execute_start_bot`)

```python
select(Bot).where(Bot.id == bid)  # no account_id filter
```

Rule create is account-scoped for the **rule row**, but `action_config.bot_ids` / `bot_id` are not validated to belong to `rule.account_id`. A user with automation write could put another account’s bot id in config (if they can guess IDs).

**Fix:** Always `Bot.account_id == rule.account_id` (and optionally `Bot.user_id` where relevant). Validate on create/update of rules.

---

## Low

### BUG-4 — Force-close reports success when only a limit was placed
**Same file as BUG-1**

When `execute_sell` returns `trade is None`, API still returns 200 “closed successfully” with zero profit. Misleading.

**Fix:** Bundle with BUG-1 — require market fill or explicit “limit close pending” payload.

---

### BUG-6 — Portfolio dust threshold still hardcoded in frontend
**File:** `frontend/src/pages/Portfolio.tsx` (`DUST_THRESHOLD_USD = 0.10`)

Backend has `constants.DUST_THRESHOLD_USD`. UI comment says keep in sync, but values can drift again.

**Fix:** Prefer shared API field, or single documented constant + test asserting both equal (or comment-only if intentional).

---

### BUG-7 / PROC-1 — CHANGELOG missing intermediate tags
Still missing sections for many tags between v3.31.2 and v3.33.0 (v3.33.1–3 present).

**Fix:** Optional docs-only backfill.

---

## Verified still healthy

| Area | Status |
|------|--------|
| Panic sell cancel + force_market | OK (v3.33.1) |
| Bot sell-all cancel + force_market | OK (v3.33.3) |
| Automation cancel_open_orders helper | OK (v3.33.3) |
| Automation stop_trading cancel | OK (v3.33.3) |
| Public + authenticated price fail-closed | OK |
| Debt 1T/5T collision + rate=0 hide | OK |
| Seasonality scope own default | OK |
| Dust backend aggregate $0.10 | OK |

---

## Priority

1. **BUG-1 + BUG-4** force-close market parity (user-facing, real money)  
2. **BUG-2** single cancel + exchange cancel  
3. **BUG-3** telegram stop cancel  
4. **BUG-5** automation bot_id account filter  
5. **BUG-6/7** polish  

Plan: `docs/PRPs/latent-bugs-2026-07-09-b.md`
