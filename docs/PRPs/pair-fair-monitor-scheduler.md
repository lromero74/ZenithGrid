# PRP: Pair-Fair Multi-Bot Monitor Scheduler

**Date:** 2026-07-09  
**Baseline:** v3.33.23  
**Current patch target:** v3.33.25  
**Priority:** High (multi-user trading responsiveness / fairness)  
**Confidence:** 7/10  

---

## Context & Goal

At the time of this PRP, production ran the trading monitor in `combined` process
mode on Lightsail. That topology is historical; current production runs on
`fedora.local` in `zenith-box`. Recent fixes restored indicator-log progress:

- `v3.33.22`: transient empty candle API responses are no longer cached as fresh
  data, so indicator calculations retry instead of staying stuck.
- `v3.33.23`: bot task timeouts now start only after a bot acquires a concurrency
  slot, so queued bots do not time out before they start.
- `v3.33.24`: in progress. Adds wide-bot pair slicing plus a quote-currency
  invariant: the bot quote is derived from configured products, persisted into
  `strategy_config.quote_currency`, and mixed quote-currency product sets are
  rejected.
- `v3.33.25`: tightens the new-entry slice cap from 24 to 6 after prod showed
  multiple 120s pair timeouts could still hold a bot slot too long.

Those fixes solved immediate correctness symptoms, but they exposed a deeper
fairness problem: the monitor schedules **whole bots** as the unit of work. A bot
semaphore slot is held for the entire `process_bot()` run, including scanning
hundreds of products. In prod, several active indicator bots are configured as
wide scanners:

| Bot | Products |
|-----|----------|
| AI Consistent Profit DCA (USD) (Copy) | 398 |
| Multiple USD paper bots | 394 |
| MACD (USD) | 392 |
| RSI RUNNING (USD) | 392 |
| QFL (USD) | 392 |

At the observed prod resource state after `v3.33.23`:

- `compute_dynamic_concurrency()` returned `(bot=8, pair=6)`.
- `compute_pair_processing_delay()` was about `0.11s`.
- The uvicorn process was also serving API traffic in the same process.
- `MACD (USD)` was fixed from `quote_currency=USDC` to `USD`, and began logging
  again after the scheduler timeout fix.
- `RSI OVERSOLD (USD)` also had stale `strategy_config.quote_currency=USDC`
  despite USD products; future create/update calls must prevent this drift.

The goal is: **promptly service multiple bots for multiple users/accounts even
when some bots scan hundreds of pairs.** A large scanner should not monopolize a
bot slot for minutes while other users' bots wait.

---

## Problem Statement

Current monitor flow in `backend/app/multi_bot_monitor.py`:

1. `monitor_loop()` builds `bots_to_process`.
2. It creates one task per due bot.
3. `_run_bot_task()` acquires `self._bot_semaphore`.
4. It calls `_process_single_bot()`.
5. `_process_single_bot()` calls `process_bot()`.
6. `process_bot()` resolves/filter pairs, then processes the full pair list for
   that bot (sequential path with per-bot pair semaphore, or batch path).

This means the scheduler's fairness unit is:

```text
one bot slot = entire bot scan, possibly 392 pairs
```

For a 392-pair bot with pair concurrency 6, the work is roughly 65 waves before
adding candle fetches, DB work, indicator calculations, budget checks, slippage
checks, LLM calls, and per-pair sleeps. If eight wide bots are due together,
smaller bots or bots owned by other users can sit behind them.

This violates the product goal for SaaS/multi-user behavior: the monitor should
be fair across users/accounts/bots, not merely across due bot records.

---

## Design Decisions

