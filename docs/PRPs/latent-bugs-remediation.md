# PRP: Latent Bugs Remediation (Assumed-Working Paths)

**Date:** 2026-07-08  
**Baseline:** v3.33.0  
**Source report:** `docs/bug-sweep-2026-07-08-latent.md`  
**Priority:** High (real-money order races + history reset integrity)  
**Confidence for one-pass implementation:** 8/10

---

## Context & Goal

Several features look complete (Reset Trade History, panic sell, market sell balance clamp, account purge, bot stop/cancel) but diverge from documented single sources of truth or leave live exchange state out of band. Operators and the UI assume a “clean slate” or “sold at market” means exchange + DB agree. They do not.

**Who benefits:** Anyone trading live with limit/post-only exits, anyone using Reset Trade History or panic sell, multi-user hosts with seasonality, portfolio totals accuracy.

**Out of scope for this PRP:**
- Implementing full short limit-close (BUG-11) — track separately or gate config only
- Full `enable_dynamic_allocation` feature (BUG-9) — hide toggle only
- DEX router wiring
- Re-fixing already-shipped v3.31.x blacklist/grace-SO items

---

## Implementation Blueprint

Ship as **two tagged releases** (or one if preferred):  
- **P0** real-money safety (BUG-3, BUG-2 stop/cancel exchange cancel, BUG-4)  
- **P1** reset/purge SSOT + reserved + seasonality + dust + docs (BUG-1, BUG-5, BUG-6, BUG-7, PROC-1, lows)

### Phase 0 — Shared helpers (do first)

**A. Exchange cancel helper (single place)**  
Reuse patterns from `backend/app/automation/__init__.py` (`cancel_open_orders`) and `sell_executor` best-effort cancel.

```python
# e.g. app/services/pending_order_cancel.py
async def cancel_pending_orders_on_exchange(
    db, exchange, *, bot_id=None, account_id=None, position_ids=None
) -> dict:
    """Load PendingOrder rows (status pending/partially_filled), cancel on exchange,
    mark cancelled/orphaned in DB. Best-effort; collect errors; never invent fills."""
```

Call sites must use this instead of ad-hoc delete-without-cancel.

**B. Extend `purge_account_history` (authoritative)**  
In `account_purge.py`:

1. Keep existing child→parent deletes.  
2. Expand bot update to zero:
   - `reserved_btc_balance`, `reserved_usd_balance`
   - `reserved_usd_for_longs`, `reserved_btc_for_shorts`
   - optionally clear `soft_ceiling_effective_max`  
3. Add optional flag or companion function for “product reset” extras:
   - deactivate bots, zero `total_running_seconds`, clear `last_*` timestamps  
   so the HTTP endpoint doesn’t reimplement deletes.

```python
async def purge_account_history(
    db, account_id, *, reset_bot_runtime: bool = False
) -> Dict[str, int]:
    ...
    values = dict(
        reserved_btc_balance=0.0,
        reserved_usd_balance=0.0,
        reserved_usd_for_longs=0.0,
        reserved_btc_for_shorts=0.0,
    )
    if reset_bot_runtime:
        values.update(
            is_active=False,
            total_running_seconds=0.0,
            last_signal_check=None,
            last_ai_check=None,
            last_started_at=None,
            updated_at=utcnow(),
        )
    await db.execute(update(Bot).where(Bot.account_id == account_id).values(**values))
```

Update `scripts/purge_account.py` docstring if behavior expands.

---

### Phase 1 — P0 real-money (BUG-3, BUG-2 partial, BUG-4)

#### Fix BUG-3: Panic market sell must cancel resting limit close first

**File:** `backend/app/position_routers/panic_sell_router.py`

Before clearing flags / `force_market` sell:

```python
order_id = position.limit_close_order_id
if position.closing_via_limit and order_id:
    try:
        if hasattr(exchange, "cancel_order"):
            await exchange.cancel_order(order_id)
    except Exception as e:
        logger.warning("panic sell: cancel limit close %s failed: %s", order_id, e)
    # mark matching PendingOrder cancelled if present
position.closing_via_limit = False
position.limit_close_order_id = None
# then execute_sell(..., force_market=True)
```

Also cancel **entry** pending orders for those positions (safety/entry limits) via the shared helper before selling, so maker bids aren’t still live.

**Tests:**  
- Panic sell with `closing_via_limit=True` and a mock exchange: assert `cancel_order` called with that id **before** market sell.  
- If cancel fails, still attempt market sell but clamp to available balance (document behavior).

