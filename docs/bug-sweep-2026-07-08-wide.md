# Bug Sweep Report — v3.31.7 (Wide Sweep)

**Date:** 2026-07-08
**Scope:** Full codebase sweep across trading engine, strategy, scheduler, API routers, exchange clients, frontend, price feeds, cross-account scoping, TODOs
**Method:** Delegated subagent code review + manual verification

---

## Summary

| Category | PASS | BUG | WARNING | TODO |
|----------|------|-----|---------|------|
| 1. Trading engine | 4 | 1 | 1 | 0 |
| 2. Strategy | 2 | 1 | 1 | 0 |
| 3. Scheduler | 1 | 0 | 1 | 0 |
| 4. API routers | 2 | 1 | 0 | 0 |
| 5. Exchange clients | 2 | 0 | 1 | 0 |
| 6. Frontend loading/errors | 2 | 0 | 0 | 0 |
| 7. Frontend form validation | 2 | 1 | 1 | 0 |
| 8. Price feeds | 2 | 0 | 1 | 0 |
| 9. Cross-account scoping | 3 | 0 | 0 | 0 |
| 10. TODOs | 0 | 0 | 0 | 4 |
| **Total** | **20** | **4** | **6** | **4** |

---

## Bugs (Fixable)

### BUG-1 [medium] — Grace safety orders disabled when max_safety_orders=0
**File:** `backend/app/strategies/indicator_based.py:623-625`

`_check_dca_conditions` has an early return `if max_safety == 0: return False, "Safety orders disabled"` that fires BEFORE `effective_max_safety_orders` is computed. When `max_safety_orders=0` but `grace_safety_orders>0`, the function short-circuits and grace SOs never fire. The `effective_max_safety_orders` function correctly returns `0 + grace = grace`, but this result is never reached.

**Fix:** Check `effective_max_safety_orders` instead of raw `max_safety`:
```python
effective_max = effective_max_safety_orders(self.config)
if effective_max == 0:
    return False, 0.0, "Safety orders disabled"
```

### BUG-2 [medium] — Per-bot allowed_categories not validated
**File:** `backend/app/routers/bot_crud_router.py` (bot create/update)

Bot `strategy_config.allowed_categories` is never validated against `VALID_CATEGORIES`. A typo (e.g. `["APROVED"]` missing a P) silently blocks all trading — the user sees "X is BLACKLISTED (blocked)" with no indication why. The global `/blacklist/categories` endpoint validates, but the per-bot config does not.

**Fix:** Add validation in `bot_crud_router.py` create/update handlers:
```python
allowed = strategy_config.get("allowed_categories", [])
invalid = [c for c in allowed if c.upper() not in VALID_CATEGORIES]
if invalid:
    raise HTTPException(400, f"Invalid allowed_categories: {invalid}. Valid: {VALID_CATEGORIES}")
```

### BUG-3 [low] — ZeroDivisionError when max_concurrent_deals=0 (legacy bots)
**File:** `backend/app/strategies/indicator_based.py:510`

`deal_divisor = self.config.get("max_concurrent_deals", 1)` lacks a `max(..., 1)` guard. The API validates `min_value=1` for new bots, but legacy bots or direct DB manipulation could set 0, causing a ZeroDivisionError at line 512. The `_shared.py:332` path already has `max(..., 1)`.

**Fix:** `deal_divisor = max(self.config.get("max_concurrent_deals", 1), 1)`

### BUG-4 [low] — budget_percentage=0 accepted with no warning
**File:** `frontend/src/components/trading/DCABudgetConfigForm.tsx`, `backend/app/routers/schemas.py:28`

A bot with `budget_percentage=0` is accepted by the backend and frontend. The bot appears active but never trades because `_calculate_budget` falls back to wallet balance which may be 0. No clear feedback to the user.

**Fix:** Frontend: show a warning when budget_percentage=0. Backend: optionally reject or warn.

---

## Warnings (Monitor)

### WARN-1 [medium] — Scheduler race: coin_review and delist_risk_classifier fire at same time
**File:** `backend/app/scheduler.py:106,178`

Both jobs have `next_run_time = startup_time + timedelta(minutes=30)`. Both write to global `BlacklistedCoin` rows. The precedence guards minimize damage, but a last-commit-wins race is possible on first startup.

**Fix:** Stagger coin_review to `+45min` or `+60min`.

### WARN-2 [medium] — get_ticker can return 0.0 prices
**File:** `backend/app/coinbase_api/market_data_api.py:87-100`

When best_bid/best_ask are missing or zero, `get_current_price` falls back to `trades[0].price` or `0.0`. A 0.0 price propagates into profit calculations and sell decisions.

**Fix:** Add a guard in `get_current_price` to raise or return None when price is 0.

### WARN-3 [low] — enable_dynamic_allocation silently ignored
**File:** `backend/app/strategies/indicator_based.py:483-487`

Feature is exposed in config but does nothing. Users who enable it get static behavior with only a log warning.

### WARN-4 [low] — get_btc_usd_price None in logs
**File:** `backend/app/trading_engine/signal_processor/buy_decision.py:452-455`

When the exchange call fails, `btc_usd_price = None` is used for logging only. Safe but logs show "None".

### WARN-5 [low] — AggregatedPrice.all_quotes defaults to None
**File:** `backend/app/price_feeds/aggregator.py:40`

Dataclass field defaults to `None` instead of empty list. Only matters if constructed outside `get_best_prices`.

### WARN-6 [low] — Soft ceiling max_concurrent_deals < 1 via API
Not possible via UI or validation, but `calculate_soft_ceiling` already clamps to `max(1, ...)`.

---

## TODOs (Known incomplete features)

1. `exchange_service.py:278` — DEX router not wired
2. `buy_executor.py:1035` — Short close limit orders not implemented
3. `dex_client.py:290,305,815` — DEX token conversion, USD value, receipt querying
4. Various DEX features incomplete

---

## PASS Areas

- **Cross-account scoping:** All position, bot, trade, and order queries properly filter by account_id or bot_id. No leaks found.
- **429 rate limit handling:** Coinbase client has exponential backoff retry + circuit breaker. Well implemented.
- **Frontend 401/403:** Centralized axios interceptor handles token refresh and force-logout. Good.
- **Frontend loading states:** Components consistently handle loading and error states.
- **Price feed aggregator:** Handles single exchange and all-failures correctly.
- **Bidirectional mode:** Simultaneous long+short signals handled by neutral zone.
- **Budget=0 handling:** Strategy catches amount <= 0 and returns safe no-trade result.
- **Position with no trades:** DCA reference price falls back to 0 safely.