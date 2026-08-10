# PRP: Latent Bugs Remediation (2026-07-09 pass B)

**Date:** 2026-07-09  
**Baseline:** v3.33.3  
**Source report:** `docs/bug-sweep-2026-07-09-b.md`  
**Priority:** High (force-close)  
**Confidence:** 9/10

---

## Context & Goal

Bulk liquidation paths (panic, sell-all, automation) now cancel exchange orders and force-market. **Per-position** force-close and cancel, and **Telegram stop**, still look complete but leave the same desync holes. Automation start/stop by bot id lacks account scoping.

**Out of scope:** Full short limit-close implementation; CHANGELOG full archaeology.

---

## Implementation Blueprint

### Fix 1 — Force-close market parity (BUG-1 + BUG-4)

**File:** `backend/app/position_routers/position_actions_router.py`

```python
from app.services.pending_order_cancel import (
    cancel_pending_orders_on_exchange,
    cancel_position_limit_close,
)

await cancel_pending_orders_on_exchange(
    db, exchange, position_ids=[position.id], mark_cancelled=True,
)
await cancel_position_limit_close(exchange, position)
position.exit_reason = "manual"

trade, profit_quote, profit_percentage = await engine.execute_sell(
    position=position,
    current_price=current_price,
    signal_data=None,
    force_market=True,
)

if trade is None:
    # Should be rare after force_market; fail closed rather than lie
    raise HTTPException(
        status_code=409,
        detail="Force-close did not produce a market fill; position may still be open. Retry or use Limit Close.",
    )
```

Keep existing limit-only market rejection → bid limit fallback path.

**Tests** (`test_position_actions_router.py`):
- `closing_via_limit=True` → cancel_order called, force_market=True, success only if trade mock non-None.
- assert execute_sell kwargs force_market=True on happy path.

### Fix 2 — Single-position cancel cancels exchange (BUG-2)

**Same router, `cancel_position`:**

```python
exchange = await get_exchange_client_for_account(db, position.account_id)
if exchange:
    await cancel_pending_orders_on_exchange(
        db, exchange, position_ids=[position.id], mark_cancelled=True,
    )
    await cancel_position_limit_close(exchange, position)
position.status = "cancelled"
position.closed_at = utcnow()
await db.commit()
```

**Tests:** pending order + limit_close id → cancel_order awaited; status cancelled.

### Fix 3 — Telegram stop cancels pending (BUG-3)

**File:** `telegram_service.py` `_cmd_stop_bot`

```python
bot.is_active = False
# accumulate running time if last_started_at set (optional parity with stop_bot)
from app.services.exchange_service import get_exchange_client_for_account
from app.services.pending_order_cancel import cancel_pending_orders_on_exchange
exchange = await get_exchange_client_for_account(db, bot.account_id)
if exchange:
    await cancel_pending_orders_on_exchange(db, exchange, bot_id=bot.id)
await db.commit()
```

**Tests:** mock exchange, pending order, assert cancel + is_active False.

### Fix 4 — Automation bot_id account scope (BUG-5)

**File:** `automation/__init__.py`

```python
# stop_strategies
select(Bot).where(Bot.id == bid, Bot.account_id == rule.account_id)

# start_bot
select(Bot).where(Bot.id == bot_id, Bot.account_id == rule.account_id)
```

Optionally validate on rule create in `automation_router.py` for `bot_id` / `bot_ids` ∈ account.

**Tests:** rule on account A cannot stop bot on account B.

### Fix 5 — Dust constant parity (BUG-6, optional low)

Export `DUST_THRESHOLD_USD` via a small settings/public metrics field, **or** add a vitest that documents `0.10` equals backend constant (if exposed via codegen skip — just add comment + single test file constant shared in frontend `constants.ts` matching backend).

Simplest: `frontend/src/constants/dust.ts` with `export const DUST_THRESHOLD_USD = 0.10` used by Portfolio, changelog notes keep in sync with `backend/app/constants.py`.

### Fix 6 — CHANGELOG backfill (optional)

Only if time permits; not blocking release.

---

## Files

| File | Change |
|------|--------|
| `position_actions_router.py` | force-close + cancel |
| `telegram_service.py` | stop cancel |
| `automation/__init__.py` | account scope |
| `automation_router.py` | optional validation |
| `frontend` dust constant | optional |
| Tests as above | |
| `CHANGELOG.md` | Fixed entries |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/position_routers/test_position_actions_router.py \
  tests/services/test_telegram_service.py \
  tests/test_automation.py \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/position_routers/position_actions_router.py \
  app/services/telegram_service.py \
  app/automation/__init__.py
```

**Manual:** Open deal with post-only limit close → Force Close → market fill, no resting order.

---

## Rollback

Code-only; revert the tag or redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Checklist

1. [ ] Force-close cancel + force_market + no false success  
2. [ ] Single cancel exchange cancel  
3. [ ] Telegram stop cancel  
4. [ ] Automation start/stop account filter  
5. [ ] Dust constant / CHANGELOG polish  
6. [ ] Ship  

**Quality score: 9/10** — patterns already exist in panic/sell-all.
