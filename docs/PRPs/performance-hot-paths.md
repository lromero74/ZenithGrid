# PRP: Performance Hot Paths (Order Poll + Portfolio Latency)

**Date:** 2026-07-09  
**Baseline:** v3.33.16  
**Source report:** `docs/performance-analysis-2026-07-09.md`  
**Priority:** Medium–High (latency / cycle-time; not a correctness emergency)  
**Confidence:** 8/10  

---

## Context & Goal

Static Big-O review shows algorithmic trading loops are **linear** and already well amortized (candle cache, batch position queries, portfolio breakdown). Remaining cost is **I/O amplification**:

1. **Limit-close and safety-order monitors** poll `get_order` **once per order, serially** → wall time Θ(L · RTT) / Θ(S · RTT) every ~10s.
2. **User portfolio merge** fetches owned CEX accounts **sequentially**.
3. **`get_account_balances`** issues **~7 sequential** balance/price exchange calls.

Who benefits: multi-account owners, accounts with many open limit closes / safety orders, anyone hitting balances/portfolio from the UI under load. Leading platforms batch order status (list open orders) and parallelize independent account reads.

**Out of scope:** Raising bot/pair concurrency caps, monitor architecture rewrite, frontend redesign, AI batching changes.

---

## Design decisions

| Topic | Decision |
|-------|----------|
| Order poll strategy | Prefer **parallel poll with semaphore** first (works for all `ExchangeClient`s that implement `get_order`). Optionally add **list_orders bulk** path for Coinbase when order ids are open and list is cheap. |
| Concurrency for order polls | Cap e.g. 5–10 concurrent `get_order` per account (configurable constant). Preserve per-order error isolation. |
| Apply path | Keep existing snapshot → poll outside DB → short session apply pattern (no long-held transactions). |
| Multi-account portfolio | `asyncio.gather` over owned live accounts with `return_exceptions=True`; skip failed parts (same as today). |
| Balances | `asyncio.gather` independent balance/price getters; do **not** change reservation math. |
| Isolation | All queries stay `account_id`-scoped; no cross-account caches without account in key. |

---

## Implementation Blueprint

### Fix 1 — Parallel limit-order status polls (P0)

**File:** `backend/app/services/limit_order_monitor.py`

Current (`_check_all_pending_limit_orders_scoped`):

```python
for snapshot in account_snapshots:
    order_data = await _poll_limit_order_without_db(exchange, snapshot)
    await _apply_polled_limit_order(...)
```

Target:

```python
sem = asyncio.Semaphore(ORDER_POLL_CONCURRENCY)  # e.g. 8

async def _poll_one(snapshot):
    async with sem:
        return snapshot, await _poll_limit_order_without_db(exchange, snapshot)

results = await asyncio.gather(
    *(_poll_one(s) for s in account_snapshots),
    return_exceptions=True,
)
for item in results:
    if isinstance(item, Exception):
        log; continue
    snapshot, order_data = item
    await _apply_polled_limit_order(...)  # still sequential apply OK for DB safety
```

Optional follow-up (same PR or next): if `exchange.list_orders` returns open orders for the account, build `order_id → status` map in one call and pass as `pre_fetched_order_data`. Fall back to parallel `get_order` for missing ids.

**Tests (TDD first):**

- Multiple snapshots → `get_order` called N times; all applied (mock exchange).
- One `get_order` raises → others still applied.
- Paper `paper-*` orders still auto-resolve without exchange.

### Fix 2 — Parallel safety-order polls (P0)

**File:** `backend/app/services/safety_order_monitor.py`

Mirror Fix 1 in `_check_all_pending_safety_orders_scoped` (same semaphore constant — share in `constants.py` as `ORDER_STATUS_POLL_CONCURRENCY = 8`).

**Tests:** Same shape as Fix 1 for safety snapshots.

### Fix 3 — Parallel owned-account portfolio merge (P1)

**File:** `backend/app/services/portfolio_service.py` — `get_account_portfolio_data`

```python
async def _one(acc):
    return await get_cex_portfolio(acc, db, get_coinbase_for_account, force_fresh=force_fresh)

gathered = await asyncio.gather(
    *(_one(acc) for acc in live_accounts),
    return_exceptions=True,
)
parts = [p for p in gathered if not isinstance(p, Exception)]
# log exceptions as today
```

