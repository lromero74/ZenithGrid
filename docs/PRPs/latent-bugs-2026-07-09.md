# PRP: Latent Bugs Remediation (2026-07-09)

**Date:** 2026-07-09  
**Baseline:** v3.33.2  
**Source report:** `docs/bug-sweep-2026-07-09.md`  
**Priority:** High (bot Sell All + automation cancel)  
**Confidence for one-pass implementation:** 8.5/10

---

## Context & Goal

After v3.33.1 fixed panic/reset/stop exchange alignment, several **sibling** paths still assume the same guarantees but do not implement them:

- Bot-level **Sell All** (UI) still skips limit-close positions and may not market-sell.
- Automation **cancel_open_orders** queries a non-existent column and wrong attribute — effectively a no-op.
- Automation **stop** does not cancel resting orders (unlike `stop_bot`).
- Public price path still returns 0.0 after authenticated path was hardened.

**Out of scope:** Implementing full short limit-close; full CHANGELOG archaeology (optional); DEX router wiring.

---

## Implementation Blueprint

### Phase 1 — Real-money sell/cancel paths (P0)

#### Fix BUG-1: `sell_all_positions` parity with panic sell

**File:** `backend/app/bot_routers/bot_control_router.py`

Before the sell loop:

```python
from app.services.pending_order_cancel import (
    cancel_pending_orders_on_exchange,
    cancel_position_limit_close,
)

pos_ids = [p.id for p in positions]
await cancel_pending_orders_on_exchange(
    db, exchange, position_ids=pos_ids, mark_cancelled=True,
)
for position in positions:
    await cancel_position_limit_close(exchange, position)
    # ...
    trade, profit_quote, profit_pct = await engine.execute_sell(
        position=position,
        current_price=current_price,
        signal_data=None,
        force_market=True,
    )
```

**Tests** (`backend/tests/routers/test_bot_control_router.py`):
- Position with `closing_via_limit=True` → `cancel_order` called then `execute_sell(..., force_market=True)`.
- Limit TP config still markets (assert force_market).

#### Fix BUG-2: Automation cancel → shared helper

**File:** `backend/app/automation/__init__.py`

Replace body of `execute_cancel_open_orders` with:

```python
from app.services.pending_order_cancel import cancel_pending_orders_on_exchange

config = rule.action_config or {}
bot_id = config.get("bot_id")
result = await cancel_pending_orders_on_exchange(
    db, exchange,
    account_id=rule.account_id if not bot_id else None,
    bot_id=bot_id,
    mark_cancelled=True,
)
await db.commit()
return f"Cancelled {result['cancelled']} open orders (attempted={result['attempted']})"
```

**Tests** (`backend/tests/test_automation.py` or new):
- Seed PendingOrder + bot on account; mock exchange; assert `cancel_order` called with `order.order_id`.
- Prove no reference to `account_id` / `exchange_order_id` on PendingOrder.

#### Fix BUG-5: Automation stop cancels exchange orders

In `execute_stop_trading` / `execute_stop_strategies`, after deactivating each bot:

```python
if exchange is not None:  # need exchange arg or resolve per account
    await cancel_pending_orders_on_exchange(db, exchange, bot_id=bot.id)
```

`execute_stop_trading` currently has no exchange parameter — resolve via `get_exchange_client_for_account(db, rule.account_id)` once per account. `execute_all` already has exchange for some actions; pass it through or fetch inside.

**Tests:** stop rule marks bot inactive and cancels pending order id.

---

### Phase 2 — Price + consistency (P1)

#### Fix BUG-3: Public price fail-closed

**File:** `backend/app/coinbase_api/public_market_data.py`

After computing `price`, if `price <= 0`, raise `ValueError` (match `market_data_api`). Do not cache zeros.

**Tests:** update/add cases in `tests/coinbase_api/test_public_market_data.py` (expect raise, not 0.0).

#### Fix BUG-4: Soft ceiling in indicator_based

**File:** `backend/app/strategies/indicator_based.py`

Use effective flag from kwargs or config consistently:

```python
soft_on = bool(kwargs.get("soft_ceiling_enabled", self.config.get("enable_soft_ceiling", False)))
if soft_on and effective_max_deals is not None and effective_max_deals > 0:
    deal_divisor = effective_max_deals
```

Prefer having `buy_decision` pass `soft_ceiling_enabled=is_soft_ceiling_enabled(bot)` so strategy stays config-agnostic.

#### Fix BUG-6: Canonical cancel status

- Constant: `PENDING_ORDER_STATUS_CANCELED = "canceled"` (model spelling).
- Writers in `limit_order_monitor`, `safety_order_monitor` switch to `"canceled"`.
- Optional one-time migration/script: `UPDATE ... SET status='canceled' WHERE status='cancelled'`.

#### Fix BUG-7: Debt milestones when rate is 0

**File:** `USDebtCard.tsx` — only render Projected Milestones when `debt_per_second > 0`.  
**File:** `formatDebtCountdown` — guard non-finite seconds → `"—"`.

---

### Phase 3 — Polish (P2)

- BUG-8: document legacy short+limit bots; optional config rewrite on bot update.
- BUG-9: optional CHANGELOG backfill for missing tags.

---

## Files to create / modify

| File | Change |
|------|--------|
| `backend/app/bot_routers/bot_control_router.py` | Sell All: cancel + force_market |
| `backend/app/automation/__init__.py` | cancel + stop use shared helper |
| `backend/app/coinbase_api/public_market_data.py` | raise on price ≤ 0 |
| `backend/app/strategies/indicator_based.py` | soft ceiling flag consistency |
| `backend/app/services/limit_order_monitor.py` | status spelling |
| `backend/app/services/safety_order_monitor.py` | status spelling |
| `backend/app/services/pending_order_cancel.py` | optional shared constant |
| `frontend/src/components/cards/USDebtCard.tsx` | hide milestones if rate ≤ 0 |
| `frontend/src/utils/marketSentiment.ts` | non-finite countdown guard |
| Tests as above | |
| `CHANGELOG.md` | user-facing Fixed entries |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/routers/test_bot_control_router.py \
  tests/test_automation.py \
  tests/services/test_pending_order_cancel.py \
  tests/coinbase_api/test_public_market_data.py \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/bot_routers/bot_control_router.py \
  app/automation/__init__.py \
  app/coinbase_api/public_market_data.py \
  app/strategies/indicator_based.py

cd frontend && npx vitest run src/utils/marketSentiment.test.ts && npx tsc --noEmit
```

**Manual:** Bot with post-only limit close open → Sell All → exchange cancel then market fill; position closed.

---

## Commercialization Check

- [x] Multi-user: automation/cancel scoped by account_id via bot join  
- [x] No new secrets  
- [x] Correct liquidation paths are table stakes for paid real-money use  

---

## Rollback Plan

- Code-only; no schema required for P0/P1 (status spelling migration optional).  
- `git revert` merge or redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).
- Frontend-only pieces: rollback dist with `activate-frontend-release.sh --rollback`.

---

## Implementation checklist

1. [ ] BUG-1 sell_all cancel + force_market + tests  
2. [ ] BUG-2 automation cancel → helper + tests  
3. [ ] BUG-5 automation stop cancel + tests  
4. [ ] BUG-3 public price raise + tests  
5. [ ] BUG-4 soft ceiling consistency  
6. [ ] BUG-6/7 spelling + debt rate 0  
7. [ ] CHANGELOG + ship  

---

## Quality score: 8.5/10

Root causes are localized; shared `pending_order_cancel` already exists. Main risk is automation stop needing an exchange client when rules fire without one — handle with clear log + skip cancel if no exchange.
