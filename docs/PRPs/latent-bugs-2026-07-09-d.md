# PRP: Latent Bugs Remediation (2026-07-09 pass D)

**Date:** 2026-07-09  
**Baseline:** v3.33.5  
**Source report:** `docs/bug-sweep-2026-07-09-d.md`  
**Priority:** High (engine protective exits)  
**Confidence:** 9/10  

---

## Context & Goal

Passes A–C fixed user-initiated stop/sell/cancel and several background deactivate paths. Pass D found that **in-engine protective exits** (stop-loss / TSL / TTP) can still be blocked by limit-TP design, and multi-pair delist / delete / rebalancer still diverge from assumed behavior.

This PRP restores the product contract:

> Stop-loss and trailing stops always get a real market exit attempt.  
> Delist and delete never leave live maker orders or invent trading pairs.

---

## Design decisions (lock these in)

| Topic | Decision |
|-------|----------|
| Protective exits | Always market: stop-loss, trailing stop-loss, trailing take-profit |
| Detection | Prefer structured `exit_kind` / flags; keep string match as fallback |
| Mark-profit gate | Applies only to non-protective TP path |
| Limit-close + protective | Cancel limit-close + pending, then market (same as failsafe) |
| Empty pairs | `get_trading_pairs()` returns `[]`, never invent `ETH-BTC` at read time |
| Multi-pair delist | Cancel removed products’ orders; empty bot → deactivate + cancel |
| Bot rebalancer | Compute real util in monitor (or fail closed if unavailable) |

---

## Implementation Blueprint

### Fix 1 — Structured protective exit + gate ordering (BUG-1, BUG-3)

**File:** `backend/app/trading_engine/signal_processor/sell_decision.py`

```python
def _is_protective_exit(sell_reason: str) -> bool:
    r = (sell_reason or "").lower()
    return any(
        s in r
        for s in (
            "stop loss",
            "tsl triggered",
            "trailing stop",
            "trailing tp",
            "trailing take profit",
        )
    )
```

In `_decide_and_execute_sell`:

1. After `should_sell`, compute `is_protective = _is_protective_exit(sell_reason)`.
2. **Skip** `_verify_mark_profit_allows_sell` when `is_protective`.
3. **Skip** slippage guard when `is_protective` (or keep if product wants it — recommend skip for SL only).
4. Pass `force_market=is_protective` into `_execute_position_close`.

Optional harden: strategies set `signal_data["exit_kind"] = "stop_loss" | "trailing_stop" | "trailing_tp" | "take_profit"` and prefer that over strings.

**Tests:**

- Limit TP config + reason `"Stop loss triggered…"` → mark gate not called / close with `force_market=True`.
- Reason `"Trailing TP triggered…"` → `force_market=True`.
- Reason `"Take profit target reached…"` → mark gate still applies; `force_market=False`.

---

### Fix 2 — Protective exit cancels limit-close (BUG-2)

**File:** `sell_decision.py` (and optionally `sell_executor.py`)

Replace unconditional `closing_via_limit` hold with:

```python
if position.closing_via_limit and not is_protective:
    # existing dedup hold
    ...
if is_protective and (position.closing_via_limit or needs_pending_cancel):
    await cancel_pending_orders_on_exchange(db, exchange, position_ids=[position.id])
    await cancel_position_limit_close(exchange, position)
```

**Defense in depth in `execute_sell`:** if `force_market` and `closing_via_limit`, clear/cancel before proceeding (or raise if exchange missing) — do not silent-return `None`.

**Tests:**

- `closing_via_limit=True` + stop-loss reason → cancel helpers awaited, then force market.
- `closing_via_limit=True` + normal TP reason → still dedupe hold (no double limit).

---

### Fix 3 — Multi-pair delist cancel + empty deactivate (BUG-4)

**File:** `delisted_pair_monitor.py` multi-pair branch after removing `delisted_pairs`:

1. Cancel pending for affected bot (simplest: `cancel_pending_for_bots` for that bot) **or** filter cancel by `product_id in delisted_pairs` if helper extended.
2. Recompute remaining pairs; if empty:
   - `bot.is_active = False`
   - cancel pending (idempotent)
   - log same style as legacy single-pair path

**Tests:** multi-pair bot loses one product → cancel called; loses all products → inactive + cancel.