**Caveat:** Sharing one `AsyncSession` across concurrent tasks is unsafe. Options:

- **A (preferred):** Each task opens its own short session via `async_session_maker` for the DB portion of `get_cex_portfolio`, **or**
- **B:** First gather only exchange/cache-heavy work per account with isolated sessions; merge in parent.

Do **not** concurrent-use the parent `db` session.

**Tests:**

- Two owned accounts → both portfolios merged; total holdings union.
- One account raises → other still included; if all fail → `ExchangeUnavailableError`.
- Cache key remains `portfolio_user_{user_id}`; no membership-shared accounts in merge.

### Fix 4 — Parallel balance fetches (P1)

**File:** `portfolio_service.get_account_balances` live branch:

```python
(
    btc_balance, eth_balance, usd_balance, usdc_balance, usdt_balance,
    current_price, btc_usd_price,
) = await asyncio.gather(
    coinbase.get_btc_balance(),
    coinbase.get_eth_balance(),
    coinbase.get_usd_balance(),
    coinbase.get_usdc_balance(),
    coinbase.get_usdt_balance(),
    coinbase.get_current_price(),
    coinbase.get_btc_usd_price(),
)
```

**Tests:** Mock client records call order; assert all seven invoked; reservation math unchanged (existing tests + one concurrent-path smoke).

### Fix 5 — Metrics (P2, optional same release)

Log or `record_server_timing` once per limit-order cycle: `n_orders`, `poll_ms`, `apply_ms`. Enables proving the win in prod logs.

---

## Files to create / modify

| File | Change |
|------|--------|
| `backend/app/constants.py` | `ORDER_STATUS_POLL_CONCURRENCY` |
| `backend/app/services/limit_order_monitor.py` | Parallel poll |
| `backend/app/services/safety_order_monitor.py` | Parallel poll |
| `backend/app/services/portfolio_service.py` | Gather portfolio merge + balances |
| `backend/tests/services/test_limit_order_monitor*.py` (or new) | Parallel + failure isolation |
| `backend/tests/services/test_safety_order_monitor*.py` | Same |
| `backend/tests/services/test_portfolio_service.py` | Multi-account gather + balances gather |
| `CHANGELOG.md` | User-facing: faster order monitoring / portfolio when multi-account |
| `docs/architecture/backend.json` | Only if new exported helpers |

No DB migration.

---

## Validation Gates

```bash
# Lint
backend/venv/bin/python3 -m flake8 --max-line-length=120 \
  backend/app/constants.py \
  backend/app/services/limit_order_monitor.py \
  backend/app/services/safety_order_monitor.py \
  backend/app/services/portfolio_service.py

# Targeted tests
cd backend && ./venv/bin/python3 -m pytest \
  tests/services/test_portfolio_service.py \
  tests/ -k "limit_order or safety_order or portfolio" -v --tb=short

# Import smoke
backend/venv/bin/python3 -c "
from app.services.limit_order_monitor import check_all_pending_limit_orders
from app.services.safety_order_monitor import check_all_pending_safety_orders
from app.services.portfolio_service import get_account_portfolio_data, get_account_balances
"
```

Manual (optional): with ≥5 synthetic pending limit closes, log cycle time before/after.

---

## Commercialization Check

- [x] Works for multiple users? (per-account grouping unchanged)
- [x] Credentials secure? (no new credential paths)
- [x] Would users pay? (snappier portfolio + safer order-monitor latency under scale)

---

## Rollback Plan

- Revert the four service/constant changes; no schema.
- Feature flag **not required** if gather is exception-safe; if prod rate-limits appear, lower `ORDER_STATUS_POLL_CONCURRENCY` to 1 (serial fallback).

---

## Implementation order (TDD)

1. Tests for limit parallel poll + one failure.
2. Implement limit parallel poll.
3. Tests + implement safety parallel poll.
4. Tests + implement balance gather.
5. Tests + implement multi-account portfolio gather (session isolation careful).
6. CHANGELOG + ship when user requests.

---

## Quality score

**8/10** — Paths and files are known; main risk is **AsyncSession sharing** on portfolio gather (called out) and exchange rate limits under high L (mitigated by semaphore).