#### Fix BUG-2 (stop / cancel): cancel exchange orders

| Path | Change |
|------|--------|
| `stop_bot` | After deactivating, cancel pending orders for that bot on exchange (best-effort). |
| `cancel_all_positions` | Cancel pending orders for those positions, then mark positions cancelled. |
| Panic `action=cancel` | Same: cancel exchange first, then DB cancel. |

UI copy (optional but recommended): note that resting limit/post-only orders are cancelled on the exchange.

**Tests:** mock exchange `cancel_order` called for each pending `order_id`.

#### Fix BUG-4: Market sell clamp + response + fresh balance

**File:** `backend/app/routers/trading_router.py`

```python
bal_info = await exchange.get_balance(base_asset, force_fresh=True)  # TypeError fallback
available = float(bal_info.get("available", 0) or 0)
# reuse clamp_sell_base_amount(recorded=request.size, available=..., precision=...)
sell_size, clamped = clamp_sell_base_amount(...)
...
return { ..., "size": sell_size, "requested_size": request.size, "clamped": clamped, ... }
```

**Tests:**  
- Request 10, available 7 → size sold 7 * haircut floored; response size matches.  
- Stale-cache regression: force_fresh path unit-tested with mock.

---

### Phase 2 — P1 reset SSOT + multi-user + polish (BUG-1, BUG-5, BUG-6, BUG-7, lows)

#### Fix BUG-1 + BUG-5: Reset uses purge

**File:** `accounts_mutation_router.py` `reset_trade_history`

```python
# After MFA + ACL:
# 1) Optional hard guard: refuse if open positions and not force? 
#    Prefer: cancel open exchange orders for account, then purge.
exchange = await get_exchange_client_for_account(db, account_id)
if exchange:
    await cancel_pending_orders_on_exchange(db, exchange, account_id=account_id)

counts = await purge_account_history(db, account_id, reset_bot_runtime=True)
return {"message": "...", "deleted": counts, "bots_preserved": ...}
```

**Delete** the duplicated delete blocks (~828–941). Keep MFA, confirm, ACL, logging.

**Frontend** `ResetTradeHistoryModal.tsx`:  
- Warn if account has open positions or pending orders (fetch counts).  
- Copy: “Does not sell holdings. Cancels resting bot orders on the exchange. Liquidate first if you want a flat wallet.”

**Tests (`test_reset_trade_history.py`):**  
- Assert reserved_* all zero after reset.  
- Assert bidirectional reserved zero.  
- Assert `purge_account_history` is the path (or behavioral parity with CLI purge).  
- Cross-account isolation unchanged.  
- `cancel_order` called when pending rows exist.

#### Fix BUG-6: Seasonality scope

**File:** `seasonality_router.py`

- Default `scope="own"`.  
- If `scope=="all"`: require superuser (or a dedicated platform permission).  
- Test: non-superuser with settings:write cannot disable other users’ bots.

#### Fix BUG-7: Dust threshold

- Introduce one constant (e.g. `DUST_THRESHOLD_USD = 0.10`) used by Portfolio UI and `MIN_USD_BALANCE_FOR_AGGREGATE` (or rename and document).  
- Align backend aggregate skip with the same value unless there is a deliberate reason for two thresholds (if so, document in DOMAIN_KNOWLEDGE).

#### Fix BUG-8: Soft ceiling helper

**File:** `buy_decision.py`

```python
effective_max_deals = (
    bot.soft_ceiling_effective_max if is_soft_ceiling_enabled(bot) else None
)
```

#### Fix BUG-9 (minimal): Hide no-op

Remove or mark experimental/hidden `enable_dynamic_allocation` in `indicator_params.py` until implemented (log-only is fine for advanced JSON config).

#### Fix BUG-10 (minimal): Price 0.0

In `get_current_price`, if final `price <= 0`, raise `ValueError` (or return None and update type). Audit high-traffic callers to fail closed.

#### Fix BUG-12 (optional in this PRP)

Add FastAPI exception handler that sets the same security headers as middleware on 500.

#### PROC-1: CHANGELOG backfill

Add `## [v3.31.2]` … `## [v3.33.0]` sections from tag messages (user-facing language), then keep current for next ship.

---

## Files to create / modify

