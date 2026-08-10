# PRP: Trading-Monitor Timeout Hardening — Orphan-Order Prevention, Budgeted Bot Timeouts, Paper-Detection Convergence

**Status**: Ready for implementation
**Created**: 2026-07-09
**Follow-up to**: v3.33.21–.25 (LLM/pair/bot timeout hierarchy) — see `docs/PRPs/pair-fair-monitor-scheduler.md`

## Context & Goal

v3.33.21 introduced a three-level timeout hierarchy to stop the trading-monitor
freeze (LLM 90s < pair task 120s < bot task 300s). It fixed the freeze but
introduced two residual risks and left one duplication:

1. **Orphaned live orders (correctness / money risk).** `asyncio.wait_for`
   cancels `_process_bot_pair` at *any* await point. The longest await stretch
   in a pair task is *after* `trading_client.buy()` succeeds — fill
   reconciliation retries up to 10 times (~30s) before the trade row is
   committed. A cancellation landing there leaves a live exchange order with no
   DB record. Crucially, the executors' `except Exception` blocks do NOT catch
   `CancelledError` (it is `BaseException` since Python 3.8), so today the
   cancellation skips even the failed-order audit logging.
   `MissingOrderDetector` (in `order_reconciliation_monitor.py`) exists for
   exactly this class but only scans products of positions **already in the
   DB** — the worst case (brand-new position, `commit_on_error=False`, session
   rolls back) escapes it entirely.

