# Scaling Plan — hundreds of bots on the v3 line (T-scaling-plan-2026-11)

Status: DRAFT rev 3 for review (docs only, no code). Base: origin/main @ 9405f55f1.
Prod evidence cited from the brief (v3.64.3, 2026-11-02 16:00Z); all
mechanism claims cite `backend/…:line` measured from code, not guesses.
Rev 2 addresses the orchestrator's 6 points plus 2 citation corrections
from the first review round.

## 0. Where we stand

The pool leak is fixed (v3.64.3); the next ceiling is request volume, not
connections. Prod minute line: candles ≈ 147–236 req/min (2.5–4 rps) against
an ordinary-lane pacer cap of ~4 rps (`PUBLIC_REQUEST_MIN_INTERVAL_SECONDS =
0.2`, 4 physical in flight). ~8 pair-fetches/min exceed the 25 s
`PAIR_FETCH_BUDGET_SECONDS`; ~1600 "checkpoint delivery delayed" events per
70 min against the 1 MiB full-send budget; ~2300 series warming/ready;
29 bots live.

## 0.5. SCALE MATH — why ingest-once + tiering are mandatory, not optional

Pacer capacity today: 0.2 s emission spacing = 5/s = 300/min theoretical;
the brief's observed ordinary-lane ceiling is ~240/min (~4 rps sustained).
Current demand (29 bots, ~2300 series): candles 147–236/min — i.e. the
pacer is already 60–98% saturated, which is exactly why ~8 pair-fetches/min
overrun the 25 s budget.

| Scenario | Demand (candles req/min) | vs ~240/min pacer | Verdict |
|---|---|---|---|
| Today: 29 bots, ~2300 series | 147–236 (prod minute line) | 0.6–1.0× | saturated |
| 10× bots (≈290), same pairs/bot, per-cycle REST — UPPER BOUND (unique (product, granularity) series grow slower than bots × subscriptions per §1, so real demand lands below this) | ≈1500–2400 | 6–10× | impossible |
| + (e) ticker batching only | candles unchanged | 6–10× | still impossible |
| + (g) pacer raise to ~2× (see §2) | cap ≈480–600 | 2.5–5× over | still impossible |
| + (a) ingest-once (REST only gaps + canonical: live-gap 12 + recovery-exercise 12 + restart-canonical 1 = 25 fixed, plus Rust finalizer 0–48 = ≈25–73/min) | ≈25–73 | 0.08–0.30× (25/300 to 73/240) | fits |
| + (d) tiering on top | warm/cold share falls further | headroom | fits with margin |

Reading: no ceiling-tuning ((b), (g)) closes a 6–10× gap. Only removing
per-bot-per-cycle REST — (a), then (d) — moves demand under supply. That is
what selects the sequence in §3.

## 1. DEMAND MODEL — who issues public REST calls

