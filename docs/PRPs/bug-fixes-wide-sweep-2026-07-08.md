# PRP: Bug Fixes from Wide Sweep (v3.31.7)

**Date:** 2026-07-08
**Priority:** Medium
**Scope:** Fix 4 bugs + 1 warning from the wide bug sweep

---

## Problem

A broad bug sweep of the ZenithGrid codebase found 4 bugs and 6 warnings. The bugs are not causing active failures but represent latent issues that could surface under edge conditions. The most impactful are BUG-1 (grace SOs silently disabled) and BUG-2 (typo in allowed_categories silently blocks all trading).

---

## Fixes

### Fix 1: Grace safety orders when max_safety_orders=0 (BUG-1, medium)

**File:** `backend/app/strategies/indicator_based.py:623-625`

Move the "safety orders disabled" check to use `effective_max_safety_orders` instead of raw `max_safety`:

```python
# Before:
max_safety = self.config.get("max_safety_orders", 5)
if max_safety == 0:
    return False, 0.0, "Safety orders disabled"

# After:
max_safety = self.config.get("max_safety_orders", 5)
effective_max = effective_max_safety_orders(self.config)
if effective_max == 0:
    return False, 0.0, "Safety orders disabled"
```

**Test:** Add test in `test_indicator_based.py` — bot with `max_safety_orders=0, grace_safety_orders=2` should allow DCA.

### Fix 2: Validate per-bot allowed_categories (BUG-2, medium)

**File:** `backend/app/routers/bot_crud_router.py` (create + update handlers)

Add validation after strategy_config validation:
```python
allowed = strategy_config.get("allowed_categories", [])
if allowed:
    invalid = [c for c in allowed if c.upper() not in VALID_CATEGORIES]
    if invalid:
        raise HTTPException(400, f"Invalid allowed_categories: {invalid}. Valid: {VALID_CATEGORIES}")
```

**Test:** Add test in `test_bot_crud_router.py` — POST with `allowed_categories: ["INVALID"]` returns 400.

### Fix 3: Guard ZeroDivisionError for legacy bots (BUG-3, low)

**File:** `backend/app/strategies/indicator_based.py:510`

```python
# Before:
deal_divisor = self.config.get("max_concurrent_deals", 1)

# After:
deal_divisor = max(self.config.get("max_concurrent_deals", 1), 1)
```

### Fix 4: Stagger scheduler jobs (WARN-1, medium)

**File:** `backend/app/scheduler.py:178`

Change coin_review `next_run_time` from `+30min` to `+60min` to avoid race with delist_risk_classifier at `+30min`:

```python
next_run_time=startup_time + timedelta(minutes=60),  # was 30
```

### Fix 5: Warn on budget_percentage=0 (BUG-4, low)

**File:** `frontend/src/components/trading/DCABudgetConfigForm.tsx`

Show a yellow warning when budget_percentage is 0: "Budget is 0% — bot will not trade unless wallet balance is available."

---

## Verification

1. `cd backend && source venv/bin/activate && python -m pytest tests/strategies/test_indicator_based.py tests/routers/test_bot_crud_router.py -v`
2. `cd backend && python -m flake8 --max-line-length=120 app/strategies/indicator_based.py app/routers/bot_crud_router.py app/scheduler.py`
3. `cd frontend && npx tsc --noEmit && npx vitest run`
4. Deploy the tagged release through Fedora's `zenithgrid-local.service` process, activating the immutable frontend artifact before restarting the manager.