---

### Fix 4 — Empty `get_trading_pairs` (BUG-5)

**File:** `models/trading.py`

```python
return []  # no invented default
```

Audit call sites that assume non-empty:

- `trading_engine_v2` product_id init
- `webhook_router` `bot.get_trading_pairs()[0]`
- `batch_analyzer`

Guard with explicit empty checks / 400 where needed.

**Tests:** bot with empty products/product_ids/product_id → `[]`; monitor skips with clear reason.

---

### Fix 5 — delete_bot exchange cancel (BUG-6)

**File:** `bot_crud_router.py` `delete_bot`

```python
# after open-position check
from app.services.pending_order_cancel import cancel_pending_for_bots
await cancel_pending_for_bots(db, [bot])
# optional: refuse if open pending still exist
await db.delete(bot)
```

Also consider blocking delete when open pending remain after cancel failure.

**Tests:** pending order present → cancel invoked before delete; open position still 400.

---

### Fix 6 — Wire bot rebalancer utilization (WARN-1)

**File:** `multi_bot_monitor.py` (and possibly `process_bot` setup)

Before overweight gate, compute util with existing `calculate_budget_utilization` (account-scoped positions + reserved balance). Attach as `bot._monitor_budget_utilization` or better: call helper inline without private attrs.

If util cannot be computed and rebalancer enabled: **fail closed** for new base orders one cycle (log + gate), don’t silently open.

**Tests:** mock util above target + tolerance → pairs filtered to open positions only; util missing → gated (fail closed).

---

### Fix 7 — Continuous seasonality (BUG-7, optional same release)

**Options:**

- A: Background task every N minutes when enabled (preferred).  
- B: Hook from multi_bot_monitor once per cycle (cheaper to wire).

On mode change vs `settings.seasonality_mode`: update setting, `auto_manage_bots` (already cancels), log transition.

**Tests:** mode flip risk_on→risk_off disables BTC bots + cancel.

---

## Files

| File | Change |
|------|--------|
| `trading_engine/signal_processor/sell_decision.py` | protective detection, gate order, cancel before market |
| `trading_engine/sell_executor.py` | force_market vs closing_via_limit defense |
| `services/delisted_pair_monitor.py` | multi-pair cancel + empty deactivate |
| `models/trading.py` | empty pairs `[]` |
| `bot_routers/bot_crud_router.py` | delete cancel |
| `multi_bot_monitor.py` | rebalancer util + optional seasonality tick |
| Call sites of `get_trading_pairs()[0]` | empty-safe |
| Tests | each fix |
| `CHANGELOG.md` | user-facing Fixed entries |

---

## Validation Gates

```bash
cd backend && ./venv/bin/python3 -m pytest \
  tests/trading_engine/test_sell_decision.py \
  tests/trading_engine/test_ai_failsafe.py \
  tests/services/test_delisted_pair_monitor.py \
  tests/models/test_bot_trading_pairs.py \
  tests/test_multi_bot_monitor.py \
  -v --tb=short

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/trading_engine/signal_processor/sell_decision.py \
  app/trading_engine/sell_executor.py \
  app/services/delisted_pair_monitor.py \
  app/bot_routers/bot_crud_router.py \
  app/multi_bot_monitor.py
```

TDD: write failing tests for BUG-1 and BUG-2 first.

---

## Rollback

Code-only. Revert the tag or redeploy the previous tag with the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md).

---

## Checklist

1. [ ] Protective exit detection + skip mark gate (BUG-1)  
2. [ ] Cancel limit-close on protective exit; executor defense (BUG-2)  
3. [ ] TTP force_market (BUG-3)  
4. [ ] Multi-pair delist cancel + empty deactivate (BUG-4)  
5. [ ] `get_trading_pairs` empty list + call-site guards (BUG-5)  
6. [ ] delete_bot cancel (BUG-6)  
7. [ ] Rebalancer util wiring or fail-closed (WARN-1)  
8. [ ] Optional continuous seasonality (BUG-7)  
9. [ ] Tests green, flake8 clean, CHANGELOG, ship  

**Quality score: 9/10** — bugs are localized; main risk is over-forcing market on non-protective reasons if string match is too broad (mitigate with tests + optional `exit_kind`).
