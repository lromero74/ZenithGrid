# PRP: Latent Bugs Remediation (2026-07-09 pass C)

**Date:** 2026-07-09  
**Baseline:** v3.33.4  
**Source report:** `docs/bug-sweep-2026-07-09-c.md`  
**Priority:** Medium (background deactivation + failsafe)  
**Confidence:** 8.5/10

---

## Context & Goal

User-facing stop/sell/cancel paths cancel exchange orders after v3.33.1–4. **Background and failsafe** paths still flip `is_active` or skip protection while leaving (or trusting) resting limits.

---

## Implementation Blueprint

### Fix 1 — Shared helper for “stop bot with cancel” (DRY)

Prefer one internal helper used by HTTP stop, telegram stop, seasonality, delist, panic phase 1:

```python
# e.g. app/services/bot_stop.py
async def stop_bot_and_cancel_orders(db, bot, exchange=None) -> None:
    """Deactivate bot and best-effort cancel resting orders."""
    # accumulate running time if last_started_at
    bot.is_active = False
    ...
    if exchange is None and bot.account_id:
        exchange = await get_exchange_client_for_account(db, bot.account_id)
    if exchange:
        await cancel_pending_orders_on_exchange(db, exchange, bot_id=bot.id)
```

Optional refactor of existing callers in a follow-up; for this PRP, call cancel at each site without full refactor if cheaper.

### Fix 2 — Seasonality (BUG-1)

**File:** `seasonality_service.py` or router after `auto_manage_bots`

When a bot is disabled, cancel its pending orders. Group disabled bots by `account_id`, one exchange client per account:

```python
# after loop, for each disabled bot_id / account
await cancel_pending_orders_on_exchange(db, exchange, bot_id=bot.id)
```

Pass `db` + optional exchange map into `auto_manage_bots` or cancel in the router after counts (need list of disabled bot objects — return them or cancel inside the loop with a cache of clients).

**Tests:** mock exchange; seasonality disables BTC bot; assert cancel_order for its pending.

### Fix 3 — Delist deactivate (BUG-2)

**File:** `delisted_pair_monitor.py` when `is_active = False` for delisted product_id:

```python
exchange = await get_exchange_client_for_account(db, bot.account_id)
if exchange:
    await cancel_pending_orders_on_exchange(db, exchange, bot_id=bot.id)
```

**Tests:** unit test on monitor path with mock.

### Fix 4 — Panic stop phase (BUG-4)

**File:** `panic_sell_router.py` phase 1 loop:

After deactivating each bot (or once per account after loop), cancel pending for those bot ids.

### Fix 5 — Failsafe force market (BUG-3)

**File:** `_shared.py` `_handle_ai_failsafe`

```python
from app.services.pending_order_cancel import (
    cancel_pending_orders_on_exchange,
    cancel_position_limit_close,
)
await cancel_pending_orders_on_exchange(
    db, exchange, position_ids=[position.id], mark_cancelled=True,
)
await cancel_position_limit_close(exchange, position)

trade, profit_quote, profit_pct = await execute_sell(
    ...,
    force_market=True,
)
# Remove early-return that skips when closing_via_limit (or only after cancel)
```

**Tests:** position with closing_via_limit + failsafe should cancel then force market; no longer return `failsafe_limit_close_already_pending` without attempting cancel.

### Fix 6 — Pending count (BUG-5)

**File:** `position_query_router.py`

```python
PendingOrder.status.in_(("pending", "partially_filled"))
```

### Fix 7 — Dynamic allocation (BUG-6, optional)

On bot create/update validation: if `enable_dynamic_allocation` is True, either 400 with “not implemented” or strip the key and log.

---

## Files

| File | Change |
|------|--------|
| `seasonality_service.py` / `seasonality_router.py` | cancel on disable |
| `delisted_pair_monitor.py` | cancel on deactivate |
| `panic_sell_router.py` | cancel in stop phase |
| `signal_processor/_shared.py` | failsafe force market |
| `position_query_router.py` | pending count |
| `bot_validation_service.py` or crud | dynamic allocation |
| Tests | each fix |
| `CHANGELOG.md` | user-facing |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/services/test_seasonality_service.py \
  tests/services/test_delisted_pair_monitor.py \
  tests/routers/test_panic_sell_router.py \
  tests/trading_engine/test_signal_processor.py \
  tests/position_routers/test_position_query_router.py \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/services/seasonality_service.py \
  app/services/delisted_pair_monitor.py \
  app/position_routers/panic_sell_router.py \
  app/trading_engine/signal_processor/_shared.py
```

---

## Rollback

Code-only. Revert the tag or redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Checklist

1. [ ] Seasonality disable + cancel  
2. [ ] Delist deactivate + cancel  
3. [ ] Panic stop phase cancel  
4. [ ] Failsafe cancel + force_market  
5. [ ] Pending count + optional validation  
6. [ ] Tests + ship  

**Quality score: 8.5/10** — cancel helper exists; main design choice is failsafe market vs limit (recommend market).
