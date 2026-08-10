# PRP: Latent Bugs Remediation (2026-07-09 pass E)

**Date:** 2026-07-09  
**Baseline:** v3.33.6  
**Source report:** `docs/bug-sweep-2026-07-09-e.md`  
**Priority:** High (bull-flag live path broken; rebalancer over-block)  
**Confidence:** 9/10  

---

## Context & Goal

Passes A–D fixed shared stop/sell/cancel and engine protective exits for the **signal processor** path. Bull-flag uses a **parallel monitor path** that still invents exchange APIs and skips the sell executor. Pass D’s rebalancer util fix also fail-closes incorrectly for the common `% budget` bot model.

Restore:

1. Bull-flag entries and exits work on real `ExchangeClient`  
2. Stopped bull-flag bots only manage exits  
3. Rebalancer util matches `get_reserved_balance` semantics  

---

## Design decisions

| Topic | Decision |
|-------|----------|
| Bull-flag I/O | Prefer shared buy/sell executors (or at minimum `create_market_order` + fill reconcile) |
| Tests | Never mock methods that do not exist on `ExchangeClient` |
| Stopped bots | Entries gated on `bot.is_active`; exits always allowed when positions open |
| Rebalancer reserved | `get_reserved_balance(aggregate)` with account-scoped budget; fail closed only if aggregate fetch fails |

---

## Implementation Blueprint

### Fix 1 — Bull-flag entry (BUG-1, BUG-5, BUG-6) — TDD first

**File:** `backend/app/monitor/bull_flag_processor.py`

1. Replace `create_market_buy_order` with one of:

```python
order = await monitor.exchange.create_market_order(
    product_id=product_id,
    side="BUY",
    funds=f"{usd_amount:.2f}",  # or size after product precision
)
```

2. Only create/open position after success + reconcile filled size/price from order response (or `get_order`).

3. Set `user_id=bot.user_id`, freeze `strategy_config_snapshot`, set initial balances / max_quote similarly to `position_manager` (or call into it with pattern_data).

4. Budget:

```python
aggregate_val = await monitor.exchange.calculate_market_budget(
    quote_currency,  # ensure account_id on client
)
usd_amount = bot.get_reserved_balance(aggregate_val) / max_concurrent  # or product-defined split
# Prefer bot.budget_percentage via get_reserved_balance over strategy_config defaults
```

5. Prefer routing through existing buy path if low-risk; else minimal create_market_order + Trade row.

**Tests:**

- Assert `create_market_order` called with `side="BUY"` (not `create_market_buy_order`).  
- Success path creates Position with `user_id`.  
- Failure / missing method not assumed.  
- Optional: real MagicMock **spec=ExchangeClient** so invented methods fail.

### Fix 2 — Bull-flag exit (BUG-2)

**File:** `bull_flag_processor.py` exit branch

```python
from app.strategies import StrategyRegistry
from app.trading_engine_v2 import StrategyTradingEngine
from app.services.pending_order_cancel import (
    cancel_pending_orders_on_exchange,
    cancel_position_limit_close,
)

await cancel_pending_orders_on_exchange(
    db, monitor.exchange, position_ids=[position.id], mark_cancelled=True,
)
await cancel_position_limit_close(monitor.exchange, position)

strategy = StrategyRegistry.get_strategy(bot.strategy_type, bot.strategy_config or {})
engine = StrategyTradingEngine(
    db=db, exchange=monitor.exchange, bot=bot, strategy=strategy,
    product_id=position.product_id,
)
trade, profit_quote, profit_pct = await engine.execute_sell(
    position, current_price, signal_data={"exit_kind": "trailing_stop"},
    force_market=True,
)
if trade is None and position.status != "closed":
    # do not mark closed; log error
    ...
```

**Tests:** force_market path; position not closed when sell returns no fill; Trade created when mocked executor returns trade.

### Fix 3 — Stopped bot no new entries (BUG-3)

```python
# After exit loop:
if not bot.is_active:
    await db.commit()  # exit logs
    return results  # skip scan/entry
```

**Tests:** inactive bot with open position → exits run, `create_market_order` BUY not called, scan may be skipped.

### Fix 4 — Rebalancer util SSOT (BUG-4)

**File:** `multi_bot_monitor.py`

When `bot_rebalancer_enabled`:

```python
quote = bot.get_quote_currency()
try:
    aggregate = await self.exchange.calculate_market_budget(quote)
    reserved = bot.get_reserved_balance(aggregate)
except Exception:
    reserved = None

if reserved and reserved > 0:
    total_spent = sum(deployed_quote(p) for p in open_positions)  # use SSOT helper if exists
    bot._monitor_budget_utilization = (total_spent / reserved) * 100.0
else:
    bot._monitor_budget_utilization = None  # fail closed only when truly unknown
```

Gate math already uses util × budget_percentage for “actual portfolio %” — verify formula still matches product intent with percentage bots; document.

**Tests:**

- `budget_percentage=20`, `reserved_usd_balance=0`, aggregate mocked, spent under target → not overweight.  
- Aggregate fetch fails → fail closed.  
- Overweight case still blocks.

### Fix 5 — Automation sold count (WARN-1, optional)

Only increment when trade or `pos.status == "closed"`.

---

## Files

| File | Change |
|------|--------|
| `monitor/bull_flag_processor.py` | entry API, exit via engine, is_active gate, user_id/budget |
| `multi_bot_monitor.py` | rebalancer util via get_reserved_balance |
| `automation/__init__.py` | optional sold count |
| `tests/monitor/test_bull_flag_processor.py` | rewrite mocks to real API |
| `tests/test_multi_bot_monitor.py` or rebalancer tests | util cases |
| `CHANGELOG.md` | user-facing Fixed |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/monitor/test_bull_flag_processor.py \
  tests/test_multi_bot_monitor.py \
  tests/trading_engine/test_sell_decision.py \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/monitor/bull_flag_processor.py \
  app/multi_bot_monitor.py
```

TDD order: failing entry test (no `create_market_buy_order`) → implement → exit → stop gate → rebalancer util.

---

## Rollback

Code-only. Redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Checklist

1. [ ] Bull-flag entry: real market buy + tests with ExchangeClient surface  
2. [ ] Bull-flag exit: force_market via engine + no silent close without fill  
3. [ ] Stopped bull-flag: exits only  
4. [ ] Rebalancer util for %-budget bots  
5. [ ] Position user_id / budget SSOT  
6. [ ] CHANGELOG + ship  

**Quality score: 9/10** — bugs are localized to bull_flag + one monitor util formula; risk is over-refactoring entry into full buy_executor (acceptable if minimal create_market_order path is solid first).
