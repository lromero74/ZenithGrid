# Scaling Plan — hundreds of bots on the v3 line (T-scaling-plan-2026-11)

Status: DRAFT for review (docs only, no code). Base: origin/main @ 652e1a5c6.
Prod evidence cited from the brief (v3.64.3, 2026-11-02 16:00Z); all
mechanism claims cite `backend/…:line` measured from code, not guesses.

## 0. Where we stand

The pool leak is fixed (v3.64.3); the next ceiling is request volume, not
connections. Prod minute line: candles ≈ 147–236 req/min (2.5–4 rps) against
an ordinary-lane pacer cap of ~4 rps (`PUBLIC_REQUEST_MIN_INTERVAL_SECONDS =
0.2`, 4 physical in flight). ~8 pair-fetches/min exceed the 25 s
`PAIR_FETCH_BUDGET_SECONDS`; ~1600 "checkpoint delivery delayed" events per
70 min against the 1 MiB full-send budget; ~2300 series warming/ready.

## 1. DEMAND MODEL — who issues public REST calls

| Caller | Call | Cadence / trigger |
|---|---|---|
| Pair evaluations (`monitor/pair_processor.py`) | candle fetch + spread ticker per pair per cycle, budget 25 s, fail-open to hold (`pair_processor.py:61-80`) | every bot × every pair × every cycle |
| Stream warmup/repair/canonical | per-category Redis-budgeted REST (`market_stream/rest_budget.py:12-19`): replay 3, parity 1, history-repair 1, live-gap 12, recovery-exercise 12, restart-canonical 1 (+floor 120)/min | backfills, restarts, gaps |
| Gap repair (`market_stream/gap_repair.py:11,96`) | `get_candles_strict` per detected gap | per gap |
| Rust shadow (`docs/RUST_MIGRATION_PLAN.md:368-374`) | canonical-close finalizer REST | ≤ 48/min beside Python |
| Delist risk, paper clients, rebalance, routers | tickers / stats / candles / bulk prices | per evaluation / request |
| Ticker fast path | `get_ticker` from sell/buy executors, signal processor, pair processor (`trading_engine/sell_executor_limit.py`, `buy_executor.py`, `signal_processor/`, `monitor/pair_processor.py`) | per decision |

Already deduped: single-flight shared fetch (`app/cache.py` `get_or_fetch`),
`api_cache` TTLs (price 60 s, negative 300 s, stats 600 s —
`app/constants.py:125-129`), `bulk_prices_for_products` over the 1-hour-cached
product list (`public_market_data.py:940`), held-tier coalescing note
(`monitor/pair_processor.py:760-771`).

NOT deduped: per-bot evaluations each fetch their own candles. Single-flight
only coalesces *concurrent* same-key fetches; staggered per-bot cycles each
pay full REST. Unique (product, granularity) series count grows slower than
bots × subscriptions — that gap is the prize.

## 2. SUPPLY MODEL — what Coinbase and the pacer actually allow

- Pacer (`public_market_data.py`): ≥ 0.2 s emission spacing, 4 physical in
  flight, priority burst 4 / held burst 8, 429 → 60 s cooldown
  (`PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS = 60.0`, line 75). Fail-open broadly.
- Coinbase public limits are **per IP** and "far above" current use: Python's
  ~240/min plus the shadow's ≤ 48/min coexist comfortably
  (`docs/RUST_MIGRATION_PLAN.md:368-374`). Headroom exists; bursts, not
  averages, trigger 429s.
- WebSocket (`market_stream/connection.py:13`): channels are `market_trades`,
  `ticker`, `status`, `heartbeats` — there is **no candles channel**
  subscription today. `candle_builder.py:1` already builds deterministic
  1-minute candles from trade events; `candle_store.py:1` keeps bounded
  immutable history (50 k cap). So ingest-once is half-built: the trade →
  candle path exists in-process, but nothing serves evaluations from it and
  live closes are provisional until the REST canonical finalizer replaces
  them (per the migration plan notes).
- Redis shared REST budget (`market_stream/rest_budget.py`, Lua atomic)
  exists but is **default-off** (`market_stream/config.py:68,110`,
  `app/config.py:132-135`).

## 3. OPTIONS with cost/benefit