| File | Change |
|------|--------|
| `backend/app/services/pending_order_cancel.py` | **New** shared cancel helper |
| `backend/app/services/account_purge.py` | Zero all reservations; optional bot runtime reset |
| `backend/app/routers/accounts_mutation_router.py` | Reset → cancel + purge |
| `backend/app/position_routers/panic_sell_router.py` | Cancel limit close before market sell |
| `backend/app/bot_routers/bot_control_router.py` | stop + cancel-all cancel exchange |
| `backend/app/routers/trading_router.py` | force_fresh, haircut, response size |
| `backend/app/routers/seasonality_router.py` | default own + superuser for all |
| `backend/app/trading_engine/signal_processor/buy_decision.py` | `is_soft_ceiling_enabled` |
| `backend/app/coinbase_api/market_data_api.py` | reject price ≤ 0 |
| `backend/app/constants.py` | dust threshold alignment |
| `frontend/src/pages/Portfolio.tsx` | import shared threshold if exposed, or document parity |
| `frontend/src/components/account/ResetTradeHistoryModal.tsx` | warnings / copy |
| `backend/tests/routers/test_reset_trade_history.py` | reserved + cancel + SSOT |
| `backend/tests/routers/test_panic_sell_*.py` or new | cancel-before-sell |
| `backend/tests/routers/test_trading_router.py` | market sell clamp response |
| `backend/tests/services/test_account_purge.py` | bidirectional reserved |
| `backend/tests/routers/test_seasonality_*.py` | scope default / ACL |
| `CHANGELOG.md` | backfill + new fix entries |
| `docs/architecture/backend.json` | if new service module (architecture-sync) |

---

## Validation Gates

```bash
# Unit / integration (targeted)
cd backend && ./venv/bin/python3 -m pytest \
  tests/routers/test_reset_trade_history.py \
  tests/services/test_account_purge.py \
  tests/routers/test_trading_router.py \
  tests/trading_engine/test_soft_ceiling_config.py \
  -v --tb=short

# Lint touched Python
./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/services/account_purge.py \
  app/services/pending_order_cancel.py \
  app/routers/accounts_mutation_router.py \
  app/position_routers/panic_sell_router.py \
  app/bot_routers/bot_control_router.py \
  app/routers/trading_router.py \
  app/routers/seasonality_router.py

# Frontend
cd frontend && npx tsc --noEmit

# Symbol registry if new functions added
python scripts/symbol_registry.py --check cancel_pending_orders_on_exchange
python scripts/symbol_registry.py --write   # if new symbols intentional
```

**Manual prod-safe checks (paper or small account):**
1. Place post-only limit close → panic sell → only one fill; no residual order on Coinbase.  
2. Reset with no open positions → reserved free; bots stopped.  
3. Portfolio market sell of full available → success; response size ≤ available.

---

## Commercialization Check

- [x] Works for multiple users? (seasonality scope fix is required for multi-tenant)  
- [x] Credentials stored securely? (no change)  
- [x] Would users pay for this? (correctness of panic/reset is table stakes for real money)

---

## Rollback Plan

- **Code only:** revert the release commit / tag; no schema migrations expected.  
- **If mid-reset production incident:** do **not** re-run reset; restore from latest `pg_dump -Fc` if history was needed; exchange orders can be cancelled manually on Coinbase Advanced Trade.  
- Before any purge/reset on prod:  
  `pg_dump -Fc -h 127.0.0.1 -U zenithgrid_app zenithgrid > ~/backup-pre-reset-$(date +%s).dump`

---

## Implementation order (checklist)

1. [ ] Shared `cancel_pending_orders_on_exchange` + tests  
2. [ ] Panic sell cancel-before-market (BUG-3) + tests  
3. [ ] Market sell clamp/response/force_fresh (BUG-4) + tests  
4. [ ] stop_bot / cancel_all / panic cancel use cancel helper (BUG-2)  
5. [ ] Extend `purge_account_history` reservations + optional runtime reset (BUG-5)  
6. [ ] Rewrite reset endpoint to call purge + cancel (BUG-1) + UI warnings  
7. [ ] Seasonality scope default + ACL (BUG-6)  
8. [ ] Dust threshold alignment (BUG-7)  
9. [ ] Soft-ceiling helper / price 0 / hide dynamic allocation (BUG-8/9/10)  
10. [ ] CHANGELOG backfill (PROC-1) + ship entries for fixes  
11. [ ] Lint, full relevant pytest, deploy via the Fedora procedure in [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md)

---

## Quality score: 8/10

Clear file targets, existing patterns (`account_purge`, automation cancel, `clamp_sell_base_amount`), and TDD-friendly surfaces. Residual risk: exchange cancel semantics differ slightly per client (paper vs Coinbase vs Bybit) — handle with `hasattr` + best-effort and tests per adapter already used elsewhere.
