# Bug Sweep Report — Latent / Assumed-Working Issues (pass G)

**Date:** 2026-07-09  
**Baseline:** `v3.33.8`  
**Scope:** Fresh scan after pass F remediations (shared activate/deactivate + seasonality on all starts, bull-flag fill reconcile, perps Trade). Focus on **stop/cancel completeness**, **background deactivation parity with `deactivate_bot`**, and **clone field fidelity**.  
**Method:** Code review of `pending_order_cancel`, `bot_lifecycle`, seasonality/delist/panic stop paths, safety-order monitor filters, clone_bot fields.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| High | 1 | Failed exchange cancel still marks PendingOrder canceled → monitors drop live orders |
| Medium | 3 | Seasonality/delist skip runtime stats; stop does not clear limit-close flags; clone drops rebalancer/market_type |
| Low | 2 | Webhook quantity ignored; CHANGELOG historical gaps |
| Warning | 1 | cancel “success” is best-effort; no retry of failed exchange cancels |

**Still healthy after v3.33.8:** HTTP/Telegram/automation start+seasonality; deactivate_bot runtime on those paths; panic stop runtime + cancel; bull-flag fill reconcile + Trade; protective force-market; multi-pair delist cancel; perps bracket Trade.

---

## High

### BUG-1 — Failed exchange cancel still marks DB `PendingOrder` as canceled

**File:** `backend/app/services/pending_order_cancel.py` (~94–106)

```python
ok = await cancel_exchange_order_id(exchange, order_id)
if ok:
    cancelled += 1
    if mark_cancelled:
        order.status = "canceled"
else:
    failed += 1
    # Still mark cancelled in DB so monitors stop tracking...
    if mark_cancelled:
        order.status = "canceled"  # even when exchange cancel FAILED
```

**Assumed:** After Stop / seasonality / delist / panic cancel-pending, no live maker orders remain **and** monitors would still track anything that failed to cancel.

**Actual:**

1. Exchange cancel fails (API error, order already partially filled race, network blip).  
2. DB status forced to `canceled`.  
3. Safety-order monitor only loads `status.in_(pending, partially_filled)` → **stops reconciling that order**.  
4. Live limit can still fill on Coinbase with **no** fill application to position averages / Trade rows until something else notices.

**Impact:** Worst case after a “successful” stop: capital still committed on exchange, fills unbooked, inventory/DB desync. Comment admits the design; product assumption is the opposite of “monitors stop tracking.”

**Fix:**

- **Do not** mark DB canceled when `ok is False`. Leave `pending`/`partially_filled` so SO/limit monitors keep polling.  
- Optionally set a soft flag / log metric `cancel_failed` and alert.  
- Optionally retry cancel N times.  
- For limit-close rows: always pair with `cancel_position_limit_close` only when exchange cancel succeeds (or when get_order confirms CANCELLED/FILLED).

---

## Medium

### BUG-2 — Seasonality and delist deactivate skip `deactivate_bot` runtime accounting

**Files:**  
- `seasonality_service.auto_manage_bots` (~56–67): `is_active = False` only (no `last_started_at` clear, no `total_running_seconds`)  
- `delisted_pair_monitor` single-pair + multi-pair empty (~499, ~615): same  

**Assumed:** Any stop path accumulates active runtime like HTTP/Telegram (v3.33.8).

**Actual:** Seasonality/delist leave `last_started_at` set while `is_active=False`. Active-days stats undercount; next start overwrites `last_started_at` without banking the prior session.

Panic stop **does** accumulate runtime (inlined, not via helper).

**Fix:** Call `deactivate_bot(db, bot, cancel_orders=False)` (or with cancel if not already calling `cancel_pending_for_bots`) from seasonality and delist, or extract runtime-only helper and use everywhere.

---

### BUG-3 — Bot stop cancel path does not clear position limit-close flags

**File:** `bot_lifecycle.deactivate_bot` → only `cancel_pending_orders_on_exchange(bot_id=…)`

Limit TP closes create both:

- `PendingOrder` (`trade_type=limit_close`)  
- `Position.limit_close_order_id` + `closing_via_limit=True`

Cancel-pending may cancel the exchange order (or mark DB canceled — BUG-1), but **never** clears `closing_via_limit` / `limit_close_order_id`. Sell-all / force-close call `cancel_position_limit_close`; plain stop does not.

**Impact:** Between stop and next limit-monitor cycle (or forever if PendingOrder dropped per BUG-1), signal path can still hit “limit close already pending” hold; flags desync from reality.

**Fix:** In `deactivate_bot` / `cancel_pending_for_bots`, after canceling pending for a bot:

```python
positions = open positions for bot with closing_via_limit
for pos in positions:
    await cancel_position_limit_close(exchange, pos)
```

Or extend cancel helper to clear limit-close flags when the matching PendingOrder is successfully canceled.

---

### BUG-4 — Clone bot drops rebalancer participation and market_type

**File:** `bot_crud_router.clone_bot` (~692–712)

Copies strategy_config, pairs, budget_percentage, etc. Does **not** copy:

- `bot_rebalancer_enabled` / `bot_rebalancer_target_pct`  
- `market_type` (create path defaults/sets; clone omits → model default)

**Assumed:** Clone is a full config twin (stopped, zero reserved).

**Actual:** Cloned bot falls out of rebalancer group participation and may wrong-foot market type if perps/spot mattered.

**Fix:** Copy `market_type`, `bot_rebalancer_enabled`, `bot_rebalancer_target_pct` (and any other non-runtime Bot columns intentionally part of config). Keep reserved balances zero and `is_active=False`.

---

## Low

### BUG-5 — Webhook `quantity` is documented as optional but ignored

**File:** `webhook_router.py` — `TradingViewAlert.quantity` is informational only; sizing always uses engine/bot budget.

**Assumed:** Users who set quantity in TradingView JSON affect size.

**Actual:** Only `side` / `symbol` / optional `price` matter.

**Fix:** Document clearly in API/UI, or support optional size override with validation (product decision).

### BUG-6 / PROC — CHANGELOG still missing intermediate tags

`v3.31.2`–`v3.31.9`, `v3.32.x`, `v3.33.0` still lack Keep-a-Changelog sections (v3.33.1–v3.33.8 present).

---

## Warning

### WARN-1 — Best-effort cancel without retry

`cancel_exchange_order_id` swallows exceptions and returns False once. Combined with BUG-1, a single blip orphans live orders from monitoring. Prefer retry + leave DB pending on failure.

---

## Verified still healthy (spot-check)

| Area | Status |
|------|--------|
| activate_bot seasonality (HTTP/Telegram/automation) | OK (v3.33.8) |
| deactivate_bot runtime on HTTP/Telegram/automation | OK |
| Panic stop runtime + cancel pending | OK (inlined) |
| Bull-flag fill reconcile + Trade | OK |
| Protective exits force_market | OK |
| Perps bracket Trade | OK |
| Empty `get_trading_pairs()` | OK |
| Rebalancer util via get_reserved_balance | OK |

---

## Priority

1. **BUG-1** do not mark canceled when exchange cancel fails  
2. **BUG-3** clear limit-close on stop  
3. **BUG-2** seasonality/delist use deactivate_bot runtime  
4. **BUG-4** clone fields  
5. **BUG-5/6**, WARN-1  

Plan: `docs/PRPs/latent-bugs-2026-07-09-g.md`