2. **False bot-timeout cancellations (availability risk).** The flat 300s bot
   budget can be exceeded *legitimately*: a wide bot processes up to
   (open-position pairs + `BOT_PAIR_SLICE_MAX`) pairs, and at
   `pair_concurrency == 1` (low-RAM sigmoid) each wave may take up to 120s.
   9 pairs × 120s ≫ 300s. Such a bot gets cancelled every cycle — its
   position-management work is discarded (and each cancellation is a fresh
   roll of risk #1's dice).

3. **Duplicated paper-detection logic (drift risk).** v3.33.19 added the shared
   async helper `app/services/exchange_paper.exchange_is_paper()` but adopted
   it only in the two order monitors. Seven hand-rolled
   `callable(x.is_paper_trading) and x.is_paper_trading()` sites plus the sync
   duplicate `_is_paper_exchange()` in `buy_decision.py` remain. An AsyncMock
   (or a genuinely async client) makes the hand-rolled sync form return a
   truthy coroutine — this exact bug silently flipped live paths to paper in
   the signal-processor tests (fixed v3.33.26).

**Who benefits**: every live-money user (no orphaned orders, no silently
starved wide bots); maintainers (one paper-detection implementation).

**How leading platforms handle it**: exchanges/brokers treat
"order submitted" → "order booked" as an atomic finalize step that must not be
interrupted by cooperative cancellation; deadline checks happen *before*
capital deployment, never mid-flight. 3Commas-style DCA bots never skip exit
(sell) logic under time pressure — only new entries are deferrable.

## Prior Art / Patterns to Follow

| Pattern | Where |
|---|---|
| Timeout constants + comments | `multi_bot_monitor.py` top (`PAIR_TASK_TIMEOUT_SECONDS`, `BOT_TASK_TIMEOUT_SECONDS`), `ai_spot_opinion.py` (`LLM_CALL_TIMEOUT_SECONDS`) |
| Task-local context | `_ctx_exchange` / `simulate_slippage_ctx` contextvars in `multi_bot_monitor.py` / trading engine |
| In-flight order guard | `shutdown_manager.increment_in_flight()` … `finally: decrement` in both executors |
| Fill retry knob | `reconcile_order_fill(..., max_retries=10)` in `trading_engine/fill_reconciler.py` |
| Shared helper adoption | `exchange_is_paper()` already used in `limit_order_monitor.py`, `safety_order_monitor.py` |
| Dynamic concurrency | `constants.compute_dynamic_concurrency()` / `compute_pair_processing_delay()` |

Key structural facts (verified):
- `pair_semaphore` is created **per bot** inside `process_bot`
  (`multi_bot_monitor.py:833`) — a bot's pair waves contend only with its own
  pairs, so its wall-clock is computable from its own pair count.
- Buy flow: `execute_buy` (buy_executor.py:476) → `_submit_buy_market_order`
  (:289, places order + reconciles fill) → `_create_buy_trade_record` (:609)
  → `await db.commit()` (:718) → `_post_buy_operations`.
- Sell flow mirrors it: `_submit_sell_market_order` (sell_executor.py:749) →
  `_create_sell_trade_record` (:308) → commit (:944 area). Short-close flow in
  `buy_executor.py:974` (`execute_buy_close_short`) and
  `sell_executor_short.py` mirror again.
- Limit paths (`execute_limit_buy` :640, `execute_limit_sell` :460) commit a
  `PendingOrder` row right after placement — much shorter window, same shape.
- The bot-task wrapper is `_run_bot_task` inside `monitor_loop`
  (`multi_bot_monitor.py:~1131`); the scheduler builds `bots_to_process` from
  full `Bot` rows, so `product_ids` and `strategy_config` are available when
  the task is created.

## Implementation Blueprint

Three independent workstreams, one dev branch, implemented in this order
(3 → 2 → 1, smallest risk first; each keeps the suite green).

---

### Workstream 3 — Converge paper detection on `exchange_is_paper`

**Files modified**
- `backend/app/multi_bot_monitor.py` (:316)
- `backend/app/trading_engine/buy_executor.py` (:250, :920)
- `backend/app/trading_engine/sell_executor.py` (:614, :1022)
- `backend/app/trading_engine/sell_executor_short.py` (:238)
- `backend/app/trading_engine/signal_processor/buy_decision.py` (delete
  `_is_paper_exchange`, :49; call site :73)

**Change**: each hand-rolled block

```python
is_paper = (hasattr(exchange, 'is_paper_trading')
            and callable(exchange.is_paper_trading)
            and exchange.is_paper_trading())
```

becomes

```python
from app.services.exchange_paper import exchange_is_paper
is_paper = await exchange_is_paper(exchange)
```

All eight sites are inside `async def` functions (verified — including
`_commit_sqlite_live_position_before_order` in buy_decision.py). Delete
`_is_paper_exchange` entirely (Do-the-Right-Thing rule: no shim left behind).

**Tests (TDD)**
- Extend `tests/services/test_exchange_paper.py` (exists since v3.33.19) if any
  gap: sync-True, sync-False, async-True, missing-attr, non-callable.
- Add one regression test per consumer family proving an **async**
  `is_paper_trading` no longer flips the decision: e.g. in
  `tests/trading_engine/test_signal_processor.py`, a bot whose exchange has
  `is_paper_trading = AsyncMock(return_value=False)` must take the live path
  (the v3.33.26 lesson, now enforced at product level, not just mock hygiene).

**Registry**: `python scripts/symbol_registry.py --write` after deleting
`_is_paper_exchange`.

---

### Workstream 2 — Budgeted bot-task timeout (replace flat 300s)

**Files modified**
- `backend/app/constants.py` — new helper + constants
- `backend/app/multi_bot_monitor.py` — scheduler computes per-bot budget;
  `_run_bot_task` uses it

**Design**: keep an outer `wait_for` (removing it entirely would reintroduce
the v3.33.21 freeze if any await lacks its own timeout), but size it from the
bot's real bounded workload instead of a flat constant.

```python
# constants.py
BOT_TASK_SETUP_TIMEOUT_SECONDS = 120   # bot fetch, exchange client, pre-pair DB work
BOT_TASK_TIMEOUT_MIN_SECONDS = 300     # never below today's behavior
BOT_TASK_TIMEOUT_MAX_SECONDS = 1800    # hard ceiling — hang guard of last resort

def compute_bot_task_timeout(pair_count: int, max_concurrent_deals: int,
                             pair_concurrency: int) -> int:
    """Wall-clock budget for one bot cycle.

    Pairs actually processed per cycle are bounded by the fair slice:
    open-position pairs (≤ max_concurrent_deals) + BOT_PAIR_SLICE_MAX new.
    The per-bot pair semaphore means waves contend only with this bot's own
    pairs. Each wave worst-cases at PAIR_TASK_TIMEOUT + max pair delay.
    """
    pairs_bound = min(pair_count, max_concurrent_deals + BOT_PAIR_SLICE_MAX)
    waves = math.ceil(max(1, pairs_bound) / max(1, pair_concurrency))
    budget = (BOT_TASK_SETUP_TIMEOUT_SECONDS
              + waves * (PAIR_TASK_TIMEOUT_SECONDS_PROXY + PAIR_PROCESSING_DELAY_SECONDS_MAX)
              + 60)
    return max(BOT_TASK_TIMEOUT_MIN_SECONDS, min(int(budget), BOT_TASK_TIMEOUT_MAX_SECONDS))
```

Note: `PAIR_TASK_TIMEOUT_SECONDS` currently lives in `multi_bot_monitor.py`.
Move it (and `BOT_TASK_TIMEOUT_SECONDS`'s replacement constants) into
`constants.py` so the helper has no circular import — `multi_bot_monitor`
already imports from `constants`. Check `scripts/symbol_registry.py --check
compute_bot_task_timeout` first.

**Scheduler wiring** (`monitor_loop`): when building `bots_to_process`, also
capture `len(bot.product_ids or [bot.product_id])` and
`(bot.strategy_config or {}).get("max_concurrent_deals", 1)`; compute the
budget with the *current* `self._pair_concurrency` and pass it into
`_run_bot_task(..., task_timeout=budget)`. The timeout-warning log line must
include the computed budget so prod logs are self-explanatory:

```python
logger.warning(f"⏱ Bot task timed out after {task_timeout}s (budgeted): bot-{bot_id}-{bot_name}")
```

Delete the now-unused flat `BOT_TASK_TIMEOUT_SECONDS`.

**Tests (TDD)** — `tests/test_constants_concurrency.py` (exists) gains a
`TestComputeBotTaskTimeout` class:
- happy path: 1 pair, high concurrency → returns MIN (300)
- wide bot: pair_count=392, mcd=3, concurrency=1 → 9 waves → > 300, ≤ 1800
- edge: pair_count=0 / concurrency=0 → no ZeroDivisionError, returns MIN
- ceiling: absurd inputs clamp to MAX
- `tests/test_multi_bot_monitor.py`: scheduler passes a budget ≥ MIN to the
  task wrapper (mock `_process_single_bot`, assert `wait_for` timeout via
  patched `compute_bot_task_timeout` or captured kwargs).

---

### Workstream 1 — Cancel-safe order finalize + buy deadline gate

**New file**: `backend/app/trading_engine/cancel_safe.py`

```python
"""Run an order-finalize section to completion even if the enclosing task
is cancelled (pair/bot watchdog timeouts), then honor the cancellation.

Works because asyncio.wait_for cancels the inner task and then AWAITS it —
so an except-CancelledError handler may keep awaiting (the DB session opened
by the enclosing `async with` is still alive while the handler runs). Only a
second cancellation (process shutdown) can interrupt the finalize; the
shutdown manager's in-flight tracking already covers that window.
"""

async def run_order_finalize(coro, *, label: str):
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if not task.cancelled():
            logger.warning("Cancelled during order finalize (%s) — completing booking before propagating", label)
            try:
                await task          # let submit→reconcile→record→commit finish
            except Exception:
                logger.error("Order finalize (%s) failed after cancellation", label, exc_info=True)
        raise                       # always propagate the cancellation
```

Also in this module: the **pair deadline** contextvar + gate:

```python
pair_deadline_ctx: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar("pair_deadline", default=None)
ORDER_FINALIZE_RESERVE_SECONDS = 45  # reconcile retries + record + commit worst case

def remaining_pair_budget() -> Optional[float]:
    deadline = pair_deadline_ctx.get()
    return None if deadline is None else deadline - asyncio.get_running_loop().time()

def buy_budget_exhausted() -> bool:
    remaining = remaining_pair_budget()
    return remaining is not None and remaining < ORDER_FINALIZE_RESERVE_SECONDS
```

**Wiring the deadline** (`multi_bot_monitor.py`, `_process_pair_task`): set
`pair_deadline_ctx.set(loop.time() + PAIR_TASK_TIMEOUT_SECONDS)` immediately
before the `asyncio.wait_for(...)` — each asyncio task gets its own context
copy, same pattern as `_ctx_exchange`.

**Deadline gate — BUYS ONLY** (domain rule: exits are risk management and must
never be skipped under time pressure; entries are optional). At the top of
`execute_buy` and `execute_limit_buy` (after the shutdown check, same shape as
the existing `is_shutting_down` guard):

```python
if buy_budget_exhausted():
    raise ValueError(
        f"Buy deferred for {product_id}: insufficient pair time budget for safe order finalize"
    )
```

`ValueError` reuses the existing failure plumbing: new position → marked
failed with the message; DCA → skipped; both already logged to order history.

**Cancel-safe finalize wrapping** — extract each submit→record→commit span
into a local `async def _finalize()` closure and run it via
`run_order_finalize`. Exactly four spans:

| Span | Location |
|---|---|
| Market buy: `_submit_buy_market_order` call → `_create_buy_trade_record` → `db.commit()` | `execute_buy` (buy_executor.py:579–~720) |
| Limit buy: order placement → PendingOrder row → commit | `execute_limit_buy` (buy_executor.py:640–) |
| Market sell: `_submit_sell_market_order` → `_create_sell_trade_record` → commit | sell_executor.py (~1054 flow) |
| Limit sell: placement → PendingOrder → commit | `execute_limit_sell` (sell_executor.py:460–551) |

The short-side mirrors (`execute_buy_close_short`, `sell_executor_short`)
reuse the same wrapper around their submit→record→commit spans.
`_post_buy_operations` / `_post_sell_operations` stay OUTSIDE the finalize
(nice-to-have work; safe to cancel).

**Bounded cleanup**: inside the finalize path, `_reconcile_buy_fill` /
`_reconcile_sell_fill` keep `max_retries=10` — acceptable because the finalize
now runs to completion regardless; the watchdog that cancelled us is
`wait_for`, which waits for us. No second knob needed (KISS).

**Explicitly out of scope** (documented in code comment): a cancellation
landing *inside* the `trading_client.buy()/sell()` HTTP await itself — the
order may or may not exist and no handler can know. That residual window is
`MissingOrderDetector`'s job; widening it to positionless products (the
"intent log" design) is deferred until evidence shows it's needed.

**Tests (TDD)** — new `tests/trading_engine/test_cancel_safe.py`:
- `run_order_finalize` returns the coro result when not cancelled
- when the awaiting task is cancelled mid-finalize, the finalize **completes**
  (side-effect flag set) and `CancelledError` still propagates
- finalize raising a real exception propagates it un-cancelled
- deadline helpers: no ctx → `remaining_pair_budget() is None`,
  `buy_budget_exhausted() is False`; expired ctx → True

Failure-injection tests in `tests/trading_engine/test_buy_executor.py` (and a
sell mirror):
- happy: buy with generous deadline books the trade exactly as before
- **the money test**: cancel the task right after the mocked
  `trading_client.buy` resolves (e.g. the mock's side effect cancels the
  current task after returning success) → assert the Trade row was still
  committed AND `CancelledError` propagated to the caller
- gate: expired deadline → `execute_buy` raises ValueError mentioning
  "deferred", `trading_client.buy` never called; `execute_sell` path ignores
  the expired deadline and still sells

---

## Files Created / Modified (complete list)

| File | Action |
|---|---|
| `backend/app/trading_engine/cancel_safe.py` | **create** |
| `backend/app/trading_engine/buy_executor.py` | modify (gate, finalize ×2, paper ×2) |
| `backend/app/trading_engine/sell_executor.py` | modify (finalize ×2, paper ×2) |
| `backend/app/trading_engine/sell_executor_short.py` | modify (finalize, paper) |
| `backend/app/trading_engine/signal_processor/buy_decision.py` | modify (delete `_is_paper_exchange`) |
| `backend/app/multi_bot_monitor.py` | modify (deadline ctx, budgeted timeout, paper) |
| `backend/app/constants.py` | modify (move/add timeout constants + `compute_bot_task_timeout`) |
| `backend/app/indicators/ai_spot_opinion.py` | none (LLM timeout already correct) |
| `backend/tests/trading_engine/test_cancel_safe.py` | **create** |
| `backend/tests/trading_engine/test_buy_executor.py` | extend |
| `backend/tests/trading_engine/test_sell_executor.py` | extend |
| `backend/tests/test_constants_concurrency.py` | extend |
| `backend/tests/test_multi_bot_monitor.py` | extend |
| `docs/symbol_registry.json` | regenerate |

**Database changes**: none. No models, no migrations, no setup.py.

## Validation Gates

```bash
# Symbol registry — before adding new names
backend/venv/bin/python3 scripts/symbol_registry.py --check run_order_finalize
backend/venv/bin/python3 scripts/symbol_registry.py --check compute_bot_task_timeout
backend/venv/bin/python3 scripts/symbol_registry.py --check remaining_pair_budget

# Lint
backend/venv/bin/python3 -m flake8 --max-line-length=120 backend/app backend/tests

# Import validation
backend/venv/bin/python3 -c "from app.trading_engine.cancel_safe import run_order_finalize, pair_deadline_ctx"
backend/venv/bin/python3 -c "from app.constants import compute_bot_task_timeout"

# Focused suites first, then full
cd backend && ./venv/bin/python3 -m pytest tests/trading_engine/ tests/test_multi_bot_monitor.py tests/test_constants_concurrency.py -q
cd backend && ./venv/bin/python3 -m pytest tests -q      # must stay 0 failed / 0 warnings

# Registry snapshot fresh
backend/venv/bin/python3 scripts/symbol_registry.py --write
cd backend && ./venv/bin/python3 -m pytest tests/test_symbol_registry.py -q
```

Post-deploy observability check (run on prod after the next backend release):
```bash
ssh fedora.local "journalctl --user -u zenithgrid-local.service --since '24 hours ago' --no-pager | grep -cE 'task timed out|order finalize|Buy deferred'"
```

## Commercialization Check
- [x] Works for multiple users — all changes are per-bot/per-account scoped; no cross-tenant surface touched (no new queries; run `multiuser-security` anyway since trading logic changed)
- [x] Credentials — untouched
- [x] Would users pay — "never orphans a live order under load" is table-stakes reliability for a paid trading platform

## Rollback Plan

No schema changes → rollback is purely git:
```bash
git revert <merge-commit>   # or redeploy the previous tag via docs/DEPLOYMENT.md
```
Behavioral kill-switches if a partial problem appears in prod:
- Workstream 1 gate: `ORDER_FINALIZE_RESERVE_SECONDS = 0` disables deferral.
- Workstream 2: `BOT_TASK_TIMEOUT_MIN_SECONDS == BOT_TASK_TIMEOUT_MAX_SECONDS == 300` restores the flat behavior.
No DB backup needed (no migration), but the standard pre-release `pg_dump` on deploy still applies.

## Risks & Gotchas

- **`except Exception` does not catch CancelledError** — do not "fix" the
  executors by widening those to `BaseException`; the finalize wrapper is the
  mechanism, the existing handlers stay as-is.
- Never swallow `CancelledError` (`raise` at the end of the handler is
  mandatory; Python 3.11 uncancel semantics make suppression a RuntimeError
  hazard).
- `contextvars` copy-per-task: set the deadline INSIDE `_process_pair_task`
  (before `wait_for`), not in the parent, or the value won't reach the pair
  task's context… actually the pair coroutine runs in the same task created
  from `_process_pair_task`; setting it at the top of `_process_pair_task`
  body is correct and simplest.
- `compute_bot_task_timeout` must not import from `multi_bot_monitor`
  (circular) — hence moving `PAIR_TASK_TIMEOUT_SECONDS` into `constants.py`.
- Keep the emoji/log style of neighboring warnings (`⏱`, `f"…"`), and update
  the existing `PAIR_TASK_TIMEOUT_SECONDS` import sites.
- The suite must end 0 failed / 0 warnings (v3.33.26 baseline).

## Quality Score

**9/10** — all touched code paths were read at line level this session; the
one soft spot is the exact extraction boundaries of the four finalize closures
(sell/short files were mapped by symbol, not fully read), which may shift a
few lines during implementation without affecting the design.
