# Bug Sweep Report — Latent / Assumed-Working Issues (pass D)

**Date:** 2026-07-09  
**Baseline:** `v3.33.5`  
**Scope:** Fresh scan after v3.33.1–v3.33.5 remediations (user stop/sell/cancel parity, seasonality/delist/panic-stop cancel, failsafe force-market). Focus on **engine protective-exit paths**, multi-pair delist completeness, bot delete, rebalancer gate wiring, and continuous seasonality.  
**Method:** Code review of `sell_decision`, `sell_executor`, delist monitor multi-pair branch, `delete_bot`, rebalancer overweight gate, seasonality callers, bull-flag exit path.

---

## Summary

| Severity | Count | Themes |
|----------|------:|--------|
| High | 2 | Stop-loss blocked by mark-profit gate; stop-loss blocked by resting limit-close |
| Medium | 4 | TTP not force_market; multi-pair delist no cancel/deactivate; empty bot → ETH-BTC fallback; delete_bot orphans exchange orders |
| Low | 2 | Seasonality not continuous; CHANGELOG historical gaps |
| Warning | 1 | Bot rebalancer overweight gate never receives utilization (dead gate) |

User-facing force-close / sell-all / panic / telegram / automation stop paths look healthy after v3.33.5. Remaining risk is mostly **in-engine exits** and **background pair maintenance**.

---

## High

### BUG-1 — Stop-loss / TSL blocked by mark-profit gate when TP is limit/post-only

**File:** `backend/app/trading_engine/signal_processor/sell_decision.py` (`_decide_and_execute_sell`, ~253–304)

**Assumed:** Stop-loss and trailing stop-loss always exit at market, even when take-profit is configured as limit/post-only.

**Actual:** Order of operations is:

1. `strategy.should_sell` → e.g. `"Stop loss triggered at -8.00%"`
2. **`_verify_mark_profit_allows_sell`** runs whenever `take_profit_order_type` is limit/post-only
3. Underwater mark profit fails the fee-adjusted TP floor → **HOLD**
4. Only *after* that does the code set `is_stop_loss` / `force_market`

```python
allowed, block_reason = await _verify_mark_profit_allows_sell(...)  # blocks first
if not allowed:
    return hold
# ...
is_stop_loss = "stop loss" in sell_reason_lower or "tsl triggered" in sell_reason_lower
```

**Impact:** Bots with limit/post-only take-profit (common for maker preference) **never execute stop-loss or TSL** through the signal path. The protection users believe is always on is a no-op until something else force-markets (manual panic, failsafe, etc.).

**Fix:** Detect protective exits *before* the mark-profit gate (or skip the gate when reason is SL/TSL/protective). Prefer structured exit kinds over substring matching.

---

### BUG-2 — Resting limit-close blocks engine stop-loss / TSL / TTP forever

**Files:**  
- `sell_decision.py` ~286–301 (`if position.closing_via_limit: return hold`)  
- `sell_executor.py` ~929–936 (same skip, **even when `force_market=True`**)

**Assumed:** A pending limit take-profit can be superseded by stop-loss; protective market sells cancel and replace.

**Actual:**  
- Signal path returns hold if `closing_via_limit` without canceling the limit.  
- `execute_sell(..., force_market=True)` still early-returns if the flag is set — callers that forget to cancel first are silently no-ops.  
- User force-close / failsafe cancel first (v3.33.4–5); **engine SL/TSL does not**.

**Impact:** Price crashes through stop while a far limit TP rests → position stays open; stop never fires.

**Fix:** For protective exits (`is_stop_loss` / structured protective flag): cancel pending + `cancel_position_limit_close`, then market sell. Optionally make `execute_sell` honor `force_market` by canceling/clearing limit-close itself (defense in depth).

---

## Medium

### BUG-3 — Trailing take-profit (TTP) does not force market

**File:** `sell_decision.py` ~281–283

```python
is_stop_loss = "stop loss" in sell_reason_lower or "tsl triggered" in sell_reason_lower
```

Protective/exit reasons that **do not** match:

| Source | Reason string | force_market? |
|--------|---------------|:-------------:|
| Indicator TSL | `"Trailing stop loss triggered at …"` | yes (`"stop loss"`) |
| Indicator SL | `"Stop loss triggered at …"` | yes |
| Indicator TTP | `"Trailing TP triggered (profit: …)"` | **no** |
| Bull-flag TTP | `"Trailing take profit triggered: …"` (via bull_flag processor) | N/A (uses `create_market_order` directly) |

**Assumed:** TTP is a protective lock-in when price reverses from peak → should fill now.  
**Actual:** With limit/post-only TP config, TTP places another passive limit and can miss the reverse.

**Fix:** Treat trailing-TP / `"trailing tp"` / structured `exit_kind="trailing_tp"` as force_market (or product decision: document limit TTP as intentional). Recommend market for TTP.

---

### BUG-4 — Multi-pair delist removes pairs but does not cancel orders or deactivate empty bots

**File:** `backend/app/services/delisted_pair_monitor.py` (~539–618)

Legacy single-pair path (v3.33.5): clear product, deactivate, `cancel_pending_for_bots`.  

Multi-pair path:

- Removes delisted ids from `product_ids` / `BotProduct`
- Does **not** cancel exchange orders for those products
- Does **not** deactivate when remaining pairs become empty
- Does **not** cancel bot-level pending when last pair is gone

**Impact:** Resting safety/TP orders on a delisted product stay live; bot may keep running with zero (or wrong) pairs.

**Fix:** On multi-pair removal: cancel pending orders for removed `product_id`s (or full bot cancel if safer); if no pairs remain, deactivate + full cancel (parity with single-pair).

---

### BUG-5 — Empty pair list falls back to `["ETH-BTC"]`

**File:** `backend/app/models/trading.py` `Bot.get_trading_pairs` (~232–240)

```python
return ["ETH-BTC"]  # Default fallback
```

After multi-pair delist empties all configured pairs, an **active** bot still reports `ETH-BTC` and the monitor will scan that pair (`multi_bot_monitor.process_bot` → `get_trading_pairs()`).

**Impact:** Silent trade intent on a pair the user never configured (subject to availability/category filters, but still wrong).

**Fix:** Return `[]` when unset; treat empty as “no pairs to scan” everywhere. Only use a default at **create** time if product policy requires it — not at read time.

---

### BUG-6 — `delete_bot` does not cancel exchange orders

**File:** `backend/app/bot_routers/bot_crud_router.py` `delete_bot` (~585–617)

Only blocks on open positions, then `db.delete(bot)`.

**Assumed:** Delete is safe after positions are closed.  
**Actual:** Open `PendingOrder` rows (or limit-close leftovers) may still be live on the exchange. ORM relationship cascade can delete DB pending rows without exchange cancel; DB FKs are `ondelete=RESTRICT` on pending→bot (IntegrityError if rows remain) — either way, user expectation of “gone = no live orders” is not met.

**Fix:** Before delete: require no open positions **and** cancel pending on exchange + clear limit-closes; refuse delete if open pending remain after cancel failure (or force-cancel + delete with warning). Prefer explicit cancel then delete children in FK-safe order if needed.

---

## Low

### BUG-7 — Seasonality auto-manage only runs when feature is toggled on

**Files:**  
- `seasonality_router.py` `toggle_seasonality` (only `if request.enabled: auto_manage_bots`)  
- No scheduled job re-applies mode on risk_on ↔ risk_off transitions

**Assumed:** With seasonality enabled, mode flips auto-disable restricted bots over the cycle.  
**Actual:** One-shot disable at enable time. Later mode transitions do not re-run `auto_manage_bots`. Start-bot still checks seasonality (good), but already-running wrong-mode bots stay active.

**Fix:** Periodic job (or monitor tick) when `seasonality_enabled`: if mode ≠ stored `seasonality_mode`, run auto_manage + update settings + cancel.

---

### BUG-8 / PROC — CHANGELOG still missing intermediate tags

Tags such as `v3.31.2`–`v3.31.9`, `v3.32.x`, `v3.33.0` lack Keep-a-Changelog sections (v3.33.1–v3.33.5 present).

**Fix:** Optional docs-only backfill; not a runtime bug.

---

## Warning (monitor)

### WARN-1 — Bot rebalancer overweight gate is wired to an attribute that is never set

**File:** `backend/app/multi_bot_monitor.py` ~566–596

```python
_budget_util = getattr(bot, '_monitor_budget_utilization', 0.0) or 0.0
```

Repo-wide search: **`_monitor_budget_utilization` is never assigned**. Gate always sees util `0.0` → `_actual_pct` always `0` → never overweight.

**Assumed:** Enabling bot rebalancer blocks new base orders when deployed capital exceeds target + tolerance.  
**Actual:** UI/flags work; **engine gate is dead**. Account-level rebalancer gate (`_quote_is_overweight` via gate cache) is a separate path and may still work.

**Fix:** Compute utilization in the monitor (reuse `calculate_budget_utilization` with live positions/balances, account-scoped) or fail closed for one cycle when data missing. Add a test that proves overweight blocks.

---

## Verified still healthy (spot-check)

| Area | Status |
|------|--------|
| HTTP stop + cancel | OK (v3.33.1+) |
| Force-close / single cancel | OK (v3.33.4) |
| Telegram stop cancel | OK (v3.33.4) |
| Panic sell + stop-phase cancel | OK (v3.33.5) |
| Seasonality disable + cancel (on enable) | OK (v3.33.5) |
| Legacy single-pair delist deactivate + cancel | OK (v3.33.5) |
| AI failsafe cancel + force_market | OK (v3.33.5) |
| Pending count includes partially_filled | OK (v3.33.5) |
| Dynamic allocation rejected at validation | OK |
| Public + auth price fail-closed | OK |
| Bull-flag exits use market `create_market_order` | OK (separate path) |

---

## Priority

1. **BUG-1** mark-profit gate vs stop-loss (real capital protection broken for limit-TP bots)  
2. **BUG-2** limit-close vs protective market exit  
3. **BUG-3** TTP force_market  
4. **BUG-4 + BUG-5** multi-pair delist + empty-pair fallback  
5. **BUG-6** delete_bot cancel  
6. **WARN-1** rebalancer gate wiring  
7. **BUG-7 / BUG-8** continuous seasonality + CHANGELOG  

Plan: `docs/PRPs/latent-bugs-2026-07-09-d.md`
