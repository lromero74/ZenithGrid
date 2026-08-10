# Big-O Performance Analysis — ZenithGrid

**Date:** 2026-07-09  
**Baseline:** v3.33.16  
**Scope:** Backend hot paths (trading monitor, order monitors, portfolio, positions API, rebalance, snapshots). Frontend polling noted only where it drives backend load.  
**Method:** Static complexity of control flow + I/O amplification (exchange/DB calls). No production profiling attached; constants from code (`main.py`, `constants.py`, monitor intervals).

---

## 1. Notation

| Symbol | Meaning |
|--------|---------|
| **B** | Active bots |
| **P** | Trading pairs on a bot (or total pair-tasks when summed) |
| **A** | Accounts in scope (owned CEX, or accessible when pinned) |
| **N** | Open positions (global or per-account as noted) |
| **L** | Positions with pending limit-close orders |
| **S** | Pending safety orders |
| **O** | Pending entry/safety/exit orders in DB |
| **H** | Portfolio holdings / assets returned by exchange |
| **C_b, C_p** | Bot / pair concurrency caps from `compute_dynamic_concurrency()` |
| **RTT** | One exchange or DB round-trip (dominates wall time) |

**Complexity model:** For this system, asymptotic CPU cost is almost always **linear** in the entity set. Wall time is dominated by **I/O amplification** (number of sequential `await`s × RTT) under concurrency caps. We therefore report both **work** (total ops) and **critical-path wall** (serial depth).

---

## 2. Executive summary

| Area | Work (ops) | Wall (typical) | Assessment |
|------|------------|----------------|------------|
| Multi-bot monitor (due bots) | O(B·P) pair work; candles amortized via shared cache | ≈ O((B/C_b)·(P/C_p)·(RTT + AI + delay)) | **Healthy under load** — dynamic concurrency, scheduling, cache coalesce |
| Limit / safety order poll | O(L) / O(S) `get_order` | **O(L)·RTT sequential** | **Highest remaining N+1** |
| Portfolio (single account) | O(1) breakdown + O(N_a)+O(B_a) DB | O(1) RTT + DB | **Good** |
| Portfolio (user owned merge) | O(A) portfolio fetches | **O(A)·RTT sequential** | **Improvable** (parallel + cache already helps) |
| Account balances endpoint | O(1) but **7 sequential** balance/price calls | ~7·RTT | **Improvable** |
| Positions list / PnL stats | O(N) rows; **fixed** batch queries | O(1) query rounds + O(N) serialize | **Good** |
| Rebalance status | O(1) bulk products + gather balances | O(1) RTT | **Good** |
| Budget calculator | O(B_bidir) with `selectinload` | O(1) DB round | **Good** (fail-closed on missing `account_id`) |
| Account snapshots (all users) | O(U·A) portfolio-class work | Scheduled, not request path | Acceptable if infrequent |

**Bottom line:** Algorithmic structure is sound (no O(N²) trading loops found in the primary paths). Remaining pain is **I/O N+1** on order status polling and a few **serial multi-call** account endpoints. A PRP is justified for those items; a full rewrite is not.

---

## 3. Trading path — `MultiBotMonitor`

**Files:** `backend/app/multi_bot_monitor.py`, `backend/app/monitor/pair_processor.py`, `backend/app/monitor/batch_analyzer.py`, `backend/app/constants.py`  
**Loop:** `interval_seconds=10` (`main.py`); bots only run when due (`_bot_next_check` + candle-aligned interval).

### 3.1 Per-cycle structure

```
each 10s:
  load active bots                         O(B) DB
  filter due bots                          O(B)
  spawn task per due bot (Semaphore C_b)
    per bot: process pairs (concurrency C_p, delay 1.5s between pairs in batch paths)
      per pair: candles → strategy → optional AI → execute
  prune caches                             O(|cache|)
```

| Phase | Work | Wall |
|-------|------|------|
| Schedule | O(B) | O(B) DB read once |
| Bot tasks | O(B_due) | O(⌈B_due / C_b⌉ · T_bot) |
| Pair work | O(P_bot) per bot | O(⌈P / C_p⌉ · T_pair) with artificial **1.5s** pair delay in batch analyzer |
| Candles | Miss: 1 exchange fetch/key; hit: O(1) | Coalesced via `_candle_fetch_locks` — concurrent misses for same key share one fetch |
| AI | O(1) LLM call when `needs_ai_analysis` | Often largest single latency |

**Amortization wins already in code:**

- Shared candle cache keyed by `product:granularity:lookback` (public market data; cross-bot).
- Per-timeframe TTL aligned to candle close (`CANDLE_CACHE_TTL`).
- Smart check interval so not every bot runs every 10s.
- Separate AI interval vs technical-only checks.
- Startup stagger when B > 5.
- RAM-aware sigmoid concurrency (`compute_dynamic_concurrency`).