| Caller | Call | Cadence / trigger |
|---|---|---|
| Pair evaluations (`monitor/pair_processor.py`) | candle fetch + spread ticker per pair per cycle, budget 25 s, fail-open to hold (`pair_processor.py:61-80`) | every bot × every pair × every cycle |
| Stream warmup/repair/canonical | per-category Redis-budgeted REST (`market_stream/rest_budget.py:12-19`): replay 3, parity 1, history-repair 1, live-gap 12, recovery-exercise 12, restart-canonical 1 (+floor 120)/min | backfills, restarts, gaps |
| Gap repair (`market_stream/gap_repair.py:11,96`) | `get_candles_strict` per detected gap | per gap |
| Rust shadow (`docs/RUST_MIGRATION_PLAN.md:368-374` gives the shadow's ≤ 48/min) | canonical-close finalizer REST | ≤ 48/min beside Python's ~240/min (Python figure is the prod minute line, not the migration plan) |
| Delist risk, paper clients, rebalance, routers | tickers / stats / candles / bulk prices | per evaluation / request |
| Ticker fast path | `get_ticker` from sell/buy executors, signal processor, pair processor (`trading_engine/sell_executor_limit.py`, `buy_executor.py`, `signal_processor/`, `monitor/pair_processor.py`) | per decision |

Already deduped: single-flight shared fetch (`app/cache.py` `get_or_fetch`),
`api_cache` TTLs (price 60 s, negative 300 s, stats 600 s —
`app/constants.py:125-129`), `bulk_prices_for_products` over the 1-hour-cached
product list (`coinbase_api/public_endpoints.py:237`; post-split path —
earlier rev cited the pre-split `public_market_data.py:940`), held-tier
coalescing note (`monitor/pair_processor.py:760-771`).

NOT deduped: per-bot evaluations each fetch their own candles. Single-flight
only coalesces *concurrent* same-key fetches; staggered per-bot cycles each
pay full REST. Unique (product, granularity) series count grows slower than
bots × subscriptions — that gap is the prize.

Attributable today vs needing increment 0: every public fetch is
attributable by *class* (which endpoint function: `get_candles`,
`get_candles_strict`, `get_product_stats`, `get_product_book`,
`bulk_prices_for_products`, `get_current_price` —
`coinbase_api/public_endpoints.py:25,42,121,169,237,292`) and by *tier*
(ordinary/priority/held via the `public_request_tier` ContextVar,
`public_market_data.py:66-75`). Caller identity is NOT plumbed: endpoint
signatures take no caller label, so the minute line cannot say how much of
`candles=` is pair_processor vs warmup vs gap_repair vs executors. That is
what increment 0 adds.

## 2. SUPPLY MODEL — what Coinbase and the pacer actually allow

- Pacer (`public_market_data.py`): ≥ 0.2 s emission spacing, 4 physical in
  flight, priority burst 4 / held burst 8, 429 → 60 s cooldown
  (`PUBLIC_RATE_LIMIT_COOLDOWN_SECONDS = 60.0`, line 75). Fail-open broadly.
- Coinbase limit (PARTIALLY VERIFIED, step 0.5; retrieved 2026-11-02, official docs):
  the **10 req/s per IP public limit (burst up to 15) and HTTP 429** are CONFIRMED on the
  EXCHANGE REST page https://docs.cdp.coinbase.com/exchange/rest-api/rate-limits, which is
  a different host (api.exchange.coinbase.com). For our host, api.coinbase.com Advanced
  Trade /api/v3/brokerage/market/*, the 10 rps per IP figure is UNVERIFIED (second-hand
  search summary only). No rate-limit headers are documented anywhere. Advanced Trade docs
  state "Public responses are cached for 1 second"
  (https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/rest-api), so polling the
  same public endpoint more than once a second buys nothing (refresh floor 1 s). Our
  `BASE_URL` is `https://api.coinbase.com` (`public_market_data.py:58`). Our pacer totals ~5
  rps. Option (g), raising the pacer, stays gated on a measured step test on the real host
  with 429 as the stop signal, never on docs alone. If the Advanced Trade limit turns
  out to equal the Exchange figure (10 rps per IP), (g) could buy at most ~2x over our
  ~5 rps pacer; the real headroom is unknown until the measured step test. Under the
  10 rps assumption (g) cannot close the §0.5 gap, so the §0.5 conclusion holds; without a
  verified or measured ceiling, that conclusion is conditional on the assumption.
- WebSocket (`market_stream/connection.py:13`): channels are `market_trades`,
  `ticker`, `status`, `heartbeats` — there is **no candles channel**
  subscription today. `candle_builder.py:1` already builds deterministic
  1-minute candles from trade events; `candle_store.py:1` keeps bounded
  immutable history (50 k cap). So ingest-once is half-built: the trade →
  candle path exists in-process, but nothing serves *production* evaluations
  from it (see below) and live closes are provisional until the REST
  canonical finalizer replaces them (per the migration plan notes).
- Which routes evaluate from the stream today: **shadow/canary only**.
  Stream evaluation is `ShadowEvaluationCoordinator`
  (`market_stream/lifecycle.py:183`) gated by `shadow_evaluation_enabled`
  (default False, `market_stream/config.py:53`); the execution variant needs
  `execution_enabled` (default False, `:54`) + the trading-leader lease +
  explicit `canary_routes` (default empty, `:73`); canary bot ids are
  "subscription-only validation; never execution" (`:72`). All 29 live bots
  evaluate via legacy REST per-cycle (`pair_processor.py`). The prod
  "Streaming evaluation snapshot blocked" WARNING
  (`market_stream/evaluation_coordinator.py:397`) comes from the shadow
  coordinator, not the trading path — so (a) is greenfield for production
  evaluation, not an extension of something half-live.
- Redis shared REST budget (`market_stream/rest_budget.py`, Lua atomic)
  exists but is **default-off** (`market_stream/config.py:68,110`,
  `app/config.py:132-135`).

## 3. OPTIONS with cost/benefit

(0) **Per-caller observability.** Thread a caller label (pair_processor /
warmup / gap_repair / canonical / delist / paper / rebalance / executors)
into `_public_request` and emit per-caller counts + pacer queue depth on the
minute health line. Benefit: §1 stops being qualitative; every later lever
gets a before/after number. Cost: tiny — label plumbing + one log line.
No behaviour change.

(a) **Ingest-once candle store, REST only for gap repair.** Serve
evaluations from `candle_store` (already fed by WS trades); keep
`get_candles_strict` for gaps + canonical finalization. Benefit: removes the
bulk of candle REST (the 147–236/min). Cost: medium — needs a read API over
the store per (product, granularity) plus multi-timeframe rollups (store is
1-minute; bots use 3m/5m+), and provisional-vs-canonical close semantics.
Per §0.5 this is MANDATORY, not optional.

(b) **Central rate budget shared by Python+Rust — SAFETY, not capacity.**
A shared Redis budget GATES requests: it adds a ceiling and removes zero
demand, so it cannot fix pacer saturation or the 25 s overruns. Re-ranked:
turn on the existing budget (`stream_shared_rest_budget_enabled`, default
False) as the multi-process guardrail (Python + Rust shadow share one per-IP
fate), then extend its categories to the hot paths. Benefit: one global
ceiling, no cross-process bursts. Cost: small-medium — flag + category wiring
+ Redis dependency in the hot path. Proof metric is 429-cooldown lines at 0,
NOT overrun reduction. Second limiter beside the pacer: the budget wins on
cross-process totals, the pacer wins on emission spacing — say which fired in
the cooldown log line.

(c) **Exits-first priority.** Partially exists: open-position pairs get the
held tier (`monitor/pair_processor.py:760-771`, burst 8). Remaining: sell
*execution* reads (tickers in `sell_executor_limit.py`) still contend as
ordinary traffic. Benefit: exit decisions survive congestion. Cost: small —
route sell-path reads through the held tier.

(d) **Per-series refresh cadence tiering (hot/warm/cold).** Hot = open
positions or sub-15m bot interval (every cycle); warm = watched, no position
(slower); cold = nothing held, no recent signal (slowest / on-demand).
Benefit: cuts warm/cold REST multiplicatively. Cost: medium — needs series
registry + cadence config + proof it doesn't stale the signals. Per §0.5
this is MANDATORY after (a) gives a single choke point to tier.

(e) **Bulk endpoints.** `bulk_prices_for_products` (already) + Level-2
`product_book` batching where tickers are now fetched one pair at a time.
Benefit: divides ticker REST by batch size. Cost: small — audit per-pair
ticker call sites (`sell_executor_limit.py`, `buy_executor.py`,
`signal_processor/`, `pair_processor.py`) for batchability.

(f) **Process split / Rust path.** Move hot evaluation reads to the Rust
side or a dedicated reader process with its own budget. Benefit: isolates
trading from analysis load. Cost: large — architecture change; last resort.

(g) **Raise the pacer toward the per-IP ceiling in measured steps**
(NEW, gated on step 0.5 verification). If the official docs confirm ~10 rps
per IP against our ~5 rps pacer total, raise `PUBLIC_REQUEST_MIN_INTERVAL_SECONDS`
in measured steps (e.g. 0.2 → 0.15 → 0.1 s) with sustained-429 as the stop
signal. Benefit: up to ~2× headroom for almost no code. Cost: small — but it
provokes bursts, so pair it with (b). Per §0.5 this buys time, not a solution.

### Recommended sequence (each independently shippable + reversible)

0. **(0) Per-caller observability** (no behaviour change). Proof: minute line
   shows per-caller counts + queue depth. Stop if the label plumbing adds
   measurable hot-path latency.
0.5. **Verify the per-IP limit** against official Coinbase docs; record the
   real public-endpoint rps figure in this doc. Gates (g).
1. **(b) Enable the Redis shared budget** as the multi-process SAFETY ceiling
   (flag-only first), then extend to pair-evaluation candle/ticker paths.
   Proof: 429-cooldown lines at 0, no new `client_recycles`. Do NOT expect
   overrun reduction — that is not what a gate delivers. Stop if Redis
   latency degrades the hot path.
2. **(e) Batch the per-pair ticker reads** behind the budget from (1).
   Proof: `ticker=` per-minute count drops while decisions/min holds.
3. **(c) Route sell-execution reads through the held tier.**
   Proof under induced load: exit latency p95 flat while analysis slows.
4. **(a) Serve evaluations from the candle store**, REST only for
   gap-repair + canonical finalization (start: 1-minute series).
   Proof: `candles=` per-minute collapses toward gap-repair volume;
   canonical-finalizer agreement rate unchanged.
5. **(d) Tier refresh cadence** once (a) gives a single choke point to tier.
   Proof: warm/cold series REST share falls; signal staleness alerts silent.
6. **(g) Pacer raise** (only if 0.5 verified headroom) to absorb residual
   peaks. Proof: overruns fall with zero 429 lines; revert on first
   sustained 429.
7. **(f) Only if 1–6 plateau** below the bot target with the per-IP ceiling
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
- **Provisional closes**: stream-built candles are provisional until the REST
  canonical finalizer replaces them; evaluations served from the store must
  know which closes are final.

## 5. FIRST INCREMENT ready to brief

**Increment 0: per-caller observability + limit verification (0 + 0.5).**
Files: `backend/app/coinbase_api/public_market_data.py` (`_public_request`,
pacer), `backend/app/coinbase_api/public_endpoints.py` (endpoint functions),
minute health-line emitter.
Tests-first list:
- unit: caller label defaults correctly when absent (back-compat), counts
  aggregate per (caller, class) without cardinality explosion;
- integration: a pair_processor fetch and a gap_repair fetch land in
  distinct buckets on the minute line; queue depth reflects a forced burst;
- gate: `select_tests.py --base origin/release/v3.x --run` zero warnings.
Acceptance numbers: every `candles=`/`ticker=` request attributable to a
caller; the §0.5 table re-computed from measured (not brief) numbers; the
verified per-IP figure recorded in §2. Revert: drop the label kwarg default
(no behaviour change to revert).