| Topic | Decision |
|-------|----------|
| Fairness unit | Move toward `(bot_id, product_id)` work items instead of whole-bot slots. |
| First production-safe step | Add a per-cycle/per-bot pair budget and cursor so wide bots yield quickly. |
| Cross-user fairness | Round-robin due work by `account_id` then `bot_id`, so one account's scanner does not dominate. |
| Existing positions | Always prioritize pairs with open positions before new-entry scan pairs. |
| Trading safety | Preserve `account_id` scoping for all queries and exchange clients. |
| Batch AI mode | Do not remove it blindly; either chunk it by pair budget or leave whole-bot batch mode for a later pass. |
| Metrics | Add monitor logs/timings for queued bots, pairs processed, pairs deferred, and per-bot cycle time. |
| Split process | Recommended operational follow-up, but not required for the scheduler code change. |

---

## Proposed Architecture

### Phase 1 — Bounded Wide-Bot Slices (fastest safe win)

Keep current `process_bot()` structure, but limit how many pairs a bot may scan in
one monitor cycle. Store a process-local cursor so the next cycle resumes from
the next pair.

Suggested constants:

```python
BOT_PAIR_SLICE_MAX = 6         # pairs per bot per cycle for new-entry scans
BOT_PAIR_SLICE_MIN = 6         # never below this if memory pressure causes scaling later
OPEN_POSITION_PAIR_PRIORITY = True
```

Behavior:

1. Build `trading_pairs` as today.
2. Compute `pairs_with_positions`.
3. Always include all `pairs_with_positions` so exits/DCA are not delayed.
4. For remaining new-entry pairs, take a deterministic slice:
   - key: `(bot.id, "new_entry")`
   - cursor stored on monitor instance, e.g. `_bot_pair_scan_cursor: Dict[int, int]`
   - rotate through the bot's list across cycles.
5. Process only `position_pairs + sliced_new_pairs`.
6. Log:
   - `bot_id`
   - `pairs_total`
   - `pairs_with_positions`
   - `pairs_processed`
   - `pairs_deferred`
   - `cursor_next`

Pros:

- Smallest behavioral change.
- Preserves existing pair processor and batch analyzer boundaries.
- Immediately prevents a 392-pair scanner from monopolizing a slot.

Cons:

- Still bot-slot-based, just much shorter slot duration.
- Very large fleets still need pair/account-level queueing.

### Phase 2 — Account/Bot Round-Robin Work Queue

Introduce a scheduler helper that expands due bots into work slices and orders
them by account/bot fairness.

Potential helper module:

```text
backend/app/monitor/fair_scheduler.py
```

Suggested data structures:

```python
@dataclass(frozen=True)
class BotWorkSlice:
    bot_id: int
    bot_name: str
    account_id: int
    needs_ai_analysis: bool
    bot_check_interval: int
    pairs: tuple[str, ...]
    total_pairs: int
    deferred_pairs: int
```

Round-robin ordering:

1. Group due bots by `account_id`.
2. Within each account, sort/stabilize by bot id or last check age.
3. Emit one slice per account per round.
4. Continue until slices are exhausted or a per-loop global work budget is hit.

Global caps:

```python
MONITOR_LOOP_PAIR_BUDGET = 160
MONITOR_LOOP_WORK_SLICE_BUDGET = 32
```

### Phase 3 — Pair-Level Workers

Longer-term target: schedule `(bot_id, product_id, phase_context)` directly into
a global bounded queue. This is the cleanest fairness model, but it touches more
contracts:

- `process_bot()` currently owns budget gating, pair filtering, max-deal gating,
  batch-vs-sequential choice, and open-position prioritization.
- Batch analyzer assumes it can see all pairs for a bot.
- Per-bot previous indicator cache is keyed `(bot_id, product_id)`, which is
  already compatible with pair-level work.

Do Phase 1 before attempting this.

---

## Implementation Blueprint

### Step 1 — Add scheduler state and helper methods

**File:** `backend/app/multi_bot_monitor.py`

Add to `__init__`:

```python
self._bot_pair_scan_cursor: Dict[int, int] = {}
```

Add or extract helper:

```python
def _slice_new_entry_pairs(
    self,
    bot_id: int,
    trading_pairs: list[str],
    pairs_with_positions: set[str],
    max_new_pairs: int,
) -> tuple[list[str], dict]:
    ...
```