**Asymptotic worst case (all bots due, AI on, cold cache):**  
**Work** = Θ(B · P · (candle_keys + strategy + AI))  
**Wall** ≈ Θ((B/C_b) · (P/C_p) · (RTT_candle + T_AI + PAIR_DELAY))

On the Fedora/Distrobox production host, `C_b` is intentionally small (resource plan caps trader bot concurrency). Throughput is **capacity-bound**, not O(N²).

### 3.2 Risk if scale grows

| Scale | Risk |
|-------|------|
| B=50, P=10, all due | Pair delays alone can push multi-minute cycles; AI quota pressure |
| Many bots same pairs | Candle cache keeps exchange candle calls ~O(unique keys), not O(B·P) |
| Split `web`/`trader` | Trading work stays on trader process — correct isolation |

---

## 4. Order monitors — limit close & safety

**Files:** `limit_order_monitor.py`, `safety_order_monitor.py`  
**Cadence:** limit ~10s; safety similar pattern (scoped snapshot + per-order poll).

### 4.1 Current complexity

```
snapshot all pending (SQL join)     O(L) rows, O(1) query
group by account_id                 O(L)
for each account:
  resolve exchange client           O(1)
  for each order:                   # SERIAL
    exchange.get_order(id)          1 RTT
    open short DB session + apply   1 DB
```

| Metric | Complexity |
|--------|------------|
| DB snapshot | O(L) rows, **1** query (good) |
| Exchange | **Θ(L)** sequential `get_order` |
| Wall | **Θ(L · RTT)** |

Same shape for safety orders with **S**.

**Contrast:** Exchange clients already expose `list_orders(...)` (Coinbase unified client, adapters). Polling does not use bulk list/filter.

### 4.2 Why this matters

At L=20 and RTT≈150ms, one cycle ≈ 3s of pure order polling (plus DB). At L=100, cycles approach or exceed the 10s tick → backlog risk under concurrent fills.

**Verdict:** Clearest **actionable N+1** in the trading subsystem.

---

## 5. Portfolio & balances

**File:** `portfolio_service.py`

### 5.1 Single-account CEX portfolio — `get_cex_portfolio`

| Step | Cost |
|------|------|
| In-memory / persistent cache | O(1) |
| `get_portfolio_breakdown()` | **O(1)** exchange call (all holdings valued) |
| Open positions + bots for account | O(N_a), O(B_a) DB |
| Build holdings / PnL maps | O(H + N_a) |

**Work:** O(H + N_a + B_a). **Wall:** O(1) RTT on cold path (excellent design choice vs per-asset price).

### 5.2 User-level merge — `get_account_portfolio_data`

Owned accounts only (wealth isolation):

```
for acc in live_accounts:          # SERIAL
  part = await get_cex_portfolio(...)
merge + balance_breakdown
```

| Metric | Complexity |
|--------|------------|
| Work | O(A · cost_portfolio) |
| Wall cold | **O(A · RTT)** sequential |
| Wall warm | O(1) cache (60s API + persistent) |

**Verdict:** Correct scoping; **parallel `asyncio.gather` over owned accounts** is a low-risk win when A ≥ 2.

### 5.3 `get_account_balances`

Live path issues **7 sequential** exchange calls:

`get_btc_balance`, `get_eth_balance`, `get_usd_balance`, `get_usdc_balance`, `get_usdt_balance`, `get_current_price`, `get_btc_usd_price`

then O(N_a) positions + O(B_a) bots + O(O) pending (batched by bot_ids).

| Metric | Complexity |
|--------|------------|
| Algorithmic | O(N_a + O) |
| Latency constant | **~7 RTT** serial |

**Verdict:** Prefer `asyncio.gather` on independent balance getters, or one breakdown/balances bulk API if available.

---

## 6. Positions API

**File:** `position_query_router.py`

### 6.1 `GET` positions list

- Scope via `wealth_account_ids` (owned vs pinned).
- Main query uses **correlated subqueries** for trade_count, SO deployed, buy prices, pending count → **one round trip** for page rows.
- Follow-up batches: pending orders `IN (position_ids)`, limit-close orders, bots `IN (bot_ids)`, blacklist symbols.

| Metric | Complexity |
|--------|------------|
| Query rounds | **O(1)** (small fixed set) |
| Row work | O(page size ≤ limit) |
| Serialize | O(N_page) |

**Verdict:** Not classic ORM N+1. Pagination keeps response O(page).

### 6.2 PnL / stats / timeseries

SQL aggregation (`func.sum`, period bounds) — work O(closed trades in range) at DB; response assembly O(periods × pairs) for timeseries maps. Prefer keeping aggregation in SQL (already directionally correct).

