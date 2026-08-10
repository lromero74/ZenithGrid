# PRP: Latent Bugs Remediation (2026-07-09 pass G)

**Date:** 2026-07-09  
**Baseline:** v3.33.8  
**Source report:** `docs/bug-sweep-2026-07-09-g.md`  
**Priority:** High (cancel integrity)  
**Confidence:** 9/10  

---

## Context & Goal

Stop/start parity improved through v3.33.8, but the shared cancel helper **lies to the DB when the exchange refuses cancel**, and background deactivators still skip runtime stats. Fix cancel truthfulness first, then lifecycle completeness.

---

## Design decisions

| Topic | Decision |
|-------|----------|
| Cancel DB status | Mark `canceled` **only** when exchange cancel succeeds **or** `get_order` confirms terminal CANCELLED/FILLED |
| Cancel failure | Leave status pending/partially_filled; log + count failed; optional retry 2–3× |
| Limit-close on stop | Always attempt `cancel_position_limit_close` for open positions on that bot |
| Seasonality/delist | Use `deactivate_bot(..., cancel_orders=False)` when cancel already done separately, or full deactivate with cancel |
| Clone | Copy config columns including rebalancer + market_type |

---

## Implementation Blueprint

### Fix 1 — Honest cancel (BUG-1, WARN-1) — TDD first

**File:** `pending_order_cancel.py`

```python
ok = await cancel_exchange_order_id(exchange, order_id)
if not ok:
    # optional: re-check get_order status
    # if still OPEN → do NOT mark canceled
    failed += 1
    continue
order.status = "canceled"
order.canceled_at = now
cancelled += 1
```

Add optional `max_retries=2` with short backoff on cancel_exchange_order_id failures.

**Tests:**

- Mock cancel fails → PendingOrder stays `pending`.  
- Mock cancel succeeds → `canceled`.  
- Optional: cancel fails but get_order returns CANCELLED → may mark canceled.

### Fix 2 — Clear limit-close on bot cancel (BUG-3)

**File:** `pending_order_cancel.cancel_pending_for_bots` and/or `bot_lifecycle.deactivate_bot`

After bot-scoped pending cancel:

```python
result = await db.execute(
    select(Position).where(
        Position.bot_id == bot.id,
        Position.status == "open",
        Position.closing_via_limit.is_(True),
    )
)
for pos in result.scalars().all():
    await cancel_position_limit_close(exchange, pos)
```

**Tests:** Position with `closing_via_limit` + limit_close_order_id after deactivate → flags cleared; cancel_order called for that id.

### Fix 3 — Seasonality / delist use lifecycle (BUG-2)

**Files:** `seasonality_service.auto_manage_bots`, `delisted_pair_monitor`

Prefer:

```python
from app.services.bot_lifecycle import deactivate_bot
# when disabling:
await deactivate_bot(db, bot, cancel_orders=False)  # caller cancels batch
```

Or deactivate with cancel and remove duplicate cancel_pending_for_bots if redundant.

**Tests:** Bot with `last_started_at` set → after seasonality disable, `last_started_at is None` and `total_running_seconds` increased.

### Fix 4 — Clone fields (BUG-4)

**File:** `bot_crud_router.clone_bot`

```python
market_type=original_bot.market_type,
bot_rebalancer_enabled=original_bot.bot_rebalancer_enabled,
bot_rebalancer_target_pct=original_bot.bot_rebalancer_target_pct,
```

**Tests:** Clone asserts those fields match.

### Fix 5 — Webhook docs (BUG-5, optional)

Comment/schema description: quantity is informational only unless implementing size override.

---

## Files

| File | Change |
|------|--------|
| `services/pending_order_cancel.py` | honest cancel; optional limit-close sweep helper |
| `services/bot_lifecycle.py` | limit-close clear on deactivate |
| `services/seasonality_service.py` | deactivate_bot for runtime |
| `services/delisted_pair_monitor.py` | deactivate_bot for runtime |
| `bot_routers/bot_crud_router.py` | clone fields |
| Tests | each fix |
| `CHANGELOG.md` | Fixed |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/services/test_pending_order_cancel.py \
  tests/services/test_bot_lifecycle.py \
  tests/services/test_seasonality_service.py \
  tests/test_delisted_pair_monitor.py \
  tests/routers/test_bot_crud_router.py::TestCloneBot \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/services/pending_order_cancel.py \
  app/services/bot_lifecycle.py \
  app/services/seasonality_service.py \
  app/services/delisted_pair_monitor.py
```

If `test_pending_order_cancel.py` missing, add it (TDD for BUG-1).

---

## Rollback

Code-only. Redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Checklist

1. [ ] Cancel only marks canceled on exchange success (or confirmed terminal)  
2. [ ] Limit-close flags cleared on bot stop  
3. [ ] Seasonality/delist runtime via deactivate_bot  
4. [ ] Clone rebalancer + market_type  
5. [ ] Tests + CHANGELOG + ship  

**Quality score: 9/10** — BUG-1 is clear and high impact; main product choice is whether failed cancel should alert the user (recommend log + leave pending).