Rules:

- Preserve order from `trading_pairs`.
- Include every pair with an open position.
- Slice only pairs without open positions.
- Rotate cursor modulo number of new-entry pairs.
- Return metadata for logging/tests.

**Symbol registry:** before adding a new function, run:

```bash
python scripts/symbol_registry.py --check _slice_new_entry_pairs
```

If adding the helper, regenerate:

```bash
python scripts/symbol_registry.py --write
```

### Step 2 — Apply slice in sequential path

**File:** `backend/app/multi_bot_monitor.py`

Apply after `_resolve_scannable_pairs()` and before batch/sequential dispatch.

Suggested initial guard:

```python
if len(trading_pairs) > BOT_PAIR_SLICE_MAX and not supports_batch:
    trading_pairs, slice_meta = self._slice_new_entry_pairs(...)
```

However, `supports_batch` is currently computed after strategy creation. Consider
either:

- create strategy before slicing, then slice; or
- slice before dispatch for both paths, accepting that batch mode receives only
  a slice.

Recommendation: **slice both paths**. A 392-pair batch still occupies a bot slot
for too long and creates huge market-data fanout. Batch AI should become
"batch this slice", not "batch the entire bot".

### Step 3 — Tune constants

**File:** `backend/app/constants.py`

Add:

```python
BOT_PAIR_SLICE_MAX = 24
BOT_PAIR_SLICE_MAX_WITH_OPEN_POSITIONS = 48  # optional cap if many open positions
```

Do not hide open-position pairs behind a hard cap unless there is an emergency;
exit/DCA checks are risk-management work.

### Step 4 — Metrics and logging

Use `record_server_timing` or structured-ish logger lines:

```text
Bot pair slice: bot=47 account=1 processed=24 deferred=368 open=0 cursor=24
```

Add aggregate per monitor loop:

```text
Monitor work: due_bots=27 slices=27 pairs_planned=...
```

### Step 5 — Optional force-run cleanup

`force_run_bot()` only adjusts `last_signal_check`; if the monitor cursor is
added, force-run may also reset that bot's cursor to 0 so the user sees the first
configured products immediately. This is optional and should be tested if done.

---

## Tests (TDD)

### Unit tests for pair slicing

**File:** `backend/tests/test_multi_bot_monitor.py`

Add tests near monitor helper tests:

1. `test_slice_new_entry_pairs_limits_wide_bot_and_advances_cursor`
   - 100 pairs, no positions, max 24.
   - First call returns pairs 0-23.
   - Second call returns pairs 24-47.

2. `test_slice_new_entry_pairs_wraps_cursor`
   - 10 pairs, max 4.
   - Calls return 0-3, 4-7, 8-9 + 0-1 or just 8-9 depending design.
   - Pick one behavior and document it.

3. `test_slice_new_entry_pairs_always_includes_open_position_pairs`
   - 100 pairs, open positions at indexes 50 and 99.
   - Result includes those even if cursor starts at 0.

4. `test_slice_new_entry_pairs_drops_cursor_when_bot_deleted_or_inactive`
   - `cleanup_caches()` or monitor-loop pruning should drop stale cursor entries
     same as `_bot_next_check`.

### Monitor loop behavior tests

1. Wide due bot with 100 products only passes <= slice max new-entry pairs into
   `_process_bot_batch` / `_process_bot_pair` path.

2. Two bots due:
   - one wide bot, one small bot.
   - Both get work in the same loop; wide bot does not consume all configured
     pairs before small bot starts.

3. Open-position pairs are processed even when bot is stopped or at max capacity.

### Regression tests from recent incident

Keep and extend:

- `test_bot_timeout_starts_after_semaphore_slot_acquired`
- `test_empty_candle_response_is_not_cached_as_fresh`

Add:

- `test_wide_bot_slice_keeps_monitor_cycle_under_timeout`
  - Use fake pair processor with small sleeps.
  - Assert a second bot is reached.

---

## Validation Gates