(a) **Ingest-once candle store, REST only for gap repair.** Serve
evaluations from `candle_store` (already fed by WS trades); keep
`get_candles_strict` for gaps + canonical finalization. Benefit: removes the
bulk of candle REST (the 147–236/min). Cost: medium — needs a read API over
the store per (product, granularity) plus multi-timeframe rollups (store is
1-minute; bots use 3m/5m+), and provisional-vs-canonical close semantics.
(b) **Central rate budget shared by Python+Rust.** Turn on the existing Redis
budget (`stream_shared_rest_budget_enabled`, default False) and extend its
categories to the hot paths. Benefit: one global ceiling, no cross-process
bursts. Cost: small-medium — flag + category wiring + Redis dependency in the
hot path (already a dependency elsewhere).
(c) **Exits-first priority.** Partially exists: open-position pairs get the
held tier (`monitor/pair_processor.py:760-771`, burst 8). Remaining: sell
*execution* reads (tickers in `sell_executor_limit.py`) still contend as
ordinary traffic. Benefit: exit decisions survive congestion. Cost: small —
route sell-path reads through the held tier.
(d) **Per-series refresh cadence tiering (hot/warm/cold).** Hot = open
positions or sub-15m bot interval (every cycle); warm = watched, no position
(slower); cold = nothing held, no recent signal (slowest / on-demand).
Benefit: cuts warm/cold REST multiplicatively. Cost: medium — needs series
registry + cadence config + proof it doesn't stale the signals.
(e) **Bulk endpoints.** `bulk_prices_for_products` (already) + Level-2
`product_book` batching where tickers are now fetched one pair at a time.
Benefit: divides ticker REST by batch size. Cost: small — audit per-pair
ticker call sites (`sell_executor_limit.py`, `buy_executor.py`,
`signal_processor/`, `pair_processor.py`) for batchability.
(f) **Process split / Rust path.** Move hot evaluation reads to the Rust
side or a dedicated reader process with its own budget. Benefit: isolates
trading from analysis load. Cost: large — architecture change; last resort.

### Recommended sequence (each independently shippable + reversible)

1. **(b) Enable the Redis shared budget** for the existing stream categories
   (flag-only), then extend to pair-evaluation candle/ticker paths.
   Proof: `client_recycles` stays 0, no 429 cooldown lines, minute counts
   smooth. Stop if Redis latency degrades the hot path.
2. **(e) Batch the per-pair ticker reads** behind the budget from (1).
   Proof: `ticker=` per-minute count drops while decisions/min holds.
3. **(c) Route sell-execution reads through the held tier.**
   Proof under induced load: exit latency p95 flat while analysis slows.
4. **(a) Serve evaluations from the candle store**, REST only for
   gap-repair + canonical finalization (start: 1-minute series).
   Proof: `candles=` per-minute collapses toward gap-repair volume (~12/min
   category rate); canonical-finalizer agreement rate unchanged.
5. **(d) Tier refresh cadence** once (a) gives a single choke point to tier.
   Proof: warm/cold series REST share falls; signal staleness alerts silent.
6. **(f) Only if 1–5 plateau** below the bot target with the per-IP ceiling
   still distant.

## 4. RISKS

- **Cross-account scoping** (repo rule `CLAUDE.md:41` §12): any shared
  candle/price store MUST key purely by (product, granularity, window) —
  never by account — and any per-account aggregate built on top must filter
  by `account_id` with a two-account regression test. Shared market data is
  account-neutral; budgets/P&L built from it are not.
- **Trading path stays wired**: order placement (`buy_executor.py`,
  `sell_executor_limit.py`) must never block on analysis budgets; exits keep
  the held tier even when analysis is throttled.
- **Single trader across hosts**: per-IP limits are shared fate for every
  process on the host (Python + Rust shadow); the central budget (b) is what
  makes multi-process safe.
- **Warmup behaviour**: cold-start backfills are the biggest burst source;
  every increment must keep restart-recovery (floor 120/min category) working
  or restarts will wedge.

## 5. FIRST INCREMENT ready to brief

**Enable the Redis shared budget (1b).**
Files: `backend/app/config.py:132` (flag already defined),
`backend/app/market_stream/config.py:68,110` (default False → True),
`backend/app/market_stream/rest_budget.py` (categories exist).
Tests-first list:
- budget unit tests: cap/spacing/cooldown semantics under the Lua scripts
  (extend `backend/tests/` budget tests if present, else add
  `test_shared_rest_budget.py`);
- integration: pair-evaluation candle path acquires the budget lease and
  degrades (waits, never fails) when Redis is down — fail-open preserved;
- gate: `select_tests.py --base origin/release/v3.x --run` zero warnings.
Acceptance numbers: 429-cooldown log lines at 0 over a 70-min window,
`candles=` p95 per-minute unchanged-or-lower, pair-fetch-budget overruns
below the current ~8/min, no new `client_recycles`. Revert: flag back to
False (one env var).