---

## 7. Rebalance, budget, snapshots

### 7.1 Rebalance (`rebalance_service.py`)

- Public/bulk product prices: O(1) product catalog parse.
- Live balances: `asyncio.gather` on currency getters.
- Open positions: single filtered select O(N_a).

**Work:** O(H + N_a). **Wall:** O(1) RTT class. **Good.**

### 7.2 Budget calculator

- Hard-requires `account_id` (no unscoped sum).
- One query + `selectinload(Bot.positions)` → O(B_bidir) Python loop over reserved amounts.

**Work:** O(B_bidir + positions loaded). **No N+1.** Good.

### 7.3 Account snapshots

Per account: portfolio-class work + position price map via gather.  
All-users job: **O(U · A)** scheduled. Acceptable off the request path; watch total runtime vs scheduler interval as user count grows.

---

## 8. Frontend load drivers (brief)

| Pattern | Location | Backend impact |
|---------|----------|----------------|
| Default `staleTime` 30s | `main.tsx` | Reduces refetch thrash |
| Portfolio cache ~25s server | `get_cex_portfolio` | Aligns with ~30s client polls |
| App-level 60s refetch | `App.tsx` | Moderate |
| Sentiment cards 10–15m / 24h | Market cards | Low |

Frontend is not the primary bottleneck relative to order polling and multi-account portfolio merge.

---

## 9. Complexity map (cheat sheet)

```
MultiBotMonitor cycle:   work O(B·P), wall O((B/C_b)·(P/C_p)·T_pair)
Limit/safety poll:       work O(L),   wall O(L·RTT)     ← improve
Portfolio account:       work O(H+N), wall O(1·RTT)     ← good
Portfolio user merge:    work O(A),   wall O(A·RTT)     ← improve
Balances endpoint:       work O(N),   wall O(7·RTT)     ← improve
Positions list:          work O(N),   wall O(1) DB rnd  ← good
Rebalance:               work O(H+N), wall O(1)         ← good
Budget reserved:         work O(B),   wall O(1) DB      ← good
```

---

## 10. What is *not* a problem (for now)

- No O(B²) nested bot loops in the monitor path.
- Positions list already batch-loads related rows.
- Portfolio breakdown avoids per-asset price N+1.
- Candle cache + fetch locks prevent stampeding herd on popular pairs.
- Concurrency deliberately capped for 4 GB / DB pool safety — raising caps without pool tuning would regress stability.

---

## 11. Prioritized recommendations

| Prio | Item | Expected win | Risk |
|------|------|--------------|------|
| **P0** | Batch or parallel poll for limit + safety orders | Wall O(L) → O(⌈L/C⌉) or O(1) list | Medium — order id matching, rate limits |
| **P1** | `asyncio.gather` owned-account portfolio merge | Wall O(A) → O(1) RTT depth | Low — isolate failures per account (already try/except) |
| **P1** | Parallelize balance getters in `get_account_balances` | ~7 RTT → ~1–2 RTT | Low |
| **P2** | Instrument cycle timings (L, B_due, pair count) in metrics | Data for next cut | Low |
| **P3** | Adaptive pair delay when resource plan has headroom | Faster full cycles on large boxes | Medium — event-loop fairness vs API |

---

## 12. PRP decision

**PRP warranted:** yes — for **P0–P1** only (`docs/PRPs/performance-hot-paths.md`).  

Not warranted as a PRP: speculative redesign of the monitor, frontend rewrites, or raising concurrency caps without metrics.

---

## 13. Related code anchors

| Concern | Path |
|---------|------|
| Monitor loop / concurrency | `backend/app/multi_bot_monitor.py` |
| Pair processing | `backend/app/monitor/pair_processor.py` |
| Concurrency / delays | `backend/app/constants.py` (`compute_dynamic_concurrency`, `PAIR_PROCESSING_DELAY_SECONDS`) |
| Limit order N+1 | `backend/app/services/limit_order_monitor.py` (`_check_all_pending_limit_orders_scoped`) |
| Safety order N+1 | `backend/app/services/safety_order_monitor.py` |
| Portfolio merge | `backend/app/services/portfolio_service.py` (`get_account_portfolio_data`, `get_cex_portfolio`) |
| Balances serial calls | `portfolio_service.get_account_balances` |
| Positions batching | `backend/app/position_routers/position_query_router.py` |
| Bulk prices | `backend/app/services/rebalance_service.py` |
| Exchange bulk orders API | `ExchangeClient.list_orders` / Coinbase unified client |

---

*End of report. Implement via PRP execution when prioritized; do not ship without TDD on cancel/fill correctness for order poll changes.*