```bash
cd backend
./venv/bin/python3 -m pytest tests/test_multi_bot_monitor.py -q
./venv/bin/python3 -m pytest tests/monitor/test_pair_processor.py -q
./venv/bin/python3 -m pytest tests/monitor/test_batch_analyzer.py -q

./venv/bin/python3 -m flake8 --max-line-length=120 \
  app/constants.py \
  app/multi_bot_monitor.py \
  app/monitor/pair_processor.py \
  app/monitor/batch_analyzer.py \
  tests/test_multi_bot_monitor.py

python scripts/symbol_registry.py --verify
```

If symbol registry changes are intentional:

```bash
python scripts/symbol_registry.py --write
```

### Production verification

After deploy:

```bash
ssh fedora.local "cd ~/ZenithGrid && git describe --tags --exact-match"
ssh fedora.local "curl -fsS http://127.0.0.1:8100/api/health"
```

Monitor:

```sql
select id, name, last_signal_check, last_ai_check
from trading.bots
where is_active = true
order by last_signal_check nulls first, id;
```

Expected:

- No active bot stays `last_signal_check is null` for more than one or two
  monitor cycles after restart.
- Wide bots show steady progress, but no longer block small bots.
- Indicator logs continue advancing for `MACD (USD)` bot `47`.

---

## Risk Analysis

| Risk | Mitigation |
|------|------------|
| Missing exit/DCA checks for open positions | Always prioritize pairs with open positions outside the new-entry slice. |
| Batch AI quality changes | Batch analyzer receives slices; document that wide-bot AI decisions are per-slice. |
| Cursor drift when bot products change | Cursor modulo current pair count; prune cursor for inactive/deleted bots. |
| More frequent candle calls due rotating slices | Existing candle cache coalesces per product/timeframe/lookback; monitor logs should show if rate limits occur. |
| Cross-account leakage | All existing bot/account exchange-client paths remain account-scoped; do not introduce shared per-account data without account_id keying. |

---

## Rollback

Code-only rollback:

1. Revert pair-slicing/scheduler changes.
2. Redeploy the previous tag through the Fedora `zenithgrid-local.service` release process.

Operational mitigation if issue appears before code rollback:

- Lower active wide-bot count manually.
- Reduce bot configured products.
- Keep `v3.33.23` timeout-after-semaphore fix; do not roll back past it unless
  absolutely necessary, because it fixed queued bots timing out before start.

---

## Current Status / Handoff Notes

As of this PRP creation:

- Current prod tag: `v3.33.23`.
- `MACD (USD)` bot `47` had bad config repaired in prod:
  - `strategy_config.quote_currency`: `USDC` -> `USD`.
- Bot `47` resumed:
  - `last_signal_check`: `2026-07-09 19:35:29 UTC`.
  - indicator logs advanced to at least `2026-07-09 19:35:47 UTC`.
- Observed active bot landscape includes many 392+ product bots.
- Observed dynamic concurrency: `(bot=8, pair=6)`.
- Immediate next coding step: write TDD tests for `_slice_new_entry_pairs`, then
  implement Phase 1 bounded wide-bot slices.

---

## Checklist

1. [ ] Add TDD tests for pair slicing helper.
2. [ ] Add `BOT_PAIR_SLICE_MAX` constant.
3. [ ] Add monitor cursor state + pruning.
4. [ ] Apply slicing before batch/sequential processing.
5. [ ] Preserve open-position pair priority.
6. [ ] Add logs/metrics for processed/deferred pairs.
7. [ ] Run targeted monitor/batch/pair tests.
8. [ ] Update `CHANGELOG.md` and architecture version for release.
9. [ ] Ship backend and verify bot `47` plus other active bots advance.

**Quality score: 7/10** — The Phase 1 slice plan is practical and low-risk, but
full fairness likely needs Phase 2 round-robin work slices or Phase 3 pair-level
workers. Do not attempt the full queue rewrite without tests around open-position
priority and batch-mode behavior.
