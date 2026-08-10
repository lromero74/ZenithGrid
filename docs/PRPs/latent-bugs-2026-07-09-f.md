# PRP: Latent Bugs Remediation (2026-07-09 pass F)

**Date:** 2026-07-09  
**Baseline:** v3.33.7  
**Source report:** `docs/bug-sweep-2026-07-09-f.md`  
**Priority:** High (seasonality bypass on start)  
**Confidence:** 8.5/10  

---

## Context & Goal

User-facing stop/sell/cancel and bull-flag live I/O were aligned through v3.33.7. Pass F finds **start-path divergence** (seasonality only on HTTP) and **accounting gaps** on alternate open/close paths (bull-flag entry, perps brackets).

Goal:

1. Every bot start path honors seasonality  
2. Bull-flag entries use the same fill-reconcile + Trade standards as DCA buys  
3. Deactivate is one helper (runtime + cancel)  
4. Seasonality mode policy is explicit (disable-only vs re-enable)  

---

## Design decisions

| Topic | Decision |
|-------|----------|
| Start | Shared `activate_bot(db, bot) -> None` raises/returns if seasonality blocks |
| Stop | Shared `deactivate_bot(db, bot, exchange=None)` accumulates runtime, optional cancel |
| Seasonality mode flip | **v1 of this PRP:** disable-only + docs; optional re-enable behind flag in follow-up |
| Bull-flag entry | Reconcile fill; no position without confirmed size; create buy Trade |
| Perps bracket | Create close Trade when booking FILLED bracket |

---

## Implementation Blueprint

### Fix 1 — Shared activate/deactivate (BUG-1, BUG-4)

**New (or extend) module:** e.g. `app/services/bot_lifecycle.py`

```python
async def activate_bot(db, bot) -> None:
    """Start bot or raise ValueError/HTTP-friendly reason if seasonality blocks."""
    from app.bot_routers.bot_control_router import check_seasonality_allows_bot
    # Avoid circular imports: move check_seasonality_allows_bot to seasonality_service
    allowed, reason = await check_seasonality_allows_bot(db, bot)
    if not allowed:
        raise BotStartBlocked(reason)
    now = utcnow()
    bot.is_active = True
    bot.last_started_at = now
    bot.updated_at = now

async def deactivate_bot(db, bot, *, exchange=None, cancel_orders=True) -> None:
    now = utcnow()
    if bot.last_started_at is not None:
        bot.total_running_seconds = (bot.total_running_seconds or 0.0) + (
            now - bot.last_started_at
        ).total_seconds()
        bot.last_started_at = None
    bot.is_active = False
    bot.updated_at = now
    if cancel_orders and exchange is not None:
        await cancel_pending_orders_on_exchange(db, exchange, bot_id=bot.id, ...)
```

**Wire into:**

| Caller | Change |
|--------|--------|
| `bot_control_router` start/stop | Use helpers |
| `telegram_service` start/stop | Use helpers; map block → user message |
| `automation` start/stop_trading/stop_strategies | Use helpers |
| Panic stop phase / seasonality disable | Prefer `deactivate_bot` for runtime |

**Tests:**

- Seasonality on + risk_off: Telegram start of BTC bot fails; HTTP still fails.  
- Automation start same.  
- Automation stop increments `total_running_seconds` when `last_started_at` set.

### Fix 2 — Bull-flag entry reconcile + Trade (BUG-2, WARN-1)

**File:** `bull_flag_processor.py`

After successful order accept:

```python
order_id = ...
filled = await reconcile_order_fill(trading_client, order_id, ...)  # reuse fills_reconciler
if filled.base <= 0:
    log error; do not create position; continue

await _create_buy_trade_record(...)  # or thin wrapper
position = Position(... totals from fill ..., user_id=bot.user_id)
```

Build `TradingClient(monitor.exchange)` if needed.

**Tests:**

- Mock reconcile returns zero → no Position.  
- Mock fill → Trade + Position with fill sizes.  
- No fallback to requested quantity when fill fields empty (fail closed).

### Fix 3 — Seasonality docs / optional re-enable (BUG-3, BUG-6)

**Minimum for this ship:** Update docstrings + user-facing copy to “disables restricted bots on mode change; does not auto-restart.”

**Optional follow-up (separate tag if large):** Store `seasonality_paused=True` when auto-disabled; on flip to allowed mode, set `is_active=True` only for those bots.

### Fix 4 — Perps bracket Trade (BUG-5)

**File:** `perps_monitor.py` after computing profit:

Create `Trade` with side/close fields consistent with `perps_executor` (reuse helper if one exists — check symbol registry first).

**Tests:** Bracket FILLED → one Trade + position closed.

---

## Files

| File | Change |
|------|--------|
| `services/bot_lifecycle.py` (new) or seasonality + control | activate/deactivate SSOT |
| `bot_control_router.py` | use helpers |
| `telegram_service.py` | use helpers |
| `automation/__init__.py` | use helpers |
| `monitor/bull_flag_processor.py` | fill reconcile + Trade |
| `services/perps_monitor.py` | close Trade |
| `services/seasonality_service.py` | docstring clarity |
| Tests | each fix |
| `CHANGELOG.md` | Fixed |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/services/test_telegram_service.py \
  tests/test_automation.py \
  tests/routers/test_bot_control_router.py \
  tests/monitor/test_bull_flag_processor.py \
  tests/services/test_perps_monitor.py \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/services/telegram_service.py \
  app/automation/__init__.py \
  app/monitor/bull_flag_processor.py \
  app/services/perps_monitor.py
```

TDD: seasonality block on Telegram start first (highest user-facing gap).

---

## Rollback

Code-only. Redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Checklist

1. [ ] Shared activate + seasonality on Telegram/automation start  
2. [ ] Shared deactivate + runtime on automation stop  
3. [ ] Bull-flag fill reconcile + Trade; fail closed  
4. [ ] Seasonality docs (or re-enable follow-up)  
5. [ ] Perps bracket Trade  
6. [ ] Tests + CHANGELOG + ship  

**Quality score: 8.5/10** — seasonality bypass is clear; bull-flag reconcile reuses existing helpers; re-enable is the main product fork (keep out of critical path unless user wants auto-restart).
