# PRP: Coinbase Streaming Market Data and Event-Driven Bot Evaluation

**Status:** Ready for phased implementation
**Created:** 2026-07-12
**Baseline:** v3.34.0
**Priority:** Critical (entry-signal coverage / Coinbase REST scalability)
**Confidence:** 8/10

> **Deployment note (current as of 2026-08-10):** Production is `fedora.local`
> inside the `zenith-box` Distrobox. The Lightsail references below are historical
> evidence from earlier releases, not current operational instructions. Use
> [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md) for all production work.

---

## Context & Goal

ZenithGrid currently discovers entry opportunities by scheduling due bots, filtering
their configured products, selecting a fair slice, and fetching enough Coinbase REST
candles to evaluate each selected pair. Recent releases improved fairness, caching,
empty-response handling, timeout retries, category filtering, and observability, but
the architecture still provides **eventual pair coverage**, not evaluation of every
eligible pair on every relevant candle close.

This matters for transient conditions such as:

- RSI `increasing` on 1m/3m/5m candles;
- `crossing_above` / `crossing_below` operators;
- short-lived oversold/overbought combinations;
- spread thresholds that can change between REST scans;
- multi-timeframe conditions whose fastest timeframe closes while a pair is deferred.

A representative production bot has nearly 400 configured USD products. A bounded
fair slice protects Coinbase and other users, but a condition can appear and disappear
before the pair rotates back into the slice. Increasing REST concurrency is not a
durable solution: it amplifies rate-limit pressure, database sessions, duplicate candle
assembly, and watchdog failures.

The goal is to build a **single shared Coinbase market-data stream** that receives each
public market event once, constructs canonical candles once, and triggers local bot
evaluation at candle boundaries for every eligible bot/pair. REST becomes bounded
startup backfill, gap repair, parity checking, and emergency fallback rather than the
normal evaluation transport.

### User outcome

For stream-enabled Coinbase bots, every eligible pair is evaluated promptly whenever
its fastest required timeframe closes, using the latest fully closed candles for all
slower timeframes. Fair slicing no longer limits ordinary signal coverage.

### Non-goals

- Do not replace order execution, fill reconciliation, position management, or the
  account-scoped exchange client path.
- Do not enable the stream evaluator for non-Coinbase exchanges in this project.
- Do not remove the REST monitor until shadow parity and canary acceptance gates pass.
- Do not evaluate strategies from partial candles unless a strategy explicitly opts in
  through a future, separate feature.
- Do not run the REST and streaming evaluators as simultaneous execution owners for the
  same bot.
- Do not bypass the `zenith:trading-leader` lease or create a second trading role.

---

## External API Facts

Official Coinbase Advanced Trade documentation, verified 2026-07-12:

- Market-data WebSocket endpoint: `wss://advanced-trade-ws.coinbase.com`.
- Public channels include `heartbeats`, `status`, `ticker`, `ticker_batch`,
  `market_trades`, `candles`, and `level2`.
- `market_trades` publishes trade batches approximately every 250 ms and includes
  product, price, size, side, and time.
- `ticker` includes current price, best bid, and best ask; `ticker_batch` does not include
  best bid/ask and therefore cannot satisfy live spread conditions.
- The Coinbase `candles` channel emits only five-minute buckets. ZenithGrid requires
  1m and 3m inputs, so the stream engine must build a canonical one-minute candle from
  trades and derive larger timeframes locally.
- Heartbeats should be subscribed on every connection because quiet channels can close
  after 60-90 seconds without updates.
- Subscription/client messages are rate limited; product subscription messages must be
  chunked and connections should be sharded rather than opened in a burst.

References:

- <https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/websocket/websocket-overview>
- <https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/websocket/websocket-channels>
- <https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/websocket/websocket-rate-limits>
- <https://docs.cdp.coinbase.com/coinbase-business/advanced-trade-apis/rest-api>

The API can add message types over time. Parsers must ignore unknown event/channel
types safely and expose a metric rather than failing the stream.

---

## Existing ZenithGrid Primitives to Reuse

| Concern | Existing source of truth |
|---|---|
| Trader ownership | `app.services.trading_leader.TradingLeaderLease`, key `zenith:trading-leader` |
| Process roles | `PROCESS_ROLE` startup fencing in `app/main.py`; only `trader`/`combined` may own loops |
| Product universe | `services/monitors/delisted_pair_monitor.py` and `monitor/pair_filters.py` |
| Category filtering | `services/coin_category_filter.py` |
| Required timeframes | `utils/candle_utils.get_timeframes_for_phases()` |
| Timeframe aggregation | `utils/candle_utils.SYNTHETIC_TIMEFRAMES` and `aggregate_candles()` |
| REST cache/fallback | `monitor/candle_cache.py` and Coinbase market-data clients |
| Pair evaluation | `monitor/pair_processor.py` and `strategies/indicator_based.py` |
| Per-bot prior state | `_previous_indicators_cache[(bot_id, product_id)]` plus position persistence |
| Existing-position priority | `monitor/scannable_pairs.py` |
| Account safety | `Bot.account_id`, account-scoped positions/exchange clients, existing access helpers |
| Current telemetry | `services/bot_scan_telemetry.py` and Indicator Logs latest-pass UI |
| WebSocket dependency | `websockets==13.1` already pinned in `backend/requirements.txt` |

Do not duplicate indicator formulas, candle aggregation formulas, category parsing, or
order-execution logic. The streaming path supplies market data to existing evaluators.

---

## Hard Correctness Rules

### Closed-candle semantics

For a strategy with mixed timeframes:

> Evaluate on the close of the fastest required timeframe, using the latest fully
> closed candle from every slower required timeframe.

Examples:

- A bot using 1m, 3m, 5m, 15m, and 4h conditions evaluates each minute.
- At `12:07:00Z`, it uses the 1m candle ending at 12:07, the latest 3m candle ending at
  12:06, latest 5m ending at 12:05, latest 15m ending at 12:00, and latest 4h ending at
  12:00.
- Candle buckets must be aligned to Unix/UTC boundaries, not process-start time.

No partial slower candle may enter a closed-candle evaluation. This must match backtest
semantics and prevent lookahead.

### Stream health and fail-closed entry behavior

A new entry must not execute when any required stream input is:

- missing;
- stale beyond its timeframe tolerance;
- inside an unrepaired sequence/time gap;
- inconsistent with the product's online/trading status;
- still warming after restart;
- awaiting REST parity/backfill.

Existing positions must continue through the current risk-management/fallback path.
Stream failure may defer new entries; it must never disable exits or DCA management
silently.

### Account isolation

Public candles and tickers are global by `product_id`; this is safe because Coinbase
public BTC-USD data does not vary by account. All trading decisions remain scoped:

- eligibility and prior-indicator state: `bot_id + product_id`;
- positions, budgets, balances, capacity gates, and exchange clients: `account_id`;
- cooldowns and signal dedupe: at least `bot_id + product_id + phase/candle_close`;
- order execution: existing bot/account exchange-client path only.

Never store per-account balances, positions, budgets, or decisions in a product-only
market-data key.

### Exactly-once decision intent

WebSocket delivery is not an exactly-once execution guarantee. ZenithGrid must enforce
idempotency locally using a decision key such as:

```text
(bot_id, product_id, phase, fastest_timeframe, candle_close_timestamp)
```

Reconnect snapshots, duplicate trade messages, worker retries, and process restarts
must not produce duplicate entry attempts for the same closed-candle decision.

---

## Proposed Architecture

```text
Coinbase Advanced Trade public WebSockets
  market_trades + ticker + status + heartbeats
                    |
                    v
          CoinbaseStreamSupervisor
     connection shards / reconnect / health
                    |
                    v
          StreamingMarketDataStore
      latest ticker + current/closed 1m OHLCV
                    |
                    v
             CandleRollupEngine
      3m / 5m / 15m / 1h / 4h / 1d closed
                    |
                    v
             CandleCloseEventBus
                    |
                    v
          StreamEvaluationScheduler
  product/timeframe -> bot subscription index
                    |
                    v
       Existing pair/strategy evaluation path
                    |
                    v
 Existing account-scoped execution/reconciliation
```

### Process ownership

The stream supervisor, candle engine, and event-driven scheduler run only in the
`trader` or `combined` process after it owns the existing trading-leader lease. The web
process may read Redis health/telemetry but must never subscribe as an evaluation owner.

If the trader loses the leader lease, stream evaluation and order submission stop
fail-closed with the rest of trading ownership.

### Connection sharding

Use a deterministic shard assignment:

```python
shard = stable_hash(product_id) % configured_shard_count
```

Each logical shard maintains two independent public market-trade sources and subscribes
in rate-limited chunks. The primary source also carries ticker/status traffic; the
secondary source carries only market trades and heartbeats. A product remains live while
either source is confirmed and sequence-clean. Only a transition from one clean source to
zero may quarantine open candles and enter REST repair. Avoid connection-per-product.

Suggested configuration (environment/settings, with safe defaults):

```text
STREAM_MARKET_DATA_ENABLED=false
STREAM_SHADOW_MODE=true
STREAM_SHADOW_EVALUATION_ENABLED=false
STREAM_CONNECTION_SHARDS=12
STREAM_MARKET_TRADE_SOURCES=2
STREAM_SUBSCRIBE_CHUNK_SIZE=50
STREAM_SUBSCRIBE_DELAY_SECONDS=0.25
STREAM_ALLOWED_LATENESS_SECONDS=1.5
STREAM_REPAIR_INTERVAL_SECONDS=60
STREAM_SUBSCRIPTION_RECONCILE_SECONDS=60
STREAM_PRODUCT_RECONCILE_SECONDS=3600
STREAM_STALE_AFTER_SECONDS=10
STREAM_RECONNECT_MAX_SECONDS=60
STREAM_PARITY_SAMPLE_SIZE=20
```

Do not hardcode production product counts or shard sizes into logic.

### Data storage

Use process memory for the hot mutable candle builder and indicator inputs. Use Redis
for cross-process observability and restart checkpoints, not for every raw trade.

Suggested Redis keys:

```text
zenith:stream:health                         # supervisor summary, TTL
zenith:stream:product:{product_id}:ticker    # latest price/bid/ask, short TTL
zenith:stream:product:{product_id}:checkpoint # last closed 1m + sequence/time, TTL
zenith:stream:decision:{bot_id}:{product_id}:{close_ts}:{phase} # SET NX, TTL
```

All market-data keys are product-global. Decision keys include `bot_id`. No account
financial state belongs in these keys.

Do not write every trade or every candle update to PostgreSQL. Existing market-data
history persistence remains a separate bounded concern.

---

## Implementation Blueprint

Implementation must be incremental. Every phase is independently deployable and
disabled by default until its validation gate passes.

### Implementation Checklist and Handoff Log

Update this checklist in every implementation commit. Do not mark a phase complete
until its tests and stated acceptance gates pass. Add dated notes beneath the checklist
when work is partial or a decision changes.

- [x] Phase 0 - Contracts, fixtures, and feature flags
  - [x] Typed trade, ticker, candle, health, and configuration contracts
  - [x] Disabled-by-default settings and execution/canary safety validation
  - [x] Recorded Coinbase protocol fixtures
  - [x] Phase 0 unit tests, lint, import check, symbol registry, architecture docs
- [x] Phase 1 - WebSocket supervisor in shadow mode
  - [x] Protocol parser and unknown-message handling
  - [x] Deterministic connection sharding and subscription pacing
  - [x] Heartbeat, reconnect/backoff, lifecycle, and Redis health
  - [x] Trader-role/leader ownership integration; no strategy/execution calls
  - [x] Two independent physical market-trade sources per logical shard
  - [x] Source-specific subscription confirmation, sequence state, reconnects, and health
  - [x] Preserve logical coverage on one-source EOF/sequence loss; quarantine only on last-source loss
  - [x] Send subscription deltas to both sources while ticker/status remain primary-only
  - [x] Recovery exercise closes both sources for one logical shard
  - [x] Serialize initial/reconnect subscription handshakes within Coinbase's public message budget
  - [x] Start primary sources before backups so redundant connection lifetimes are staggered
  - [x] Bound the current product universe into twelve smaller reconnect-repair cohorts
  - [x] Fan canonical Coinbase transports into logical USD/USDC aliases without duplicate subscriptions
  - [x] Tagged production proves redundant coverage and one-source EOF continuity within resource limits
- [x] Phase 2 - Canonical 1m candle builder and rollups
  - [x] Trade deduplication, UTC buckets, allowed lateness, closed-candle publication
  - [x] Existing aggregation helper parity for all supported timeframes
  - [x] Bounded REST backfill, atomic gap repair, and stale/gap health states
  - [x] Compact, versioned, timeframe-aware Redis candle checkpoints
  - [x] Supervisor checkpoint restore and runtime candle/checkpoint publication wiring
  - [x] Bound minute-close checkpoint persistence into non-transactional Redis pipeline batches
  - [x] Coalesce live-close checkpoint bursts off the candle-evaluation critical path
  - [x] Retain coalesced checkpoint waves across transient Redis failures and gate terminal loss
  - [x] Maximum shared-lookback reconciliation and supervisor startup REST repair
  - [x] One-hour/count-bounded closed-bucket trade-ID retention suppresses delayed alternate-source replay
  - [x] Publish dedupe occupancy/evictions and fail acceptance/recovery preflight on any capacity eviction
  - [x] Size closed-bucket replay capacity for the alias-heavy 473-product production cohort
  - [x] Close on a per-shard minimum source-publication watermark after every redundant envelope is ingested
  - [x] Fence live REST history restoration to the per-product source-close watermark
  - [x] Reconcile preloaded REST candles at source-safe 1m and higher-timeframe close boundaries
  - [x] Attribute late-after-close rejection to published/source-timely, published/source-late, or deadline-late cause
  - [x] Keep delayed pre-start source replay in fail-closed restart recovery without exempting live/new-product gaps
  - [x] Prioritize live gap repair ahead of restart recovery and warming within the unchanged REST ceiling
  - [x] Persist bounded per-series candle history checkpoints and restore them across restart
  - [x] Retain per-series acceptance/parity evidence across requirement cohort changes instead of resetting the window
- [ ] Phase 3 - Bounded REST parity service
  - [x] Sampling budget and publication-lag handling
  - [x] OHLCV tolerances, divergence quarantine, rolling metrics
  - [x] Durable acceptance telemetry and fail-closed gate checker
  - [x] Production shadow resource-budget acceptance sample
  - [x] Quiet-market/sparse-history acceptance and repair correction
  - [x] Parity telemetry refresh independent from REST comparison latency
  - [x] Cold-history readiness gate separated from post-ready repair SLA
  - [x] Bucket-specific authoritative REST repair evidence
  - [x] Authoritative no-trade window proof for startup/reconnect quarantine repair
  - [x] Sparse no-trade rollups through shared candle-gap filling
  - [x] Causal sparse direct-timeframe history repair with REST/stream synthetic-metadata parity
  - [x] Causal hierarchical rollups and restart-stable synthetic provenance
  - [x] Independent parity-comparison and candle-progress freshness gates
  - [x] Evidence-volume, product-breadth, exact-cohort, and recovery acceptance gates
  - [x] Adaptive shared repair/parity REST allocation without increasing the global cap
  - [x] Share canonical REST repair/parity pages across logical USD/USDC aliases
  - [x] Capture tagged production proof that alias-heavy warm-up saturates repair without Coinbase throttling
  - [x] Restart recovery proof survives same-cohort warm-up without reusing quantitative evidence
  - [x] Restart restore window accommodates fenced production startup without weakening live continuity
  - [x] Tagged same-cohort production restart arms the schema-v4 recovery challenge
  - [x] Operator-safe single-shard recovery exercise command and fail-closed production wrapper
  - [x] Physical REST retry accounting and 15-request/minute headroom after live Coinbase throttling
  - [x] Serialize physical public responses and cool every endpoint after a confirmed Coinbase 429
  - [x] Gap-first fair repair selection within the unchanged physical REST ceiling
  - [x] Preserve validated sparse REST coverage when history normalization remains incomplete
  - [x] Plan closed exact-gap proof independently from full strategy-history warm-up
  - [x] Keep unavailable strategy-history readiness observational for canonical Phase 3 promotion
  - [x] Keep shadow decision evidence observational for canonical Phase 3 promotion
  - [x] Keep recovery-exercise preflight scoped to the canonical transport cohort
  - [x] Quarantine delayed startup first-live trades by their event bucket before canonical parity
  - [x] Use one-page leading context for authoritative thin-market exact-gap proof
  - [x] Share aligned multi-timeframe exact-gap proof by unique physical page
  - [x] Prove all bounded same-series gap buckets covered by one validated page
  - [x] Measure repair cadence from iteration start under the unchanged rolling REST cap
  - [x] Separate planned restart-quarantine recovery from live 300-second repair-SLA evidence
  - [x] Read GAP, WARMING, and exact restart-window state atomically during repair
  - [x] Discard repaired exempt clocks before live repair-SLA accounting
  - [x] Do not enqueue enclosing late-trade repair before that timeframe bucket closes
  - [x] Extend exact restart quarantine through bounded initial shard subscription completion
  - [x] Tagged crossed-boundary startup retains exact cohort through the live repair SLA
  - [x] Publish tenant-free evidence-window reset cause and count
  - [x] Settle replayed late-trade gaps after three exact authoritative unchanged confirmations
  - [x] Clear series repair backoff when an unchanged-content generation settles
  - [x] Apply Coinbase 429 feedback to the shared adaptive repair/parity ceiling
  - [x] Feed process-wide public Coinbase 429s into the shared adaptive stream ceiling
  - [x] Bound each atomic repair batch to the current adaptive global/owner allowance
  - [x] Remove speculative legacy candle warmup before eligibility filtering and fair slicing
  - [x] Start a fresh live repair-SLA clock when an old restart-only series gains an unplanned gap
  - [x] Require 100% redundant source confirmation in Phase 3 acceptance and recovery preflight
  - [x] Enforce same-generation quantified shadow/REST decision evidence in Phase 3 and canary admission
  - [x] Retry causally unseeded thin-market history with one fully budgeted coarse context page
  - [x] Reuse only validated exact-window coarse context across independent fine-content confirmations
  - [x] Preserve authoritative reset cause across the first post-configuration readiness observation
  - [x] Keep unresolved live-gap retries on the repair cadence while restart/history work retains exponential backoff
  - [x] Bypass inherited restart/history backoff when a series acquires a new live gap
  - [x] Keep successful exact-gap proof confirmations on cadence while failures and warming retain backoff
  - [x] Publish bounded per-live-gap repair outcomes without adding Coinbase requests
  - [x] Track restart recovery by exact bucket identity so delayed pre-start buckets can join without replay exemption
  - [x] Preserve exact restart attribution across requirement resets without restoring challenge credit
  - [x] Isolate external content refresh from the split trader event loop with role-owned scheduler jobs
  - [x] Coalesce per-bot coverage publication and count any loss in fail-closed aggregate health
  - [x] Retry one transient exact-account bot coverage publication before latching permanent loss
  - [x] Restore bounded live product-status state before restart requirement generation
  - [x] Armed production restart challenge completes after readiness and a new live candle
  - [x] Tagged production bounded shard reconnect and gap-repair exercise completes
  - [ ] Evidence-sufficient production shadow-ingestion acceptance run
- [x] Phase 4 - Bot subscription index and shadow evaluator
  - [x] Immutable account-scoped startup subscription index and supervisor retention
  - [x] Bounded periodic DB subscription reconciliation and additive socket deltas
  - [x] Event-driven bot/category/account subscription invalidation
  - [x] Product list/delist universe reconciliation under a bounded shared source
  - [x] Bounded per-route account-scoped claims/results with atomic pending lease commit/release
  - [x] Global route/memory ceiling and usage telemetry before scheduler activation
  - [x] Fixed-worker FIFO scheduler with bounded evaluator/Redis stages and replay-safe overflow
  - [x] Exact 5,000-route structural burst test across per-account journal ceilings
  - [x] Process-lifetime scheduler backlog high-water telemetry for production headroom review
  - [x] Immutable as-of candle snapshots using each bot's own lookbacks
  - [x] Exact-account read-only strategy adapter with external-data suppression
  - [x] Bounded restart-safe prior-indicator checkpoint committed with the route watermark
  - [x] Exact-account frozen-position candle requirements merged into standing subscriptions
  - [x] Supervisor close capture/fan-out activation after reconciliation and authoritative handler work
  - [x] Authoritative bot reload, filters, and existing strategy analysis invocation
  - [x] Closed multi-timeframe prior-indicator state and REST decision comparison
  - [x] Restart-safe prior state and bounded shadow-result comparison
  - [x] Same-user second-account, shared-manager RBAC, and different-user routing isolation tests
  - [x] Retry transient terminal journal timeouts and require zero shadow failures for Phase 3 admission
  - [x] Isolate terminal journal retry depth from strategy retry depth across boundary stalls
  - [x] Move stream-safe indicator computation off the trader event loop without moving account state
  - [x] Retain published closes off the socket loop until exact-account journal capture succeeds
  - [x] Reuse immutable account-scoped fingerprints and TLS context outside minute-close fan-out
- [ ] Phase 5 - Canary execution owner
  - [x] Authoritative operator-controlled engine configuration, execution kill switch, and exact-route allowlist
  - [x] REST new-entry fence preserving existing-position management
  - [x] Initial exact-account execution-decision claim scaffold (not execution-ready)
  - [x] Token-aware Redis decision claim/resume/commit with repeated exact scope, explicit outcomes, and real-Redis tests
  - [x] Stable exchange idempotency identity and unknown-order reconciliation
  - [x] Durable exact-route `rest -> draining -> stream` ownership state and monotonic epoch
  - [x] Exact-route live stream lease bound to ownership epoch, subscription fingerprint, and leader generation
  - [x] Atomic exact-route entry-attempt lease and REST-to-stream transition exclusion
  - [x] Shared strict REST/stream fastest-closed-candle decision identity
  - [x] Shared atomic REST/stream final-entry authorizer after preflights and before exchange side effects
  - [x] Exact-canary runtime route activation and live-lease renewal controller
  - [x] Atomic activation/lease creation and explicit failed-start handback primitive
  - [x] Stream base-order handler using the existing order executor; DCA/exits remain REST-owned
  - [x] Explicit reconciled stream-to-REST handback; lease loss alone never grants REST ownership
  - [x] Bounded stopped-service global handback command with exact-account validation and leader/attempt fencing
  - [x] Phase-3-gated exact-paper activation command with filtered-route and post-start lease verification
  - [x] Stopped-bot subscription-only canary with zero evaluation and execution routes
  - [x] Production stopped-bot subscription-only exercise with exact-route isolation and zero execution work
  - [ ] Stopped bot, paper bot, then explicitly approved real canary
- [x] Phase 6 - UI and operational observability
  - [x] Stream health/admin endpoint, metrics, alerts, per-bot engine/coverage UI
  - [x] Superuser-only split-process stream health endpoint backed by the trader Redis publication
  - [x] Aggregate exact-route activation, renewal, loss, and handback health alerts without tenant identifiers
  - [x] Per-bot authoritative entry-engine UI with REST-owned DCA/exit disclosure
  - [x] Streaming evaluated-pair coverage, rolling latency, and actionable degraded-reason UI
  - [x] Dense viewport-bounded Indicator Logs layout preserves telemetry while expanding condition history
- [ ] Phase 7 - REST monitor reduction
  - [x] Remove stream-owned new-entry pairs from normal REST slices
  - [x] Preserve open-position DCA/exits and unsupported/live-spread/external-indicator REST fallback
  - [x] Provide a fail-closed global rollback command that restores durable REST ownership before restart
  - [ ] Preserve REST repair/fallback and rehearse global rollback

**Handoff status (2026-07-14):** Phases 0-2 shipped in `v3.35.0`; Phase 3 code is
implemented but its production acceptance window remains pending. Corrective work after
the first production shadow run is on `fix/stream-shadow-acceptance`. One leader-owned shadow pipeline now
loads the standing requirements of every active Coinbase/Coinbase-paper bot, applies the
same listed/stable/category rules as the REST scanner, restores exact-account open-position
pairs, and max-merges public `(product, timeframe)` lookbacks across bots and accounts. The
REST monitor and stream loader share one authoritative requirement service, so batch and
indicator warm-up sizes cannot drift.

The `v3.36.0` production activation exposed a redis-py 8.0.0 behavior where blocking
`pubsub.listen()` inherited a five-second response deadline and treated an idle invalidation
channel as a connection failure. `v3.36.1` changes that listener to one-second
`get_message()` polls: idle periods remain connected, real Redis errors still retry, and the
60-second authoritative subscription reconciliation remains the fail-safe. Production
acceptance evidence must start after the `v3.36.1` restart so this correction is included in
the continuous evidence cohort.

The first evaluator-enabled production close on `v3.36.1` exposed a second fail-closed
edge case: combining readiness reasons across many required timeframes could exceed the
500-character result contract, converting a normal cold-history suppression into a retried
failure. `v3.36.2` caps suppression diagnostics at that existing storage boundary. It does
not change readiness, strategy decisions, or execution ownership. Evidence collection must
restart after the corrective deploy and the durable failed work has replayed without errors.

The `v3.36.2` evaluator/resource run then showed every selected history repair failing while
1,325 retained series remained warming and 408 were degraded. A bounded production diagnostic
confirmed Coinbase returns up to 301 rows for a 300-candle request, including a candle whose
start equals the requested end. The loader incorrectly treated that API boundary behavior as
out-of-window; paginated histories would also duplicate each inclusive page end. `v3.36.3`
validates every response against its own inclusive page window, discards only the exact
page-end candle, and still rejects any candle before the page start or after the page end. It
does not increase the shared 20-request/minute ceiling, concurrency, request count, or REST
monitor breadth. Acceptance evidence restarts after the corrective deploy and is not credited
until retained histories warm and repair errors remain clear.

The first `v3.36.3` production passes confirmed inclusive responses were accepted and reduced
boundary-related failures, but also exposed a fair-cursor defect under the unchanged 20-request
repair ceiling: the requirements scheduler advanced by one series per run rather than past the
whole admitted slice, so consecutive runs redundantly refetched most of the prior slice and
warmed only about one new series per minute. `v3.36.4` resumes at the earliest eligible plan
deferred by the current request budget. Equal-weight and mixed one-/two-/three-page tests prove
broad progress without starving heavier histories; permanently oversized invalid plans do not
anchor rotation. Limits, concurrency, request permits, and thin-market error backoff are unchanged.
Acceptance evidence restarts after the `v3.36.4` deploy.

The `v3.36.4` evidence run then exposed a distinct sparse-market proof defect rather than a
request-budget shortfall. Startup and each shard reconnect quarantine the partial observation
minute. Coinbase correctly omits candles for no-trade buckets, but repair forwarded only returned
candle starts, so a quiet quarantined minute could never clear and 1,181 of 1,937 required series
remained GAP after more than nine hours despite 100% subscription coverage, no health alerts, and
zero evaluator failures. Repair now anchors each series' existing fair-sliced request to its oldest
closed unresolved bucket and forwards the exact validated target window fetched, advancing through
multiple gaps as each is proven. An absent bucket inside that window proves only an ordinary
startup/reconnect quarantine had no trades. Only a valid Coinbase 200 response containing a candle
list is authoritative; negative-cache hits, live 404s, malformed payloads, unrelated windows, and
request failures provide no proof. Late-trade `require_change` gaps still demand changed OHLCV
content, and empty histories remain WARMING with normal repair backoff. The fix does not add
requests, raise the shared 20/minute or repair-owner 10/minute ceilings, change concurrency, or
alter normal monitor breadth. Acceptance evidence must restart after the corrective deploy.

Phase 5 now has a default-off ownership foundation on
`feat/stream-canary-ownership-fence`. One pure selector maps validated operator flags and
an exact `(account_id, bot_id, category_user_id)` canary route to `rest`, `stream_shadow`,
or `stream`; users cannot set this through bot configuration. A separate default-off
execution flag prevents non-shadow ingestion alone from transferring ownership. The REST
pair processor consults that selector only at the
new-entry boundary, so a future stream-owned bot cannot open a duplicate base/simultaneous
deal while REST continues DCA and exits for every exact-account open position. A separate
exact-account/user/bot/product/timeframe/close base-order claim with a 48-hour TTL is available
for the future stream handler. Token-aware Lua now resumes an ambiguous same-token claim,
blocks foreign tokens with an explicit busy outcome, validates repeated scope, and commits
idempotently under real Redis; DCA/exit phases remain excluded until position identity is
included. A separate durable exact account/user/bot/product/fastest-timeframe/base-order record
starts only from explicit REST initialization, increments a bounded epoch on the atomic move to
draining, and activates stream ownership only for the same subscription fingerprint, trading
leader generation, transition token, and epoch. Missing, malformed, stale, and cross-account
state fails closed; the durable record has no expiry, so lease loss cannot silently return
ownership to REST. A separate short exact-route lease can be acquired or renewed only while that
same durable stream epoch, subscription fingerprint, trading-leader generation, and transition
token remain active. Lease payloads repeat the full account scope, contenders cannot renew or
release another token, and expiry leaves the durable stream owner unchanged for explicit
reconciliation. Each exact account/category-owner/bot/product/timeframe/candle/base-order decision
now also derives one deterministic UUIDv5 exchange identity. The existing buy executor accepts that
identity without changing current callers and preserves configured market, limit, and post-only
routing through Coinbase. Coinbase ambiguous-response recovery resubmits the same create-order POST
identity, relying on the exchange's duplicate-order safeguard rather than an unbounded historical
order scan; tests simulate a lost first response for both market and limit orders. Exact-account and
bot-scoped ledger reconciliation returns already-booked market trades or pending limit orders without
changing position totals or publishing another fill. Paper clients preserve the deterministic identity,
and committed paper retries consult that durable ledger before simulated balance mutation. An exact-route
atomic authorizer now combines durable route ownership, the live stream lease, the candle decision, and a
renewable execution-attempt lease in one Redis operation. A deterministic decision token survives process
retries while a separate attempt token serializes the active worker; another candle on the same route remains
busy rather than corrupting or overtaking it. REST-to-stream transition cannot enter draining while a REST
attempt is active, so that worker retains renewal authority until explicit completion or release; draining
then prevents new REST authorization before stream activation. Stream completion and release must present
the attempt's captured epoch and lease token even after lease loss, while cross-account keys remain isolated
in exact account Redis hash slots. The process lifecycle now installs one shared final authorizer even when
stream ingestion is disabled. Normal REST monitor base/simultaneous entries, accepted TradingView buys, and
bull-flag buys on stable-identity exchanges all claim it after their final data/balance/slippage preflights,
renew synchronously at the actual market/limit submit boundary, retain ambiguous attempts, and complete only
after durable trade or pending-order booking inside the cancellation-safe finalize span. Exact-account/bot
ledger replay prevents Coinbase and paper retries, including bull-flag retries, from booking the same order
twice. Pre-submit cancellation fails any already-committed empty position before releasing the attempt.
Unsupported exchanges, DCA, and exits remain unchanged. At this historical Phase 5 stage, REST scan breadth
also remained unchanged; the Phase 7 release later removes only compatible stream-owned new-entry pairs
before fair slicing while retaining every open-position pair for REST DCA and exits. A real PaperTradingClient
plus real Redis integration test covers the first-canary execution lifecycle. An exact-canary runtime controller turns each subscription's fastest product route into
a durable stream owner and publishes an in-memory execution fence only after its matching live lease is
acquired. It renews each route independently, removes authorization immediately on missing, busy, malformed,
or failed renewal, and never changes the durable owner back to REST. Exact allowlist enforcement inside the
controller prevents a lifecycle caller from transferring a same-user second account or different-user bot;
durable activation and lease creation occur in one Redis operation, and failed, partial, or cancelled startup
uses an explicit exact-fence handback that removes the lease, increments the epoch, and restores REST only
when no entry attempt is active. A new trading leader reconciles an old durable route only after its lease and
entry attempt are absent; subscription changes use the same exclusion before publishing a new index. Lease loss
alone still leaves the route stream-owned and entry-disabled. Lifecycle authenticates ownership from the process
trading-leader token after history repair and starts durable evaluation workers only after activation. The handler
reuses the shadow evaluator's exact-account filters and immutable full signal, then invokes the existing
`StrategyTradingEngine` with an exact stream authorization and `position_override=None`. DCA/exits remain
REST-owned, while one shared simultaneous-deal gate preserves configured new same-pair base deals. Real Redis
plus the actual `PaperTradingClient` proves one booked order and replay suppression without another balance
mutation. Empty-condition entries still defer to the authoritative strategy decision, legacy `conditional_dca`
loads the registered indicator strategy, and simultaneous deals union current base-order inputs with frozen
position inputs. Retryable pre-submit failures, busy authorization, and ambiguous post-submit responses release
the evaluation claim but retain durable work for the same stable exchange identity. Executable subscription and
authoritative reload queries require account ownership or an active manager membership, so expired, read-only,
or absent shared-account access cannot load credentials. Fatal ingestion task failure stops workers and revokes live route leases without implicitly
granting REST ownership. Production remains `stream_shadow`; real execution still requires acceptance evidence
and explicit canary approval.

Phase 6 now has a partial operational slice on the same branch. The trader's existing bounded Redis health
publication includes aggregate target and active execution-route counts, renewal-task state, and cumulative
activation, renewal, lease-loss, explicit-handback, and telemetry failures. It emits machine-readable alerts for
incomplete route activation, stopped renewal, ownership failures, or unavailable sampling without publishing
account, bot, category-user, or product identifiers. Sampling failure cannot suppress the base health publication,
and blocked handback preserves the prior target while reporting the failure. A superuser-only web endpoint reads
that publication, so split-process deployments do not depend on web-process memory. Per-bot monitor telemetry now
resolves the authoritative operator configuration for the exact account/bot/category-owner route and tells
Indicator Logs whether configured base-entry ownership is REST or streaming; non-executing shadow comparison is
shown separately, and DCA and exits remain REST-owned. Account-backed telemetry always requires current account
access, so a revoked manager cannot retain visibility merely because they originally created the bot. When
streaming is configured to own base entries,
the existing fair-slice counts are explicitly labeled as a REST monitor pass; they are not misrepresented as
streaming coverage. Phase 6 is now complete: the durable coordinator publishes one product-free, exact-account
snapshot per bot under an account-qualified Redis key with a 24-hour TTL. Each snapshot retains at most 60 close
boundaries and reports latest and rolling eligible/completed/evaluated/suppressed/failed coverage, p95/max
close-to-evaluation latency, and stable degraded-reason totals for warming, disconnect, stale timeframe, gap
repair, product-offline, category-excluded, capacity-gated, failed, and other policy suppressions. Capture and
result recording mutate memory without awaiting Redis. One coalescing background publisher serializes snapshots,
bounds each write timeout, and prevents older concurrent writes from replacing newer state; telemetry outages
cannot delay ingestion, comparison observation, strategy evaluation, or execution. Reads validate the full
bounded schema, finite counters/latencies, timestamps, allowed reason vocabulary, and exact account/bot/category-
user scope before returning the snapshot, while ordinary users never receive product or shard identifiers.
Existing REST monitor telemetry keys and stored payload identities are now account-qualified as well. These
changes do not alter subscriptions, Coinbase REST request budgets, fair slicing, strategy conditions, or execution
flags. Production remains at `v3.36.5` in shadow mode until this slice is released.

**Production observation (2026-07-15 12:36 UTC):** `v3.36.5` retained 100% of 319 intended
product subscriptions with live heartbeat/message flow, zero parse failures, sequence gaps, evaluator failures,
capture failures, pending scheduler work, timeouts, or overflows. The exact evaluation cohort expanded to 4,558
of the 5,000 route ceiling (91.16%), correctly raising `shadow_evaluation_capacity_high`; 47 durable journal items
remained with no live scheduler backlog. Do not raise the ceiling or expand canaries without a separate measured
capacity decision. The candle acceptance cohort also changed to 2,194 series while quiet-gap repair continued, so
its evidence window reset and the production acceptance gate remains open. Two reconnects had occurred without a
sequence gap or subscription-coverage loss. This evidence does not authorize paper or real canary execution.

**Capacity and cohort follow-up (2026-07-15 13:14 UTC):** the production service had not
restarted (`NRestarts=0`) when the 2,194-series acceptance clock moved. The clock was resetting
fail-closed because 945 required histories were still WARMING, not because subscription transport
or the process had failed. Reconciliation also reset the shared acceptance/parity generation for
lookback-only changes even though evidence identity is the exact product/timeframe set. The branch
now preserves generation state for same-series depth changes; if a deeper lookback makes history
WARMING, the existing readiness observation still resets the clock. Genuine series additions,
removals, continuity gaps, and warming transitions remain fail-closed. A deterministic coordinator
test reserved, admitted, evaluated, committed, and acknowledged exactly 5,000 same-close routes
across account splits of 2,000/2,000/1,000 using the default four workers, with zero deferred,
overflowed, failed, timed-out, or pending work; 5,001 routes still fail at construction. A live
read-only sample saw a 475-item minute burst drain before the next six-second poll with zero
failures, followed by a later 128-item boundary sample. The aggregate health snapshot now retains
the process-lifetime scheduler-pending high-water so a tagged shadow deployment can measure true
burst pressure without relying on polling timing. This structural and live evidence does not yet
authorize a paper or real canary; the production acceptance gates remain open and the 5,000-route
ceiling and Coinbase REST budgets remain unchanged.

**Stopped-canary implementation (2026-07-15):** `STREAM_CANARY_BOT_IDS` now has one narrow,
explicit purpose: allow an exact stopped bot with no open positions to contribute its filtered public
candle requirements for subscription/warm-up validation. The immutable subscription marks evaluation
disabled, exposes zero fastest-close routes, never enters the coordinator, and cannot activate an
execution fence. Stable-pair, category, eligible-product, account-active, exchange, and current manager
access checks remain authoritative. Same-user second-account and different-user stopped bots are not
included unless their exact bot IDs are separately allowlisted. A stopped bot with an exact-account open
position is never downgraded to subscription-only; its existing-position evaluation requirements remain
active. `STREAM_CANARY_ROUTES=account_id:bot_id:category_user_id` remains the distinct execution
authority. This closes the code path for canary progression step 1 but does not mark the operational
stopped-bot exercise complete, enable a paper bot, or authorize real execution.

**Stopped-canary production exercise (2026-07-17):** on tagged production `v3.37.0`, stopped
real-account bot `64` was temporarily and exactly allowlisted through `STREAM_CANARY_BOT_IDS` while
stream execution remained disabled. The authoritative loader retained 360 public candle requirements,
created zero evaluation requirements and zero open-position routes, and the health snapshot retained
full subscription coverage with no execution route. Removing the allowlist and restarting restored the
original environment. This proves the stopped subscription-only step; it does not authorize the paper
route, a real execution route, or credit any acceptance evidence gathered across either restart.

**REST monitor reduction implementation (2026-07-17):** the Phase 7 code now removes compatible,
exact-route stream-owned new-entry products before REST fair slicing and candle analysis. Exact-account
open-position products remain in the REST pass for frozen-config DCA and exits. One authoritative
compatibility helper keeps unsupported strategies, live-spread conditions, and AI/fear-greed external
indicators on REST, and the same decision drives execution fencing, buy-webhook fencing, shadow
suppression, subscription fingerprints, durable route activation/handback, and Indicator Logs ownership
labels. New-entry ownership always uses current bot config while frozen position config remains
authoritative only for DCA/exit analysis. Execution-disabled, shadow, non-allowlisted,
same-user/different-account, and different-user routes retain full REST ownership. Unit/integration
coverage passed across ownership, monitoring, evaluator, pair processing, bull-flag fallback, telemetry,
webhooks, and route replacement. The AI batch path also now reuses the authoritative exact-account open-
position loader, closing an unscoped `bot_id` reload that could contaminate budget and capacity across
accounts. The repository-wide backend validation completed with 9,085 passing tests and 60 skips, full
Python lint, a current symbol registry, and clean tenant-isolation and regression audits. Operational
kill-switch rehearsal remains open, so Phase 7 is not complete.

**Current production acceptance observation (2026-07-17 09:10 UTC):** tagged production `v3.37.0`
reported 307/307 confirmed subscriptions across six connected shards, 1.65 million messages, zero
reconnects, sequence gaps, parse failures, evaluator failures, timeouts, or overflow, and 108,035
completed shadow evaluations. History repair reduced the warming cohort from approximately 1,414 after
the 06:04 UTC restart to 1,085 of 2,101 required series without an active repair-SLA breach. Because
history is not 100% ready, the schema-v3 evidence generation correctly remains at zero trade-bearing
closes and zero parity comparisons and resets rather than crediting incomplete input. Repeated bounded
sparse-series repair failures remain visible in service logs and fail closed. Keep the shared
20-request/minute Coinbase ceiling and 10-request/minute repair allocation unchanged; no paper or real
canary is authorized by this observation.

At 09:31 UTC the same uninterrupted process had advanced to 1.84 million messages and 121,190 completed
shadow evaluations while the warming cohort fell further to 1,052. All 307 subscriptions and six shards
remained confirmed, scheduler pending returned to zero after the boundary burst, and reconnect, gap,
parse, evaluator-failure, timeout, overflow, and active repair-SLA-breach counters remained zero. This is
progress evidence only; history readiness and the acceptance generation remain open.

**Terminal-journal recovery correction (2026-07-17):** a 09:39 UTC production inspection found four
committed shadow routes whose bounded terminal acknowledgement timed out while the coordinator lock was
busy. Their exact-account Redis journal records remained durable, so a restart would replay them and the
committed state fence prevented duplicate strategy or order execution, but the records were absent from
the in-memory deferred set and health still reported zero evaluator failures. The scheduler had applied
its short Redis-operation deadline to the entire terminal callback, including legitimate coordinator-lock
waits during minute-boundary capture. Terminal work now retains bounded global and exact-account capacity
while waiting for that lock, and the timeout is applied only to the actual Redis journal acknowledgement.
Genuine Redis failures enter a bounded recovery queue; the next close drains it under the coordination
lock, deduplicates the committed result, and clears the journal without waiting for restart.
The scheduler also publishes a tenant-free terminal acknowledgement failure count through aggregate
health and includes it in the existing failure alert. Terminal handoff retains both global and exact-
account capacity until the coordinator owns and drains the recovery record, preventing concurrent
captures from exceeding either ceiling while leaving unrelated accounts schedulable. Regressions
prove a lock wait longer than the Redis deadline completes without a failure, a hung Redis acknowledgement
still times out and replays safely, and capacity transfer preserves global bounds and exact-account
fairness. Shutdown while terminal work waits on the lock also restores the committed journal record after
restart without a second strategy evaluation. All 815 market-stream tests pass. This
correction adds no Coinbase request and changes no REST or repair budget. Production `v3.37.0` does not
contain it, so existing acceptance evidence cannot authorize a paper canary until a tagged correction is
deployed and a clean post-restart evidence generation is collected.

At 10:09 UTC production remained healthy at the socket layer with 307/307 subscriptions, 2.19
million messages, zero reconnects, sequence gaps, or parse failures, and no active repair-SLA breach;
history warming had improved to 990 of 2,101 series. The unchanged `v3.37.0` process had nevertheless
logged 20 terminal acknowledgement timeouts across seven separate minute boundaries since 09:39 UTC,
and its durable journal had grown to 217 records while aggregate health still reported zero failures.
This recurring load evidence confirmed the correction was release-blocking rather than a one-off log
artifact. Pull request `#18` was reviewed and merged as `bdbe8a37`, tagged `v3.38.0`, and deployed to
Lightsail at 10:36 UTC through the canonical backend ship path. The release used pre-deploy PostgreSQL
backup `/home/ubuntu/backups/zenithgrid-pre-v3.38.0-20260717T103554Z.dump` (SHA-256
`6f75576c174759236eb2323596b810daaaf28bbee7ce0aa629eb4e046374bf21`) and the migration runner's
second backup; no migration was required. The merged feature branch was deleted locally and remotely.

**`v3.38.0` post-deploy generation (2026-07-17 10:43 UTC):** the combined production service held the
renewing `zenith:trading-leader` lease with `NRestarts=0`, reported the exact release tag, and retained
307/307 subscriptions. Across the first five observed one-minute close boundaries, received messages
rose from 30,528 to 67,152 and completed shadow evaluations rose from 1,154 to 4,274. One sample caught
148 live scheduler items during a close-boundary burst; the next sample had drained live, durable, and
terminal-recovery pending work to zero. All five retained zero reconnects, sequence gaps, parse failures,
evaluation failures, timeouts, overflows, or terminal acknowledgement failures. The scheduler's
process-lifetime peak was 698 of the fixed 5,000 pending-work ceiling (13.96%). Route occupancy was 4,351
of the separate 5,000-route ceiling (87.02%), so the existing capacity alert remains valid; neither ceiling
nor the shared 20-request/minute and repair-owner 10-request/minute Coinbase REST budgets were changed.
The pre-release durable journal backlog was absent after restart and neither durable nor recovery work grew
during the sampled boundaries; the duplicate-evaluation guarantee remains covered by the committed-state
replay regressions.

This is a new fail-closed evidence generation, not Phase 3 acceptance. Required history warming moved from
1,774 to 1,765 series during those samples, so the evidence clock correctly remained at zero closes and
zero parity comparisons. Pre-existing bounded checkpoint timeouts and sparse repair retries remained
visible; closed candles stay available in memory, repairs back off, and no active repair-SLA breach was
recorded. The automated acceptance checker remains false until history, volume, breadth, parity, recovery,
and resource gates all pass. Do not enable the paper candidate from this early observation.

**REST candle-identity correction (2026-07-17):** the post-deploy log audit found 66 REST pair-processing
failures on `v3.38.0` with `execution decision candle start is invalid`, plus 1,284 identical failures before
the release on `v3.37.0`. The affected cycles included `RSI OVERSOLD (USD)`, `RSI RUNNING (USD)`, and
`MACD (USD)`, so this was a pre-existing opportunity-miss defect rather than a streaming execution failure.
The REST synthetic-timeframe cache grouped base candles by list position instead of exchange bucket; a
history beginning one or two minutes into a three-minute bucket therefore produced an invalid decision
start. Coinbase can also include a currently forming native candle, which the strict close-event identity
correctly rejected but REST polling had not removed. The patch aligns native request ends, discards Coinbase's
inclusive forming boundary, and uses the existing time-bucket-aware aggregate helper with partial groups
excluded. Synthetic requests obtain at most `factor - 1` extra base rows within the same API call and retain
the largest truthful closed lookback supported by Coinbase's 300-base-candle response limit (`3m=99`,
`10m=149`, and `4h=74`). Requirement discovery and cache metadata share those derived limits, so a larger
configured warmup never treats a deficient response as complete or repeatedly refetches it. REST polling
and direct buy webhooks defensively select the newest
aligned, fully closed candle for deterministic order identity, while stream close events remain strict.
Configured conditions, exact-account identity, fair slicing, and Coinbase request counts remain unchanged;
REST analysis and comparison now use the same closed inputs as stream evaluation. The focused monitor,
webhook, fence, requirements, and gap-repair suites pass 148 tests. The `v3.38.0` observation above is diagnostic only; production
acceptance must restart after this correction is tagged and deployed as `v3.38.1`.
The finalized repository-wide validation passes 9,093 backend tests with 60 skips, full Python lint,
TypeScript type checking, symbol-registry verification, architecture JSON validation, and the clean
328-test regression audit.

**Global rollback control (2026-07-17):** a dedicated ownership rollback service now scans only the
versioned `zenith:market-stream:ownership` namespace under a hard 25,000-record bound, reconstructs and
validates every exact account/category-owner/bot/product/timeframe scope against both its Redis key and
stored payload, and preflights the complete set before mutation. It refuses any live route lease or entry
attempt and uses the existing token-fenced Lua handback for each stream-owned record; an interrupted partial
run is idempotently resumable while trading stays stopped. Same-user second-account and different-user
real-Redis coverage proves every scope returns independently to REST and unrelated Redis data is untouched.
The operator CLI additionally refuses mutation unless combined and split trader units are both inactive and
the `zenith:trading-leader` lease is absent. `deployment/rollback-stream-execution.sh --yes` backs up the
environment, stops the detected trading unit, performs handback before atomically disabling all stream flags,
supports combined and split topology, and starts the prior unit only after success. It never deletes or
bypasses the trading-leader key. Topology is recoverable from one enabled-but-stopped unit after a failed or
interrupted attempt, while conflicting combined/split active or enabled states fail closed. Any failed start,
health probe, ownership inspection, or zero-owner assertion explicitly stops the unit again. Sixteen focused
tests, Python lint, shell syntax, and symbol-registry validation pass. This closes the missing operational
mechanism, not the operational rehearsal gate; the command must
still be exercised during the quantitative paper canary before Phase 7 is credited.
The finalized repository-wide release validation passes 9,109 backend tests with 60 skips, full Python lint,
TypeScript type checking, architecture JSON validation, and a clean 138-test regression audit.

**`v3.38.1` acceptance restart (2026-07-17):** tagged production restarted at 11:23 UTC with 307/307
confirmed subscriptions, zero reconnects, sequence gaps, parse failures, evaluation failures, timeouts,
overflows, terminal acknowledgement failures, or REST candle-identity errors. The fresh schema-v3 tracker
correctly held evidence at zero while required history warmed from 1,464 to 1,412 of 2,101 series by 11:42
UTC under the unchanged ten repair requests/minute allocation. No active or cumulative repair-SLA breach
was present. This proves broad bounded convergence but does not credit readiness, volume, parity, recovery,
resource review, or canary gates.

The same uninterrupted `v3.38.1` process then passed the complete 900-second combined-topology resource
assessment from 11:29-11:44 UTC: 44.06% aggregate service CPU, 556,294,144-byte service memory peak,
3,712,334-byte stream Redis peak, 61,027 bytes/second WebSocket ingress, 0.112-second maximum API latency,
30/30 healthy API probes, stable topology/counters/wall clock, and zero restarts, trading-leader losses, or
OOM events. Every automated resource check passed against the documented limits. This is sufficient for the
resource-budget review flag once the same acceptance generation reaches history readiness; it does not waive
any history, six-hour, volume, breadth, parity, decision-comparison, or recovery requirement.

**`v3.38.2` uninterrupted acceptance observation (2026-07-17 12:29 UTC):** the operator-only rollback
tooling was deployed without restarting the `v3.38.1` backend process, preserving its 11:23 UTC evidence
generation. Required-history warming continued from 1,356 at 12:01 UTC through 1,287, 1,283, 1,250, and
1,248 of 2,101 series during a bounded sample ending at 12:29 UTC. Production retained 307/307 subscription
coverage across six connected shards, zero service restarts, zero reconnects, zero sequence gaps, and zero
Coinbase throttling events. Eight checkpoint-write timeouts occurred in two isolated four-series bursts at
11:26 and 12:18 UTC, with two bot-telemetry publication timeouts in the latter burst; all were fail-soft and
subsequent writes recovered without a restart. No checkpoint or telemetry timeout recurred after 12:18 UTC,
and Redis reported no evictions, rejected connections, blocked clients, or persistence work in progress.
This is convergence and resilience evidence only; it does not credit history readiness or any post-readiness
volume, parity, recovery, or canary gate.

**`v3.38.4` heavy-warmup resource and convergence observation (2026-07-17 13:49 UTC):** dormant
operator tooling releases preserved the uninterrupted `v3.38.1` backend PID and 11:23 UTC start. Production
retained 304/304 subscription coverage, all six connected shards, fresh heartbeat/message flow, zero reconnects,
sequence gaps, parse failures, service restarts, or stream-owned routes. Every one-minute history was ready;
the remaining higher-timeframe warmup decreased from 888 to 813 series during the bounded observation and
continued to use the unchanged ten repair requests/minute owner allocation. Because the acceptance contract
starts only after every required timeframe is ready, audited closes and parity comparisons correctly remained
zero and the paper preflight failed closed without changing the environment or process.

The paired 900-second combined-topology resource sample from 13:33-13:48 UTC passed every automated check
under simultaneous stream warming and normal REST monitor load: 62.88% aggregate service CPU,
1,129,332,736-byte service memory peak, 3,609,217-byte stream Redis peak, 132,288 bytes/second WebSocket
ingress, 0.303-second maximum API latency, 30/30 healthy probes, stable topology/counters/wall clock, and zero
restarts, leader losses, or OOM events. This independently reconfirms the resource-budget review flag. It does
not credit history readiness, the post-ready evidence window, parity, recovery, or canary gates.

**Sparse-history acceptance correction (2026-07-15):** a live read-only inspection found the
acceptance generation resetting every health publication because 690 required histories remained
WARMING. Five direct one-minute requirements (`FLOKI-USD`, `FLOW-USD`, `FLUID-USD`, `FOX-USD`, and
`GFI-USD`) each required 200 candles, while Coinbase returned only 8-55 trade-bearing rows in the
authoritative 200-minute windows. The normal REST monitor already fills internal no-trade intervals
before indicator evaluation, but direct stream backfill retained only Coinbase's sparse rows and
therefore could never reach lookback. Stream repair now spends unused capacity in each conservative
300-bucket page on earlier history, uses the last real pre-window close to causally fill the leading
edge, and fills later quiet buckets from the prior close. It never backfills earlier buckets from a
future candle. Exact parity requests and bucket-specific gap proof keep their original exact windows.
Synthetic metadata survives the typed stream model so otherwise-identical REST and stream inputs hash
identically. Aggregation into Coinbase-native target timeframes suppresses internal source-bucket
provenance that Coinbase's direct target candles cannot provide; same-timeframe repair and synthetic
target timeframes retain it. Live hierarchical rollups use the latest retained pre-window close and defer rather than
inventing a leading price when none exists. Redis checkpoint v2 retains synthetic flag/count provenance
across restarts while loading legacy v1 checkpoints with safe defaults. A 2026-07-16 live public-data
sample confirmed all five blocked pairs had a real seed in
the spare 100-minute region. Exact page multiples predeclare and permit the additional seed page. The
20-request/minute shared ceiling and 10-request/minute repair allocation remain unchanged; missing
seeds, empty responses, and malformed data fail closed. Production remains on `v3.36.5`, so the
acceptance window must restart after this correction is tagged and deployed.

REST comparison and stream execution use the same fastest-closed-candle constructor for
`ExecutionDecision`. Stream close events retain strict latest-candle validation; REST polling may carry a
trailing forming candle and explicitly walks backward to the newest closed candle. Missing, unsupported,
misaligned, or entirely open candle series fail closed, and identical exact-account work coordinates
produce the same stable exchange UUID.

Phase 4 now also has an unwired Redis state foundation for shadow evaluation. It keeps one
route hash plus one expiry index per exact `account_id`, caps each account at 5,000 routes,
uses Redis server time for 30-second fencing leases, resumes an ambiguous claim retry only
with the same stable token while renewing that token's full lease, and reports the remaining
lease when another token owns the route. Compact monotonic watermarks survive the 48-hour result-payload TTL;
both account keys expire after the longest retained route, with 60 days covering two
`ONE_MONTH` intervals. The keys share an account hash tag for Redis Cluster compatibility.
Real-Redis tests cover token fencing, account isolation, capacity, watermark retention,
malformed state, and inactive-key expiry. This state is not scheduler- or supervisor-wired,
and Phase 4 must define and enforce a global route/Redis-memory ceiling before any fan-out.

The next Phase 4 slice adds immutable as-of snapshots and an unwired scheduler without
changing production behavior. A snapshot is captured under the candle pipeline mutation
lock, excludes every candle beyond its close boundary, uses the requesting bot's own
lookbacks instead of the largest global lookback, and caps each snapshot at 2,000 candle
references. Sparse Coinbase histories remain valid when no explicit transport gap exists;
unhealthy, short, or latest-bucket-missing series fail closed.

The scheduler uses four long-lived workers by default rather than one task per bot/pair,
deterministically shards exact `(account_id, bot_id, product, fastest_timeframe)` routes for
FIFO processing, and caps configured routes, global pending work, and per-account pending
work. It returns exact deferred items when capacity is reached, prevents a newer close from
overtaking the oldest deferred close on a route, and returns queued plus in-flight items on
shutdown for explicit replay. Stable claim tokens make a lost Redis response retryable;
separate Redis and analysis timeouts reserve every lost-reply claim retry, retry delay, and
commit margin inside the injected state store's actual lease. Scheduler start/stop is
serialized, and stale reconciled subscriptions are checked both before and after the awaited
claim. This component remains deliberately
unwired: it does not reload bots, apply entry/exit/category filters, call strategies, emit
decision logs, place orders, add Coinbase REST traffic, or reduce REST monitor breadth.
The supervisor now reloads bot requirements from the database every 60 seconds and also wakes
immediately after relevant outer database commits through one tenant-free Redis pub/sub signal.
The publisher covers bot, normalized bot-product, account, exact-account position, category-policy,
blacklist, and bulk ORM mutations; rollback emits nothing, and pub/sub failure falls back to the
periodic authoritative reload. Web/trader/combined roles install the publisher when streaming is
enabled, while only the fenced trading leader owns reconciliation.

The same supervisor exact-replaces pipeline/store/builder/acceptance membership and sends paced
subscribe or unsubscribe socket deltas without reconnecting healthy shards. Stopped bots remain present only for exact `(bot_id, account_id)` open
positions, stale in-flight repair results are discarded, and remove/re-add resets parity fail-closed.
Reconciliation caps routes/derived series at 5,000, rejects reconnect plans over five seconds before
mutation, stages acknowledgement accounting before delta sends, and commits the immutable index only
after retryable parity/observation/acceptance safety steps succeed. An empty startup index stays alive
for later bot discovery.

Product membership refreshes hourly through the existing cached public product list with no cache
bypass. Public and authenticated lists use distinct cache keys, and the public path is single-flight,
so the leader adds at most one public list request per cache expiry and never spends the candle
repair/parity budget. Status messages update a timestamped fail-closed desired-state overlay immediately,
then wake a contained background worker; failures retry without blocking ingestion or disconnecting a
healthy shard. Cached list refreshes preserve newer offline state. A transiently disabled product keeps
its existing bounded full socket subscription so a newer online status can restore it, while its trades
are filtered before the pipeline; once the public universe confirms removal, it is unsubscribed and
leaves shard reconnect plans and health denominators.

Before activation, Phase 4 still requires the remaining read-only authoritative decision gates,
global usage telemetry and load evidence, decision comparison, supervisor lifecycle wiring,
and cancellation proof for the exact account/user-scoped handler.
The supervisor must durably own every deferred/shutdown replay item and retry the oldest
route close before accepting newer publications; returned work is intentionally not persisted
inside this isolated scheduler foundation.

The next Phase 4 slice now has that handler foundation, still deliberately unwired. It
reloads `Bot` through the exact queued `bot_id + account_id + category_user_id`, accepts
only active CEX accounts that are Coinbase or marked paper, loads open positions through exact
`bot_id + account_id + product_id`, and uses a detached projection under an unconditional
rollback. New-entry routes reapply current bot activity, configured-product, cache-only listed,
stable, category-owner, and candle-requirement policy; exact-account open positions keep
exit/DCA analysis available for stopped or newly excluded bots. AI/fear-greed and live
spread configurations are explicitly suppressed, and a missing listed-product cache fails
closed, so the adapter cannot add Coinbase or external-provider calls. It invokes only the
existing strategy analysis method and cannot
reach diagnostic logging, trading-engine preflight, order execution, monitor cursors, or
timeout carry-forward state.

Each evaluated result may carry at most 4 KiB of finite JSON prior-indicator state. The
state is stored in a separately retained field inside the existing exact-account route by
the same token-fenced Lua
commit as its monotonic candle watermark, then restored after the next claim under the
scheduler's bounded Redis timeout. Suppressed/short-lived result payloads do not erase it,
and route retention covers the next supported monthly close. Exact
`account + bot + category-user + product + timeframe` identity is revalidated on read. Shadow
state overrides the detached position's older indicator snapshot, while the first shadow
evaluation may still seed from authoritative position state. Real-Redis tests prove the
state survives a store/process restart; same-user second-account, different-user, and
shared-manager RBAC tests prove it does not cross tenant/account/category boundaries.

The adapter records raw `base_order`, `safety_order`, and `take_profit` strategy flags but
keeps `action=hold`; it does not claim those flags are executable buy/sell decisions before
direction, phase applicability, capacity, cooldown, budget, and rebalancer gates exist.
More than one open position for the same exact route is suppressed. A frozen position
configuration contributes its own exact-account timeframe/lookback requirements to the
standing subscription, while current bot requirements apply only to new-entry pairs. The
adapter revalidates coverage at evaluation time and explicitly suppresses stale/incomplete
work rather than analyzing a position with the current bot's incompatible history.

The authoritative handler now applies exact-account capacity, deal-cooldown, and current rebalancer
suppression before new-entry analysis. Raw strategy flags remain non-executable because budget,
direction, and final order preflight stay in the existing trading engine until Phase 5. The comparison
and restart requirements are closed by the dated proof summary below; production evidence is pending.

The durable Phase 4 runtime slice is now wired behind the independent, default-off
`STREAM_SHADOW_EVALUATION_ENABLED` flag. Lifecycle creates one read-only evaluator,
account-scoped state store, durable work journal, and fixed-worker coordinator only when
shadow ingestion is also enabled. The supervisor starts evaluation after checkpoint restore,
bounded REST warm-up, and subscription reconciliation; it updates coordinator membership at
the same commit point as its immutable subscription index and captures every published
fastest-timeframe close without changing REST monitor or execution ownership.

Before scheduler admission, compact route metadata is atomically reserved in one Redis Lua
call per account per published batch. The payload contains exact account, bot, category owner,
product, timeframe, close start, and a canonical configuration fingerprint, but no candles,
credentials, balances, or strategy configuration. Per-account journal capacity is 2,000 and
the coordinator rejects startup above 5,000 total pending items. Completed, deduplicated, and
stale work is compare-before-delete acknowledged; failures and shutdown work remain durable.
Restart reconstructs immutable snapshots at the original close boundary from the warmed shared
pipeline, rejects changed scope/config fingerprints, and retries the oldest close per route
before admitting newer journaled closes. Same-user second-account and different-user Redis
integration tests prove account-key isolation, while failure/restart tests prove no endless
newer-close replay or lost acknowledgement. Capture failures are contained and counted without
forcing a Coinbase reconnect or adding any Coinbase REST request.

The health publisher now samples the coordinator and durable journal before activation. It
reports aggregate route and in-memory pending usage against their hard 5,000-item ceilings,
durable pending/account counts, Redis bytes, and scheduler completion, deduplication, failure,
timeout, overflow, and stale counters. Journal sampling fails closed before more than 5,000
account hashes and uses one bounded non-transactional pipeline; no account or bot identifiers
enter the health payload. Route or backlog use at 80% emits a capacity alert, while evaluation
failures and unavailable journal telemetry have distinct alerts. Sampling errors are contained
inside the health loop and cannot reconnect Coinbase, stop candle ingestion, or add REST calls.
The account-count/byte scan is cached for 60 seconds while in-memory counters remain live, and
each refresh has a two-second timeout so base stream health cannot expire behind Redis latency.

REST and stream analysis now emit one canonical observation only for supported, fully local
indicator evaluations. REST captures config, prior indicators, exact position/trade context,
canonical closed candle tails, and raw strategy output immediately after analysis and before
the monitor cache or execution path mutates; the stream side emits the same fingerprints only
after its fenced route result commits. Both use the shared authoritative candle-lookback
builder; oversized REST responses are excluded until analysis itself consumes the same bounded
tail. Live-spread, external-indicator, max-hold, pre-analyzed, and ambiguous multi-position routes remain visibly
not comparable instead of producing false parity.

One bounded nonblocking REST queue keeps Redis latency off trading and caps queued plus in-flight
work per account so one tenant cannot monopolize evidence admission. The account-hash-tagged Redis
store accepts only routes in the current immutable stream index, assigns two slots per active route
up to 2,000/account, and coalesces each route/source to its newest unmatched close. Delayed REST fair
slices therefore compare the current close instead of wedging behind fast stream publications.
Atomic Lua finalization uses Redis time, classifies input, config, prior, position, and decision
differences, and increments per-account counters once. Removed/unsupported routes receive zero new
capacity. Coordinator health caches scoped sampling for 60 seconds and exposes aggregate capacity,
rejection, non-comparable, and failure counters without account/product identifiers.

**Decision-comparison closure (2026-07-14):**

- retention requirements and phase-applicable evaluation requirements are distinct; both REST and
  stream use the same phase builder and an end-to-end test proves identical route/input fingerprints;
- exact analyzed history length and current price are fingerprinted with config, prior, position/trade,
  and raw decision state;
- post-commit observer failure remains journaled, reloads the committed result after restart, and
  replays before a queued newer close without rerunning strategy;
- one account-slot Lua operation makes concurrent finalization idempotent, while latest-source
  coalescing prevents fair-slice starvation under the bounded route allocation;
- recorder admission is exact-route/account scoped, per-account admission-capped, detached before a five-second
  shutdown drain, and cleaned on constructor, exception, or false-start paths;
- exact-account position/cooldown predicates and pre-commit subscription revalidation have same-user
  second-account and different-user regression coverage.

Phase 4 remains globally unchecked until the evidence-sufficient production shadow run proves the
volume, breadth, decision-comparison, recovery, and resource gates. Per the 2026-07-14 operator
decision, acceptance is data-driven: no arbitrary seven-day wait is required, but the documented
six-hour minimum plus close/sample diversity and forced edge cases remain mandatory.

Startup restores every required timeframe checkpoint, performs one globally bounded REST
repair, then subscribes only required public products. Runtime creates immutable UTC 1m
candles and recursively derives complete higher intervals through the existing aggregation
formula; long weekly/monthly horizons use bounded 1d intermediates instead of unbounded 1m
history. REST application is serialized with stream publication and protected by a
pre-fetch tail fence, so a delayed repair cannot overwrite a candle published while the
request was in flight. Reconnect/startup partial buckets are quarantined and only mark the
series whose close was genuinely missed. Late events conservatively degrade every dependent
series for authoritative repair.

One supervisor-owned coordinator caps each repair run at its reserved 10 requests with
concurrency two, rotates deferred series, retries errors or incomplete depth with
exponential per-series backoff, and also backs off successful but unchanged thin-market
responses. Repair-loop failures cannot terminate WebSocket ingestion. Compact Redis
checkpoints remain bounded and contain no account state. The stream is still disabled by
default and shadow-only: no strategy evaluation, signals, orders, extra normal-monitor
REST traffic, or fair-slice reduction exists yet. Standing requirements are intentionally
loaded once at startup in Phase 2; Phase 4 must implement incremental updates plus periodic
DB reconciliation before the stream evaluator can own decisions.

Phase 3 code now queues only the latest closed candle for each public product/timeframe,
preserves stable round-robin order, and spends at most `STREAM_PARITY_SAMPLE_SIZE` public
REST requests per UTC minute (20 by default), subject to the stricter shared 20/minute
repair-plus-parity budget. The shared budget reserves 10 requests/minute for repair and 10
for parity by default, releases its lock while an owner waits, and spaces background
requests by at least one second so neither background owner can starve the other and normal
monitor calls retain the public request lane. Sampling waits five seconds after close; a
missing REST candle through 30 seconds is classified as publication lag and retried, while
a later absence is a parity failure. Three consecutive missing/divergent references
quarantine the public series in the authoritative CandleStore health overlay and three
consecutive matches recover it without clearing unrelated gap/stale state. New or
restored-unproven series remain fail-closed until those three matches. Parity quarantine is
independent from Phase 2 gap repair, so it cannot create a REST repair loop. Validated and
explicitly quarantined states restore from Redis across restart. Comparable totals and validation
restore only when the schema, timestamps, and exact retained requirement generation match the
acceptance window; requirement changes and continuity resets clear the evidence cohort. Missing,
expired, future-dated, or malformed snapshots retain the startup fail-closed state. Compact rolling metrics are
capped at 5,000 series and publish to Redis once per minute from a dedicated publisher, so
slow budgeted REST comparisons cannot let the telemetry key expire. Protected-capacity exhaustion
fails closed, retains untracked samples for retry, and safely evicts recovered series when
capacity becomes available instead of latching permanently. The entire parity task is
exception-contained. The production evidence gate is not complete, so Phase 3 remains unchecked
and no stream evaluator/canary may be enabled.

Phase 3 acceptance evidence now publishes to `zenith:market-stream:acceptance` with a
15-day TTL and restores only when the exact configured series set matches and the prior
observation is no more than 120 seconds old. This restart-only bound accommodates the measured
fenced production startup path; live observations retain a separate 30-second continuity-gap
limit. An older restart snapshot, requirement-set change, missing key, or malformed snapshot
starts a new evidence window. Every configured
one-minute trade-bearing bucket contributes one expected close; quiet Coinbase intervals
and partial startup buckets are excluded because both REST and WebSocket candle histories
legitimately omit no-trade intervals. Subscription acknowledgements, heartbeats, sequence
checks, and bounded REST parity independently guard transport completeness. Emitted closes
count as on-time only at `<= 2s`; the 1.5-second default lateness window and 100 ms fallback
close sweep preserve a bounded publication margin. WARMING transitions block and reset the evidence window through a separate
100%-history-readiness gate, while only explicit sequence/reconnect/late-trade GAP
requirements track the documented 300-second repair SLA. Any
over-SLA incident remains a failed gate for the rest of that evidence window even after
the series heals; active and cumulative breach counts remain distinct. Snapshots publish
at least every 20 seconds under the five-second maximum health-loop interval so the
120-second restart freshness check has ample checkpoint headroom. State is bounded at 5,000 series
and 25,000 pending publications; overflow is visible and conservatively becomes missing
availability. Version-four snapshots persist the complete warming set and exact-cohort recovery
proofs separately from quantitative evidence. A fresh exact-series restore discards pre-restart
close, latency, volume, and breadth samples and arms a restart challenge. Warm-up retains that
challenge without advancing evidence; the ready transition starts a new evidence window and arms
the first new live trade-bearing bucket as the boundary probe. Only that streamed post-ready candle
can credit restart recovery; REST repair, checkpoints, and unrelated candles cannot. Reconnect recovery requires a previously live shard in the same
evidence generation, a valid post-reconnect envelope, full confirmed coverage, and no remaining
GAP/WARMING requirement on that shard. Series-membership changes, stale snapshots, and observation gaps
erase recovery proofs rather than carrying them into a different cohort.
Bucket-specific ordinary startup/reconnect gaps clear only when a valid authoritative REST
response covers every affected bucket; a covered absent bucket proves a legitimate no-trade
minute, while an unrelated sparse window cannot clear it. Late-trade gaps require the affected
bucket to be present and its OHLCV to change from the pre-gap candle, ignoring REST's unavailable
trade-count metadata, so an eventually consistent but still-stale response remains fail-closed
and eligible for bounded retry. Sparse one-minute histories reuse
the authoritative candle-gap filler before higher-timeframe aggregation so legitimate
no-trade minutes do not prevent rollup publication. Shard heartbeats trigger quiet-edge rollup
sweeps; high-frequency trade envelopes evaluate only their newly closed candidates, avoiding
an inbound-rate-multiplied full-product scan. Coinbase `market_trades` snapshot/update metadata
is preserved per trade: bounded snapshot records seed trade-ID deduplication only and never
construct incomplete candles, while live update records remain the sole streaming OHLCV input.
REST repair stays authoritative for startup/reconnect buckets, and true late updates remain
fail-closed. The acceptance checker separately
requires recent WebSocket trade progress and a recent completed parity comparison, preventing
fresh periodic telemetry from masking a stalled ingestion or comparison loop. Future-dated
restored progress timestamps are rejected fail-closed.

**Production shadow note (2026-07-13):** `v3.35.0` passed the full 900-second Lightsail
resource gate (37.84% CPU, 667,865,088-byte service memory peak, 317,304-byte stream Redis
peak, 57,626 bytes/second WebSocket ingress, 0.093-second maximum API latency, and zero API
failures, restarts, leader loss, or OOM events). The same run exposed invalid acceptance
assumptions: sparse no-trade intervals produced false missing closes and 1,977 false
post-SLA gaps, while parity telemetry expired behind comparison work. The corrective stage
above keeps the shared repair/parity cap unchanged. The prior evidence is invalid; start a
fresh then-current schema-v3 evidence window only after the corrective release reports fresh parity,
`history_ready_100=true`, and no explicit repair-SLA breach.

**Evaluator-enabled production note (2026-07-14):** `v3.36.2` passed a fresh 900-second
combined-topology Lightsail resource gate with shadow ingestion and evaluation enabled:
43.60% CPU, 674,177,024-byte service memory peak, 2,304,746-byte stream Redis peak,
66,917 bytes/second WebSocket ingress, 0.416-second maximum API latency, 30/30 healthy API
probes, and zero restarts, trading-leader losses, or OOM events. All 272 intended products
were confirmed across six connected shards with no reconnect or sequence gap. The
evaluator replayed 646 previously failed cold routes and subsequently processed more than
10,000 cold-history routes with zero failures, timeouts, overflows, capture failures, or
health alerts; these are non-comparable suppressions and do not count toward the strategy
decision gate. At the post-sample check, 1,325 retained series were still warming and 408
were degraded, so `history_ready_100`, candle/parity progress, evidence duration/volume,
recovery, and decision-comparison gates correctly remained false. Keep the shared
20-request/minute REST ceiling unchanged and allow the production data to warm; do not
credit or manually override this incomplete evidence window.

Subscription coverage is not credited when the client merely sends a request. A product
is confirmed only when Coinbase's `subscriptions` control envelope acknowledges it under
`market_trades`, or when a valid `market_trades` event provides equivalent evidence on the
requested shard. Coinbase sequence numbers are connection-global in observed public
traffic, including `subscriptions` control messages, so every valid envelope advances one
per-shard high-water mark. A forward gap conservatively marks every configured timeframe
for every requested product on that shard as GAP and enters bounded repair; reconnect
clears only the old connection's sequence high-water mark. Health also exposes
requested/confirmed coverage,
raw bytes, sequence gaps, out-of-order messages, heartbeats, reconnects, and shards. The
protocol parser accepts Coinbase's documented Go-style heartbeat `current_time` while
keeping envelope/trade/ticker/status timestamps strict ISO timestamps.

After a tagged Phases 0-3 release is deployed and shadow ingestion is enabled, inspect the
machine-readable gate without changing runtime state:

```bash
ssh fedora.local 'distrobox enter zenith-box -- bash -lc "cd /home/louis/ZenithGrid/backend && \
  set -a && source .env.banmonitor && set +a && \
  venv/bin/python3 ../scripts/check_stream_acceptance.py --json"'
```

After separately reviewing CPU, RSS, socket bandwidth, and Redis usage against the agreed
Fedora budgets, rerun with `--resource-budget-reviewed`. The command exits nonzero until
all automated gates and that explicit review pass. The first `v3.35.0` production window
was invalidated by the shadow findings recorded above and must not be credited toward the
evidence gate.

**History-checkpoint correction (2026-07-28):** the v3.39.47 production window showed
warm-up regressing (2,359 → 2,416 WARMING series between hours 3 and 5.4) because the
single-candle Redis checkpoint preserves only close-boundary continuity: every restart
discarded each series' warmed lookback history and re-fetched it through the shared
20-request/minute REST budget, competing with gap proofs — a 30+ hour warm-up per deploy
for the alias-heavy cohort. The correction adds a bounded per-series history list
(`zenith:market-stream:candle-history:<product>:<timeframe>`) appended on the existing
batched non-transactional checkpoint pipeline (RPUSH + LTRIM to the store capacity +
refreshed expiry) and re-installed at startup restore. Restore is fail-closed: any
malformed entry discards the whole list, duplicate starts keep the last write, and only
the longest contiguous timeframe-aligned suffix is installed, capped to the series
capacity — holes degrade into ordinary restart-gap repair rather than being papered
over. The single-candle checkpoint remains authoritative at its own start and the
restart-quarantine, source-close-watermark fencing, and repair-proof machinery are
unchanged; restored history only moves the series' tail earlier. REST ceilings,
concurrency, and request counts are unchanged. The first deploy carrying this change
still re-warms cold (no lists exist yet); lists fill from live closes thereafter, so
subsequent restarts restore warmed history and re-prove only the downtime gap.

**Evidence-cohort correction (2026-07-28):** the v3.39.48 production window still could not
complete: the requirement cohort (positions opening/closing, category/delist/status changes)
shifted every few minutes under real trading, and the v4 tracker reset ALL quantitative
evidence — window age, sample counts, on-time/availability tallies, the repair-SLA latch, the
shared parity/decision evidence generation — on every single change. 18 resets landed in three
hours; the acceptance window was structurally uncompletable under any realistic trading
activity, independent of warm-up speed. `StreamAcceptanceTracker` moves to schema v5:
`retain_series()` adopts a changed cohort in place — surviving series keep every accumulated
sample and proof, departed series' gap/breach/warming state is pruned, added one-minute
products seed at the next full bucket so they cannot contribute false missing closes — and the
window/parity/decision evidence generation is untouched. A real warming or restart-challenge
transition now *pauses* evidence accrual (`evidence_accrued_seconds`/`evidence_accruing`
replace the raw wall-clock `evidence_window` gate) instead of resetting the window; the
pre-first-observation span is discarded as unproven, not credited. The repair-SLA breach latch
(`no_gap_over_repair_sla`) is scoped to current cohort membership via a tracked breached-series
set, so a departed series cannot hold the gate down forever. `CoinbaseStreamSupervisor` now
calls `retain_series()` on requirement-index reconciliation and detects a *genuine* discontinuity
in `_publish_health` by comparing `window_started_at` before/after `observe()`, rather than
inferring one from any warming blip — only an actual window-generation change still resets the
shared parity evidence generation and clears pending reconnect-recovery bookkeeping. Restart
restore (`restore_snapshot`) tolerates cohort drift the same way: an overlapping snapshot
retains its surviving series' proofs; only a fully disjoint cohort is incompatible and starts
clean. This does not change transport, repair, or execution-ownership behavior — REST ceilings,
concurrency, decision idempotency, and the fail-closed entry gates are unchanged. Acceptance
evidence must restart under this schema (v4 snapshots are incompatible and start clean); the
window should now survive ordinary requirement churn and only reset on a genuine transport
discontinuity. `assess_acceptance` and its private gate-assessment helpers moved to the new
`app/market_stream/acceptance_gate.py` module (import site only — logic unchanged) to keep
`acceptance.py` under the repo's file-size ratchet after the schema-v5 additions.

**v3.39.49 deployed (2026-07-29 03:47 UTC):** both split processes confirmed `version=v3.39.49`
immediately after restart; `acceptance_schema_v5=true` and `parity_evidence_generation=true`
observed in the first post-restart snapshot. This restart still starts a fresh evidence window
(unavoidable — it is the deploy itself) and re-warms the full cohort cold, since the v3.39.48
history-checkpoint lists only began filling after that release went live and this is the first
restart since. All remaining unmet Phase 3 gates at this point are exclusively warm-up-dependent
(`history_ready_100`, `sample_volume`, `availability_99_9`, `on_time_99_9`, parity/decision
volume); every transport flag (`no_coinbase_throttling`, `no_gap_over_repair_sla`,
`all_shards_connected`, `subscription_coverage_100`, `subscription_redundancy_100`) is healthy
immediately. The real test of both fixes together — whether a routine restart from here forward
resumes warm and whether the evidence window survives the requirement churn of live trading
without resetting — starts now. Production is being watched continuously; the acceptance
window's progress determines the next PRP action (resource-budget review and paper-canary
activation once all automated gates pass), not further code changes.

**Cold-warm rate observation (2026-07-29, ~3.75h post-restart):** `warming_series_count` fell
from a peak of 2,137 to 1,825 — roughly 90 series/hour, not the faster pace briefly seen in the
first post-restart minutes. Traced the cause: the acceptance tracker's `repaired_gap_count`
counts only forced *gap* repairs and is independent of *warming* clearance, which requires
fetching each series' full required lookback (e.g. many weeks of 4h/1d history for a series with
none saved yet). Per the already-shipped priority rule ("prioritize live gap repair ahead of
restart recovery and warming"), any ongoing trickle of ordinary live gaps continues to take
budget priority over general warming backfill, so `repaired_gap_count` keeps climbing while the
aggregate warming count plateaus for a while. At the observed net rate this specific cold
re-warm could take on the order of a day, not hours — this is the one-time cost of this being
the first restart since the history-checkpoint fix shipped (the lists had only ~4-5 hours to
fill before this restart tested them), not a defect in either fix. Restart-recovery gap count
continues falling steadily throughout, and no single series repeats a repair failure — no
regression signal, just a slower-than-hoped one-time bill.

**Extended observation (2026-07-29, ~9.3h post-restart):** ruled out a scheduling-fairness bug
by comparing the per-timeframe warming breakdown across two samples 17 minutes apart — every
timeframe (including `ONE_DAY`, a native single-page Coinbase granularity with zero observed
repair errors) shrank by roughly the same small amount, confirming uniform round-robin
selection rather than starvation of any particular timeframe. At the observed net rate
(~9-32 series/hour, itself noisy due to periodic shard reconnects transiently re-warming a
shard's products), fully clearing this specific cold cohort could take multiple days, not
hours. This is a direct, expected consequence of the fixed 15-request/minute shared REST
ceiling divided across ~2,245 total series with live-gap repair prioritized ahead of general
warming (both pre-existing, deliberate design choices this PRP's history repeatedly declined to
relax) — not a defect in the two fixes shipped today. No code change is warranted; this is a
patience problem, not a bug, and the ceiling must not be raised to accelerate it per the
established repair-budget-safety rule.

### Phase 0 - Contracts, fixtures, and feature flags

**Create**

- `backend/app/market_stream/__init__.py`
- `backend/app/market_stream/models.py`
- `backend/app/market_stream/config.py`
- `backend/tests/market_stream/fixtures/*.json`
- `backend/tests/market_stream/test_models.py`
- `backend/tests/market_stream/test_config.py`

Define typed internal records:

```python
@dataclass(frozen=True)
class TradeEvent:
    product_id: str
    trade_id: str
    price: Decimal
    size: Decimal
    side: str
    event_time: datetime
    sequence_num: int | None

@dataclass(frozen=True)
class TickerEvent:
    product_id: str
    price: Decimal
    best_bid: Decimal | None
    best_ask: Decimal | None
    event_time: datetime

@dataclass(frozen=True)
class ClosedCandle:
    product_id: str
    timeframe: str
    start: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    trade_count: int
```

Use `Decimal` while ingesting/aggregating. Convert only at the existing strategy
boundary if current indicator code requires floats.

Add settings validation. `STREAM_MARKET_DATA_ENABLED` must not imply execution unless
shadow mode is explicitly disabled, `STREAM_EXECUTION_ENABLED` is explicitly true, and
the exact account/bot/category-user canary route allowlist is non-empty.

Fixtures must cover snapshot/update messages, multiple trades per update, unknown
message types, malformed numerics, out-of-order trades, duplicate trade IDs, missing
bid/ask, and product status changes.

### Phase 1 - WebSocket supervisor in shadow mode

**Create**

- `backend/app/market_stream/coinbase_protocol.py`
- `backend/app/market_stream/connection.py`
- `backend/app/market_stream/supervisor.py`
- `backend/app/market_stream/health.py`
- corresponding tests under `backend/tests/market_stream/`

Responsibilities:

1. Load the public eligible Coinbase product universe without account credentials.
2. Deterministically assign products to shards.
3. Connect to the official Advanced Trade market-data endpoint.
4. Within five seconds, subscribe each shard to heartbeats, then chunked
   `market_trades`, `ticker`, and `status` subscriptions.
5. Parse snapshot/update events into typed internal records.
6. Track last message time, last heartbeat, reconnect count, parse failures, unknown
   event count, and per-product last event time.
7. Reconnect with exponential backoff + jitter.
8. Publish health to Redis with a short TTL.
9. Never invoke a strategy or execution code in Phase 1.

Lifecycle integration:

- start only in `trader`/`combined` after acquiring trading leader;
- stop before Redis closes and during leader-loss shutdown;
- never start on the web role;
- do not start a second Fedora manager or trader;
- test startup failure/cancellation and clean socket closure.

### Phase 2 - Canonical 1m candle builder and rollups

**Create**

- `backend/app/market_stream/candle_builder.py`
- `backend/app/market_stream/candle_store.py`
- `backend/app/market_stream/rollups.py`
- `backend/app/market_stream/gap_repair.py`
- corresponding tests

Requirements:

- Align one-minute buckets to `floor(event_epoch / 60) * 60`.
- Deduplicate trades by stable trade ID with a bounded per-product window.
- Handle out-of-order trades deterministically within a configured lateness window.
- Close a bucket only after the boundary plus allowed lateness.
- Never mutate a published closed candle silently; late corrections trigger a health
  event and parity/gap repair workflow.
- Do not synthesize zero-volume candles for minutes with no observed trades. A missing or
  quarantined minute remains fail-closed (`gap`/`stale`) until bounded REST repair supplies
  authoritative history; repeated empty, sparse, or unchanged results use per-series
  exponential backoff rather than being fetched every repair tick.
- Reuse or extend `aggregate_candles()` for higher timeframes; do not create a second
  timeframe formula.
- Maintain sufficient history based on the live maximum lookback requirement plus a
  safety margin.
- Reconcile shared store requirements to the maximum lookback across every subscribed bot;
  never let one bot's smaller requirement or repair window trim history another bot needs.
- Backfill required history through existing bounded REST candle clients at startup.
- Use one supervisor-owned recovery coordinator per trading process so per-run request and
  concurrency budgets cannot be multiplied by bot count; rotate deferred products fairly.
- Mark each product/timeframe `warming`, `healthy`, `stale`, `gap`, or `unsupported`.
- Persist compact Redis checkpoints, not raw trade streams.

Timeframes must include every value currently accepted by strategy configuration.
Inventory them from `utils/candle_utils.py` and strategy parameter definitions rather
than embedding only the representative bot's set.

### Phase 3 - REST parity service

**Create**

- `backend/app/market_stream/parity.py`
- `backend/tests/market_stream/test_parity.py`

While still shadow-only:

- sample products/timeframes after candle close;
- fetch the matching REST candle through the existing cached client;
- compare bucket alignment, OHLC, volume, and missing buckets;
- define documented absolute/relative tolerances;
- distinguish expected REST publication lag from real divergence;
- publish rolling parity metrics by product/timeframe;
- quarantine products with persistent divergence;
- bound REST sampling globally so parity checks cannot recreate throttling.

Implemented comparison policy:

- price fields match when the absolute difference is at most the greater of `1e-8` and
  `1e-6 * max(abs(stream), abs(REST))`;
- volume matches when the absolute difference is at most the greater of `1e-8` and
  `1e-3 * max(abs(stream), abs(REST))`;
- product, timeframe, and UTC bucket start must match exactly; REST trade counts are not
  compared because the public candle response does not provide an authoritative count;
- every unproven series starts fail-closed; three consecutive matches validate it, three
  consecutive missing/divergent samples explicitly quarantine a validated series, and
  three later matches recover it; lag and transport errors do not alter the streak;
- the parity sampler and repair coordinator share one process-level budget capped at 20
  combined requests/minute with one-second spacing and default 10/minute owner sublimits,
  then also pass through the public client's existing five-request/second reservation
  guard;
- parity-only quarantine never enters Phase 2 REST repair requirements, so divergence does
  not manufacture repair traffic; bounded state exhaustion retains pending work and
  recovers without reopening unknown or evicted series.

Acceptance before Phase 4:

- at least 100,000 audited trade-bearing one-minute closes over at least six continuous
  production hours; these are minimum diversity/volume bounds, not a time substitute;
- at least 95% of eligible one-minute products contribute three or more audited
  trade-bearing closes, so BTC/ETH volume cannot hide an unobserved thin-market tail;
- >= 99.9% one-minute candle availability for online/liquid eligible products;
- >= 99.9% closed-candle events emitted within two seconds of configured close;
- no sequence/time gap exceeds the repair SLA during the acceptance window;
- at least one bounded gap recovery, one restart that completes every restored unpublished boundary
  bucket (or the first new trade-bearing boundary probe when none was pending), and one same-generation
  live disconnect/reconnect recovery;
- at least 10,000 comparable REST samples, >=99.9% parity, and 100% validation coverage
  across the retained product/timeframe series;
- acceptance and parity evidence must identify the exact same requirement generation;
- memory, CPU, socket bandwidth, and Redis usage remain within production budgets.

The automated portion is evaluated by `scripts/check_stream_acceptance.py`. It requires
fresh health (30s), acceptance (30s), and parity publication (180s) snapshots; recent
candle progress (300s) and a completed parity comparison (180s); shadow mode; a fresh
heartbeat; every shard connected; 100% `market_trades`-confirmed intended products; all
evidence-window/sample-volume/product-breadth/availability/latency/repair gates; observed bounded
gap/restart/successful-reconnect recovery; >=10,000 comparable samples; >=99.9% REST parity; 100%
required-series validation; zero parity quarantine; and available parity cardinality. Strategy-history readiness
and same-generation shadow/REST decision comparisons are operator-visible Phase 4 entry diagnostics, not
canonical-transport promotion gates: strategy evaluation and trading remain fail-closed until their full inputs
are available, and any decision input, configuration, prior-indicator, or position drift fails that later
execution admission closed. The checker reports blocking transport failures separately from these
observational diagnostics; unavailable strategy history must not delay canonical Phase 3 closure.
Resource-budget approval remains an
explicit manual input and cannot be inferred from a stale or partial snapshot.

The restart-accounting correction starts a new acceptance schema generation. A snapshot recorded before
the correction is deliberately rejected on restore so pre-fix startup-miss counters cannot contaminate the
new canonical evidence window; the resulting cohort remains fail-closed until it earns its own recovery,
availability, parity, duration, volume, reconnect, and resource evidence.

Coinbase subscription snapshots are not live trades and must never create acceptance-close obligations.
Acceptance now filters them exactly as the candle pipeline does. The correction starts another schema generation
so snapshot-only misses from the preceding cohort cannot be reused; Phase 3 remains fail-closed until the new
live-only cohort independently meets every canonical transport gate.

The first live minute after a source begins is also deliberately quarantined when it is partial and has no
already-live alternate source. Acceptance receives the same admission decision as the candle pipeline, so it
cannot count a close obligation for a bucket that the pipeline correctly discarded. This correction starts a
new schema generation; the fresh cohort must independently earn all canonical transport evidence.

That startup quarantine is cohort-wide across the redundant feeds: once either source identifies a partial
first-live minute without an already-live alternate, acceptance excludes the same product/minute from every
source. The corresponding schema generation is fresh and fail-closed, so duplicate-source counters from an
earlier cohort are not reused.

Initial Fedora shadow-acceptance ceilings are intentionally conservative for the
current production host. Review a representative busy 15-minute interval and the complete
evidence-collection window before passing `--resource-budget-reviewed`:

- aggregate `MemoryPeak` across the active ZenithGrid service topology must remain <= 2.5
  GiB, leaving at least 1.5 GiB for PostgreSQL, Redis, nginx, and the operating system;
- service CPU must remain below 150% averaged over the busy interval, preserving at least
  half of one vCPU for database/API bursts;
- all `zenith:market-stream:*` Redis keys together must remain <= 32 MiB;
- WebSocket ingress derived from `health.bytes_received` must remain <= 5 MiB/s averaged
  over the busy interval;
- the service must have no OOM kill, unexpected restart, trading-leader loss, or sustained
  API health degradation during the window.

Capture a paired busy-window sample with the read-only resource checker. It detects the
active combined or split service topology, rejects topology/counter resets during the
window, uses monotonic duration/rate math while rejecting wall-clock jumps, aggregates all
active service counters, pipelines stream Redis memory in bounded batches every five
minutes, schedules every active API role at a configured interval no greater than 30
seconds, and searches the
service/kernel journals for both leader-loss paths and OOM evidence:

```bash
ssh fedora.local 'distrobox enter zenith-box -- bash -lc "cd /home/louis/ZenithGrid/backend && \
  set -a && source .env.banmonitor && set +a && \
  venv/bin/python3 ../scripts/check_stream_resources.py --json"'
```

The command samples for 900 seconds at 30-second intervals. Runtime bounds reject windows
outside 15-60 minutes or probe intervals outside 5-30 seconds, and the assessor independently
requires the expected probe count plus a measured maximum start-to-start/tail gap <=31
seconds (one second of scheduler tolerance). Fixed monotonic deadlines prevent probe work
from accumulating into cadence drift. It exits nonzero on missing, malformed, reset,
clock-shifted, under-sampled, or over-budget evidence. Preserve its JSON output with the
release record. A PASS is required before supplying `--resource-budget-reviewed` to the
Phase 3 acceptance checker, but does not replace reviewing the full evidence-window host/service
graphs and logs.

The 2026-07-13 disabled-stream baseline was `MemoryCurrent=945307648`,
`MemoryPeak=1081663488`, process `%CPU=25.7` over roughly four hours, and Redis
`used_memory_human=1.29M`. These are comparison evidence, not acceptance results; repeat
the measurements after the tagged shadow release is running.

### Phase 4 - Bot subscription index and shadow evaluator

**Create**

- `backend/app/market_stream/subscriptions.py`
- `backend/app/market_stream/evaluation_scheduler.py`
- `backend/app/market_stream/idempotency.py`
- `backend/app/market_stream/shadow_results.py`
- corresponding tests

Build an index from active bot configuration:

```text
(product_id, fastest_required_timeframe) -> bot IDs
bot_id -> account_id, allowed pairs, required timeframes, lookbacks
```

Rebuild incrementally when bots start/stop/edit, categories change, products list/delist,
or account access changes. Periodically reconcile against the database as a safety net.

For each fastest-timeframe close:

1. Resolve the bot and confirm it remains active and account-valid.
2. Reapply listed-product, stable-pair, category, rebalancer, capacity, cooldown, and
   existing-position rules using current authoritative services.
3. Verify all required candle inputs are healthy and fully closed.
4. Load bot/pair prior-indicator state.
5. Call the existing strategy analysis path in **shadow/no-execution mode**.
6. Record a compact result keyed by bot/product/close timestamp.
7. Compare with any REST-monitor evaluation for the same logical candle.

Do not use the normal diagnostic-log suppression as the only parity record. Shadow
results need bounded Redis storage or sampled database persistence with TTL/cleanup.

Crossing/increasing state must survive restart. Define a compact Redis checkpoint per
`bot_id + product_id`, or derive it from the last two fully closed candle evaluations.
Open-position persistence remains the existing database source of truth.

### Phase 5 - Canary execution owner

Use operator-controlled configuration rather than user-editable bot configuration:

```json
{
  "evaluation_engine": "rest" | "stream_shadow" | "stream"
}
```

Backend validation is authoritative. Stream ownership requires an independent execution
kill switch and an exact account/bot/category-user route match. The UI may expose this only
after operational readiness; do not let arbitrary users enable an unfinished engine.

Execution fencing:

- only one engine may own new-entry evaluation for a bot;
- REST monitor must skip new-entry scanning for a `stream` bot;
- REST monitor continues existing-position management until the stream path has an
  independently approved position-management migration;
- an idempotency `SET NX` decision key is acquired before execution;
- the normal order executor still enforces account budget, capacity, slippage, and
  position checks immediately before placement;
- stream health loss automatically disables new entries and optionally falls back to
  REST only after an explicit, tested ownership handoff (never both).

Canary progression:

1. stopped development bot (verify subscriptions only);
2. paper bot;
3. one low-risk real bot/account with explicit user approval;
4. selected indicator strategies;
5. progressively larger product universes;
6. all compatible Coinbase bots.

The paper-bot canary gate is quantitative rather than time-based. One exact paper route
must produce at least 1,000 completed eligible pair evaluations across at least 20 distinct
fastest-timeframe closes, with 100% terminal coverage, zero evaluation/execution failures,
and no unexplained ownership, input, prior-state, position, or configuration mismatch. At
least one condition-matching base-order decision must traverse the real paper executor and
book exactly one paper position/order; replay of that same candle must book nothing else.
Evidence must also include at least one completed close before and after each controlled
service restart, WebSocket disconnect/reconnect, and execution kill-switch handback/restore.
The route must return to REST ownership before the paper gate is credited. These thresholds
fit within the existing bounded 60-pass exact-bot telemetry window for the selected 24-pair
paper candidate and do not require increasing Coinbase REST budgets.

Bots created during development remain stopped.

### Phase 6 - UI and operational observability

**Backend**

- Add an authorized/admin health endpoint that reads Redis stream health.
- Extend per-bot scan telemetry with engine, last candle close, evaluated pairs,
  suppressed/stale/gap counts, evaluation latency, and coverage percentage.
- Add Prometheus/internal performance counters without product-cardinality explosion.

**Frontend**

- Indicator Logs latest-pass card shows `Engine: Streaming` or `REST fallback`.
- Show eligible/evaluated coverage for the latest candle and rolling window.
- Show actionable degraded reasons: warming, disconnected, stale timeframe, gap repair,
  product offline, category excluded, capacity gated.
- Do not display raw connection shard internals to ordinary users.

**Alerts**

- no heartbeat/message by threshold;
- reconnect loop;
- subscription rejection;
- candle-close delay SLA breach;
- parity divergence;
- product/timeframe gap repair failure;
- duplicate decision prevented;
- stream bot falling back or becoming entry-disabled.

### Phase 7 - REST monitor reduction

Only after canary acceptance:

- remove streamed new-entry pairs from fair-slice REST scans;
- retain REST backfill, repair, parity, and unsupported-strategy fallback;
- retain existing-position management until separately migrated and proven;
- reduce REST request budgets rather than immediately reallocating them to more polling;
- keep a tested global kill switch that returns all bots to REST ownership safely.

Do not delete fair slicing. It remains required for fallback exchanges and recovery.

---

## Expected Files

Likely new backend package:

```text
backend/app/market_stream/
  __init__.py
  models.py
  config.py
  coinbase_protocol.py
  connection.py
  supervisor.py
  health.py
  candle_builder.py
  candle_store.py
  rollups.py
  gap_repair.py
  parity.py
  subscriptions.py
  evaluation_scheduler.py
  idempotency.py
  shadow_results.py
```

Likely modified:

- `backend/app/main.py`
- `backend/app/config.py`
- `backend/app/monitor/bot_runner.py`
- `backend/app/monitor/scannable_pairs.py`
- `backend/app/monitor/candle_cache.py`
- `backend/app/monitor/pair_processor.py`
- `backend/app/services/trading_leader.py` only if lifecycle hooks cannot remain in main
- `backend/app/services/bot_scan_telemetry.py`
- bot CRUD/config validation and schemas
- system/admin status router
- `frontend/src/components/IndicatorLogs.tsx`
- `frontend/src/services/api/bots.ts` and/or system API module
- architecture docs, symbol registry, README/CHANGELOG as applicable

Avoid a new database model in early phases. If later audit requirements need persistent
shadow samples, add an idempotent migration only after explicitly defining retention,
indexes, account/bot ownership, setup.py parity, backup, and service-stop procedure.

---

## Testing Strategy

### Protocol fixtures

- snapshot and update message parsing;
- multiple products/trades in one event;
- unknown channels/events ignored and counted;
- malformed numeric/timestamp/product rejected without killing connection;
- heartbeat and status handling;
- subscription chunking and rate pacing;
- reconnect/backoff cancellation.

### Candle property tests

- UTC boundary alignment;
- OHLCV aggregation independent of arrival order inside lateness window;
- duplicate trade IDs do not double volume;
- 3m/5m/15m/1h/4h rollups equal existing `aggregate_candles()` results;
- empty minute policy is explicit and matches strategy/backtest expectations;
- daylight-saving/local timezone has no effect;
- restart checkpoint/backfill produces identical closed history;
- late event after publication is quarantined/repaired, never silently rewritten.

### Scheduler tests

- every eligible bot/pair receives one evaluation per fastest candle close;
- no duplicate execution on reconnect/snapshot replay;
- slower timeframes use latest fully closed bucket;
- missing/stale/gap input blocks new entry with reason;
- open positions retain management through fallback;
- bot edits/start/stop/category changes update subscriptions;
- same user, second account and different user do not share bot state, positions, budgets,
  cooldowns, decisions, or execution clients;
- shared public candle data remains safe across accounts;
- split `web`/`trader` topology exposes health without starting a web-side evaluator;
- leader lease loss stops evaluation and execution.

### Shadow/canary tests

- recorded stream inputs replay deterministically offline;
- REST and stream strategy outputs match for identical closed candles;
- paper bot produces expected decisions without live orders;
- kill switch hands ownership back without duplicate entries;
- restart during candle formation and during evaluation is idempotent;
- Coinbase disconnect during a matching condition blocks entry rather than using stale
  data.

### Load tests

Simulate at least the current full USD universe and production bot count:

- high-volume and illiquid products together;
- multiple bots sharing the same products/timeframes;
- 400+ products, 1m close fan-out, mixed 3m/5m/15m/4h rules;
- reconnect snapshot burst;
- CPU/memory/Redis/network budgets on the Fedora Distrobox production host;
- API responsiveness while combined mode is still supported.

---

## Validation Gates

Run after every phase, not only at final cutover:

```bash
# Symbol registry before and after new functions
backend/venv/bin/python3 scripts/symbol_registry.py --check <name>
backend/venv/bin/python3 scripts/symbol_registry.py --write
backend/venv/bin/python3 scripts/symbol_registry.py --verify

# Targeted stream tests
backend/venv/bin/python3 -m pytest backend/tests/market_stream -v

# Existing trading regressions
backend/venv/bin/python3 -m pytest \
  backend/tests/monitor \
  backend/tests/trading_engine \
  backend/tests/services/test_trading_leader.py -v

# Multi-user/account isolation
backend/venv/bin/python3 -m pytest \
  backend/tests/services/test_portfolio_service.py \
  backend/tests/routers/test_bot_indicator_logs_router.py -v

# Import architecture
backend/venv/bin/python3 -m pytest backend/tests/test_import_graph.py -v

# Full backend
backend/venv/bin/python3 -m pytest backend/tests -v

# Python lint
backend/venv/bin/python3 -m flake8 backend/app backend/tests --max-line-length=120

# Frontend
cd frontend
npx tsc --noEmit
npm test -- --run
npm run lint

# Release consistency
backend/venv/bin/python3 scripts/check_version_consistency.py --expected vX.Y.Z
```

Tests must perform no live Coinbase calls. Use recorded fixtures and fake WebSocket/REST
clients. All failures and new warnings block canary execution.

---

## Production Acceptance Gates

Before enabling `evaluation_engine=stream` for a real bot:

- [ ] At least 100,000 audited trade-bearing closes across at least six continuous production hours.
- [ ] At least 95% of eligible 1m products contribute three or more audited closes.
- [ ] 100% intended online product subscriptions confirmed.
- [x] Heartbeat/reconnect/gap metrics visible and alertable.
- [ ] >= 99.9% eligible 1m candle-close availability.
- [ ] 100% intended stream-routed history requirements warmed before evidence collection.
- [ ] >= 99.9% candle-close publish latency <= 2 seconds.
- [ ] Cohort-scaled REST comparisons with 100% required-series validation and >=99.9% parity.
- [ ] Cohort-scaled paired shadow/REST strategy decisions with >=99.9% decision matches among
      context-identical comparisons; every input/config/prior/position mismatch is investigated and
      no unexplained mismatch remains.
- [ ] No unresolved gap older than repair SLA.
- [ ] At least one bounded gap recovery, same-cohort restart recovery, and successful reconnect recovery observed.
- [ ] Shadow strategy decisions meet the quantified paired-comparison gate on identical context.
- [x] Duplicate-event/reconnect tests produce no duplicate decision ownership.
- [x] Split-process topology test proves only trader evaluates and web can read health.
- [x] Same-user second-account, shared-manager RBAC, and different-user isolation tests pass.
- [ ] Paper canary reaches the defined decision sample volume and exercises restart/disconnect/kill-switch cases.
- [ ] Real canary has explicit user approval and conservative order limits.
- [ ] Rollback/kill switch is rehearsed before real execution.

**Independent acceptance evidence (2026-07-17):** a focused 14-test suite proved global
trade-ID deduplication, disconnect-boundary quarantine, exact-account scheduler replay
deduplication, concurrent comparison finalization, ambiguous-submit stable-identity replay,
web-role evaluator exclusion, process-role health verification, split-role dual probes,
authenticated Redis-backed web health reads, and reversible split deployment wiring. The
repository-wide 9,080-test run also passed. These close only the duplicate/reconnect-test and
split-topology structural gates; they do not substitute for the live production recovery,
latency, parity, or paper-canary evidence gates.

The same production health publication exposes fresh heartbeat/message timestamps, per-shard
connection and reconnect counts, sequence-gap counts, per-series repair state, and bounded
machine-readable alerts through the superuser endpoint; this closes the metrics-visibility
gate without crediting the still-incomplete production evidence window.

**Paper candidate preflight (2026-07-17):** the exact production route
`account_id=9, bot_id=57, category_user_id=7` remains an active 24-product paper bot named
`RSI RUNNING (BTC) (Paper)` with zero exact account-and-bot open positions. Its current indicator-based
configuration uses only local RSI/BB-percent candle inputs and passes the authoritative stream
new-entry compatibility policy. It remains REST-owned and was not modified or canary-enabled;
this read-only preflight identifies the candidate but provides no paper-canary credit.

**Paper activation admission implementation (2026-08-09):** the
`deployment/enable-stream-paper-canary.sh` command now requires a clean tagged Fedora Distrobox checkout, the
complete machine-readable Phase 3 gate with explicit resource-budget review, and zero pre-existing
stream-owned routes before changing service state. Its exact-account database preflight accepts only an
active CEX paper account and active compatible spot bot with zero exact `(account_id, bot_id)` open positions.
Same-user second-account and different-user positions cannot affect admission. The expected activation count
comes from the authoritative category/stability/listing-filtered `StreamRequirementLoader` subscription rather
than the bot's raw product list and must retain at least 20 unique products. The wrapper also stops an active
split web process before the stopped-service leader fence and second preflight, so API position or bot mutations
cannot race the flat handoff. The same preflight must return identical evidence again so a last-second REST
position, bot edit, or filter change leaves application services stopped and configuration untouched. After the
atomic environment update, a separate verifier reloads the exact paper account and bot plus the authoritative
filtered subscription. It permits a position opened by the newly active canary, but the filtered subscription
count and shared fingerprint
must still match the stopped preflight and every stream-owned record. The verifier then requires the configured
exact route, one live lease per route, running renewal, and zero activation, renewal, lease-loss, or handback
failures. A failed start, database revalidation, subscription comparison, health check, ownership count, lease
count, or renewal check invokes the global REST handback. Split web traffic is restored only after stream
verification succeeds or global REST handback completes successfully. Direct configuration or ownership mutation
therefore fails closed. This closes the activation mechanism only; the paper canary remains gated on Phase 3
evidence and has not been enabled.

**Recovery preflight schema alignment (2026-08-09):** `v3.39.79` makes the guarded reconnect-exercise
preflight consume the acceptance tracker’s authoritative schema version rather than a stale schema-4 literal.
The fresh USD production cohort emits schema 5, so the required reconnect proof can now proceed once all
history is ready without weakening any continuity, redundancy, repair, or ownership checks.

**Fedora recovery authority correction (2026-08-09):** `v3.39.80` runs only the reconnect-exercise CLI
through non-interactive `sudo` inside `zenith-box`, creating the root-owned authority file that the trader
verifies before accepting a reconnect command. The wrapper still cannot stop or restart services, change stream
execution settings, mutate route ownership, or alter the trading-leader lease.
`v3.39.81` updates the supervisor regression fixture to exercise that same schema-5 production gate.

**Close-latency default correction (2026-08-09):** `v3.39.82` aligns the `Settings` fallback with the PRP
and environment template’s one-second stream candle grace. The prior unstated 30-second fallback could never
meet the existing two-second Phase 3 close-SLA gate; the next shadow cohort begins cleanly after the explicit
Fedora configuration update and controlled restart.

**Close/audit timing separation (2026-08-09):** `v3.39.83` makes the canonical close grace zero seconds and
holds acceptance availability accounting open through the independent two-second close SLA. This prevents the
zero-grace path from turning a candle that arrives within the SLA into a false missing close; it does not relax
the required 99.9% on-time threshold.

**Reconnect-boundary evidence correction (2026-08-09):** `v3.39.84` quarantines the exact last-source-loss
products in acceptance accounting until the supervisor confirms both physical sources, subscription redundancy,
and history readiness. The intentionally dropped partial buckets cannot become false availability failures, while
the first recovered live bucket remains subject to the normal two-second SLA and all later evidence gates.

**v3.38.3 release verification (2026-07-17):** 25 focused paper-canary tests, 863 broader
market-stream/deployment tests (2 skipped), and the final-tree repository backend suite (9,134 passed, 60
skipped) are green. Full Python lint, shell syntax, symbol-registry, JSON, and diff checks pass. The unchanged
frontend suite passes 2,846 tests; TypeScript has no errors and ESLint has no errors. Account-safety and
regression re-audits found no remaining release blocker. The activation tooling ships dormant: the Phase 3
quantitative gate still prevents activation, so these results do not check the paper-canary or real-canary
rollout boxes.

**v3.38.4 production clean-check correction (2026-07-17):** the dormant v3.38.3 preflight failed
closed on the incomplete Phase 3 gate without changing `backend/.env`, the backend PID, or its restart count.
That verification also showed the canonical deployer's untracked `frontend/dist`, `frontend/releases`, and
release-pointer artifacts would make both root wrappers reject the production checkout before their safety
checks. The wrappers now retain the exact-tag requirement, reject every tracked or staged change and every
unexpected untracked path, abort when checkout inspection fails, and allow only the versioned release directory,
active `dist` symlink, and previous-release pointer. Focused tests cover both
activation and rollback checks; no
stream flag or ownership state was changed in production.

**v3.38.4 shadow resource observation and adaptive-budget follow-up (2026-07-17):** a fresh
15-minute production sample passed every configured resource ceiling with 30/30 samples:
62.881499% peak process CPU, 1,129,332,736 peak process RSS bytes, 3,609,217 peak Redis stream
bytes, 132,288 peak WebSocket bytes/second, 0.3021-second maximum public API latency, and zero
process restarts, leader-lease failures, or OOM events. All 304 intended products remained subscribed
across six healthy shards with no reconnect, sequence-gap, or parse failures. Required one-minute
history was ready, while 813 higher-timeframe requirements were still warming and therefore correctly
prevented acceptance and parity evidence from starting. The fixed 10/10 repair/parity owner split was
wasting the parity half because parity evidence is intentionally inadmissible and reset during warm-up.
The v3.38.5 implementation tightens the process-wide ceiling to at most 20 REST requests in any rolling
60 seconds with one-second minimum spacing, assigns all capacity to repair while any requirement is warming,
splits it after readiness when an eligible repair remains, and assigns it to parity when repair is idle or in
backoff. Tests prove reassignment does not reset consumed global capacity, cannot burst across a fixed-minute
boundary, and is recomputed consistently by repair and parity. This accelerates convergence without claiming any still-open acceptance,
paper-canary, real-canary, or rollback-rehearsal gate.

**v3.38.5 post-release resource evidence and restart-gate correction (2026-07-17):** a second
15-minute production sample passed all 15 resource checks under adaptive repair load. Across 30/30
healthy probes it measured 47.533606% process CPU, 1,042,366,464 peak process RSS bytes, 3,750,437
peak Redis stream bytes, 51,527.183944 WebSocket bytes/second, and 0.146274-second maximum API
latency, with zero service restarts, leader losses, OOM events, or probe failures. Subscription coverage
remained 304/304 across six shards with zero reconnects, sequence gaps, parse failures, or Coinbase
429/throttle logs, and all one-minute history was ready while higher timeframes continued converging.
The run also proved the schema-v3 restart gate was infeasible for this production-sized cohort: only the
latest candle per series is checkpointed, so a restart necessarily re-enters higher-timeframe warm-up;
the first health observation then reset the restored restart challenge, and no later path re-armed it.
Schema v4 therefore treats recovery as an exact-series-cohort proof separate from quantitative
acceptance. A fresh matching snapshot arms the challenge, warm-up resets pre-restart close/latency/volume/
breadth evidence but retains recovery proofs, the transition to full readiness starts a clean evidence window,
and only a newly streamed post-ready trade-bearing candle can credit restart recovery. Requirement membership
changes, stale or malformed snapshots, observation gaps, REST backfill, and checkpoints cannot grant credit.
This correction itself provides no recovery or acceptance credit until exercised on tagged production.
Because the first deployment upgrades a schema-v3 snapshot and intentionally starts clean, that deploy cannot
earn restart credit. After production publishes a fresh schema-v4 snapshot, perform one bounded same-tag restart
within the 120-second restart snapshot freshness limit. That second restart arms the challenge; its subsequent warm-up,
ready transition, and first new live trade-bearing candle are the production recovery exercise.

**v3.38.6 production restart exercise (2026-07-17):** the schema-v4 deployment behaved fail closed,
rejecting the schema-v3 snapshot and starting with zero inherited quantitative evidence or restart credit.
The first same-tag exercise began from a 0.572-second-old snapshot, but normal Lightsail restart fencing took
about 87 seconds from the last acceptance observation to stream-supervisor initialization: two startup attempts
correctly refused the still-live trading-leader lease before the third acquired it. The shared 30-second limit
therefore rejected the snapshot and left `restart_recovery_pending=false`. The schema-v4 correction separates the limits:
restart restore accepts only an exact-cohort snapshot no more than 120 seconds old, while live health observations
still reset every recovery proof after a gap over 30 seconds. Every restore continues to discard quantitative
evidence, and future or older snapshots fail closed. This failed exercise grants no recovery or acceptance credit;
repeat it only after the corrective tagged release publishes a fresh snapshot.

**v3.38.7 production restart evidence (2026-07-17):** the corrective deployment restored the exact
2,077-series schema-v4 cohort within the 120-second bound and armed `restart_recovery_pending=true` while
discarding all quantitative evidence. A separate same-tag restart then began from a 0.686-second-old checkpoint
and returned healthy without a systemd retry. Its fresh acceptance snapshot retained the armed challenge through
initial warm-up with `restart_recovery_count=0`, `expected_closes=0`, and `emitted_closes=0`; 1,760 series were
still warming. Transport remained 304/304 across six connected shards with zero reconnects, sequence gaps, parse
failures, Coinbase throttling, leader loss, or startup errors. This proves exact-cohort challenge arming and clean
evidence reset on the real fenced restart path. It does not yet prove recovery completion: keep the production
checklist item open until `warming_series_count=0`, the ready transition occurs, and the first newly streamed
trade-bearing candle sets `restart_recovery_count>=1` and `restart_recovery_pending=false`.

**v3.38.7 natural reconnect and throttle finding (2026-07-17):** before the armed challenge reached
readiness, shard 2 reconnected naturally and 497 series became degraded. Repair exceeded its SLA and invalidated
the current acceptance window. Two consecutive Coinbase 429 log entries exposed a physical-request accounting
loophole: one coordinator-permitted public candle call could retry beneath the permit layer, so the configured
logical ceiling was not a strict physical ceiling. v3.38.8 disables hidden retries for stream repair and parity,
reduces the process-wide rolling allowance from 20 to 15 physical requests per minute for 25% headroom, and gives
eligible explicit transport gaps the full allowance while repair can proceed, while backed-off gaps leave parity
capacity available. Normal non-stream callers retain their existing
single retry. It also adds a fail-closed, root-only exact-tag command that may close one selected shadow shard only
after a root-owned short-lived authority file, complete schema-v4 readiness, full coverage, no active gap or restart
challenge, one unambiguous trader subscriber, and a safe configured timeframe boundary. A Redis NX cooldown survives
trader restart, socket close is time-bounded, and success requires the selected shard's exact reconnect recovery plus
repaired-gap counters to advance within the bounded timeout. Accepted/completed state is monotonic when recovery
overtakes the close acknowledgement, and completion publication remains pending for retry after transient Redis
failure. The natural reconnect earns no restart or acceptance
credit, and the new operator exercise remains unchecked until it passes on tagged production.

**v3.38.8 production gap-priority finding (2026-07-17):** the tagged deployment remained healthy at
304/304 subscription coverage across six connected shards with zero reconnects, parse failures, fatal errors, or
Coinbase 429s, proving the 15-request physical ceiling and hidden-retry correction are safe. However, 28 minutes
after restart, 302 of the 304 quarantined one-minute startup buckets were still degraded and had breached the
five-minute repair SLA while 1,737 broader histories continued warming. The adaptive owner budget correctly gave
repair all 15 permits, but the backfill planner's single fair cursor still interleaved explicit GAP and WARMING
plans across the 2,077-series cohort. v3.38.9 gives GAP plans their own fair weighted cursor ahead of WARMING plans
inside the unchanged 15-request slice; unused slots continue the existing warm-up cursor, backed-off gaps are
excluded before selection, and oversized/error plans cannot anchor either cursor. Structural tests drain a shrinking
304-gap plus 100-warming cohort without replay, keep warm-up behind the gap cohort except for leftover capacity, and
prove backed-off gaps do not starve breadth.
This correction grants no acceptance or reconnect-exercise credit until verified on tagged production.

**v3.38.9 production sparse-coverage finding (2026-07-17):** the gap-first selector shipped without changing
the physical request ceiling, but live evidence rejected the correction as sufficient. The restart began with 306
one-minute gaps and added 305 due three-minute rollup gaps; after roughly ten minutes, 605 of 611 remained active,
only seven repairs were observed, and 608 series had breached the five-minute SLA. Repair batches were rotating,
but valid sparse Coinbase pages that lacked a causal leading close failed history normalization and discarded their
otherwise authoritative no-trade coverage window. v3.38.10 preserves that validated window so the exact forced gap
can clear while incomplete strategy history remains WARMING and fail-closed. Transport errors, malformed pages,
out-of-window candles, duplicates, and alignment failures still carry no proof. This correction grants no acceptance
credit until the same behavior is verified on tagged production.

**v3.38.10 production exact-gap planning finding (2026-07-17):** retaining validated sparse coverage improved
live clearing, but the tagged restart still failed the five-minute repair SLA. The cohort fell from 306 to 294 after
roughly six and a half minutes, while 297 series recorded a breach. Each exact gap was still weighted by the bot's
entire strategy lookback, so a 700-candle requirement could consume three physical requests before the separate
WARMING path retried the same history. v3.38.11 plans a closed gap as only its exact target bucket: one source candle
for direct timeframes or the exact underlying source span for synthetic timeframes, always within one Coinbase page.
Full lookback completion remains on the normal fair warm-up cursor, evaluation remains fail-closed until that history
is ready, and the physical rolling ceiling remains 15 requests per minute. Structural tests drain 304 anchored gaps
with 700-candle lookbacks in the theoretical 21 slices without replay or early warm-up displacement. This correction
grants no acceptance or recovery-exercise credit until verified on tagged production.

**v3.38.11 production context-page finding (2026-07-17):** the one-request exact-bucket plan reached the full
15-series selection slice, but thin-market one-bucket Coinbase queries commonly returned non-authoritative no-data
or 404 responses. The first two live batches logged 11 and 13 errors; only one of the 306 restart gaps cleared, and
all 305 remaining gaps breached the five-minute SLA. v3.38.12 keeps the exact target coverage window and one-request
weight, but uses the otherwise-unused leading capacity of that same 300-source-candle page to obtain an authoritative
Coinbase response and causal context. Only the exact target bucket is eligible for gap proof; any transport failure,
malformed page, bounds/alignment failure, or other validation error still carries no proof. Direct and synthetic
structural tests assert the contextual page bounds, exact target coverage, and single repair permit. This correction
grants no acceptance or recovery-exercise credit until verified on tagged production.

**v3.38.12 production shared-page finding (2026-07-17):** the contextual request made exact-gap proof materially
more effective, but the tagged restart crossed a five-minute boundary and quarantined aligned ONE_MINUTE and
FIVE_MINUTE buckets for roughly 303 products. The cohort therefore opened at 606 degraded series. Successive repair
slices cleared 8, 8, 8, and 7 series, reaching 575 active gaps after the five-minute boundary; 582 series had already
recorded an SLA breach. No Coinbase 429, reconnect, fatal, or process-health regression was observed. The remaining
breadth bottleneck is duplicate physical work: the aligned one- and five-minute proof plans for one product request
separate Coinbase pages even though one validated one-minute page covers both exact target windows. v3.38.13 selects
closed target gaps up to five hours from a canonical one-minute source, charges the slice by unique physical page,
and shares the resulting task inside the batch. Exact per-timeframe proof bounds remain independent, different
products remain separately charged, and a shared transport or validation failure carries no proof for any consumer.
A 304-product structural cohort with both aligned timeframes drains all 608 series in 21 slices using 304 physical
requests, never exceeding 15 in a slice. This finding grants no Phase 3 acceptance credit until tagged production
confirms the expected increase in series cleared per physical slice.

**v3.38.13 production bounded-span finding (2026-07-17):** the tagged restart began at 05:34:41 UTC and its restore,
requirement reconciliation, and shard subscription stages crossed consecutive minute boundaries. The resulting 912
degraded series comprised 306 ONE_MINUTE, 269 FIVE_MINUTE, and 277 THREE_MINUTE series. Shared-page repair cleared
15 series per useful slice (912 to 897 to 882 to 867, then 852), approximately doubling v3.38.12's 7-8-series
yield, with zero Coinbase 429s, rate-limit events, reconnects, fatal errors, or tracebacks. The fleet cohort still
breached the five-minute SLA: 867 series recorded a breach and 852 remained active at 399 seconds. Inspection showed
that a single series can retain multiple bounded startup buckets, while the already-validated 300-candle page proves
only its oldest bucket and replays the next anchor in a later cycle. v3.38.14 exposes the full bounded gap span from
the candle store through the pipeline and uses that span only when it fits one canonical source page. A wider span
falls back to exact oldest-bucket proof; unbounded gaps remain unchanged; ordinary buckets inside the authoritative
window can clear together; and unchanged content-change/late-trade gaps remain degraded. A regression audit exposed
that sparse normalization could synthesize an absent content-change bucket from a prior close and mistake the changed
fill for authoritative late-trade evidence. The store now preserves the captured baseline whenever the candidate is
synthetic, so a fill can neither overwrite nor prove a content-change gap; direct store and end-to-end supervisor tests
cover the absent required bucket plus later real bucket case. Both initial startup repair and periodic repair use the
same authoritative window path. This correction grants no Phase 3 acceptance credit until verified on tagged
production.

**v3.38.14 production fixed-cadence finding (2026-07-17):** the tagged restart produced 610 degraded series,
materially below v3.38.13's 912-series two-boundary cohort. Each useful repair slice fully removed 15 series
(610 to 595 to 580 to 565, then 550), confirming that bounded span proof no longer replays a selected series'
oldest startup bucket. At 417 seconds, 565 series had recorded an SLA breach and 550 remained active. The service
stayed healthy on the tagged version with zero Coinbase 429s, rate-limit events, reconnects, fatal errors, or
tracebacks. Batch log timestamps also showed a separate utilization loss: useful iterations began 75-79 seconds
apart because 15-19 seconds of request work was followed by the full configured 60-second sleep. v3.38.15 measures
the interval from iteration start and sleeps only the remainder, floored at zero for an overrun. The unchanged shared
StreamRestRequestBudget remains authoritative for the rolling 15-request global ceiling, minimum request spacing,
and dynamic repair/parity allocation, so this recovers idle cadence without increasing Coinbase pressure. This
correction grants no Phase 3 acceptance credit until verified on tagged production.

**v3.38.15 production restart-accounting finding (2026-07-18):** fixed cadence used the full unchanged
15-request/minute rolling REST budget and cleared 30 series per minute (612 to 582 to 552 to 522), with zero
Coinbase 429s, rate-limit events, reconnects, fatal errors, or tracebacks. The planned fleet restart cohort still
could not meet the live five-minute gap SLA: 432 series remained degraded at 383 seconds and 492 series had recorded
a breach. This is an acceptance-accounting error rather than evidence of live continuity loss. Every process start
intentionally quarantines its partial first bucket, and the bounded global REST ceiling makes repairing hundreds of
those planned gaps inside 300 seconds mathematically impossible. The next correction captures only exact GAP series
marked by restored-bucket expiry while the restored pipeline quarantine is pending, blocks restart credit until that
cohort and warm-up
both clear, and excludes only that captured cohort from the live repair-SLA counter. A later gap, a gap outside the
captured cohort, or a repaired cohort member that gaps again remains subject to the normal 300-second SLA. Quantitative
evidence restarts when planned recovery completes, and restart credit still requires a newly streamed trade-bearing
candle afterward. This grants no Phase 3 acceptance credit until the correction is tagged and production-verified.

**v3.38.16 restart-cohort implementation (2026-07-17):** the pipeline now retains a separate bounded set for only
the partial product buckets created by checkpoint restore; reconnect and subscription-change quarantine never enter
that set. As each restore bucket expires, the pipeline records the exact configured series and bounded window it marks
GAP, then atomically reports only series whose entire current unresolved window still equals that startup window. An
additional live bucket on the same series therefore removes the exemption. Acceptance adds each exact series at most
once,
closes capture when every startup bucket expires, then permits the cohort only to shrink. The cohort blocks restart
boundary credit
and is excluded from repair-SLA breaches, but a later/outside gap or a repaired member that gaps again is tracked by
the normal five-minute SLA. When the cohort and WARMING state both clear, quantitative evidence resets before exactly
one newly streamed trade-bearing boundary is armed. Additive bounded telemetry reports capture state and cohort
membership. Tests cover delayed startup-gap materialization, reconnect exclusion, later live gaps, non-reentry,
post-recovery boundary proof, supervisor propagation, and quarantine expiry. Repository gates pass with 9,216 tests,
60 skips, zero failures/warnings, full flake8, TypeScript, file-size, JSON, and symbol-registry validation. Keep the
production restart and Phase 3 acceptance checklist items open until tagged live evidence verifies these semantics.

**v3.38.16 production atomicity finding (2026-07-18):** a fresh same-tag restore armed the restart challenge and
closed capture with 260 exact startup-window series. At 333 seconds, the cohort had shrunk to 200 and correctly showed
zero active or historical repair-SLA breaches, with no Coinbase 429, rate-limit, fatal, traceback, or acceptance
publication failures. By 674 seconds, the cohort had shrunk to 110 and active breaches remained zero, but the lifetime
breach counter had incorrectly advanced to 90. The supervisor read global GAP state synchronously, then awaited the
locked exact restart-window state; a repair completing between those reads could transiently pair stale GAP membership
with post-repair loss of restart identity, retroactively charging the old gap clock. v3.38.17 replaces those split reads
with one mutation-locked pipeline snapshot containing GAP, WARMING, exact restart identity, and pending quarantine.
This changes no repair selection, cadence, REST budget, or restart exemption rule. Restart/Phase 3 checklist credit
remains open until a tagged restart crosses the SLA boundary without false lifetime breaches and later completes the
post-ready streamed-candle challenge.

**v3.38.17 production repaired-clock finding (2026-07-18):** the tagged deploy restored and captured 260 exact
startup-window series with zero initial breaches. At 353 seconds, the cohort had shrunk to 185 and active breaches
were zero, but the lifetime counter had advanced to 15 despite zero reconnects and zero sequence gaps. Atomic pipeline
state was coherent; the remaining issue was ordering inside acceptance. A repaired exact member was removed from the
cohort, but its old gap clock remained until after breach accounting. If WARMING still blocked the overall restart
transition, no evidence reset cleared that clock, so each successful post-SLA repair was charged once and immediately
deactivated. v3.38.18 snapshots the pre-observation exempt cohort and removes clocks only for those members that are no
longer globally GAP before breach accounting. A member that loses exact identity but remains GAP because its window
expanded keeps its clock and normal live-SLA behavior. Focused tests reproduce continued WARMING, a repaired exempt
gap after 300 seconds, and the existing genuine live gap repaired after 300 seconds. Restart/Phase 3 credit remains
open pending tagged production verification and eventual post-ready candle completion.

**v3.38.18 production repaired-clock proof (2026-07-18):** the tagged Lightsail deploy captured and closed an exact
490-series startup cohort with zero initial breaches. Across minute samples the cohort shrank 490 -> 461 -> 433 ->
405 -> 377 -> 348 while the repaired counter rose 472 -> 614. Most importantly, after the oldest remaining startup
gap crossed the 300-second SLA boundary and reached 363 seconds, both lifetime and active repair-SLA breach counters
remained zero. Stream health simultaneously reported 42,895 messages, zero reconnects, zero sequence gaps, zero parse
failures, and no 429, rate-limit, fatal, or traceback journal matches. This is sufficient production evidence that
repaired exact startup gaps no longer create the false lifetime failure found in v3.38.17. The broader armed restart
challenge remains open because 1,256 series were still warming, the exact cohort had not fully repaired, and no
post-ready streamed candle had yet credited restart recovery.

The same uninterrupted run fully repaired the startup cohort at 08:42:55 UTC, about 23.5 minutes after service
start. The cohort reached zero, repaired-gap count reached 962, and lifetime/active repair-SLA breaches remained
zero throughout. Restart recovery correctly stayed pending with `restart_capture_next_bucket=false` because 1,575
strategy histories were still WARMING. The warming count then began declining after the gap-first queue drained;
this is the documented latest-candle checkpoint behavior, not a transport failure. Do not credit the armed restart
challenge until all histories are ready and the subsequent streamed boundary candle completes it.

**v3.38.18 production open-bucket repair finding (2026-07-18):** after the exact startup cohort cleared, a live
late-trade cohort grew to 168 degraded series and crossed the 300-second SLA despite zero reconnects, sequence gaps,
parse failures, Coinbase 429s, or rate-limit logs. One late one-minute correction was unconditionally marking every
configured enclosing timeframe GAP. At 09:08 UTC, 22 of the 42 remaining active breaches were `ONE_DAY` buckets for
the still-open UTC day; several still-open 4h/1h buckets had the same defect and could not possibly be repaired before
their own close. A separate read-only three-minute Coinbase sample of the 26 affected products observed 69 update
trades with 0.103-second p99 and 0.119-second maximum delivery lag, ruling out upstream transport delay as the primary
cause. v3.38.19 propagates a late correction only when the enclosing bucket's own close plus allowed-lateness deadline
has passed. The closed one-minute source remains GAP and blocks downstream rollup publication until authoritative
repair; a genuinely closed enclosing bucket still enters repair. Tests cover all seven production timeframes at an
open boundary, a closed three-minute control, and post-repair heartbeat publication of the deferred rollup. The REST
ceiling, selection cadence, account routing, strategy
conditions, and execution ownership are unchanged. This finding invalidates no quantitative window because history
was still WARMING, but it blocks restart/reconnect/acceptance credit until verified on the tagged correction.

**v3.38.19 production startup-subscription finding (2026-07-18):** the tagged correction eliminated the impossible
open 5m/15m/1h/4h/day repair gaps: the new startup cohort contained only `ONE_MINUTE` and its closed `THREE_MINUTE`
rollup. The run then exposed a separate planned-boundary accounting defect. Checkpoint restore began in one partial
minute, while the bounded multi-message subscription plan completed after the next minute started. Restore correctly
classified the first minute as planned restart quarantine, but each shard's first completed subscription used the
ordinary observation path and classified the second planned startup minute as a live gap. The exact cohort therefore
fell from 520 to roughly half while degraded state remained near the original size, and 227 live repair-SLA breaches
appeared despite zero reconnects, sequence gaps, parse failures, Coinbase 429s, or rate-limit events. v3.38.20 extends
only an already-restored product's exact restart quarantine through its shard's first successfully completed
subscription. An initial socket failure does not consume that one-time extension; every connection after the first
successful subscription remains an ordinary reconnect, and a product first added later cannot enter restart state.
Multiple planned minutes for one series retain exact bucket identity while repair still uses one bounded request
window. A remaining nonempty subset stays restart-exempt after partial repair, while any interior or outside live gap
immediately removes the exemption. Tests cover a crossed startup boundary, delayed initial connection, genuine
reconnect exclusion, later-product isolation, non-contiguous retry gaps, partial repair, and invalid reset/extend flags.
The REST budget, selection cadence, account routing, strategy conditions, and execution ownership remain
unchanged. This grants no Phase 3 acceptance credit until the tagged correction crosses the five-minute boundary in
production without false live breaches and the broader restart challenge later completes.

**v3.38.20 production crossed-boundary proof (2026-07-18):** the tagged Lightsail service was restarted with
checkpoint restore beginning at 10:16:52 UTC and the initial shard subscription completing after the minute boundary.
Once both planned buckets expired, current GAP state and the exact restart cohort closed at the same 520 series:
260 `ONE_MINUTE` and 260 `THREE_MINUTE`. This directly reproduces the v3.38.19 startup shape that previously caused
the exact cohort to fall to roughly half while live GAP state remained near 520. On v3.38.20 the two counts remained
equal and shrank together across production samples: 520 -> 490 -> 460 -> 430 -> 400 -> 370. At more than five
minutes after capture, repaired-gap count had reached 2,043 while lifetime and active repair-SLA breach counts both
remained zero. The same run processed 43,986 WebSocket messages with 260/260 intended products active, 100% request
and socket coverage, and zero reconnects, sequence gaps, out-of-order messages, parse failures, shadow-evaluation
failures, Coinbase 429s, or rate-limit events. The service remained active on exact tag v3.38.20 with `NRestarts=0`
(no unexpected restart). This closes the crossed-boundary startup-accounting correction only. Restart recovery remains pending with
1,234 histories still WARMING, so the same-cohort restart-completion, reconnect exercise, and evidence-sufficient
Phase 3 acceptance checklist items remain open.

**v3.38.20 production challenge-invalidation finding (2026-07-18):** after the crossed-boundary cohort fully
repaired at 10:36:19 UTC with zero lifetime or active breaches, history warm-up fell from 1,578 to 1,153 series while
restart recovery remained pending. At 11:33:51 UTC the acceptance window reset, `restart_recovery_pending` became
false, and `restart_recovery_count` remained zero while more than 1,100 histories were still WARMING. The service had
continuous WebSocket traffic, zero reconnect/sequence/parse counters, no Coinbase 429 or rate-limit events, and no bot
row update in the surrounding database window. Existing schema-v4 telemetry could not distinguish a requirement-set
change from a live observation gap or another reset path after the snapshot was overwritten. v3.38.21 adds additive,
tenant-free `window_reset_reason` and process-local `window_reset_count` fields. Reasons distinguish initial series
configuration, missing/incompatible/stale restart snapshots, restore exceptions, requirement membership changes,
live continuity gaps, history readiness transitions, restart-ready transitions, and successful restart restore. No
reset behavior, threshold, evidence counter, strategy route, execution owner, or Coinbase request limit changes. The
invalidated v3.38.20 run earns no restart-completion credit; use the new reason telemetry to investigate any recurrence
before attempting the bounded reconnect exercise.

**v3.38.21 production reset-observability proof (2026-07-18):** tagged Lightsail production deployed healthy in
combined shadow mode at 11:58:44 UTC with stream execution still disabled. The schema-v4 acceptance snapshot
immediately published `window_reset_reason=restart_restored` and process-local `window_reset_count=2`, proving the
new tenant-free fields are live and that this startup restored rather than discarded the prior evidence state. All
267 intended products were active across six connected shards with 100% request/socket coverage, zero reconnects,
sequence gaps, out-of-order messages, parse failures, or health alerts. The armed exact restart cohort then drained
1,482 -> 1,395 -> 1,312 -> 1,225 -> 1,142 -> 1,060 -> 978 -> 898 -> 724 -> 563 -> 398 -> 312 -> 144 -> 66 -> 0
while repaired-gap count rose 9 -> 1,491. It fully cleared at 12:23:19 UTC; reset reason/count remained unchanged and
repair-SLA breach count remained zero throughout. Repeated repair-error summaries correlated with valid HTTP 200
empty-candle responses on thin markets, not Coinbase 429/rate-limit events, and the bounded queue continued to
converge without widening REST pressure. History warm-up is still in progress and restart recovery remains pending
with count zero, so this proves deployment, reset observability, and exact-cohort repair only; it grants no
restart-completion, reconnect-exercise, or Phase 3 acceptance credit yet.

**v3.38.21 production unchanged-content finding (2026-07-18):** after the exact restart cohort cleared with zero
breaches, an ordinary live late-trade cohort appeared. By 12:36 UTC it contained 296 degraded series and 24 lifetime
repair-SLA breaches despite 267/267 active products, zero reconnects or sequence gaps, and no Coinbase 429/rate-limit
events. The persistent members were bounded content-change repairs: Coinbase REST repeatedly returned the same
non-synthetic OHLCV already stored for replayed or already-incorporated trades. The store intentionally required a
content difference, so authoritative equality could never prove the bucket and exponential retry backoff carried it
past five minutes. This invalidates the v3.38.21 quantitative acceptance generation. v3.38.22 treats the third
successful authoritative unchanged response as settled, which occurs on the existing 0/60/180-second retry cadence
before the 300-second SLA. Confirmation state lives beside the captured content-gap baseline and is isolated by exact
product, timeframe, and bucket; changed content still proves immediately, while synthetic fills, empty windows,
sibling buckets, resolved generations, and removed configuration cannot contribute or leak confirmation. This adds no
Coinbase request, changes no repair cadence or physical ceiling, and grants no production credit until tagged live
evidence verifies the correction.

**v3.38.22 initial production proof (2026-07-18):** tagged Lightsail production deployed healthy at 14:01 UTC in
combined shadow mode with stream execution disabled. The planned startup cohort reached 266 degraded/exact-restart
series, then drained through 206 -> 161 -> 131 -> 116 -> 86 -> 56 -> 41 -> 11 -> 0 while repaired-gap count rose
101 -> 367. It fully cleared by 14:24 UTC with zero lifetime or active repair-SLA breaches, stable
`window_reset_reason=restart_restored` / `window_reset_count=2`, 266/266 active subscription coverage, zero reconnects,
sequence gaps, out-of-order messages, parse failures, health alerts, Coinbase 429s, or rate-limit events. The next ten
post-startup minutes had no ordinary degraded series or new repair work, zero breaches, and history warm-up declined
1,641 -> 1,557 without an evidence reset. This proves the tagged deployment, unchanged startup isolation, and no
immediate transport/repair regression. It does not yet grant specific unchanged-content production credit because no
natural three-match content-gap event occurred in the observation window; restart completion, bounded reconnect, and
Phase 3 acceptance gates remain open.

**Settled-generation backoff correction (2026-07-18):** the v3.38.22 store correctly removed an exact gap after its
third authoritative unchanged-content confirmation, but the supervisor independently classified the raw REST page as
unchanged and retained that series' exponential-backoff deadline after the store was healthy. A later unrelated gap
on the same product/timeframe could therefore inherit up to the previous generation's bounded delay. v3.38.24 makes
post-apply pipeline health authoritative for backoff and captures that state under the candle mutation lock before
checkpoint I/O: unresolved first and second confirmations remain degraded and back off normally, while the settled
third confirmation clears both the failure count and retry deadline. A new gap arriving during checkpoint persistence
therefore starts a new generation without inheriting the resolved attempt's delay. This changes no Coinbase request
ceiling or cadence and grants no additional production acceptance credit until tagged live proof.

**Adaptive Coinbase throttle feedback (2026-07-18):** v3.38.24 production returned six public candle `429`s while
the stream coordinator remained inside its fixed 15-physical-request rolling-minute ceiling. The fixed cap prevented
hidden retries but treated each rejection as a series-local repair failure, so unrelated queued series continued at
the same rate and neither health nor the durable acceptance checker could prove a throttle-free evidence window.
v3.38.25 routes the exact `PublicRateLimitError` back to the one shared repair/parity budget: all owners pause for 60
seconds, the effective ceiling drops by 20% to a bounded five-request/minute floor, and one request/minute of breadth
returns per ten clean minutes up to the unchanged 15-request maximum. Non-429 transport and coverage errors do not
reduce capacity. Health publishes the effective ceiling, window usage, owner totals, cooldown, and process-local
throttle count with an active alert. The durable acceptance tracker records every rejection and starts a new evidence
generation at that boundary; parity resets to the identical generation, and the checker fails closed while cooldown
is active or throttle evidence is malformed. Execution remains disabled and account routing, bot conditions, repair
priority, and the maximum Coinbase ceiling are unchanged. This grants no production acceptance credit until the
tagged release demonstrates a clean recovery window.

**v3.38.25 failed-start finding and rollback (2026-07-18):** the tagged deploy stopped the combined service before
startup, then failed closed because lifecycle attached the parity observer through a nonexistent
`CandleParityService.reference_backfill` attribute. Unit wiring used a permissive `MagicMock`, so the invalid concrete
contract was not exercised. Production was immediately checked out at the last known-good `v3.38.24` tag and returned
healthy with stream execution still disabled. v3.38.26 retains the concrete `BoundedCandleBackfill` in lifecycle,
passes it into `CandleParityService`, and attaches the shared observer directly to that retained object. A new test
starts lifecycle with the real parity service and proves both repair and parity backfills share the observer. The
failed `v3.38.25` process produced no trading loop or acceptance evidence and grants no rollout credit.

**Process-wide public throttle feedback (2026-07-18):** after v3.38.26 started cleanly, production logged public
Coinbase `429`s for both subscribed and non-subscribed products while the stream budget still reported zero events.
The rejections came through ordinary retrying public market-data paths, which intentionally sat outside the stream's
15-request/minute repair/parity coordinator; the earlier observer therefore could not see aggregate process pressure.
v3.38.27 adds a thread-safe subscription at the public HTTP boundary so every physical public `429`, including a
legacy/paper candle or ticker request, schedules the same stream cooldown, adaptive ceiling reduction, acceptance
generation reset, and parity reset on the stream owner loop. Coordinator-owned candle calls suppress the global
notification and retain their exact local observer, preventing one rejection from being counted twice. The
subscription is installed only after acceptance-safe supervisor startup and is removed on shutdown. This does not
serialize ordinary multi-bot requests behind the stream queue, change pair selection or strategy conditions, increase
the 15-request ceiling, or enable execution. The observed v3.38.26 events grant no acceptance credit because that
release could not record them;
tagged v3.38.27 production evidence must prove feedback and a subsequent clean convergence window.

**v3.38.27 tagged production throttle proof (2026-07-18):** the canonical Lightsail deploy started the combined
service at `2026-07-18T16:46:54Z` with all six shards connected, 261/261 subscriptions, stream execution disabled,
and the shared REST ceiling initially clean at 15/minute. Five natural ordinary public candle `429`s arrived from
`16:56:03Z` through `16:57:03Z` for both subscribed and non-subscribed products. The process-wide observer recorded
exactly five budget and durable acceptance events, reset the evidence window to `coinbase_rate_limit` at the last
physical rejection, activated `stream_rest_rate_limited`, paused all stream REST owners, and reduced effective
capacity to the bounded five-request/minute floor. At `16:59:43Z` cooldown was zero, the alert had cleared, the rolling
window contained exactly five requests, no later `429` had appeared, and execution remained disabled. This proves
aggregate public feedback, single physical-event accounting, adaptive pause/reduction, and bounded resumption on the
tagged release. It does not grant Phase 3 acceptance: the restart cohort was still warming, parity remained at zero
capacity behind repair, and the quantitative, restart-completion, and reconnect gates remained open.

**Adaptive-batch repair-SLA finding and correction (2026-07-18):** the same v3.38.27 evidence generation exposed a
second-order cadence defect after the process-wide feedback correctly reduced effective capacity to five requests per
minute. Repair selection still admitted the configured maximum of fifteen physical pages into one atomic batch, then
waited for permits across roughly three rolling windows before applying any completed histories. With no additional
Coinbase rejection after `16:57:03Z`, six ordinary live series crossed the 300-second repair SLA: one- and three-minute
AMP-USD, VIRTUAL-USD, and WLD-USD. This invalidates that acceptance generation even though the shared rolling ceiling
itself remained intact. v3.38.28 snapshots the post-reallocation budget and limits each repair batch to the smaller of
the current effective global ceiling and repair-owner allowance. Fair priority/warming cursors retain all deferred
work; a history needing more pages than a temporary adaptive allowance is deferred rather than mislabeled as a
permanent oversized error, while the configured fifteen-page hard maximum remains authoritative. Focused regressions
and the complete 948-test market-stream suite prove the bounded selection and unchanged fair/pagination behavior. The
fix raises no Coinbase ceiling, changes no strategy condition or account route, and grants no acceptance credit until
a fresh tagged production generation proves live repair cadence and convergence.

**v3.38.28 tagged adaptive-floor proof (2026-07-18):** the canonical Lightsail backend deploy started the exact
`v3.38.28` tag at `17:24:38Z` with all six shards connected, 261/261 subscriptions, stream execution disabled, and
zero evaluator failures. Six natural ordinary public `429`s from `17:31:03Z` through `17:35:04Z` exercised the new
batch path without synthetic load: process-wide feedback reduced the effective stream ceiling from fifteen to nine
and then to the five-request/minute floor, reset acceptance once per physical rejection, and cleared cooldown/alerts
normally. At the floor, repair batches completed at `17:36:10Z`, `17:37:14Z`, `17:38:12Z`, `17:39:29Z`, and
`17:40:33Z` rather than retaining the old fifteen-page atomic selection. At `17:41:03Z`, 359.7 seconds after the
last rejection, the rolling window contained exactly five stream REST requests, effective capacity remained five,
all 261 subscriptions remained active, evaluator overflow/failure/timeout counts remained zero, and both active and
lifetime repair-SLA breach counts remained zero. This proves adaptive global feedback, bounded floor operation, and
post-throttle repair application beyond the live 300-second SLA boundary on the tagged release. It does not complete
Phase 3: the exact restart cohort still had 1,343 WARMING and 269 degraded series, restart recovery was pending,
parity had not begun, and the quantitative/reconnect gates remained open. Paper and real execution remain disabled.

**v3.38.28 mixed restart/live gap-clock finding and correction (2026-07-18):** continued tagged observation showed
the adaptive repair cohort converging from 269 to 115 degraded series while its effective limit recovered from five
to seven requests/minute without another Coinbase rejection. Four apparent live repair-SLA breaches then appeared.
The affected series had held exact planned restart gaps since `17:35:05Z`, correctly exempt from the live 300-second
SLA while 1,491 other histories remained WARMING. When a later live bucket expanded one of those same series beyond
the exact restart window, acceptance correctly removed restart exemption but retained the old exempt gap timestamp,
making the new live generation appear more than twenty minutes old immediately. v3.38.29 resets the repair clock
only for a still-degraded series transitioning from the exact restart cohort to non-exempt live repair; unrelated
gaps and already-recorded lifetime breaches remain unchanged, and the new clock still fails closed after 300 seconds.
A regression holds the planned restart gap beyond its SLA while another series keeps readiness blocked, introduces
the same-series live expansion, proves no immediate breach, and then proves the genuine overdue breach. The
v3.38.28 generation is invalid and grants no Phase 3 credit; a fresh tagged generation is required.

**v3.38.29 natural EOF capacity finding and dual-source correction (2026-07-19):** an overnight tagged observation
processed more than 4.6 million WebSocket messages and approximately 1.99 GB without evaluator failures, timeouts,
overflow, sequence gaps, parse failures, service restarts, or execution activation. It nevertheless recorded 23
natural Coinbase EOF reconnects, concentrated on logical shards 3 and 4. Before a later process-wide rate-limit reset,
a captured health snapshot proved 216 active gaps, 240 lifetime repair-SLA breaches, an oldest gap near 1,789 seconds,
and an adaptive REST ceiling of seven requests/minute. At that ceiling a disconnected 44-product cohort can obtain at
most 35 one-page repair permits in 300 seconds, so selection changes cannot satisfy the fixed SLA without either
raising Coinbase pressure or relabeling genuine unavailability. This invalidates the v3.38.29 acceptance generation.

The corrective implementation keeps six logical product cohorts but gives each two independent physical
market-trade sources. The primary also carries ticker/status; the secondary carries only market trades. Confirmation
and sequence state are source-specific, one-source loss leaves candle ingestion live on the alternate, and only the
last clean-source transition quarantines products. Subscription deltas reach both sources, the bounded recovery
exercise closes both sources, and the acceptance/recovery gates require 100% redundant confirmation. A one-hour
closed-bucket trade-ID retention layer suppresses delayed duplicate replay after the high-volume rolling ring evicts
an ID. The feature does not raise or bypass the adaptive REST ceiling and remains shadow-only in production until a
tagged run proves redundant coverage, natural one-source continuity, resource headroom, and a genuine both-source
recovery. Closed-bucket replay protection is hard-capped at 250,000 retained trade IDs; oldest buckets evict
fail-closed into ordinary late-trade repair, while occupancy and lifetime capacity evictions are published and any
eviction blocks Phase 3 acceptance and the bounded recovery exercise. Last-source sequence loss now uses the same
exactly-once open-bucket quarantine as last-source EOF, and reconnect proof cannot complete until both sources are
confirmed again. Phase 3, paper canary, and real execution remain open.

**v3.39.0 delayed-source replay finding (2026-07-19):** the tagged dual-source deployment held 100% logical and
redundant coverage across all 284 products and all 12 physical sockets, with no reconnect or sequence gap. Its
15-minute Lightsail resource sample passed all 15 gates at 41.37% CPU, 751,632,384-byte peak service memory,
68,201 bytes/second WebSocket ingress, and 3,710,589-byte peak stream Redis usage. After the original ten-minute
closed-ID window expired, however, a lagging source delivered 2,786 already-closed trades and created hundreds of
false multi-timeframe repair gaps despite only about 10,000 of the 250,000 retained-ID capacity being occupied.
The production evidence therefore disproves the ten-minute assumption and invalidates the v3.39.0 acceptance
generation. The default retention is extended to one hour while the hard capacity ceiling and fail-closed eviction
gate remain unchanged; tagged production must prove the longer window before any recovery exercise or canary.

**v3.39.1 process-wide public pacing finding (2026-07-19):** the one-hour replay correction crossed the former
failure point with 256,257 messages, 51,443 duplicates suppressed, zero late trades at that boundary, zero capacity
evictions, zero repair-SLA breaches, and 100% redundant coverage. A second 15-minute resource sample passed all 15
gates at 42.53% CPU, 683,458,560-byte peak service memory, 69,964 bytes/second WebSocket ingress, and
3,766,268-byte peak stream Redis usage. The run nevertheless accumulated repeated Coinbase 429s even after the
stream-owned repair budget reached its five-request/minute floor. Logs proved unrelated legacy candle and ticker
requests still used the public transport's 200 ms spacing and bypassed the stream rolling permit. Audit then found
that a 429 or transport retry bypassed that shared slot reservation and could collide with an already scheduled
request. Every physical attempt now reserves its own slot while the five-request-per-second baseline is retained;
slowing every request to one per second was rejected because a 284-product cold warmup would exceed the 60-second
one-minute candle TTL before completing. The v3.39.1 quantitative generation is invalid, and tagged production must
prove that retry-safe pacing prevents further throttling before recovery or canary credit.

**v3.39.2 physical-emission finding (2026-07-20):** tagged production reproduced the public throttle pattern
within four minutes: `PYR-USD` and `PYTH-USD` candle requests both received 429 responses at 07:09:03 UTC
despite every retry reserving a fresh transport slot. The reservation queue advanced by 200 ms, but an event-loop
stall could wake multiple already-reserved sleepers together and let their physical requests start as a burst. A
second process-wide fence now records the actual request-start time under the same loop-agnostic lock and makes a
late sleeper re-wait until the preceding physical request is at least 200 ms old. This retains the breadth-safe
five-request-per-second baseline while preventing delayed slot coalescence. The 15-minute resource sample still
passed all 15 gates at 39.52% CPU, 734,408,704-byte peak service memory, 68,691 bytes/second WebSocket ingress, and
3,797,034-byte peak stream Redis usage with no restart, leader loss, OOM, or API failure; the same window nevertheless
recorded 48 pair watchdog timeouts. The v3.39.2 generation is invalid and grants no Phase 3, recovery, parity, or
canary credit; tagged production must prove the physical-emission fence.

**v3.39.3 bounded-warmup finding (2026-07-20):** the physical-emission fence crossed every earlier throttle
boundary with zero Coinbase 429s, zero API failures, and zero pair watchdog timeouts through the first 12 minutes.
The 15-minute Lightsail sample passed all 15 resource gates at 39.07% CPU, 677,810,176-byte peak service memory,
68,757 bytes/second WebSocket ingress, and 3,794,660-byte peak stream Redis usage with no restart, leader loss, or
OOM. At 07:46:39 UTC, however, broad bot scans began timing out in clustered batches and accumulated 60 pair
watchdog failures by 07:48:52 UTC while the public transport still reported zero 429s. Code tracing showed the
legacy monitor built shared warmup requirements from all 382-392 configured products for each due wide bot before
the authoritative fair slice limited actual evaluation. A proposed raw-pair slice preview was rejected because
availability/category gates and warmup-driven pair-quality changes could make the later evaluated slice differ and
nearly double REST work. Eager cycle warmup and its snapshot bypass are therefore removed. Bots now fetch on demand
only after availability, category, rebalancer, stream-ownership, open-position, and fair-slice decisions are final.
The existing process-wide TTL candle cache continues to reuse sufficient histories across bots, and per-key locks
serialize same-market cache misses; callers that require a deeper history may correctly make a second serialized
fetch. Timeout carry-forward, rotation state, strategy conditions, and the five-request-per-second public pacing
limit are unchanged. This correction grants no Phase 3 or canary credit until a tagged production run proves the
late watchdog batches are gone.

The fixed pre-release baseline was extended through 08:18:43 UTC: the same `v3.39.3` process accumulated 427
`Pair task timed out after 120s` events while retaining zero Coinbase 429s, zero service restarts, 100% logical and
redundant subscription coverage, and a passing repair-SLA check. The machine-readable Phase 3 checker still failed
15 gates, including history readiness, evidence volume, parity coverage/volume, restart recovery, and reconnect
recovery. The post-`v3.39.4` comparison must use the same exact log pattern and must not treat throttle-free transport
alone as breadth success.

**v3.39.4 on-demand REST finding (2026-07-20):** removing speculative cycle warmup did not solve aggregate
authoritative REST contention. The tagged generation accumulated 42 pair watchdog timeouts by minute four and 270
by minute fifteen, with zero Coinbase 429s, zero bot-level watchdogs, zero tracebacks, and zero service restarts.
The stream acceptance snapshot simultaneously moved repaired restart gaps into cold-history warming, reaching 1,433
warming series with no restart or reconnect completion. Audit found that the legacy transport lets bot cache misses
reserve an unbounded tail of future 200 ms slots. Stream repair consumes its strict 15-request/minute permit before
joining that same tail, so a permit is not proof of timely physical emission. Only lifecycle-wired repair and parity
calls holding the shared coordinator permit now skip the future-reservation tail, register as physical-priority
waiters, and still pass through the unchanged process-wide 200 ms actual-emission fence. Standalone backfills remain
ordinary traffic, and priority construction without a permit is rejected. Ordinary requests yield while bounded work
is physically waiting; cancellation releases the waiter count in `finally`, retries remain coordinator-owned, and no
path can raise total Coinbase throughput. Repair warnings also publish at most three public product/timeframe error
samples with each reason capped at 160 characters, making history failures diagnosable without unbounded logs or
tenant data. The `v3.39.4`
generation grants no Phase 3 or canary credit; tagged production must prove priority requests complete promptly,
Coinbase remains throttle-free, history warming converges, and legacy watchdog pressure does not worsen.

**v3.39.5 tagged priority proof and remaining cold-history finding (2026-07-20):** the canonical Lightsail backend
deploy started the exact `v3.39.5` tag at `13:32:13Z` in the combined role with all 266 intended products at 100%
logical and redundant subscription coverage. At the comparable four-minute checkpoint it had 30 pair watchdogs,
down from `v3.39.4`'s 42, with zero Coinbase 429s, bot watchdogs, tracebacks, service restarts, or repair-SLA breaches.
At 15 minutes it had 255 pair watchdogs versus `v3.39.4`'s 270, still with zero Coinbase 429s, bot watchdogs,
tracebacks, or restarts. The repair coordinator completed its configured 15 requests in every rolling minute and
240 requests total; bounded response samples appeared each minute, proving prioritized requests reached Coinbase
instead of remaining behind the legacy reservation tail. The responses exposed the remaining blocker: many quiet
or thin product windows returned valid empty candle pages or could not establish the causal prior close needed to
synthesize history safely. At `13:47:59Z`, 1,306 series remained WARMING, 388 were degraded, availability was
84.108199%, and 224 active / 256 lifetime repair-SLA breaches invalidated the acceptance generation. Restart and
reconnect recovery counts remained zero and parity could not start while history was cold. The priority transport
change is therefore production-safe and modestly reduces legacy timeout pressure, but it does not complete Phase 3.
Do not enable a canary or raise the 15-request/minute ceiling from this evidence. Preserve the uninterrupted tagged
generation so completed histories persist, then distinguish bounded cold-start convergence from a stalled
sparse-history cohort before changing repair planning or request capacity. By `14:05:49Z`, after 34 uninterrupted
minutes, degraded series had fallen from 388 to 122, active breaches from 224 to 102, and repaired gaps had risen
from 1,356 to 1,622 across 510 coordinated requests with zero rate-limit events. WARMING rose to 1,563 as repaired
gaps transitioned into insufficient-history state, proving fair progress rather than a dead queue while isolating
history normalization as the next constraint.

**v3.39.5 empty-window normalization finding and v3.39.6 correction (2026-07-20):** continued tagged observation
showed the priority lane rotating fairly across products while bounded diagnostics repeatedly reported
`REST backfill returned no candles` for exact quiet buckets. Read-only Coinbase samples confirmed those same
300-minute context pages contained real candles before the requested bucket. `_fetch_source_history` identified the
valid prior close, then filtered to the requested window and returned early when that window had no trade candles,
preventing the existing causal gap-fill helper from synthesizing the REST-proven quiet interval. v3.39.6 removes
that early discard and extends the shared rollup contract with explicit product/source identity for an entirely
quiet authoritative window. A finite positive prior close produces correctly aligned zero-volume synthetic candles;
a missing, invalid, non-positive, or non-finite prior still returns no history or fails closed. Existing store rules
continue to reject synthetic candles as proof of a content-change gap. The correction adds no REST request, changes
no coordinator limit, and touches no account-scoped state. Focused tests cover direct helper behavior, invalid priors,
same-timeframe history, and exact bounded-gap normalization. Production remains on `v3.39.5`, so this grants no new
Phase 3 or canary credit until a tagged generation proves that the sparse cohort drains without throttling.

**v3.39.6 tagged quiet-window proof and startup timing finding (2026-07-20):** the canonical Lightsail deploy
started exact tag `v3.39.6` at `14:44:39Z` in combined shadow mode with 266/266 products confirmed on both
physical sources. At 14 minutes it had repaired 2,300 gaps and reduced active breaches to 114, compared with 224
at the comparable v3.39.5 sample, while retaining zero Coinbase 429/rate-limit events, reconnects, sequence gaps,
parse failures, bot watchdogs, tracebacks, or service restarts. That improvement proves the quiet-window correction
is useful but does not validate the generation: 114 gaps still crossed the 300-second live SLA. The candle builder's
late-after-close counter jumped to 648 during startup and then remained exactly flat. A separate read-only two-minute
Coinbase sample across all breached products observed 2,500 snapshot trades and 171 update trades with 0.167-second
p99, 0.324-second maximum source lag, and zero updates older than 62 seconds. The evidence isolates local sequential
processing of the large dual-source startup snapshots: an update can be read locally just after the one-second
deadline even though Coinbase published its envelope before that deadline. v3.39.7 preserves the strictly parsed
envelope publication timestamp for deadline classification and as a feed-progress watermark. The pipeline advances a
physical source's watermark only after ingesting that envelope, closes each shard against the minimum watermark across
its active redundant sources, and atomically removes disconnected sources so failover continues without indefinite
stalling. This prevents a fast source from publishing a bucket ahead of a second source's queued source-timely update.
Local receipt time remains authoritative for future-skew checks, recorded publication time, health, and acceptance
latency; an already-published bucket still enters fail-closed content repair. Focused parser, builder, pipeline, and
supervisor tests reproduce local queue delay, consecutive and cross-source queued updates, pre-deadline heartbeats,
source disconnect progress, shard isolation, source-late updates, restored closed buckets, and future-skew isolation.
No REST request, coordinator capacity, account state, strategy condition, or execution owner changes. This invalid
v3.39.6 generation grants no Phase 3/canary credit.

The required v3.39.6 900-second read-only resource sample did pass every budget check: 47.18% aggregate CPU,
588,484,608-byte service peak memory, 4,095,456-byte peak stream Redis usage, 95,349 bytes/second WebSocket ingress,
0.076-second maximum API latency across 30/30 healthy fixed-cadence probes, and zero restart, leader-loss, or OOM
events. Retain this as capacity evidence only; repeat or pair it with the eventual passing quantitative generation
before setting `--resource-budget-reviewed`.

**v3.39.7 tagged watermark finding (2026-07-20):** exact tag `v3.39.7` started on Lightsail at `15:36:57Z`
with 265/265 products confirmed on both sources, zero reconnects, sequence gaps, parser failures, Coinbase rate-limit
events, watchdogs, tracebacks, service restarts, or alerts. The source watermark eliminated the former immediate
startup symptom: `late_after_close` stayed zero through the first drained boundary, and the first 39 published candles
were all on time. By 319 seconds, however, periodic REST warming had advanced the builder's restored close fence while
the source watermark was still draining; `late_after_close` then rose to 1,577 even though all 153 emitted closes were
on time. This proves source-coordinated `close_ready` alone is insufficient because `apply_backfill` can independently
publish the same logical bucket. v3.39.8 retains authoritative history warming but advances the builder's restored
one-minute fence only through the product's current close-safe source watermark. A product remains pending before its
first active-source envelope, and adding or reactivating a redundant source resets the product watermark for that
shard until the source initializes. When REST history already contains the eventual non-synthetic stream-close
bucket, the pipeline reuses that authoritative candle for close evaluation rather than overwriting it, throwing a
published-candle conflict, or manufacturing another repair; same-bucket synthetic carry-forwards yield to real stream
closes at both one-minute and rolled-up timeframes without proving or clearing repair state. Higher-timeframe due checks
use the same source watermark, and an existing authoritative rollup is delivered once when its close boundary arrives.
Focused tests reproduce live backfill/source queue ordering, pending activation, partial safe-history restoration,
authoritative reuse, synthetic replacement, rollup delivery, and requirement-removal cleanup. A read-only follow-up
at 984 seconds still showed 265/265 redundant coverage, zero reconnects, sequence gaps, parse failures, REST
budget rate-limit events, or alerts, while `late_after_close` had reached 3,557, corroborating that the unfenced
backfill race continued after the first sample. The v3.39.7 generation is invalid and grants no Phase 3 or canary credit.

**v3.39.8 tagged reconciliation finding (2026-07-20):** exact tag `v3.39.8` started on Lightsail at
`16:11:31Z` in combined shadow mode with no service restart, Coinbase throttle, reconnect, sequence, parse,
watchdog, or traceback event. Its first source-safe window emitted 192/192 expected candles with 100% availability
and on-time publication, but `late_after_close` rose to 1,652 by 156 seconds and 4,739 by 358 seconds while
availability fell to 48%. A separate 90-second read-only Coinbase WebSocket sample across all 265 products observed
1,556 envelopes and 2,990 update trades with zero source-late trades, timestamp regressions, or heartbeat overtakes;
maximum trade publication lag was 0.439 seconds. This rules out ordinary exchange publication delay in that sample
but does not identify which local fence rejects the production trades. v3.39.9 therefore adds bounded aggregate
causal counters for source-timely trades rejected by an already-published fence, source-late trades rejected by that
fence, and deadline-late trades rejected before publication. The health contract validates that these categories sum
exactly to the existing late-after-close total. The diagnostic adds no product identifiers, REST traffic, account
state, strategy behavior, or execution path. The v3.39.8 generation is invalid and grants no Phase 3 or canary credit.

**v3.39.9 causal attribution and restart-cohort finding (2026-07-20):** exact tag `v3.39.9` started on
Lightsail at `16:39:33Z` in combined shadow mode with 265/265 products confirmed on both physical sources. By
150 seconds, all 915 late-after-close updates were source-late and already published; source-timely/published and
unpublished/deadline-late counters remained zero. The total then stayed exactly 915 through the 439-second sample,
proving a bounded initial-subscription replay rather than a continuing watermark race. Nevertheless those historical
updates entered the ordinary live gap cohort: at 439 seconds the generation had 69 active five-minute repair-SLA
breaches, 64.54% availability, and 85.15% on-time publication. The service remained healthy with zero current-
generation Coinbase rate-limit events, cooldown, reconnects, sequence gaps, parse failures, watchdogs, tracebacks,
or alerts; the restored acceptance counter's prior 152 rate limits last occurred at `07:09:03Z`. v3.39.10 retains
the exact per-product process-restore cutoff and adds an affected timeframe bucket to restart recovery only when its
publication deadline was already past at that cutoff. Such gaps remain fail-closed and consume the bounded REST
repair queue, including when first discovered after the initial quarantine capture closes. Post-start buckets, new
products without a restart cutoff, series containing any live gap, and repaired series attempting to re-enter the
cohort retain the live SLA. The v3.39.9 generation is invalid and grants no Phase 3 or canary credit.

**v3.39.10 tagged restart-attribution proof and live-priority finding (2026-07-20):** exact tag `v3.39.10`
started on Lightsail at `17:03:27Z` with full 265/265 dual-source coverage. At the matched 440-second boundary,
active and cumulative live repair-SLA breaches were both zero, compared with 69 active and 73 cumulative on
v3.39.9. Availability improved from 64.54% to 80.15% and on-time publication from 85.15% to 94.95%; 386 exact
restart-recovery series remained fail-closed and warming. The 2,327 late-after-close total comprised 2,323
published/source-late startup updates and four unpublished/deadline-late updates, with no source-timely/published
rejects. Startup replay then remained flat. By 521 seconds the four genuinely live gaps had crossed the five-minute
SLA because the single priority rotation still placed them behind hundreds of exact restart gaps: availability was
84.83%, active/cumulative breaches were 4/4, and restart recovery had fallen to 375 series. Both samples retained
zero current-generation Coinbase rate-limit events/cooldown, reconnects, sequence gaps, parser failures, alerts, or
service errors. v3.39.11 therefore partitions the existing bounded repair selector into independently rotating live-
gap, exact-restart-gap, and warming tiers in that order. It does not change the adaptive per-run request limit, shared
15-request-per-minute ceiling, REST coordinator, gap proof, account routing, strategy conditions, or execution.
The v3.39.10 generation validates restart attribution but remains quantitatively invalid and grants no Phase 3 or
canary credit.

**v3.39.11 tagged live-priority and resource evidence (2026-07-20):** exact tag `v3.39.11` started on Lightsail
at `17:42:37Z`. At 560 seconds it retained 265/265 logical and redundant product coverage while reducing exact
restart recovery from 250 to 145 series, with zero active/cumulative live repair-SLA breaches, current-generation
Coinbase throttles/cooldown, alerts, reconnects, sequence gaps, or parser failures. No natural live gap occurred in
that sample, so deterministic selector tests remain the direct live-over-restart ordering proof; production proves
the unchanged shared 15-request/minute ceiling and continued restart breadth. A separate read-only 900.03-second
resource window passed every automated budget gate: 46.06% aggregate service CPU, 567,119,872-byte peak service
memory, 4,251,014-byte peak stream Redis usage, 78,772.59-byte/second WebSocket ingress, 0.0911-second maximum API
latency across 30 cadence-valid probes, and zero service restarts, OOMs, or trading-leader losses. This is valid
resource/headroom evidence for v3.39.11 but does not grant quantitative Phase 3 credit or replace a final-tag
resource review. The completion audit then found that the documented 10,000 paired shadow/REST strategy-decision
gate was not consumed by `assess_acceptance`; v3.39.12 adds exact-generation aggregate baselines and makes that
gate mandatory before paper-canary admission. Raw comparison state remains exact-account scoped, while health and
the assessor receive only tenant-free totals.

**v3.39.12 decision-gate deployment evidence (2026-07-20):** exact tag `v3.39.12` started on Lightsail at
`18:34:40Z`; the combined service and public health endpoint were healthy on that exact tag. The first tagged
health publication retained 265/265 requested, active, and redundantly active products with zero current-generation
Coinbase throttling. Decision evidence version 1 started at `2026-07-20T18:34:42.745793Z`, exactly matching the
authoritative acceptance `window_started_at`, and exposed only tenant-free aggregate counters. The production
acceptance checker failed closed with zero post-baseline decision comparisons: `decision_evaluation_available`,
`decision_evidence_generation`, `decision_context_identical`, and `no_coinbase_throttling` passed, while
`decision_sample_volume` and `decision_match_99_9` failed as required. This verifies deployment and admission
semantics only; the warming, quantitative parity/decision, restart, reconnect, and canary gates remain open.

**v3.39.12 sparse-history stall and v3.39.13 correction (2026-07-20):** after an uninterrupted production run,
the intended universe expanded safely from 265 to 269 products with 100% logical and redundant coverage, but that
membership change correctly invalidated the armed restart challenge. At `01:42:45Z`, 117 histories remained WARMING
and 246 GAP series had crossed the repair SLA while the adaptive stream budget still reported zero current rate-limit
events, zero cooldown, and an effective 15-request/minute ceiling. Logs showed the bounded fair rotation repeatedly
reaching thin products but failing with `authoritative leading candle fill requires a prior close`; several sparse BTC
pairs also returned valid empty fine-grained pages. This generation is quantitatively invalid and grants no Phase 3
credit. v3.39.13 keeps the first fine-grained attempt unchanged, remembers only the bounded public series that proved
unseeded, and plans one aligned hourly context page for sub-hour sources or daily context page for hour/day sources on
the next retry. The coarse page ends before the retried fine window begins, so only a real causal close can seed quiet
candles. Every fine and coarse page is selected, permitted, and charged before another series enters the fair slice;
malformed, empty, or still-unseeded data remains fail-closed. Learned keys survive per-series backoff in a
process-local 5,000-series FIFO cap and contain no account data. Tagged production must prove convergence and zero
throttling before any acceptance credit.

**v3.39.13 tagged coarse-seed and final resource evidence (2026-07-20):** the canonical Lightsail backend deploy
started exact tag `v3.39.13` at `02:10:43Z` in the combined role. It confirmed all 269 intended products on both
physical market-trade sources, restored the same-cohort restart challenge, retained the unchanged effective
15-request/minute cap, and reported zero current rate-limit events, cooldown, telemetry failures, service restarts,
or alerts. From 77 to 1,084 seconds, degraded histories fell 538 -> 96, repaired gaps rose 0 -> 795, and active plus
cumulative repair-SLA breaches remained zero. WARMING rose 1,207 -> 1,633 as repaired gaps advanced into full-lookback
normalization; total not-ready histories fell 1,745 -> 1,729, so quantitative evidence correctly remains paused.
Bounded diagnostics recorded three unique missing-prior series and eight unique empty-normalized series during that
window; each appeared once and none repeated after its learned coarse retry, unlike the persistent v3.39.12 loop.
A detached 900.003-second final-tag resource audit passed all 15 automated checks: 39.18% aggregate service CPU,
580,112,384-byte peak service memory, 4,404,885-byte peak stream Redis usage, 61,027.46-byte/second WebSocket ingress,
0.1154-second maximum API latency across 30 cadence-valid probes, and zero service restarts, OOMs, or trading-leader
losses. This validates the v3.39.13 correction and final-tag resource budget only; restart completion, reconnect,
history readiness, quantitative parity/decision evidence, and canary gates remain open.

**v3.39.13 reset-attribution finding and v3.39.14 correction (2026-07-20):** the v3.39.13 GAP cohort reached zero
with zero active/cumulative repair-SLA breaches or Coinbase throttling, proving the coarse-seed correction cleared
live continuity work. A later exact requirement-membership change correctly invalidated the armed restart challenge,
but `configure_series` cleared the tracker's prior readiness state and the next nonempty WARMING observation started a
second reset. The published reason therefore became `history_readiness_transition` instead of the causal
`requirements_changed`; process-local reset count moved twice and the original cause was lost. v3.39.14 suppresses
only that duplicate initial transition when readiness has not yet been observed. The first observation still records
the exact WARMING set and keeps every history/readiness gate closed; a genuine later WARMING-to-READY or
READY-to-WARMING transition still resets quantitative evidence, including restored restart generations whose
readiness state is authoritative. No requirement, repair, Coinbase budget, account, strategy, or execution behavior
changes.

**v3.39.14 live-gap retry finding and v3.39.15 correction (2026-07-20):** at `03:34:25Z`, the exact tagged
production generation retained 268/268 logical and redundant subscription coverage, zero current Coinbase
throttling/cooldown, and clean heartbeat/candle progress, but four genuine live one- and five-minute gaps had crossed
the 300-second repair SLA while 92 other GAP series remained exact restart recovery. Code inspection confirmed that
live-gap priority applied only after per-series exponential retry admission: an unresolved series was deferred for
60, 120, 240, 480, and eventually 3,600 seconds. This is incompatible with late-trade gaps that deliberately require
three exact unchanged-content confirmations. v3.39.15 keeps genuine live gaps at the configured 60-second repair
cadence after an attempted unresolved repair, including contained batch failures, while restart recovery and
cold-history warming retain exponential backoff. Fair tier selection, physical-page permit accounting, adaptive
feedback, and the shared 15-request-per-rolling-minute ceiling remain unchanged. The failed v3.39.14 generation grants
no Phase 3 credit; tagged v3.39.15 must prove live-gap convergence and zero Coinbase throttling before acceptance work
continues. The canonical v3.39.15 backend deployment started exact tag `v3.39.15` at `04:02:37Z` with the combined
service healthy. At 360.885 seconds, exact restart-recovery gaps had fallen 536 -> 428 and repaired-gap count had
risen 580 -> 688 while both active and cumulative live repair-SLA breaches remained zero. All 268 intended products
were confirmed on both physical sources; 105 repair requests retained the effective 15-request-per-minute ceiling
with zero current-generation Coinbase throttles or cooldown, and alerts, reconnects, sequence gaps, and parse failures
remained zero. No natural live late-trade gap occurred in this short post-deploy window, so this proves tagged
stability through the SLA boundary but does not by itself complete the bounded live-gap/reconnect production exercise
or Phase 3 evidence gate.

**v3.39.15 natural reconnect finding and v3.39.16 correction (2026-07-20):** continued exact-tag observation
reached zero restart GAP series at `04:24:27Z`, with 1,116 repaired gaps, zero repair-SLA breaches, 268/268 redundant
coverage, and no Coinbase throttle after 330 requests. Five natural WebSocket reconnects then introduced a bounded
mixed cohort. At `04:35:14Z`, seven gaps remained: five genuine live series were 239-249 seconds old and two BAND-USD
series retained exact restart identity. The cohort cleared by `04:37:15Z`, but one live series crossed 300 seconds
before its final confirmation, incrementing the cumulative breach count and invalidating the generation. The shared
ceiling remained 15/minute with zero throttles. Repair-plan inspection showed that once a fine page learned it lacked
causal leading context, every later unchanged-content confirmation downloaded the same coarse hourly/daily seed again
alongside its fresh fine page. Under a reconnect cohort those duplicate immutable context pages consumed enough
permits to defer one otherwise prioritized live series into a sixth tick. v3.39.16 retains only a validated, fully
closed coarse candle under its exact public request-window identity in a separate 5,000-window FIFO. Subsequent
confirmations reuse that causal close but still fetch and validate a fresh fine page independently; a different
window fetches new context, and invalid/empty/misaligned seed data is never cached. Actual pages remain precharged and
the adaptive 15-request/minute ceiling is unchanged. The v3.39.15 generation grants no Phase 3 credit.

**v3.39.16 delayed pre-start bucket finding and v3.39.17 correction (2026-07-21):** exact tag `v3.39.16`
started at `04:54:33Z` with full redundant subscription coverage and the unchanged 15-request-per-minute ceiling.
At `05:03:50Z`, one redundant source delivered 1,681 source-late trades whose affected candle deadlines preceded
process startup. The pipeline correctly classified their exact bucket starts as restart-only, but acceptance had
already repaired and permanently marked several of the same product/timeframe series as seen. Its series-level fence
therefore refused the newly discovered pre-start bucket identities, started live clocks for them, and recorded 26
cumulative / 25 active repair-SLA breaches despite zero Coinbase throttles, reconnects, sequence gaps, parse failures,
or health alerts. This invalidates the `v3.39.16` evidence generation. v3.39.17 carries the pipeline's exact current
restart bucket sets through the atomic acceptance snapshot and remembers seen `(product, timeframe, bucket_start)`
identities instead of whole series. A different pipeline-proven pre-start bucket may join while recovery remains
pending; the same repaired bucket cannot regain exemption, and any interior, outside, mixed, post-start, or
new-product live gap is absent from the exact restart-only map and starts a fresh five-minute SLA clock. This changes
no repair permit, ordering, shared REST ceiling, pair coverage, account scope, strategy condition, or execution path
and grants no Phase 3 credit until the tagged correction proves the behavior in production.

**v3.39.17 requirement-reset finding and v3.39.18 correction (2026-07-25):** exact tag `v3.39.17` started at
`03:11:32Z` with 278/278 products confirmed on both physical sources, zero reconnect, sequence, parse, alert, or
current-generation Coinbase throttle events, and the unchanged effective 15-request-per-minute ceiling. Its exact
restart cohort initially contained 556 series with zero repair-SLA breaches. The first periodic subscription
reconciliation changed requirement membership at `03:12:57Z`, correctly reset quantitative evidence, and correctly
disqualified the exact-cohort restart challenge. However, acceptance also discarded active restart attribution while
the pipeline still reported hundreds of the same exact pre-start bucket identities. Those buckets became apparent
live gaps; at 318 seconds, 414 remaining series simultaneously recorded false live SLA breaches despite unchanged
transport health and zero source-late trades. This invalidates the `v3.39.17` generation. v3.39.18 separates exact
bucket attribution from challenge credit: `requirements_changed` retains active and seen bucket identities only for
overlapping configured series while still clearing the restart challenge and every quantitative counter. The next
atomic pipeline observation intersects retained attribution with the current exact restart-only map. Removed series
are pruned, a repaired exact bucket cannot re-enter, a new pipeline-proven pre-start bucket can join, and any mixed or
live expansion loses attribution and begins a fresh five-minute clock. The global REST ceiling, repair priority,
subscription breadth, account scope, strategy conditions, and execution ownership remain unchanged. No Phase 3
credit is granted until the tagged correction crosses the production SLA boundary and a fresh restart challenge
later completes.

**v3.39.18 production crossed-boundary checkpoint (2026-07-25):** the canonical backend deployment started exact
tag `v3.39.18` at `03:29:51Z` in combined shadow mode. Across an 11-minute observation, the exact restart cohort
drained from 1,078 to 778 series while repaired-gap count advanced from 472 to 772. At the final sample the oldest
degraded series was 681.240 seconds old, every one of the 778 degraded series remained in the exact restart-attributed
set, and both active and cumulative live repair-SLA breach counts remained zero. All 278 intended products stayed
confirmed on both physical sources, the shared adaptive ceiling remained 15 requests/minute through 180 repair
requests, and current-generation Coinbase rate limits, cooldown, reconnects, sequence gaps, parse failures, alerts,
late-after-close trades, and dedupe capacity evictions remained zero. No natural requirement-membership change or
delayed pre-start source replay occurred during this window, so the exact reset transition remains proven by the
production-shape regressions while this tagged run proves ordinary crossed-boundary attribution and unchanged
throttle headroom. Restart recovery is still pending with 1,039 histories WARMING; this checkpoint grants no
same-cohort restart-completion, bounded reconnect-exercise, quantitative Phase 3, or canary credit.

**v3.39.18 correlated reconnect finding and pending correction (2026-07-25):** the same exact-tag process completed
its 1,550-series startup-gap cohort at `04:09:45Z` with zero repair-SLA breaches and no Coinbase throttle. At
`04:35:13Z`, both physical sources for logical shard 5 disconnected within the same second; both sources for shard 4
then disconnected within four seconds. A later isolated shard-3 source loss retained alternate coverage. Last-source
loss correctly failed closed and quarantined only the affected logical cohorts, but two 46-product shards produced
approximately 111 required one-minute/enclosing-timeframe repair series. The unchanged safe ceiling can issue at most
75 physical repair requests in 300 seconds, so 111 series breached the live repair SLA despite full redundant
reconnection, zero Coinbase REST throttles, and no sequence or parse failure. The generation is invalid and the
earlier checkpoint grants no Phase 3 credit.

The pending correction keeps two independent sources and the 15-request-per-minute REST ceiling, but changes the
default from six to twelve logical shards. For the observed 278-product universe, the two largest cohorts contain at
most 48 products rather than 92 before timeframe fan-out. A process-local handshake lock serializes socket creation
and initial subscription sends; all primary source tasks enter that fair lock before backup tasks, staggering
redundant connection lifetimes. Sources join the candle-close watermark only after their subscription handshake
succeeds on reconnect; startup still pre-registers every configured source before task launch so a fast primary
cannot close a candle ahead of a delayed backup snapshot. The same lock serializes reconnect handshakes, while
existing per-source reconciliation remains sequentially paced. This stays below Coinbase's documented public
connection rate and eight unauthenticated messages/second input limit without adding candle REST calls. Bot breadth,
category and strategy rules, account scope, repair selection, and execution ownership are unchanged. The correction
has no restart, reconnect, Phase 3, or canary credit until a tagged production run proves full 24-socket redundant
coverage, resource headroom, and bounded natural or operator-exercised last-source recovery.

**v3.39.19 tagged topology/resource proof and inherited-backoff finding (2026-07-25):** the canonical backend
deployment started exact tag `v3.39.19` at `05:28:11Z` in combined shadow mode. All 287 intended products reached
100% confirmation on both physical sources across twelve logical shards and 24 sockets, with the primary-source
cohort visibly completing before backups. The initial exact restart cohort contained 287 one-minute gaps rather than
v3.39.18's 1,078 multi-timeframe gaps. At 361 seconds, 229 degraded series remained, every one was exact
restart-attributed, the oldest was 313 seconds, and active/cumulative live repair-SLA breaches remained zero after 90
requests at the unchanged 15-request-per-minute ceiling. The exact 15-minute resource sample passed all 15 automated
checks under maximum repair load: 46.443596% CPU, 510,566,400-byte peak service memory, 4,549,408-byte peak stream
Redis usage, 51,065.957 bytes/second WebSocket ingress, 0.521259-second maximum API latency, and zero probe failures,
service restarts, leader loss, or OOM events.

Around minute 23, one alternate source delivered 1,705 pre-start source-late trades. Exact bucket attribution
correctly placed 210 resulting gaps back into restart recovery without an immediate live breach. However,
`HYPE-USD|ONE_MINUTE` acquired a genuine live late-trade gap while that series still had a future WARMING-history
retry deadline. Periodic repair filtered by `_repair_not_before` before computing the live/restart partition, so the
new live key never reached the priority selector. At age 416 seconds it recorded one active and cumulative live
repair-SLA breach while 126 restart gaps remained. Transport stayed at 287/287 redundant coverage with zero
reconnect, sequence, or parse failures; 445 repair requests retained the effective 15/minute ceiling with zero
current-generation Coinbase throttle. This invalidates the v3.39.19 generation despite its successful topology and
resource evidence.

v3.39.20 computes the current exact live-gap set before retry eligibility. A live gap bypasses any inherited
restart/WARMING deadline and enters the current priority slice immediately; a backed-off restart or WARMING key
remains deferred. The shared owner allocator uses the same preemption rule, so a fully warmed process cannot assign
zero repair permits merely because the live key inherited a future deadline. After an actual live attempt, unchanged
or failed repair still receives the existing fixed one-minute retry cadence. Production-shape regressions start all
three tiers with future deadlines and prove only the new live key reaches backfill as primary priority while the full
repair allowance remains assigned. Request pacing, the 15/minute global ceiling, bot breadth, strategy/category
rules, account scope, and execution ownership are unchanged. v3.39.20 receives no Phase 3 or canary credit until the
tagged generation crosses the live SLA with replay/reconnect pressure.

**v3.39.20 replay-load finding and v3.39.21 correction (2026-07-25):** the canonical backend deployment started
exact tag `v3.39.20` at `06:22:52Z` in combined shadow mode. It restored 287/287 intended products across twelve
logical shards and both physical sources, while delayed alternate-source replay grew the exact restart cohort to 608
series. At 679 seconds every degraded series remained restart-attributed, active and cumulative live repair-SLA
breaches remained zero, and 175 repair requests retained the unchanged effective 15-request-per-minute ceiling with
zero current-generation Coinbase throttle, reconnect, sequence, or parse events. This validates the inherited
live-gap backoff correction under replay pressure but does not complete restart recovery or Phase 3.

During the replay burst, two terminal journal acknowledgements exceeded their two-second Redis-operation deadline.
Both exact-account records remained in the durable journal, the recovery queue replayed them without a second
strategy invocation, and by `06:40Z` scheduler, terminal-recovery, and durable pending counts all returned to zero.
Two strategy attempts also reached the 20-second analysis deadline and succeeded on their existing second attempt.
Redis reported no blocked/rejected clients and recent slow commands remained below 73 milliseconds, isolating a
transient combined-process scheduling/load delay rather than Redis or Coinbase saturation. No further evaluation or
acknowledgement warning occurred after `06:29Z`. Nevertheless, v3.39.20 permanently latched two terminal failures in
health, and the Phase 3 checker did not explicitly require the aggregate failure count to be zero, so the generation
cannot authorize a canary.

v3.39.21 retries only timed-out terminal acknowledgement/admission critical sections within the scheduler's existing
two-attempt, bounded-delay policy. The journal acknowledgement is idempotent, so an ambiguous first Redis completion
can safely return absent on retry; non-timeout errors and exhausted timeouts retain the existing durable recovery
path and exact-account capacity reservation. Tenant-free telemetry counts absorbed retries separately from terminal
failures. Phase 3 assessment now requires a well-formed zero aggregate shadow failure count, ensuring no recovered or
unrecovered evaluator, comparison-observer, or terminal handoff failure can be omitted from admission. This changes
no Coinbase request limit, pair breadth, strategy/category rule, account query or key scope, execution owner, or
shadow-only deployment state, and grants no acceptance or canary credit until tagged production proof.

**v3.39.21 production load finding and v3.39.22 correction (2026-07-25):** exact tag `v3.39.21` started at
`07:00:19Z` in combined shadow mode. By `08:48Z`, all 286 intended products retained 100% logical and two-source
redundant confirmation through five aggregate source reconnects. The candle builder had accepted/deduplicated
129,015 alternate-source trades, classified all 930 late-after-close trades as source-late, and recorded zero dedupe
capacity eviction. Twenty remaining degraded series were exact restart gaps, active and cumulative live repair-SLA
breaches stayed zero, and every shadow queue and durable journal count returned to zero after 38,193 completed
evaluations. This continues to validate live-gap priority and durable replay but does not complete readiness or the
restart/reconnect acceptance gates.

Three terminal acknowledgement timeouts were absorbed by the new bounded retry. A fourth exhausted both attempts at
`08:31Z` and correctly latched one shadow failure, invalidating the generation despite zero failed or finally timed
out evaluations. Redis commands around that event completed in 35-53 milliseconds, while one earlier strategy
attempt also reached its 20-second deadline before succeeding on retry. This isolates combined-loop scheduling
starvation rather than Redis execution latency. v3.39.22 keeps exact-account database sessions, filters, position
state, durable claims, and result commits on the trader loop, but sends only stream-approved indicator computation
to a worker thread. AI, fear/greed, and live-spread configurations remain suppressed before that boundary.

At `08:37:59Z` an ordinary public ticker request received a Coinbase 429; one second later a public candle request
also received 429. The shared stream feedback correctly reset evidence and lowered its effective budget from 15 to
10 requests/minute, but the public transport fence had released each timestamp before awaiting `client.get`.
Consequently, a stalled earlier coroutine could resume beside a later caller after both had passed the timestamp
check, and the first 429 did not stop a different endpoint during recovery. v3.39.22 gives every physical attempt a
process-wide cancellation-safe response ticket across the main and secondary loops. Only one response turn may be
active; priority repair still overtakes ordinary callers that remain in their reservation delay, while an
already-serving normal turn completes before later priority work. Any actual 429 starts a process-wide 60-second
cooldown before candles, tickers, paper lookups, repair, parity, or retries may emit again. The clean-state 200 ms
cadence, caches, fair multi-bot breadth, 15/minute stream ceiling, strategy conditions, account scope, and
shadow-only execution state remain unchanged. The `v3.39.21` generation grants no Phase 3 or canary credit, and
v3.39.22 must prove zero acknowledgement failures and zero current-generation Coinbase throttles in production.

**v3.39.22 final-tag resource and convergence checkpoint (2026-07-25):** exact tag `v3.39.22` started at
`09:18:43Z` in combined shadow mode. Through `11:05Z`, all 293 intended products retained 100% logical and two-source
confirmation with zero reconnects, sequence gaps, parse failures, dedupe-capacity evictions, current-generation
Coinbase throttles, terminal acknowledgement failures, or stream execution. More than 30,000 shadow evaluations
completed; three terminal acknowledgements used their bounded retry during early load, did not increase afterward,
and every scheduler, durable journal, terminal, and recovery queue drained to zero.

The uninterrupted final-tag 900.004-second resource audit passed all 15 gates: 55.542454% aggregate service CPU,
919,597,056-byte peak service memory, 4,492,969-byte peak stream Redis usage, 45,302.779294 bytes/second WebSocket
ingress, 0.370489-second maximum API latency, 30/30 healthy API probes with a 30.061825-second maximum cadence gap,
and zero service restarts, leader-loss events, or OOM events. This completes final-tag resource validation for the
transport/evaluator correction but does not waive the quantitative Phase 3 gates.

An interim audit found 892 ordinary REST pair watchdogs between `09:22Z` and `10:39Z`. Baseline comparison prevented
a false attribution to v3.39.22: v3.39.21 recorded 1,611 watchdogs in the preceding 138-minute interval, effectively
the same rate. No speculative four-response transport relaxation was committed or deployed. The persistent watchdog
rate is the known legacy REST-demand ceiling this PRP is intended to remove; timeout carry-forward preserves eventual
REST coverage, while same-candle opportunity coverage remains unproven until stream ownership is admitted. At
`11:05Z`, exact-account strategy history had converged from 1,637 to 1,232 warming series under the unchanged
15-request/minute repair ceiling, with one restart-exempt degraded series and zero active or cumulative live repair-SLA
breaches. History readiness, fresh evidence collection, parity/decision volume, restart completion, and bounded
reconnect recovery remain open, so no Phase 3 or canary credit is claimed.

**Open convergence watch:** the remaining degraded member is `GIGA-USD|THREE_MINUTE`. At `11:10Z`, its public
one-minute checkpoint was current through `11:09Z`, but its three-minute checkpoint remained at `06:39Z`; this is a
stalled restart-only rollup proof rather than missing live ingestion. The exact-gap unchanged-content path requires
three authoritative confirmations. `update_repair_backoff` currently gives a still-degraded restart member
exponential backoff even when the physical repair completed successfully, so confirmations can stretch to the
one-hour maximum. Do not restart merely to change this while the broader final-tag history is converging. Observe
whether the existing confirmations settle before readiness. If it remains the only blocker, the targeted TDD fix is
to pass successfully completed exact-gap keys, not errors or general warming keys, through the fixed repair cadence
when updating backoff; preserve the 15-request/minute ceiling and secondary priority. A new tagged generation must
then repeat resource, throttle, and recovery proof.

At `11:38:24Z`, the authoritative requirement membership changed from 293 to 270 eligible one-minute products.
Subscription reconciliation exact-replaced the cohort with 270/270 logical and redundant confirmations and correctly
started schema-v4 generation four with reset reason `requirements_changed`. At `11:50Z`, 714 series remained WARMING,
the same one restart-exempt member remained degraded, and active/lifetime live repair-SLA breaches and
current-generation Coinbase throttles remained zero. Do not combine pre-reset quantitative samples with this
generation or infer whether the membership change came from Coinbase status or bot configuration without stronger
evidence.

**v3.39.23 held correction:** the targeted test seeds a restart-only exact gap with a sixth prior attempt, returns a
successful physical repair that remains degraded for another unchanged-content confirmation, and proves the old code
scheduled the next attempt at the one-hour cap. v3.39.23 intersects only the pre-attempt exact GAP cohort with
`result.completed` and passes those keys through the existing fixed-cadence set. The test now proves a 60-second
deadline. Errors, deferred keys, and general WARMING work retain exponential backoff; live gaps retain primary
priority, restart gaps retain secondary priority, and every request still consumes the shared adaptive
15-request/minute allowance. The correction changes no strategy, account, cache, category, pair, execution-owner, or
public transport behavior. It is committed on `fix/restart-gap-confirmation-cadence` but must not be deployed merely
to accelerate the current run; first determine whether the existing v3.39.22 confirmations settle before readiness.

Continued `v3.39.22` observation disproved natural convergence. `GIGA-USD|THREE_MINUTE` remained degraded across the
`12:21Z` and `13:21Z` hourly retry boundaries while broad WARMING history fell from 685 to 78 series. Two natural
backup-source reconnects at `12:16Z` and `12:52Z` retained full logical/redundant subscription coverage and zero
Coinbase throttles, but a later authoritative membership change from 270 to 269 products started generation five at
`19:06:13Z`. At `22:11Z`, five one-day histories remained WARMING, 218 exact restart-attributed gaps were still
degraded, and two non-exempt `ETHFI-USD` series had crossed the live repair SLA. The current generation therefore
cannot receive quantitative, restart, reconnect, or canary credit and justifies shipping the fixed confirmation
cadence before a fresh evidence run.

The same long run exposed a separate combined-process isolation blocker. At the scheduled 30-minute content-refresh
bursts, external feed requests, bot telemetry Redis writes, and shadow terminal journal acknowledgements timed out
together. Generation-five health eventually reported four aggregate shadow failures, including one exhausted work
timeout and three terminal acknowledgement failures, while durable recovery queues drained and stream execution
remained disabled. In the existing split topology the web role returned before starting APScheduler, so every news
and video fetch still ran on the trader event loop. v3.39.23 makes the scheduler role-aware: combined mode retains all
jobs, split web owns only `content_refresh_news` and `content_refresh_videos`, and split trader retains every trading,
account, safety, batch, and cleanup job except content refresh. This moves the observed external fan-out off the
trading event loop without adding Coinbase requests or changing account scope, strategy behavior, or execution
ownership. A fresh tagged split-process generation must prove zero shadow failures through multiple refresh
boundaries before Phase 3 admission.

**v3.39.23 split-process proof and Redis cleanup finding (2026-07-25):** Lightsail cut over to separate web and trader
units at `22:30Z`, with the legacy combined unit inactive, one unchanged trading-leader lease, and stream execution
disabled. Requirement membership stabilized at 291 products for generation six by `23:33:45Z`. Logical and redundant
subscription coverage remained 291/291 with zero reconnects, sequence gaps, parse failures, Coinbase rate-limit
events, service restarts, or health alerts. The fixed restart-confirmation cadence visibly drained exact
restart-attributed gaps from 12 to 8 while repaired-gap count rose to 17 and active/lifetime live repair-SLA breaches
remained zero. A scheduled content burst after `00:01Z` produced 15 web-unit content events and zero trader-unit
content events, directly proving scheduler ownership isolation.

That same observation cannot receive Phase 3 credit. History still had 1,835 WARMING series, restart recovery and
parity evidence were incomplete, and the trader logged legacy pair watchdogs plus one per-bot stream telemetry Redis
publication timeout. Redis reported no rejected connections, evictions, or latency events, but its slowlog attributed
23 commands above the configured threshold during the four-minute burst to account-scoped shadow-state activity.
The slowest claim scripts reached 144.484 ms. Code inspection found that every claim pruned up to 1,000 expired route
fields with an `HDEL` and `ZREM` loop, issuing up to 2,000 Redis calls inside one atomic Lua script. The v3.39.24
regression seeds the full bounded batch and proves the old script reports 1,000 calls of each command. The correction
uses one variadic `HDEL` and one variadic `ZREM` for the exact same at-most-1,000 fields, retains the atomic
account-hash-tag boundary, and proves a second account for the same user plus a different user's account are
unchanged. Strategy decisions, route capacity, retention, Coinbase REST breadth/ceiling, and execution ownership do
not change. A fresh tagged generation must prove the Redis/telemetry correction before history, recovery, parity, or
canary gates can close.

**v3.39.24 early production evidence (2026-07-26 UTC):** the split web/trader deployment retained one trading leader,
disabled stream execution, and exact 291/291 logical plus redundant product coverage. Delayed replay initially raised
exact restart-attributed gaps to 606, then the fixed confirmation cadence drained them monotonically to 332 within
the first ten observed minutes while repaired count rose from 20 to 294. Active and lifetime live repair-SLA breaches,
Coinbase throttles, shadow evaluator failures/timeouts, terminal failures, and service restarts all remained zero.
The optimized account-shadow claim script's worst observed slowlog duration fell to 86.8 ms from the prior 144.484 ms.
History was still warming and restart recovery was incomplete, so this interval receives no Phase 3, restart,
reconnect, or canary credit. The next operational step remains passive convergence to zero WARMING/degraded series
before the bounded restart and reconnect exercises.

**v3.39.25 web-pool isolation finding (2026-07-26 UTC):** the fresh split generation retained exact 291/291 public
product coverage and stream execution remained disabled, but the two-vCPU host experienced severe steal-time pressure.
During a Bots-page refresh burst, 11-14 web sessions remained `idle in transaction` while account-scoped handlers
waited on exchange balance/price I/O; the 17-connection web pool then rejected unrelated bot-rebalancer, portfolio,
product, position, and WebSocket-auth requests. The planned `v3.39.26` correction loads all bot/position/account inputs
first and releases each read transaction before external I/O in the bot-budget and portfolio-rebalance status paths.
It also makes bot quote-currency transitions explicit: the edited bot leaves its prior rebalancer slot and the UI
reloads the new server-authoritative grouping. Cross-account aggregate fallback remains forbidden, Coinbase request
pacing and the 15-request repair ceiling are unchanged, and no stream execution/canary flag is enabled. Because the
same generation already recorded a telemetry publication failure and history/restart recovery remained incomplete,
this finding grants no Phase 3, restart, reconnect, or canary credit.

**v3.39.26 exhausted-burst telemetry finding (2026-07-26 UTC):** the exact split deployment retained 291/291
logical and redundant public subscriptions and completed 8,667 shadow evaluations with a bounded 1,660-work
peak and no scheduler failure. It nevertheless produced eight per-bot coverage-publication timeouts while aggregate
shadow health incorrectly reported zero failures. Redis held only about 7.6 MB, with zero rejected connections or
evictions, but Lightsail reported effectively zero burst credit after at least 24 hours at the instance's 20% CPU
baseline; host steal time reached roughly 42-46%, and otherwise small atomic shadow-state commands took 60-158 ms.
The same generation remained in restart/history warm-up and receives no Phase 3, restart, reconnect, or canary credit.

The v3.39.27 correction keeps capture and every strategy evaluation unchanged, but coalesces repeated dirty updates
for an exact-account bot into one product-free publication per bounded five-second window. Explicit and
graceful-shutdown flushes bypass the debounce and still persist the newest snapshot within the existing bounded
write deadline. A publication failure increments a process-generation counter that contributes to aggregate shadow
failures, so the acceptance gate cannot silently accept another lossy run.
The Redis key remains qualified by exact `account_id` and `bot_id`; no tenant details enter aggregate health.
Coinbase pacing, the shared 15-request/minute repair ceiling, multi-bot coverage, strategy conditions, and
shadow-only execution ownership are unchanged. A fresh tagged generation must prove zero counted failures before
history, recovery, parity, or canary gates can close.

**v3.39.27 resource proof and live-gap diagnostic finding (2026-07-26 UTC):** the exact split deployment retained
291/291 logical and redundant subscriptions, one trading leader, shadow-only ownership, and zero Coinbase rate-limit
events. A 900.03-second resource audit passed all 15 gates with 48.42% service CPU, 590.8 MB peak service memory,
4.85 MB peak stream Redis usage, 58.5 KB/s WebSocket ingress, 0.571-second maximum API latency, cadence-valid probes,
and zero restarts, OOMs, or leader loss. The coalesced bot telemetry counter remained zero while thousands of
evaluations completed. The acceptance run nevertheless found one non-restart `DIA-USD|ONE_MINUTE` gap that crossed
the 300-second live repair SLA while the shared repair owner continuously consumed the bounded 15 requests/minute
with no throttle. Aggregate repair logs could prove neither that pair's selection nor whether its successful result
remained degraded, so the generation is invalid and no Phase 3/restart/reconnect/canary credit is granted.

v3.39.28 adds bounded process-generation repair outcome evidence to the existing tenant-free stream health snapshot:
attempts, successful completions, repaired versus still-degraded results, deferrals, errors, contained iteration
and telemetry failures, total active live gaps, and at most 100 sorted active product/timeframe samples with their exact repair
window. Resolved or no-longer-live state is pruned. The accounting runs only after the existing in-memory result and
has a separate non-propagating failure boundary, so it cannot reapply backoff or label pre-request preparation as a
Coinbase attempt. It does not add a Coinbase request, Redis operation inside the repair loop, retry, strategy evaluation,
account lookup, or execution path. A fresh tagged generation must use this evidence to explain any live gap before acceptance can
close; canary and reconnect exercises remain prohibited.

v3.39.29 compacts the Indicator Evaluation Log without removing REST-pass, stream-coverage, ownership, latency, degraded-reason,
filter, or footer data. The dialog now occupies a bounded viewport height, presents the eight REST counters in one desktop row,
uses shorter stream summary cards, and gives the condition-history list an explicit shrinking flex boundary and the remaining
scrollable height. Short viewports bound and independently scroll the still-visible summaries so they cannot collapse the
history region, and the close control retains a 44-pixel target. A layout regression renders both summary panels and asserts
the accessible dialog, summary fallback, and log-scroller contracts. This release is
frontend-only in application behavior and changes no trader workload. During validation, an authoritative bot/configuration
change independently reset the v3.39.28 generation with `requirements_changed` and canceled its armed restart challenge.
The tagged deployment may therefore use the canonical backend restart path to arm a fresh exact-cohort challenge without
discarding any creditable quantitative evidence.

**v3.39.29 redundant-source and resource proof (2026-07-26 UTC):** the tagged split deployment naturally lost and
reconnected shard 11 source 1 at `05:11:27Z`, shard 7 source 0 at `05:11:34Z`, and shard 8 source 0 at `05:11:48Z`.
The alternate physical source preserved logical candle ingestion throughout each event. Health subsequently retained
267/267 logical and 267/267 redundant product confirmation across all 24 physical sockets, with zero sequence gaps,
parse failures, active live repair gaps, current-generation Coinbase rate-limit events, shadow-evaluation failures,
or health alerts. The restart challenge remained exact and continued bounded recovery independently; the
single-source events neither manufactured a repair cohort nor consumed Coinbase REST headroom.

An uninterrupted exact-tag 900.031-second Lightsail resource audit then passed all 15 automated gates in the split
topology: 38.3189% aggregate service CPU, 827,670,528-byte peak service memory, 4,646,145-byte peak stream Redis usage,
50,055.59 bytes/second WebSocket ingress, 0.071-second maximum API latency, 30/30 successful API probes with a
30.029-second maximum cadence gap, and zero service restarts, OOM events, or trading-leader loss. This closes the
remaining Phase 1 production proof for redundant coverage, natural one-source continuity, and resource headroom.
It does not grant restart-completion, both-source reconnect exercise, quantitative Phase 3, or canary credit.

**v3.39.29 long-run restart-replay finding and v3.39.30 correction (2026-07-26 UTC):** the controlled tagged restart
at `06:19:51Z` restored and armed an exact 1,964-series challenge for the then-current 291-product cohort. Its initial
613 exact restart gaps repaired without a live-SLA breach or Coinbase throttle, and another natural single-source
reconnect preserved full redundant coverage. Later bot/configuration changes correctly reset the evidence window and
eventually produced a 261-product cohort at `20:20:18Z`; no restart or quantitative credit survives those resets.

The new generation exposed two `KITE-USD` gaps whose exact buckets had already been repaired and then replayed.
Acceptance correctly prevented the consumed bucket identities from re-entering the restart-exempt cohort, started
fresh live clocks, and recorded both one- and three-minute SLA breaches. The repair scheduler independently retained
those identities in the pipeline's restart map, however, so it continued treating them as secondary restart work and
pruned them from live repair telemetry. This explains the otherwise contradictory snapshot with two active
acceptance breaches and zero active live-gap telemetry.

The v3.39.30 correction gives the pipeline the same single-use exact-bucket semantics as acceptance. Authoritatively
repaired restart identities are consumed; replay of the same identity becomes ordinary live work with primary
priority and telemetry, while a distinct delayed pre-start bucket may still join restart recovery. A new process
restart clears the consumed set for the new generation, requirement replacement prunes removed series, and neither
path changes the shared 15-request/minute Coinbase ceiling. Focused pipeline, acceptance, and supervisor coverage
includes the production replay shape, partial repair, and the distinct delayed-bucket control. The settled set is
hard-capped at 50,000 exact identities; exhaustion clears restart exemptions and treats all subsequent gaps as live
until the next process generation rather than evicting an identity that could regain exemption. The final complete
backend suite passed 9,407 tests with zero failures or warnings, and all 1,070 market-stream tests passed after the
bounded-capacity follow-up. This implementation evidence does not grant restart, quantitative Phase 3, paper-canary,
real-canary, or rollback-rehearsal credit; those gates require fresh tagged production evidence.

The same long process also recorded one coalesced per-bot telemetry publication loss at `18:51:46Z` when a Redis
connection attempt exceeded its bounded one-second publish timeout. The failure remained visible and correctly
invalidated shadow admission even though subsequent work drained; a fresh tagged generation must prove zero
publication loss rather than resetting the counter for convenience. A later SAND route timed out once and recovered
within the scheduler's existing bounded retry policy, so terminal work, durable work, and timeout counters returned
to zero. No execution route was enabled.

**v3.39.30 tagged deployment and restart baseline (2026-07-26 UTC):** the canonical Lightsail backend deployment
completed at `23:30Z` after a PostgreSQL backup and a no-op migration pass. Both split services started on the exact
tag with zero systemd restarts, the combined unit remained inactive, one trading-leader lease existed, and stream
execution remained disabled and available for REST ownership. All 24 physical sockets confirmed 261/261 intended
products from both independent sources. Health reported no alerts, reconnects, sequence gaps, parse failures, live
gaps, repair errors, shadow-evaluation failures/timeouts, bot-telemetry publication failures, or current-process
Coinbase rate-limit events; the shared repair ceiling remained 15 requests/minute.

The restart armed an exact 1,659-series `restart_restored` generation at `23:30:06Z`. At 301.658 seconds, delayed
startup replay had expanded bounded restart recovery to 494 series while 72 gaps had already repaired and 1,143
series were still warming. There were zero active or cumulative repair-SLA breaches and no live-gap telemetry,
including no recurrence of the prior `KITE-USD` mismatch. This is a clean deployment/convergence baseline only:
restart recovery remained pending, quantitative evidence had not started, and no reconnect, Phase 3, canary, or
rollback credit is granted.

At 829.022 seconds the same untouched generation retained full 261/261 dual-source coverage, one leader, zero service
restarts, and zero alerts, stream failures/timeouts, live gaps, repair-SLA breaches, or current-process rate-limit
events. Bounded repair had completed 205 startup gaps with 361 still pending, while 6,777 shadow evaluations completed
and all scheduler, terminal, durable, and deferred queues drained to zero. Eight independent 120-second pair-task
watchdog events appeared in the legacy REST monitor logs; these are handled by its existing timeout carry-forward and
are not stream-scheduler failures or evidence for stream admission. Because 1,263 series remained WARMING and restart
recovery was still pending, the controlled both-source reconnect exercise remained correctly blocked.

The exact-tag busy-window resource audit then rejected the generation. Fourteen of 15 resource checks passed over
900.039 seconds: aggregate service CPU was 71.85386%, peak service memory 881,537,024 bytes, peak stream Redis usage
4,655,195 bytes, WebSocket ingress 67,477.29 bytes/second, and there were zero service restarts, OOM events, leader
losses, API failures, or probe-cadence gaps. One API health probe took 4.5706 seconds and exceeded the two-second gate.

More importantly, the `00:01Z` minute-close burst produced four terminal shadow-evaluation timeouts, 13 bot-telemetry
publication failures, and dozens of bounded candle-checkpoint write failures. The failures shared the local Redis
connection/read path while the server had no rejected connections and slowlog command durations remained below about
54 milliseconds. This is consistent with excessive concurrent client operations during close fan-out, not Coinbase
traffic or one long Redis command. Full dual-source coverage, the 15-request/minute Coinbase ceiling, zero
current-process rate-limit events, and zero live gaps remained intact, but the failure latch and API-latency breach
invalidate the generation. Do not restart merely to clear the counters; first replace per-candle checkpoint fan-out
with bounded bulk persistence, verify shadow/telemetry priority under the close burst, and collect a fresh tagged
resource and restart generation.

**Bounded checkpoint-burst correction (2026-07-26):** checkpoint serialization now validates the complete close
batch before mutation, then persists at most 250 latest-candle keys per non-transactional Redis pipeline execution.
The stream pipeline submits one bounded store batch per close/apply pass instead of launching up to 20 simultaneous
Redis writes. A shared lock also serializes checkpoint persistence across concurrent shard close handlers. Each
close pass receives one one-second deadline beginning before lock acquisition; each physical 250-key pipeline uses
only the remaining budget. Queued passes therefore drop best-effort checkpoint work together instead of forming a
many-second timeout convoy that could delay Coinbase ingestion. A structured partial-batch failure excludes prior
successful chunks while conservatively counting the current and unattempted remainder. Per-timeframe TTLs and
best-effort in-memory candle availability are unchanged. This removes connection/read fan-out without increasing
Coinbase REST traffic, changing public pair coverage, moving account state into public checkpoint keys, or altering
strategy/execution ownership. Tests cover a 251-candle two-pipeline boundary, validation before any write, partial
second-batch failure accounting, single-batch close fan-out, cross-shard serialization, bounded failure-convoy
handling and recovery, timeout containment, repair/checkpoint ordering, and rollup persistence. Focused tests and
Python lint are clean; all 1,076 market-stream tests and the complete 9,413-test backend suite pass with zero failures
or warnings, and a real redis-py smoke test persisted all 251 keys across the chunk boundary. Implementation evidence
grants no restart, resource, Phase 3, or canary credit until a fresh tagged production generation proves the close
burst, resource budget, readiness convergence, and zero shadow/telemetry/checkpoint loss.

**v3.39.31 production checkpoint-concurrency finding (2026-07-27 UTC):** the canonical tagged deployment started
both split roles at `01:20:07Z` with one trading leader, stream execution disabled, 300/300 logical and redundant
product coverage across all 24 sockets, zero reconnects, sequence gaps, parse failures, live gaps, current-process
Coinbase rate limits, shadow failures/timeouts, or bot-telemetry publication failures. The first busy close dropped
two bounded checkpoint batches totaling 16 candles. Later quiet closes recovered, but the exact-tag resource audit
then observed 18 more dropped shard batches totaling 134 candles at `01:30Z` and `01:31Z`; the audit was terminated
once the repeated pattern was conclusive. Evaluation and telemetry remained healthy, proving that bulk persistence
removed the correlated Redis-client failure, but recurring restart-checkpoint loss still invalidates resource and
Phase 3 credit.

The remaining cause is the single global checkpoint lock: one larger repair/apply pass can consume the full
one-second deadline while every independent shard close waits behind it. The follow-up replaces that lock with four
bounded batch slots. At most four non-transactional Redis pipelines may execute at once, one fifth of the former
20-per-candle fan-out, while every caller still shares one deadline across slot acquisition and all physical chunks.
Failure-convoy coverage starts eight simultaneous hung batches, proves only four reach Redis, completes all eight
near one deadline, counts every failed candle, and verifies a later healthy batch recovers. This follow-up requires
a new tag and untouched production generation. All 1,076 market-stream tests and the complete 9,413-test backend
suite pass with zero failures or warnings; the focused partial-batch accounting test also passes 20 repeated runs
after replacing an unrealistic `0.1s` test-only deadline with a five-second harness margin. `v3.39.31` grants no
restart, resource, reconnect, Phase 3, or canary credit.

**v3.39.32 production resource proof and telemetry finding (2026-07-27 UTC):** the canonical tagged deployment
started at `01:54:59Z` with 300/300 logical and redundant product coverage, one trading leader, stream execution
disabled, and the combined service inactive. Across multiple minute boundaries and a five-minute rollup boundary,
no checkpoint batch was dropped. An uninterrupted 900.031-second split-topology resource audit passed all 15 gates:
48.190426% aggregate service CPU, 527,355,904-byte peak service memory, 4,916,566-byte peak stream Redis usage,
67,121.43 bytes/second WebSocket ingress, 0.489-second maximum API latency, 30/30 successful API probes with a
30.052-second maximum cadence gap, and zero service restarts, OOM events, leader loss, Coinbase rate-limit events,
sequence gaps, or reconnects. Shadow evaluation completed more than 11,000 route evaluations without scheduler or
terminal failure during the audit, proving the four-slot checkpoint correction stays within the measured host budget.

Immediately after the audit window, the next busy close produced one bot-telemetry Redis response timeout for exact
route account 9/bot 57. Redis had zero rejected connections and evictions, and the publisher subsequently drained,
but the process-lifetime failure latch correctly invalidated the generation. The publisher had removed that scope
from its dirty set before writing and treated its first one-second timeout as permanent; recovery depended on a later
evaluation dirtying the same bot again. This does not revoke the measured resource-budget proof, but it grants no
restart, reconnect, quantitative Phase 3, or canary credit.

The `v3.39.33` follow-up keeps one serialized publisher and the existing one-second per-write deadline, but permits
exactly two attempts. After a first timeout or Redis error it refreshes the newest coalesced payload for the same
exact account/bot/category-owner scope and retries once; only a second failure increments the fail-closed publication
loss counter. First-failure retry attempts are separately visible in aggregate health, so resilience does not hide
close-burst pressure. Updates that arrive during the first stalled write are included in the retry without a
redundant third write. Explicit and shutdown flushes scale their deadline to the bounded active subscription count
and two waves, ensuring every sequential exact-account scope can exhaust both attempts plus one final update recorded
while the current wave is in flight. A hard 30-second flush cap reserves 45 seconds of the trader unit's 75-second
systemd stop budget for the rest of graceful shutdown; if that cap is reached, the publisher counts each distinct
dirty or currently publishing exact-account scope as lost before cancelling its task instead of risking SIGKILL or
silently undercounting loss. The existing same-user second-account and different-user isolation test remains green, and
permanent failure coverage proves the loop stops after two attempts per scope. Test Redis subprocess pipes are also
closed deterministically so Python 3.14 warning-as-error validation is reliable. All 1,080 market-stream tests pass
with warnings treated as errors, and the complete backend suite passes 9,417 tests with 60 intentional skips. This
implementation evidence requires a fresh tagged production generation and grants no restart, reconnect, quantitative
Phase 3, or canary credit.

**v3.39.33 tagged deployment baseline (2026-07-27 UTC):** the canonical Lightsail backend deployment completed after
a PostgreSQL backup and no-op migration pass. Both split roles started at `02:52:33Z` on the exact tag with zero
systemd restarts, the combined unit inactive, one trading-leader lease, and stream execution disabled. All 300
intended products confirmed on both physical market-trade sources. Through the first minute and five-minute close
boundaries, shadow evaluation completed 1,039 routes with zero pending, failed, timed-out, terminal, overflow,
bot-telemetry retry, bot-telemetry loss, or checkpoint-batch failure. There were no current-generation Coinbase
rate-limit events, cooldown, reconnects, sequence gaps, parse failures, or active live gaps. The only alert remained
the pre-existing 4,251/5,000 route-capacity warning.

That alert is the intended 80% early warning, not a Phase 3 or paper-canary admission gate. The current cohort retains
749 fail-closed route slots, while the tagged process's scheduler peak was 866/5,000 (17.32%), durable shadow memory
was under 1 KiB at inspection, and comparison usage was below 6%. The 5,000-route cap remains unchanged: increasing a
structural memory/CPU bound without a higher-route load proof would trade a visible warning for unmeasured risk rather
than create real capacity.

The fresh schema-v4 `restart_restored` challenge is exact but incomplete. At 283.93 seconds, readiness observation
was active with 571 exact restart gaps, 1,449 warming series, zero active or cumulative repair-SLA breaches, and no
current-generation throttle gate failure. Quantitative evidence and parity had not started. The bounded reconnect
exercise therefore remains correctly blocked until restart/history recovery completes; this baseline grants no
restart, reconnect, quantitative Phase 3, or canary credit.

At 1,487.267 seconds, beyond the age at which v3.39.32 lost bot telemetry, v3.39.33 had completed 13,313 shadow
evaluations. A close burst temporarily raised scheduler/terminal work, then every scheduler, durable, terminal, and
deferred queue drained to zero. Bot-telemetry retry attempts and permanent losses both remained zero, as did
checkpoint-batch failures, shadow failures/timeouts, overflows, current-generation Coinbase throttles, live gaps,
reconnects, sequence gaps, parse failures, and service restarts. Exact restart gaps fell from 571 to 98 without an
active or cumulative repair-SLA breach. This proves the tagged correction remains lossless through the prior failure
window and actual close pressure, but restart/history convergence and every later gate remain open.

At `03:23:02Z`, the same untouched generation dropped three checkpoint batches containing 7, 7, and 8 candles after
their shared one-second deadlines expired. At `03:24:06Z`, three more checkpoint pipelines failed with 6, 8, and 6
candles remaining, coincident with one shadow evaluation timeout for account 9/bot 56 on `PUMP-USD` one-minute data.
Redis showed zero blocked clients, rejected connections, or evictions; the trader remained leader with roughly 55%
CPU and 427 MB RSS, and current-generation Coinbase throttling remained zero. Slowlog samples instead showed
concurrent shadow Lua work reaching roughly 234 ms while restart repair and minute-close persistence competed through
the same four checkpoint slots. Bot-telemetry retries and losses remained zero, so the v3.39.33 publisher correction
is behaving as designed, but checkpoint and shadow loss invalidate the entire generation for restart, resource,
reconnect, quantitative Phase 3, and canary credit. Do not restart merely to clear these process-lifetime counters.
The follow-up must remove per-shard live checkpoint fan-out from the evaluation path and order repair/live writes
without increasing total Redis concurrency or Coinbase traffic.

**v3.39.34 live-checkpoint coalescing correction (2026-07-27 UTC):** production already has one serialized periodic
repair loop, so a separate repair semaphore would not have changed the observed topology and was rejected during
test audit. Instead, source-close and rollup publications now merge into one latest-candle-per-public-series queue.
One background writer drains that queue through the unchanged bounded checkpoint batch path while the shard handler
returns the immutable closed candles to shadow evaluation immediately. Simultaneous shard closes therefore produce
one coalesced Redis batch rather than one competing write per shard; a newer candle arriving during an in-flight
write is retained for a second wave, and an older candle cannot replace a newer queued checkpoint. Repair/apply
persistence enters the same keyed writer, and the production supervisor's single periodic repair loop awaits the
flush before advancing repair backoff state. This orders live and repair writes for the same Redis key, preventing a
stalled older repair from overwriting a newer live checkpoint and preserving later same-start authoritative
replacements. The production topology has one checkpoint writer, below the existing four-slot hard ceiling, and
every physical write retains the same one-second queue-and-write deadline. Supervisor shutdown cancels shard
producers first and then explicitly flushes the bounded queue before stopping evaluation components. Awaiters shield
the pipeline-owned writer from caller cancellation, so canceling the periodic repair loop cannot cancel an in-flight
shared batch before the supervisor's final flush.

The close-burst regression drives eight concurrent public `process_trades` close passes through a stalled checkpoint
store, proves all eight candle batches return for evaluation before Redis is released, and proves the store receives
one eight-series checkpoint batch. Second-wave coverage proves the newest same-series update is flushed after an
in-flight write. Cross-source ordering coverage stalls a repair checkpoint, queues both newer-start and same-start
authoritative live replacements, and proves the final persisted checkpoint cannot move backward after release. The
existing four-slot fallback, timeout/failure convoy, partial-batch accounting, repair ordering, and rollup persistence
tests remain green. Direct and supervisor-level cancellation tests stall repair persistence, cancel its waiter, queue
a newer live checkpoint, and prove the shared writer survives through the final flush with no uncounted loss. All
1,087 market-stream tests pass with warnings treated as errors, and the complete backend suite passes 9,424 tests
with 60 intentional skips. The change makes no Coinbase request, pair-selection, strategy, execution-ownership, or
account-scoped data change. It requires a fresh tagged production generation and grants no
restart, resource, reconnect, quantitative Phase 3, or canary credit until that generation proves zero checkpoint,
shadow, and telemetry loss through recovery and close pressure.

**v3.39.34 tagged deployment baseline (2026-07-27 UTC):** the canonical Lightsail deployment backed up PostgreSQL
to `backups/postgres.bak.update_20260727_041055.dump`, applied zero new migrations, and started both exact-tag split
roles at `04:11:56Z` with zero systemd restarts, the combined service inactive, one trading leader, and stream
execution disabled. All 267 currently required products confirmed on both physical Coinbase sources with zero
reconnects, sequence gaps, parse failures, current-generation rate-limit events, or health alerts. No
`Streaming candle checkpoint` warning appeared through the natural `04:15Z` five-minute close/rollup boundary.
Shadow evaluation completed 2,039 routes, reached a peak scheduler depth of 514/5,000, then drained every scheduler,
terminal, durable, and deferred queue to zero with no failure, timeout, overflow, acknowledgement failure, telemetry
retry, or telemetry loss. Startup repair logged only expected causal-prior-close and empty-market deferrals, with no
repair-SLA breach.

At 318.533 seconds, restart/history recovery remained correctly open with 1,464 warming series and 223 exact restart
gaps. This early boundary proof shows the coalesced writer survives the pressure that immediately invalidated prior
checkpoint generations, but the untouched generation must continue through recovery and later close bursts. It
grants no restart, resource, reconnect, quantitative Phase 3, or canary credit.

The uninterrupted exact-tag 900.047-second resource audit then passed all 15 gates: 45.366144% aggregate service CPU,
538,603,520-byte peak service memory, 4,663,312-byte peak stream Redis usage, 61,925.120307 bytes/second WebSocket
ingress, 0.691788-second maximum API latency, and 30/30 successful API probes with a 30.047312-second maximum cadence
gap. Split topology, wall clock, monotonic counters, and service set stayed stable with zero service restarts, OOM
events, trading-leader loss, or API failures. The window crossed natural five-, ten-, and fifteen-minute rollup
boundaries; shadow evaluation reached a bounded peak scheduler depth of 701/5,000 and completed 11,768 routes before
all scheduler, terminal, durable, and deferred queues drained to zero. Checkpoint warnings, shadow failures/timeouts,
telemetry retries/losses, health alerts, Coinbase rate-limit events, reconnects, sequence gaps, and parse failures all
remained zero.

This grants the fresh generation's resource-budget proof. It does not grant later gates: at 1,347.884 seconds, exact
restart gaps had fallen to zero without a repair-SLA breach, but restart observation remained pending and 1,626
series were still warming. The reconnect exercise, quantitative Phase 3 window, and canary therefore remain blocked.

At 1,731.658 seconds, beyond the age and 13,313-evaluation window after which v3.39.33 failed, v3.39.34 had completed
15,247 shadow evaluations across another natural five-minute rollup boundary. The scheduler peak remained 701/5,000;
every scheduler, terminal, durable, and deferred queue again drained to zero. Raw trader logs still contained zero
checkpoint, shadow-evaluation, or bot-telemetry error/timeout entries, while aggregate checkpoint-correlated health,
telemetry retry/loss, transport, and current-generation Coinbase rate-limit counters remained zero. Exact restart
gaps and degraded series were both zero without a repair-SLA breach. Restart observation remained pending because
1,559 broad-history series were still warming, so reconnect, quantitative Phase 3, and canary gates remain open.

The authoritative Phase 3 checker remained fail-closed after resource review: health/schema freshness, full logical
and redundant coverage, candle progress, dedupe/parity capacity, shadow evaluation availability, decision-generation
identity, context identity, gap-recovery observation, no shadow failures, no repair-SLA breach, and no Coinbase
throttling passed. History readiness, restart/reconnect proof, evidence duration/volume/coverage, quantitative
parity/decision matching, and parity quarantine clearance remained open. At the next observation, 1,536 WARMING
series were distributed across all configured timeframes: 257 three-minute, 228 one-minute, 220 one-hour, 218
five-minute, 212 fifteen-minute, 204 one-day, and 197 four-hour. The repair owner had completed 465 requests through
the unchanged shared 15-request/minute ceiling with zero rate-limit events. This is broad cold-history convergence,
not one stalled key or a transport failure; do not raise the Coinbase ceiling or run the reconnect exercise until
`history_ready_100` and the recovery preflight pass.

At `04:47:14Z`, after the clean checkpoints above, v3.39.34 encountered a shared Redis response stall during close
pressure. The exact-account bot-telemetry writer timed out twice for account 1 / bot 47 and dropped that dirty
snapshot; the next account 7 / bot 48 attempt also timed out once before recovering. The same interval logged a
shadow claim-release failure and one shadow evaluation timeout, confirming that this was not an isolated UI-write
failure. Redis reported no rejected connections, blocked clients, evictions, or Coinbase rate-limit events, and the
evaluation queues subsequently drained. Nevertheless, the permanent telemetry loss increments aggregate shadow
failures and invalidates the v3.39.34 generation. Later uptime from this process grants no restart, reconnect,
quantitative Phase 3, or canary credit. The next tagged generation must retain coalesced exact-account telemetry
through a transient multi-timeout Redis stall rather than discarding the newest snapshot after two attempts.

**v3.39.35 planned telemetry-retention correction (2026-07-27 UTC):** the runtime publisher now distinguishes a
transient bounded-attempt timeout from a graceful-shutdown flush failure. An active exact-account scope that times out
twice remains dirty and is retried with the newest coalesced snapshot on a later debounce wave; a removed bot scope is
discarded, while shutdown retains its existing finite deadline and counts any scope still unpublished at that
deadline. Retry telemetry counts every later-wave attempt, and terminal publication failures remain available for
deterministic payload or shutdown loss. Regression coverage reproduces two consecutive timed-out writes followed by
recovery and proves the newest exact-account snapshot is published with zero permanent failures. It also forces only
one account to time out while a second account for the same user and a third account for another user publish
normally, proving retry state and Redis keys do not bleed across accounts or users. Active-flush, stale-signal,
scope-removal, non-timeout failure, coalescing, and bounded-shutdown regressions remain green. The change adds no
Coinbase calls and does not alter subscriptions, strategy evaluation, durable shadow replay, or execution ownership.
All 1,092 market-stream tests pass with warnings treated as errors, and the complete backend suite passes 9,429 tests
with 60 intentional skips. It requires a fresh tagged production generation and grants no acceptance credit before
deployment.

**v3.39.35 tagged deployment baseline (2026-07-27 UTC):** the canonical Lightsail deployment backed up PostgreSQL
to `backups/postgres.bak.update_20260727_053806.dump`, applied zero new migrations, and started both exact-tag split
roles at `05:38:28Z`. The split release remained stream-shadow-only for base entries, with the existing REST
execution owner and unchanged shared 15-request/minute Coinbase ceiling. Both roles reported v3.39.35, raw trader
warnings were empty, and all 24 physical shard/source connections covered the 267 required products with zero
reconnects, sequence gaps, parse failures, or health alerts.

Through the first natural minute/five-minute close boundary, shadow evaluation completed 1,434 routes and reached a
peak scheduler depth of 758/5,000 before every scheduler, terminal, durable, terminal-recovery, and deferred queue
drained to zero. Bot-telemetry retries and permanent losses, aggregate shadow failures/timeouts, acknowledgement and
observer failures, checkpoint warnings, active repair-SLA breaches, and current-generation Coinbase rate-limit events
all remained zero. The authoritative checker passed coverage, redundancy, connectivity, no-shadow-failure,
no-throttle, decision-generation, context-identity, and repair-SLA gates, but correctly remained fail-closed. At
216.251 seconds, 1,203 histories were still WARMING, 480 restart-attributed series remained degraded, restart recovery
was pending, and evidence/parity/reconnect/resource gates were not complete. This baseline grants no restart,
reconnect, resource, quantitative Phase 3, or canary credit.

The uninterrupted exact-tag 900.030-second resource audit then passed all 15 automated gates: aggregate service CPU
was 35.392501%, peak service memory was 524,242,944 bytes, peak stream Redis usage was 4,640,976 bytes, and WebSocket
ingress averaged 53,571.705 bytes/second. All 30 API probes succeeded with 75.571 ms maximum latency and 30.029-second
maximum cadence; topology, service counters, and wall clock remained stable with zero restart, OOM, or trading-leader
loss. At 1,362.662 seconds, the same process had completed 12,239 shadow evaluations, reached a peak scheduler depth
of 822/5,000, and drained all work queues with zero shadow failure/timeout, telemetry retry/loss, terminal or observer
failure, repair-SLA breach, health alert, or current-generation Coinbase rate-limit event. The authoritative checker
therefore passes `resource_budget_reviewed`.

This does not waive later gates. The history cohort still contained 1,631 WARMING series, restart recovery remained
pending despite zero remaining restart gaps, only 147/266 eligible one-minute products had samples, and the
quantitative parity, decision-volume, and reconnect exercises had not started. The trader also emitted one
non-checked-in SQLAlchemy connection warning at `05:40:40Z`; it was not accompanied by stream queue, Redis, or
resource failure, but remains a separate lifecycle defect to trace. Resource credit is granted to v3.39.35; restart,
reconnect, quantitative Phase 3, and canary credit remain open.

At `06:09:21Z`, v3.39.35 then lost one published-close capture when the exact-account shadow work journal hit
`Timeout reading from localhost:6379`. The supervisor contained the exception to keep WebSocket ingestion alive, but
discarded the only in-memory reference to that close and incremented permanent `capture_failures=1`. The same interval
included multiple legacy REST pair watchdogs, one recovered shadow evaluation timeout, and primary-source WebSocket
keepalive timeouts; Redis reported no journal-capacity overflow, and every scheduler queue later drained. The journal's
per-account reservation is atomic and idempotent, but the supervisor has no retained retry above that boundary, so an
ambiguous or pre-write Redis timeout can strand eligible route evaluations. This invalidates the v3.39.35 generation
for restart, reconnect, quantitative Phase 3, and canary credit; later uptime from this process cannot restore those
gates. The already completed bounded resource audit remains useful resource-only evidence. The next tagged generation
must retain published closes until journal capture succeeds, safely replay a partially completed multi-account
capture, expose pending/retry/permanent-loss telemetry, and avoid blocking WebSocket ingestion on Redis availability.

**v3.39.36 capture-retention correction (2026-07-27 UTC):** published close identities now enter a bounded,
process-local background writer synchronously from the WebSocket path. The writer retains the immutable
publication-time subscription generation and retries transient Redis, journal-capacity, coordinator-capacity, socket,
and timeout failures until the exact-account work is durably captured. It batches no more expanded route work than
the coordinator can reserve, while partial multi-account retries remain exact-once at the existing durable
handler/idempotency boundary. Newly added accounts cannot inherit an older queued close, removed routes cannot
execute stale work, and same-user and different-user accounts remain isolated.

The supervisor exposes pending route work, pending closes, bounded capacity, peak depth, retries, and permanent
failures. Phase 3 acceptance, reconnect recovery, and live recovery remain fail-closed while retained capture work is
nonzero or any permanent loss is recorded. WebSocket ingestion never awaits Redis capture; graceful shutdown has a
ten-second flush bound and counts any work that cannot be retained beyond process exit. The bounded process-local
pre-journal window is explicit: abrupt process death before journal success can still lose those closes, so a fresh
tagged generation must prove zero permanent loss before receiving acceptance credit.

Validation passes all 1,106 market-stream tests and the complete backend suite with warnings promoted to errors:
9,443 passed and 60 intentionally skipped. Transient retry, delayed nonblocking capture, duplicate coalescing,
capacity exhaustion, bounded shutdown, in-flight arrival preservation, deterministic poison-work handling,
replacement-worker cleanup, partial same-user/different-user multi-account replay, publication-generation isolation,
and exact-account route-capacity splitting are covered directly. Python lint, TypeScript type-checking, symbol
registry verification, architecture validation, and independent regression/test audits are clean. The change adds no
Coinbase requests and does not alter pair selection, strategy conditions, REST execution ownership, or the shared
request ceiling. This development evidence grants no production acceptance credit before deployment.

**v3.39.38 planned logical-alias correction (2026-07-27 UTC):** production inspection after bots were converted from
USD to USDC found that the public stream covered 253 USD products and two standalone USDC markets but none of the
aliased USDC bot pairs. Coinbase accepts requests such as `BTC-USDC` but acknowledges and publishes the canonical
`BTC-USD` transport identity, so removing the old USDC exclusion alone would have produced false logical coverage.

The connection plan now derives each online product's canonical transport from Coinbase's public `alias` metadata.
Logical aliases sharing one transport remain on the same shard and generate one paced subscription per physical
source. Each parsed trade, ticker, status, and acknowledgement is expanded only to the logical products currently
required on that source before health, candle construction, repair, parity, or evaluation sees it. Dynamic quote
changes add or remove logical health coverage without resubscribing when the physical transport is already present.
Quiet-market aliases inherit the already-confirmed canonical source, direct logical status records override conflicting
canonical fan-out from the same envelope, split aliases are re-coalesced, and failed product reconciliation arms an
immediate retry rather than waiting for the discovery interval. An absent, cyclic, or offline canonical alias target
is excluded fail-closed. Existing alias targets are process-generation-pinned so Coinbase metadata cannot move a
still-confirmed logical product onto an unconfirmed socket mid-run; a changed target is adopted through guarded
restart recovery. This changes no bot/account routing, strategy
conditions, execution ownership, or shared 15-request-per-minute REST ceiling, and it adds no Coinbase WebSocket
subscriptions for alias pairs.

Unit and supervisor integration coverage proves canonical subscription deduplication, logical USD/USDC trade fan-out,
truthful logical health confirmation, same-shard alias placement, no-churn logical reconciliation, standalone USDC
markets, generation-pinned remap handling, and fail-closed missing alias targets. The final release tree passes all
1,129 market-stream/architecture guard tests and the complete backend suite with warnings treated as errors:
9,467 passed and 60 intentionally skipped. Python lint, TypeScript type-checking, symbol-registry verification, JSON
validation, diff checks, and independent architecture/regression/test audits are clean. A fresh tagged production
generation is required because prior
v3.39.37 evidence omitted the active USDC bot cohort and therefore grants no Phase 3 acceptance credit.

**v3.39.38 tagged production resource proof and checkpoint-retention finding (2026-07-27 UTC):** the canonical
Lightsail backend deployment started split web/trader roles at `09:39:25Z`. The current bot cohort expanded to 449
logical products, including 172 USDC products, with 100% primary and redundant confirmation across 24 physical source
sockets. Transport health retained zero reconnects, sequence gaps, parse failures, and Coinbase rate-limit events
under the unchanged shared 15-request/minute REST ceiling.

An uninterrupted exact-tag resource audit from `09:41:43Z` through `09:56:43Z` passed all 15 gates over 900.031
seconds: 53.872223% aggregate service CPU, 527,036,416-byte peak service memory, 5,032,414-byte peak stream Redis
usage, 49,649.420471 bytes/second WebSocket ingress, 1.057018-second maximum API latency, 30/30 healthy API probes
with 30.045806-second maximum cadence, and zero service restarts, OOM events, or trading-leader loss. This grants
resource-budget proof only.

The same generation exposed a distinct durability defect. Redis checkpoint pipelines exhausted their one-second
attempt for 85 candles at `09:45:07Z`, 84 at `09:55:03Z`, four at `09:56:03Z`, and another 130 at `09:57:03Z`.
Closed candles remained available in process, but the coalescing writer cleared each failed wave before writing and
did not retry it. The missing restart checkpoints would force avoidable REST repair after a process restart, so
v3.39.38 grants no restart, reconnect, quantitative Phase 3, or canary credit despite the independent resource pass.

**v3.39.39 planned checkpoint-retention correction (2026-07-27 UTC):** the single coalescing checkpoint writer now
retains every failed write wave and retries it after the existing bounded attempt. A newer candle for the same public
product/timeframe supersedes an older retained retry, keeping memory bounded by configured series cardinality and
preserving latest-writer order. Candle publication and repair/backfill progress never wait for the retry delay, so a
persistent Redis failure cannot hang startup restoration or monopolize the repair loop. Graceful shutdown gets a
bounded ten-second drain; only unique latest checkpoints still unpersisted at that deadline become terminal failures.

Health publishes retained checkpoint count, retry attempts, and terminal failures. Phase 3 acceptance fails closed
while retained work is nonzero or any terminal loss exists, while recovered transient retries remain admissible.
Shutdown publishes retained state before draining and recovered or terminal state afterward so loss cannot disappear
between health-loop cancellation and the next generation. Both shutdown health writes are best-effort and bounded to
two seconds so the Redis failure being reported cannot itself defeat bounded checkpoint drain or execution teardown.
Targeted coverage proves transient recovery, partial-batch identity, newer-wave coalescing, bounded persistent-failure
shutdown, health validation/alerts, supervisor publication/shutdown, and fail-closed acceptance. The correction adds
no Coinbase requests, account data, cache keys, or pair-selection changes and leaves the global REST ceiling,
strategy conditions, shadow-only ownership, and multi-bot routing unchanged. A fresh tagged production generation
must repeat resource, recovery, and quantitative evidence; v3.39.38 resource evidence cannot waive those gates. The
final tree passes all 1,122 market-stream tests and the complete backend suite with warnings treated as errors:
9,470 passed and 60 intentionally skipped. Full Python lint, TypeScript type-checking, version/JSON/diff validation,
symbol-registry verification, and independent architecture/regression/test audits are clean.

**v3.39.39 tagged production checkpoint-recovery and resource proof (2026-07-27 UTC):** the canonical Lightsail
backend deployment backed up PostgreSQL to `backups/postgres.bak.update_20260727_101741.dump`, applied zero pending
migrations, and started split web/trader roles at `10:18:54Z`. Both roles reported exact tag v3.39.39 with zero
systemd restarts. The stream confirmed all 449 logical products on both independent sources, including the 172 USDC
products introduced by the alias release, with zero reconnects, sequence gaps, parse failures, health alerts, or
Coinbase rate-limit events.

The production workload exercised the retained checkpoint path twice during observation. At `10:22:03Z`, a
one-second checkpoint attempt failed for 56 candles; at `10:31:03Z`, another failed for 15 candles. Both exact waves
were retained, retried, and drained. Health advanced `checkpoint_retries` from zero to two while
`checkpoint_pending` returned to zero and `checkpoint_failures` remained zero after each wave. Later close bursts
did not replay either wave. At `10:36:37Z`, 7,941 shadow evaluations had completed with zero scheduler failures,
timeouts, overflow, capture loss/retry, terminal acknowledgement loss/retry, or bot-telemetry loss/retry. This is
direct live proof that the v3.39.38 drop condition now recovers without adding REST requests, blocking repair
progress, starving evaluation, or creating endless replay.

An uninterrupted exact-tag resource audit from `10:22:00Z` through `10:37:00Z` passed all 15 gates over 900.008
seconds: 47.829867% aggregate service CPU, 541,949,952-byte peak service memory, 5,230,942-byte peak stream Redis
usage, 49,909.865521 bytes/second WebSocket ingress, 1.801658-second maximum API latency, 30/30 healthy API probes
with 30.044534-second maximum cadence, and zero service restarts, OOM events, or trading-leader loss. This grants the
fresh generation's resource-budget proof.

Immediately after the resource window, two more independent close bursts exercised the same recovery: 26 candles at
`10:37:03Z` and 98 at `10:38:03Z`. By `10:38:45Z`, all four retained waves had drained, checkpoint retries were
exactly four, pending and terminal failures remained zero, and 8,947 shadow evaluations had completed without
failure, timeout, overflow, capture loss, or bot-telemetry loss. Repeated stalls therefore remain bounded and do not
form an endless replay queue.

The authoritative Phase 3 checker with explicit resource review remains correctly fail-closed. It passes fresh
schema/health/heartbeat/candle progress, all shards connected, full redundant subscription coverage, checkpoint
delivery, dedupe capacity, gap recovery, zero repair-SLA breach, zero throttling, available/failure-free shadow
evaluation, drained capture, exact decision context/generation, and resource review. At `10:37:11Z`, 2,386 strategy
histories were still WARMING, 408 exact restart gaps remained, 228/449 eligible one-minute products had samples,
and parity/decision comparisons had not begun. History readiness, evidence duration/volume/breadth, 99.9%
availability/on-time rates, restart completion, bounded reconnect recovery, parity volume/coverage/match, and
decision volume/match remain open. Do not run the reconnect exercise, paper canary, or real execution route until
those existing gates pass.

**Canonical alias REST sharing implementation (2026-07-27):** repair and parity now use the process-generation-pinned
logical-to-transport plan for Coinbase REST requests as well as WebSocket subscriptions. Identical physical pages
needed by logical USD/USDC aliases are selected, permitted, fetched, and charged once, then converted back into each
logical product identity before history restoration or parity comparison. Direct repairs also use the pinned
transport while retaining their requested logical identity.

Default parity sampling batches candidates by exact candle close so the bounded backfill page cache can share alias
requests. A different physical page that does not fit the one-request parity batch is requeued for the existing fair
rotation rather than recorded as missing or divergent; a shared transport failure fans out to every affected logical
series without duplicate Coinbase attempts. Product refreshes retain the generation-pinned mapping, and newly
discovered logical products update repair and parity routing together. Product-plan mutation and authoritative
requirement/subscription reconciliation share one lock boundary, so repeated failures or queued older shard work
cannot drop or resurrect an alias transport between generations.

This implementation does not increase the shared 15-request/minute ceiling, concurrency, subscriptions, or strategy
scope. It changes no account, balance, position, budget, execution, category, or bot-selection state. The local
market-stream suite passes all 1,141 tests with warnings treated as errors; the complete backend suite passes 9,489
tests with 60 intentional skips. A tagged production generation must still prove the armed restart challenge,
quantitative parity/decision evidence, bounded reconnect recovery, paper canary, real canary, and rollback rehearsal
before their existing checklist items can be marked complete.

**v3.39.39 alias-heavy warm-up saturation evidence (2026-07-27 UTC):** after the live account's configured cohort
expanded to four USDC bots, one USD bot, and one BTC bot, the canonical tagged split deployment remained transport
healthy. At `12:05:04Z`, all 473 logical products had primary and redundant confirmation across the twelve logical
shards, with zero sequence gaps, zero Coinbase rate-limit events, and no health alerts. The unchanged shared REST
budget was fully occupied at 15 requests/minute, all 1,577 process-generation requests belonged to repair, and parity
correctly retained a zero-request owner allowance rather than competing with incomplete history.

The corresponding acceptance snapshot had 2,389 warming series, 4,986 expected closes, 4,323 emitted closes,
324/473 sampled one-minute products (68.498943% breadth), and 83 repaired gaps. Quantitative availability/on-time,
parity, restart, and reconnect gates remained fail-closed. The product and strategy requirement changes reset the
acceptance window three times, and parity had begun a fresh evidence generation at `12:04:29Z` with zero comparisons.
An exact join of this snapshot's 3,015 logical product/timeframe series against the same cached Coinbase product plan
found no missing mappings and only 1,893 unique physical series. The 1,122 shared USD/USDC physical series therefore
remove 37.214% of aligned full-pass REST work, with at most two logical aliases per physical request.

The rebalancer hotfix and alias-sharing branch also merge cleanly in an isolated worktree. Their combined tree passes
236 affected market-stream tests with warnings treated as errors, 28 focused frontend rebalancer/helper tests, the
TypeScript compiler, full Python lint, symbol-registry verification, architecture JSON parsing, and diff checks.
`v3.39.40` was merged and tagged first; the backend branch was then rebased and versioned independently as
`v3.39.41` under explicit ship authorization. Its fresh production generation must still supply every unchecked
operational gate below.

This evidence demonstrates that the blocker is duplicated logical-alias REST history work under the safe ceiling, not
subscription loss or inadequate Coinbase request pressure. Do not raise the 15-request/minute cap, run the reconnect
exercise, or activate a canary. Deploy the canonical alias REST-sharing implementation in a fresh tagged generation,
then collect new restart, quantitative, reconnect, and canary evidence.

**v3.39.41 tagged production baseline (2026-07-27 13:05 UTC):** the canonical Lightsail deployment completed from
the exact annotated tag after a PostgreSQL backup and a no-op migration pass. The immutable `v3.39.41` frontend
artifact is active, the `web` and `trader` split units are active and enabled with zero systemd restarts, the combined
unit remains inactive and disabled, and the trader continues to renew the existing leader lease. Both role-specific
health endpoints report `v3.39.41`.

The account-scoped production read for account 1 derives the current rebalancer groups as one BTC bot, one USD bot,
and four USDC bots. Each converted bot's authoritative current pair set resolves to USDC, so the backend source of
truth and the newly activated race-fenced frontend now agree; no other account was queried or included.

The fresh schema-v4 stream generation started at `13:00:13Z` with 3,015 logical product/timeframe series. At
`13:05:09Z`, all 473 intended products had primary and redundant subscription confirmation across twelve logical
shards. The process had accepted 47,457 messages with zero reconnects, sequence gaps, parse failures, health alerts,
dedupe-capacity evictions, checkpoint failures, or shadow-evaluation failures. Repair had consumed 75 physical REST
requests while the unchanged process-wide ceiling remained saturated at 15 requests/minute; Coinbase rate-limit
events and cooldown remained zero.

This is deployment and immediate-regression evidence, not Phase 3 acceptance credit. At `13:05:03Z`, 2,578 series
were still warming, 399 were degraded, restart recovery remained pending, and the new window had emitted 450 of 552
expected closes with zero repair-SLA breaches. Parity had zero validated series/comparisons and decision comparison
evidence had not started. Keep the armed-restart, reconnect exercise, quantitative acceptance, paper canary, real
canary, and rollback-rehearsal checklist items open until their existing data gates pass.

**v3.39.41 resource and warm-up evidence (2026-07-27 13:24 UTC):** an uninterrupted exact-tag 900.068-second
resource audit under saturated repair load passed all 15 automated checks. Aggregate service CPU was 75.682311%,
peak service memory was 570,044,416 bytes, peak stream Redis usage was 5,357,860 bytes, WebSocket ingress was
65,571.524424 bytes/second, and maximum API latency was 1.088087 seconds across 30 cadence-valid probes. There were
zero probe failures, service restarts, OOM events, trading-leader losses, topology changes, or counter regressions.

During the same window, degraded histories fell from 295 to zero while the unchanged 15-request/minute physical
ceiling processed 359 repair requests without a Coinbase rate-limit event. At `13:24:46Z`, all remaining incomplete
history was fail-closed as 2,931 warming series; 270/473 one-minute products had been sampled, 635 gaps had repaired,
and there were still zero current or historical repair-SLA breaches. The scheduler had completed 12,732 shadow
evaluations with no pending work, failures, capture failures, or overflow. This qualifies the current exact-tag
resource review, but does not grant readiness, restart, parity, decision, reconnect, or canary credit.

**v3.39.41 dedupe-capacity finding (2026-07-27 14:03 UTC):** the fresh generation crossed the one-hour retention
boundary with 250,343 logical closed-trade IDs, exceeding the fixed 250,000 cap inherited from the earlier
284-product cohort. Health correctly reported 343 oldest-bucket capacity evictions and
`stream_dedup_capacity_exhausted`, invalidating the generation before any recovery or canary exercise. This was not a
Coinbase throttle or process failure: the same snapshot retained 473/473 redundant subscriptions, zero sequence
gaps, zero parse failures, zero checkpoint failures, and zero rate-limit events.

The bounded default is raised to 1,000,000 IDs, four times the measured alias-heavy hourly peak. The exact-tag
resource audit above leaves more than 2 GB of service-memory headroom, while the change preserves one-hour
time-based expiry, oldest-bucket fail-closed eviction, occupancy/eviction telemetry, and acceptance rejection on any
capacity loss. It changes no Coinbase request rate, account state, bot scope, strategy condition, or execution
ownership. An isolated worst-case allocation of 1,000,020 realistic retained trade-ID strings added 95,813,632 bytes
of RSS, keeping the measured production peak plus full additional capacity well below the 2.5 GB service budget. A
fresh tagged generation must still prove zero capacity evictions across the full evidence window.

**v3.39.42 deployed baseline (2026-07-27 14:22 UTC):** the canonical tagged deployment completed after a fresh
PostgreSQL backup and no-op migration pass. Both split roles and the immutable frontend report `v3.39.42`, the
combined service remains disabled, the trader has zero systemd restarts and continues renewing the leader lease, and
stream execution remains disabled. The new live builder publishes the 1,000,000-ID bound with zero capacity
evictions, alerts, checkpoint failures, sequence gaps, parse failures, reconnects, or Coinbase rate-limit events.
All 473 intended products have primary and redundant confirmation under the unchanged 15-request/minute ceiling.
This starts a fresh fail-closed generation; cross the one-hour boundary and the complete acceptance window before
crediting the capacity correction.

**v3.39.42 one-hour capacity proof (2026-07-27 15:28 UTC):** the exact-tag generation crossed 67.6 minutes and
1,159,880 accepted messages without a capacity eviction. Retained closed-trade IDs peaked at 334,710 and then fell
to 326,666 as the one-hour expiry boundary advanced, proving occupancy is time-bounded rather than growing toward the
new ceiling. Five natural primary-source keepalive reconnects preserved 100% redundant product confirmation with
zero sequence gaps or requirement-generation resets. The same window retained zero health alerts, Coinbase
rate-limit events, checkpoint failures, shadow failures, service restarts, or leader losses while processing 994
physical repair requests at the unchanged 15-request/minute ceiling. This validates the capacity correction; it does
not grant the still-pending history-readiness, restart-boundary, parity, decision, bounded both-source reconnect, or
canary evidence.

**v3.39.42 terminal-acknowledgement finding (2026-07-27 16:27 UTC):** after more than 89,000 completed shadow
evaluations, the exact-account terminal journal acknowledgement for account 7/bot 49/`FLR-USD` exceeded both
two-second attempts during a minute-boundary burst. The committed result and journal record remained durable; the
next close replayed the committed route, removed the journal entry without a second strategy invocation, and drained
terminal recovery to zero. Health correctly retained one cumulative shadow failure and invalidated the generation.
Redis had zero blocked/rejected clients or evictions, and contemporaneous slow commands were at most about 140
milliseconds, isolating trader-loop response starvation rather than Redis execution or Coinbase pressure.

Terminal acknowledgement now has an independent five-attempt budget with one-second spacing. The idempotent
compare-before-delete journal operation retains exact-account and global capacity throughout retry, while exhausted
timeouts still enter the existing durable recovery queue and fail admission. Strategy work retains its separate
two-attempt/20-second policy, non-timeout conflicts remain immediate failures, and stream execution stays disabled.
Regression coverage hangs the first three acknowledgements, proves the fourth clears the journal with one strategy
invocation and zero failure, and separately proves an exhausted terminal budget remains replayable and visible. A
fresh tagged generation must prove zero terminal acknowledgement failures under the current 3,752-route cohort.

**v3.39.43 deployed baseline (2026-07-27 16:43 UTC):** the canonical Lightsail deployment completed from the exact
annotated tag after a PostgreSQL backup and no-op migration pass. The immutable frontend and both split-process
health endpoints report `v3.39.43`; web and trader are active with zero systemd restarts, the combined service remains
inactive and disabled, and the trader continues renewing the leader lease. Stream execution remains disabled.

The fresh fail-closed generation confirmed all 473 intended products on both public sources across 12 shards. It
started with zero terminal acknowledgement retries or failures, shadow failures, dedupe-capacity evictions,
checkpoint failures, sequence gaps, reconnects, parse failures, Coinbase rate-limit events, or health alerts. The
builder publishes the 1,000,000-ID ceiling and the shared REST repair ceiling remains 15 requests/minute. Automated
acceptance correctly remains false while history, parity, decision volume, elapsed evidence, and recovery exercises
warm from the new generation; do not credit the invalidated `v3.39.42` generation toward those gates.

**v3.39.43 resource finding (2026-07-27 17:21 UTC):** an uninterrupted 900.029-second exact-tag saturated-repair
audit passed 13 of 15 checks but failed API health and latency: one of 30 paired web/trader probes failed and maximum
combined probe latency reached 7.080 seconds against the two-second budget. The same window remained within CPU,
memory, Redis, WebSocket-ingress, cadence, leader, restart, and OOM budgets. A separate five-second endpoint trace
isolated the delay to trader while web remained responsive, repeatedly reproducing 1.5-3.3-second trader pauses at
minute close.

A 100 Hz production sampling profile attributed 2.3 seconds of the boundary window to serializing and hashing the
same immutable, large bot subscription for every captured pair close. It also caught 1.6 seconds of synchronous TLS
trust-store construction by a normal public Coinbase request. v3.39.44 computes each subscription fingerprint once
per immutable index generation, keys it by exact `(account_id, bot_id, category_user_id)`, and atomically replaces the
cache with the index. Public requests retain a new async client, response-ticket ordering, retry/cooldown behavior,
and the shared physical ceiling while reusing one immutable TLS context. Local worst-cohort microbenchmarks reduced
3,752 fingerprint accesses from 0.990 seconds to 0.000153 seconds and 20 client initializations from 0.130 seconds to
0.00194 seconds. The failed v3.39.43 resource window grants no acceptance credit; a fresh tagged generation must
repeat the complete resource and Phase 3 evidence.

**v3.39.44 deployed resource proof (2026-07-27 18:06 UTC):** the canonical exact-tag deployment completed after a
PostgreSQL backup and no-op migration pass. Both split roles and the immutable frontend report `v3.39.44`, web and
trader have zero systemd restarts, the combined service remains inactive and disabled, the leader lease renews, and
stream execution remains disabled. All 473 intended products have primary and redundant confirmation across 12
shards under the unchanged 15-request/minute physical repair ceiling.

The uninterrupted 900.031-second saturated-repair audit passed all 15 checks: 28.028274% aggregate service CPU,
486,178,816-byte peak service memory, 5,448,518-byte peak stream Redis usage, 67,990.154594 bytes/second WebSocket
ingress, 30/30 healthy paired API probes, 0.320162-second maximum paired API latency, and zero restarts, leader-loss
events, or OOM events. A separate 120-sample five-second trace across ten minute boundaries returned HTTP 200 for
both roles throughout; trader latency peaked at 0.638603 seconds, compared with 3.283607 seconds in the pre-fix
trace. At the post-audit checkpoint, the fresh generation had completed 8,819 shadow evaluations with zero
evaluation, timeout, overflow, terminal-acknowledgement, checkpoint, dedupe-capacity, sequence, parse, throttle, or
health-alert failures. History remained fail closed at 2,391 warming and 586 degraded series, so recovery, parity,
decision-volume, and canary gates remain open.

**v3.39.44 in-flight generation finding (2026-07-27 18:55 UTC):** a live subscription-index replacement occurred
while old-generation evaluation work remained in flight. The coordinator's first fingerprint optimization had
atomically discarded the old index cache, so terminal acknowledgement reconstructed old work with the replacement
fingerprint. The exact-account journal correctly rejected the mismatch rather than deleting a different generation's
record. By the diagnostic snapshot, 637 terminal acknowledgements had failed, 2,806 capture routes had been counted
failed, and 444 durable records remained pending; stream execution stayed disabled and REST remained the sole entry
owner. A coincident natural source reconnect reset quantitative evidence. This invalidates the complete `v3.39.44`
generation for Phase 3 even though its earlier resource-only performance window passed.

v3.39.45 stores the precomputed fingerprint on each frozen `BotStreamSubscription` object rather than in a
replace-on-generation coordinator map. An old `ShadowEvaluationWork` therefore retains the exact old subscription
and fingerprint through terminal acknowledgement, while replacement work receives a distinct frozen object. The
fingerprint payload still includes `account_id`, `bot_id`, and `category_user_id`; there is no shared global cache or
unbounded old-generation map. A deterministic regression blocks an old handler, replaces the same bot's index,
releases the handler, and proves the original journal entry clears with zero terminal or scheduler failures. A
different-account regression proves JSON/SHA serialization occurs once per exact subscription object and produces
different fingerprints. A fresh tagged generation must repeat resource, recovery, and complete Phase 3 evidence.

**v3.39.45 deployed resource proof (2026-07-27 19:28 UTC):** the canonical Lightsail deployment completed from
annotated tag `v3.39.45` at commit `e4604235723de7327f1990ce0d14b8a0cc05de89` after a PostgreSQL backup and no-op
migration pass. Both split roles report the exact tag with zero systemd restarts, the trader renews the sole leader
lease, and stream execution remains disabled. All 444 intended products had primary and redundant source
confirmation across the 12 logical shards.

The uninterrupted 900.024-second exact-tag resource audit passed all 15 automated checks: 27.052424% aggregate
service CPU, 526,467,072-byte peak service memory, 5,478,484-byte peak stream Redis usage, 69,696.83912 bytes/second
WebSocket ingress, 30/30 healthy cadence-valid API probes, 0.431052-second maximum paired API latency, and zero
service restarts, leader-loss events, or OOM events. At the post-audit checkpoint, the generation had accepted
183,373 messages and completed 9,344 shadow evaluations with zero capture, evaluation,
terminal-acknowledgement, durable-recovery, sequence-gap, throttle, or health-alert failures. This validates the
v3.39.45 resource correction and the in-flight subscription acknowledgement fix under repeated live reconciliation
and close bursts, but does not grant Phase 3 acceptance credit.

**v3.39.45 restart-cohort finding (2026-07-27 21:16 UTC):** the initial tagged generation started with 444 products
and 2,802 product/timeframe series, then reset after 57 minutes to 464 products and 2,938 series with
`requirements_changed`. The reset correctly discarded restart credit, and 13 previously restart-attributed gaps
later became live repair-SLA breaches. A fenced exact-tag trader restart at `20:18:48Z` re-armed the stable
464-product cohort with zero historical breaches. It cleared all 907 delayed restart gaps, warmed for another
57 minutes, and then reset again to 430 products and 2,697 series. The second reset again occurred before restart
credit and invalidated the generation.

This was not Coinbase list instability, account activity, or request throttling. One bounded comparison found both
the cached and fresh public endpoint responses contained the same 937 raw products and produced the same
929-product logical transport plan. No position opened or closed around the reset, both generations retained full
primary and redundant subscription coverage, and Coinbase rate-limit counters remained zero. The repeating
post-restart timing isolated process-local live `status` state: startup built bot requirements from REST product
metadata, but a later status snapshot removed products that Coinbase currently marked disabled. Restart discarded
that newer status state, so the same membership correction and evidence reset recurred.

v3.39.46 persists the latest public product status and event time in one tenant-free Redis checkpoint, bounded to
5,000 products with a two-hour TTL. Startup restores current entries before loading any bot requirements, while
removed products and entries older than the TTL are pruned. Newer online events are retained as well as disabled
events, preventing stale offline replay from suppressing a restored product. Status persistence runs in the existing
background reconciliation worker rather than the WebSocket receive loop, and a concurrent newer event keeps the
checkpoint dirty for a follow-up write. The payload contains no user, account, bot, strategy, position, balance, or
budget data. A fresh tagged production generation must prove the cohort remains exact across the status-refresh
boundary before restart, reconnect, quantitative acceptance, or canary credit is granted.

**v3.39.46 tagged production continuation (2026-07-27 21:48 UTC):** the canonical Lightsail backend deployment
completed from annotated tag `v3.39.46` at merge commit `8687c8e21f4907c4f4a0dfe180dbb740e60c5b52` after backup
`backups/postgres.bak.update_20260727_214807.dump` and a no-op migration pass. Both split roles reported the exact
tag with zero systemd restarts, the trader retained the sole leader lease, stream execution remained disabled, and
REST remained the sole entry owner. The restored evidence cohort initially remained exact at 430 intended products
and 2,697 product/timeframe series with `window_reset_reason=restart_restored`; both physical sources confirmed all
430 products and health retained no alerts.

The new `zenith:market-stream:product-status` checkpoint appeared immediately with schema version 1, a two-hour TTL,
430 bounded public product entries, and only `disabled` plus `event_time` fields. It contained no user, account, bot,
strategy, position, balance, budget, or execution data. During the first 20 minutes, the initial 477 exact restart
gaps repaired to zero under the unchanged 15-request-per-minute global Coinbase REST ceiling. Additional delayed
pre-start timeframe buckets subsequently joined the exact restart challenge, so restart completion remained open.
No active or cumulative repair-SLA breach, rate-limit event, checkpoint loss/retry, capture loss/retry, terminal
acknowledgement failure/retry, scheduler failure/timeout/overflow, or health alert occurred. Two natural
primary-source keepalive reconnects were absorbed by redundant sources before history readiness; they receive no
controlled reconnect credit.

An uninterrupted exact-tag resource audit under maximum repair load passed all 15 automated gates over 900.031
seconds: 32.912884% aggregate service CPU, 575,528,960-byte peak service memory, 5,463,889-byte peak stream Redis
usage, 63,120.391474 bytes/second WebSocket ingress, 30/30 cadence-valid API probes, 0.542205-second maximum API
latency, and zero service restarts, leader-loss events, OOM events, topology changes, or probe failures. This grants
fresh v3.39.46 resource-budget evidence only.

**v3.39.46 recurring-cohort root cause (2026-07-27 22:45 UTC):** the exact cohort reset again at the same
approximately 57-minute post-start boundary, from 430 products and 2,697 series to 448 products and 2,825 series.
The product-status checkpoint was present, current, bounded, and healthy. A simultaneous cached-versus-fresh
Coinbase product comparison was also exact: both responses contained 937 raw products and produced the same
929-product logical transport plan. The v3.39.46 product-status hypothesis was therefore disproved.

The actual changing input was the global delist-risk classifier. APScheduler launched it 30 minutes after every
process start, regardless of when its previous daily pass completed. Its metrics and AI pass took approximately
27 minutes, then restored category rows and legitimately changed bot category-filtered requirements. Because its
last completion existed only in process scheduling state, every deployment or trader restart repeated the global
classification and reset the acceptance cohort around startup plus 57 minutes. Production retained REST execution
ownership throughout, so this invalidated evidence without exposing order execution to the unstable generation.

v3.39.47 makes the classifier cadence durable in the global `system.settings` table. A successful classifier pass
records its UTC completion in the same transaction as category mutations; failed passes do not advance the marker.
An hourly due check skips completions from the preceding 23 hours, preventing restart-triggered duplication without
letting a restart just before the threshold postpone classification for another day. The first scheduled invocation
after this release initializes a missing marker without reclassifying, avoiding one final transition reset on
deployments upgraded from v3.39.46. The marker is global because the classified category catalog is global and
contains no account, user, bot, position, balance, budget, credential, or execution state. Direct classifier
invocations retain their existing behavior.

**v3.39.47 continuation checklist:**

- [ ] Deploy the exact annotated tag with split-role health and REST-only execution ownership.
- [ ] Confirm the first scheduled classifier invocation initializes the missing durable marker without category changes.
- [ ] Retain one exact requirement cohort beyond the previous 57-minute reset boundary.
- [ ] Settle every exact restart bucket without a repair-SLA breach or Coinbase throttle.
- [ ] Reach zero WARMING series without a requirement/status-cohort reset.
- [ ] Credit the armed restart challenge from the first post-ready live trade-bearing candle.
- [ ] Complete the bounded both-source shard reconnect and exact-gap repair exercise.
- [ ] Complete the six-hour cohort-scaled breadth, availability, and latency window.
- [ ] Complete cohort-scaled REST candle and context-identical decision comparisons.
- [ ] Activate, quantify, replay-test, restart-test, disconnect-test, and hand back the exact paper canary.
- [ ] Rehearse the global rollback/kill switch and return all routes to REST.
- [ ] Obtain explicit approval and conservative limits before any real-account canary.

For the six-hour window, the acceptance target is the larger of 3,000 statistical
samples or 35% of the configured cohort's scheduled capacity. Every covered product
must contribute at least 30 trade-bearing one-minute buckets and product coverage must
remain at least 95%. Parity uses the same 35% capacity rule over the cohort's required
series (including the configured 1m/3m/5m/1d mix); shadow-decision evidence uses the
one-minute cohort capacity. These targets remain fail-closed on malformed or missing
cohort cardinality and do not credit empty market intervals as missed stream candles.

---

## Rollout and Deployment

1. Ship Phases 0-3 with stream disabled by default.
2. Enable `STREAM_MARKET_DATA_ENABLED=true`, `STREAM_SHADOW_MODE=true` on the Fedora production host.
3. Observe ingestion/parity only; current REST monitor remains sole execution owner.
4. Ship shadow evaluator; compare results without orders.
5. Enable the exact paper route only after Phase 3 passes:
   `deployment/enable-stream-paper-canary.sh --route 9:57:7 --resource-budget-reviewed --yes`.
6. Enable one real canary only after acceptance review.
7. Expand progressively; never bulk-switch all bots.

The canonical Fedora deployment builds the frontend artifact off-host, uploads it to
`~/ZenithGrid/frontend/releases/vX.Y.Z/`, then activates it and restarts the active
`zenithgrid-local.service` manager:

```bash
ssh fedora.local 'cd ~/ZenithGrid && git pull --ff-only origin main && \
  bash deployment/activate-frontend-release.sh vX.Y.Z && \
  systemctl --user restart zenithgrid-local.service'
```

The Phase 3 evidence window starts only after the tagged release is deployed with
`STREAM_MARKET_DATA_ENABLED=true` and `STREAM_SHADOW_MODE=true`. Do not mark Phase 3 or
start Phase 4 from a development/local telemetry run.

For the first paper-canary proof, set `STREAM_ACCEPTANCE_ROUTES` to the same exact
`account_id:bot_id:category_user_id` route that Phase 4 will later admit. This constrains
shadow subscriptions, repair, parity, and decision evidence to that route while every other
bot remains REST-owned. The setting is valid only for shadow ingestion and is cleared by
both paper-canary activation and rollback tooling.

Do not start a second Fedora manager or trader, or modify/bypass the trading-leader key.

---

## Rollback Plan

Every phase must have an immediate configuration rollback:

```bash
deployment/rollback-stream-execution.sh --yes
```

The command verifies a clean tagged checkout, backs up `backend/.env`, stops the selected combined or split
trader unit (including an enabled-but-stopped unit on a safe rerun), refuses an extant trading-leader lease or
any exact-route lease/entry attempt, hands every
validated durable route back to REST, atomically applies the disabled configuration below, restarts the same
unit, and verifies zero remaining stream-owned records. Any failure leaves trading stopped for inspection.

```text
STREAM_MARKET_DATA_ENABLED=false
STREAM_SHADOW_MODE=true
STREAM_SHADOW_EVALUATION_ENABLED=false
STREAM_EXECUTION_ENABLED=false
STREAM_CANARY_ROUTES=
STREAM_CANARY_BOT_IDS=
```

Rollback behavior:

1. Disable stream new-entry ownership.
2. Stop stream evaluator/supervisor gracefully.
3. Clear/expire stream decision and checkpoint keys only through versioned tooling; do
   not delete the trading-leader lease.
4. Restore REST monitor ownership after verifying no stream evaluation is in flight.
5. Existing positions continue through the established monitor/order reconciliation
   paths throughout rollback.
6. Use the normal tagged rollback/deploy process; never hand-edit production code.

No database rollback is expected for Phases 0-4 because no schema is proposed. If a
later phase adds persistence, back up PostgreSQL with `pg_dump -Fc`, stop services, and
provide a separately reviewed idempotent migration/rollback.

---

## Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Silent WebSocket gap causes false indicator state | Sequence/time gap detection, fail-closed entries, bounded REST repair |
| Locally built candles diverge from Coinbase | Quantitative shadow parity, tolerances, quarantine, REST reference |
| Duplicate reconnect events place duplicate orders | Stable trade dedupe plus bot/product/candle decision `SET NX` key |
| Stream overload on 2 vCPU host | Sharded connections, bounded queues, recorded load tests, lag alerts |
| High-volume ticker bandwidth | Subscribe only required products; evaluate ticker vs level2 needs; configurable shards |
| Illiquid products close connections | Heartbeats on every shard, stale status, gap-fill policy tests |
| Mixed partial/closed candles cause lookahead | One documented closed-candle rule used by live and backtest |
| Stream and REST both execute | Per-bot engine owner, trading-leader lease, idempotency key, rehearsed handoff |
| Cross-account contamination | Global public market data only; all bot/position/budget/execution state scoped and tested |
| Split process reads stale local state | Redis health/checkpoints; evaluator only in trader process |
| Redis unavailable | New entries fail closed or remain REST-owned; existing position management continues |
| Product list changes | Status/product reconciliation updates subscription index deterministically |
| Scope expands into full order WebSocket rewrite | User order channel explicitly out of scope for initial PRP |

---

## Commercialization Check

- [x] Works for multiple users and many bots without duplicating public market-data calls.
- [x] Keeps credentials out of public subscriptions; authenticated user channels are out
  of initial scope.
- [x] Preserves strict per-account trading state and execution.
- [x] Improves a user-visible paid-product property: reliable, timely signal coverage.
- [x] Differentiates ZenithGrid from polling-only retail bot engines.
- [x] Provides measurable health/coverage rather than unverifiable “real-time” claims.

---

## Open Decisions Required Before Phase 1 Implementation

These decisions should be resolved through shadow measurements, not guesses:

1. Number of WebSocket shards and maximum products per shard on the Fedora production host.
2. Allowed trade lateness window before closing a 1m candle.
3. Exact empty-minute candle policy and parity implications.
4. REST OHLCV parity tolerances, especially volume and late trades.
5. Redis checkpoint history depth versus startup REST backfill volume.
6. Whether live spread requires full `ticker` for every product or only products whose
   non-spread conditions are close enough to evaluate; correctness comes before bandwidth.
7. Which first paper and real canary bots are approved.

None of these blocks building protocol fixtures, supervisor shadow ingestion, or the
canonical candle builder behind disabled flags.

---

## Quality Score

**8/10 confidence for one-pass implementation of Phases 0-3.**

The repository patterns, Coinbase protocol, lifecycle fence, candle utilities, REST
fallback, and validation gates are identified. Confidence is not 10/10 because shard
capacity, late-trade behavior, and REST parity tolerances require production shadow data.
Phases 4-7 intentionally require gated operational evidence and should be executed as
separate reviewed releases rather than one large change.

**Initial-readiness evidence boundary correction (2026-08-09):** `v3.39.85` keeps live parity
sampling available while other histories warm, but discards only the pre-readiness parity samples and
begins decision-comparison baselining only when the exact acceptance cohort first becomes fully ready.
The acceptance window generation remains unchanged, so subsequent warm pauses and the required
restart-recovery proof preserve the established parity/decision cohort rather than resetting it. A
monotonic parity evidence epoch also rejects a reference request that began before readiness but
finishes after this one-time purge.

**REST-parity and repair-evidence correction (2026-08-09):** the `v3.39.87` Fedora shadow cohort
closed on time and reached full subscription/history readiness, but its parity comparison remained
unsafe for promotion. Direct Coinbase checks showed that a one-bucket candle request can omit the
requested start or include an adjacent bucket; `v3.39.88` requests one preceding bucket and selects
only the candle with the stream candle's exact start. The same observation recorded late source batches
after a candle had already been compared and repaired. Any such invalidation now restarts both acceptance
and parity evidence from the same timestamp, so no provisional result survives into the six-hour gate.
The cohort must be reset after deploying this correction; do not run recovery exercises or enable the
paper route until all Phase 3 checks pass on the new generation.

**Readiness-generation correction (2026-08-09):** the first `v3.39.88` shadow run reached full
history readiness at `10:19:10 UTC`, but parity retained its `10:00:01 UTC` warm-up generation because
the supervisor reset parity to the acceptance window start rather than the first evidence-ready timestamp.
`v3.39.89` resets parity to `evidence_started_at` when readiness first becomes true, preserving the window
start only for genuine continuity resets. The prior run is invalid for promotion; deploy this correction and
collect a new clean cohort before exercising recovery or enabling the paper route.

**Canonical-publication grace correction (2026-08-12):** direct Coinbase public REST probes showed that
just-closed one-minute candles could change or remain absent through 85 seconds after close, while sampled
active products were stable at 125 and 185 seconds. `v3.39.135` therefore increases the shared canonical
publication grace to 120 seconds and advances the evidence marker to
`canonical-one-minute-cohort-v5`. The deployment must discard every prior acceptance, parity, and decision
sample collected using the 30-second grace; unavailable higher-timeframe history remains outside the
one-minute Phase 3 acceptance cohort and must not delay this clean run.

**Canonical-depth readiness correction (2026-08-12):** filtering Phase 3 to one-minute routes was not
sufficient: the accepted route retained each bot's full indicator lookback (for example, 200 candles), so a
sparse or unavailable long-history repair could still prevent the canonical transport cohort from becoming
ready. `v3.39.136` makes the shared `CANONICAL_CLOSE_LOOKBACK=2` authoritative for that cohort, matching
the canonical REST finalizer's own two-candle fetch depth. The Phase 3 gate therefore proves live close
transport, canonical REST publication, parity, and decision comparison without waiting for unavailable
strategy history. Full route-specific history remains independently required and fail-closed for shadow
evaluation and trading. The evidence marker advances to `canonical-one-minute-cohort-v6`; all evidence
from the coupled-depth cohort is invalid for promotion.

**Evidence-ready generation alignment correction (2026-08-12):** a normal startup window can begin before
the canonical cohort is ready. Parity and decision evidence correctly begin at `evidence_started_at` after
that readiness transition, but the Phase 3 checker still compared them to the older process-window start and
therefore rejected valid evidence as cross-generation. `v3.39.137` compares all evidence streams to the
authoritative evidence-ready timestamp instead. This gate-only correction does not change candle transport,
canonical publication, or evidence contents, so the already-running v6 cohort remains valid; missing,
malformed, or truly different evidence starts still fail closed.

**Restart quiet-gap repair correction (2026-08-12):** production restart recovery exposed
exact one-minute gaps where Coinbase confirmed the target REST window was quiet but did not return an older
seed candle. The repair path previously waited for that unrelated historical seed and could let a confirmed
restart gap age into the ordinary repair-SLA latch. `v3.39.138` permits only a contiguous,
authoritative locally restored one-minute candle immediately before an exact restart-attributed gap to seed
the quiet REST normalization. Synthetic, noncontiguous, non-restart, and higher-timeframe history remain
ineligible. This does not relax live-gap SLA enforcement or strategy-history readiness. The subsequent
`canonical-one-minute-cohort-v7` marker invalidates the v6 cohort because its restart-era repair-SLA
breaches are fail-closed; collect a fresh clean cohort before Phase 3 recovery exercises or Phase 4 promotion.

**Delayed startup subscription attribution correction (2026-08-12):** a lengthy initial backfill can delay
the first live subscription across multiple one-minute boundaries. The pipeline previously tagged only the
startup bucket and the eventual subscription bucket as restart recovery, leaving every intervening startup
minute as an ordinary live gap despite no source having yet been requested. `v3.39.140` extends only that
first planned-subscription interval from the restart observation through the subscription bucket. Reconnects
and all later gaps remain ordinary SLA-governed gaps. Because the v7 cohort breached the repair SLA during
this misclassification, `canonical-one-minute-cohort-v8` invalidates it and begins a fresh clean Phase 3 run.

**Restart identity lifetime correction (2026-08-12):** the temporary quarantine for the initial restart bucket
can expire during a lengthy startup backfill before the first subscription arrives. The pipeline retained the
durable restart observation timestamp but mistakenly required the expired temporary bucket to extend the
planned startup interval, so the delayed startup minutes again became ordinary live gaps. `v3.39.141` extends
only products carrying that durable restart marker; newly added products and reconnects remain ordinary live
observations. The v8 cohort breached the repair SLA from this defect, so `canonical-one-minute-cohort-v9`
invalidates it before the next clean Phase 3 evidence run.

**First-live-minute canonical parity correction (2026-08-12):** even after subscriptions are active, a
source's first non-snapshot trade can arrive partway through its current one-minute bucket. The raw candle
then has only post-subscription volume while Coinbase REST contains the full bucket, creating a false
canonical parity divergence. `v3.39.142` quarantines only that exact first-live bucket as restart recovery
unless an alternate source was already live before the bucket began. The v9 parity samples include that
partial boundary and are therefore invalid; `canonical-one-minute-cohort-v10` starts the next clean Phase 3
evidence run.

**Delayed first-live delivery correction (2026-08-12):** a source's first non-snapshot trade may be delivered
after its exchange event minute has rolled over. The initial guard compared the event bucket with the local
receipt bucket and skipped that partial prior-minute candle, allowing the v10 cohort to retain stale canonical
parity divergences. `v3.39.143` quarantines the trade's exact event bucket before ingestion. The v10 samples
cannot prove the corrected boundary, so `canonical-one-minute-cohort-v11` starts a fresh clean Phase 3 run.

**Alternate-covered startup lifecycle correction (2026-08-12):** an alternate source can legitimately cover a
product's first live minute, so that minute must remain eligible. The prior guard retained the product's
process-start marker in that case; after the source later reconnected, its next first-live trade could be
misclassified as a fresh startup boundary and create a repeated restart-attributed repair. The lifecycle now
clears the startup marker whenever the first live trade is observed, while quarantining only an uncovered first
minute. `canonical-one-minute-cohort-v13` rejects the repeated-boundary cohort and requires a fresh tagged
production run demonstrating that normal source reconnects do not manufacture restart-recovery gaps.

**History-independent recovery proof (2026-08-12):** `v3.39.147` removes the last stale runtime
`history_not_ready` rejection from the bounded operator reconnect command. Strategy-specific history remains
fail-closed for evaluation and trading, but it is not a prerequisite for canonical transport recovery. On
`fedora.local` in `zenith-box`, the tagged recovery exercise for shard `0` was accepted at `08:31:00 UTC` and
completed at `08:31:03 UTC`. Both physical sources reconnected, `reconnect_recovery_count` increased from `0`
to `1`, `restart_recovery_count` reached `2`, all 150 products retained 100% primary and redundant coverage,
and repair-SLA breaches remained `0`. The post-exercise artifact recorded zero degraded series and 779 repaired
gaps. This closes the tagged restart and bounded reconnect-recovery checklist items only. Phase 3 remains open
for the fresh `canonical-one-minute-cohort-v11` six-hour canonical availability, parity, and paired
decision-evidence volume gates; unavailable broader strategy history is not a Phase 3 blocker.

**Canonical trade-feed correction (2026-08-09):** the aligned `v3.39.89` cohort still produced real
post-readiness OHLCV divergence with no late source arrivals or source reconnects. An isolated Advanced
Trade `market_trades` capture reproduced the missing-trade candle values, proving the issue was upstream of
the builder and parity selector. An isolated Coinbase Exchange `matches` capture reconciled exactly with
the canonical Coinbase Exchange REST candle, including OHLC, volume, and trade count. `v3.39.90` therefore
moves both redundant trade sources to the Exchange feed, keeps status reconciliation on one source only,
and deliberately does not treat the Exchange feed's global filtered sequence number as a per-connection
gap detector. This transport change invalidates every prior Phase 3 cohort. Deploy it, reset only the
acceptance/parity keys, and collect the required clean evidence before any recovery exercise or paper canary.

**Canonical-close architecture correction (2026-08-09):** subsequent live authenticated, pre-subscribed
Advanced Trade captures proved that `market_trades` is not a complete canonical trade feed: both volume and
occasionally OHLC differed from Coinbase's own REST candle after publication grace. The public Advanced
`ticker` channel cannot replace it because its updates omit the timestamp and per-trade size required to build
OHLCV. Coinbase Exchange `full` requires Exchange-specific credentials that are not available to the Advanced
Trade account. The production design therefore treats the WebSocket solely as a low-latency trade-bearing-close
trigger. It finalizes exactly one REST `ONE_MINUTE` candle per active product, derives every configured slower
timeframe from the canonical one-minute history using the existing rollup helper, and never dispatches the raw
higher-timeframe value. A measured, read-only 48-request production probe completed with zero Coinbase rate-limit
errors; the shared budget is therefore 48 requests/minute and startup refuses execution when the eligible product
universe exceeds the post-replay capacity. Raw-versus-REST differences remain durable observability, but Phase 3
promotion now requires canonical sample volume and zero terminal canonical skips in addition to the existing
history, subscription, recovery, shadow-decision, resource-review, and rollback gates. Every existing raw-parity
cohort is invalid for promotion and must be reset after deployment.


### 2026-09-08 — Repair tier starvation correction (v3.41.36)

The v3.41.35 post-restart run did not establish production acceptance. At
15:48 UTC, the live USDC QFL route evaluated one of 161 eligible pairs and
the BTC QFL route still had no fresh post-restart evaluation report. Diagnostics
showed incomplete hourly/daily strategy histories; repair telemetry showed 542
live-gap deferrals and zero live-gap attempts while restart recovery remained
pending. Existing live deal 3655 was independently verified open after restart.

A regression reproduced persistent first-tier repair work starving both later
tiers indefinitely. Repair selection now promotes a constrained tier after four
batches with postponed work, using the longest wait first. Free shared-alias
admissions and partial admissions do not erase the wait. Existing per-tier
cursors, physical-page deduplication, hard request caps, and soft batching remain
authoritative. This bounds selection opportunities, not wall-clock recovery time.

Production acceptance remains open: verify live repair attempts advance, required
histories warm, and evaluation coverage recovers after deployment. The existing
Phase 3 checker treats parity and decision checks as observational; its PASS alone
does not prove the PRP's complete correctness or paper/recovery/rollback gates.
No acceptance checkbox is closed by this scheduling fix or by service health.


### 2026-09-08 — Resource evidence accounting correction

The v3.41.36 15-minute resource report ending 16:23:08 UTC is **invalid for
CPU and memory acceptance**, despite its automated PASS. It measured only
`zenithgrid-local.service` (the Distrobox launcher): 32,530,432 bytes peak and
0.084% CPU. Host process/cgroup inspection proved web and trader run in the
separate `zenith-box` libpod container group. The original result must not be
used to assert the resource-review gate.

The corrected sampler adds the exact running container's cgroup v2 cumulative
CPU and current/peak memory, validating its ID, start identity, and membership.
It uses host execution when invoked inside Distrobox and fails closed when
accounting is unavailable. Container identity changes invalidate paired samples.
The unchanged resource ceiling now conservatively includes PostgreSQL and Valkey
in that container, as well as web/trader and the separately counted launcher.
A corrected 15-minute read-only measurement is required; no service restart is
needed to run this CLI correction.

The broader backend validation found activation-wrapper help/runtime ordering,
three over-limit stream modules, and a public-request timing assertion requiring
resolution. The concurrent symbol-registry failure was caused by adding the
sampler helper during the run; the snapshot has been regenerated. These findings
remain separate from live coverage, parity, canary, and rollback acceptance.


### 2026-09-08 — Corrected resource window and structural validation

The corrected sampler completed a 900-second production window from 16:37:55
to 16:52:55 UTC, counting both the launcher and exact running `zenith-box`
container. It measured 1,297,223,680 bytes combined peak memory, 27.188% of one
CPU core, 54,817,856 bytes peak stream Redis usage, and 30 healthy API probes
(maximum latency 0.023 seconds). No service restart or leader loss was observed.
All resource assessment checks passed. This is evidence for the resource budget
only; it does not establish candle coverage, parity, or canary completion.
Raw before/after snapshots and assessment are preserved in the session artifact
[`evidence/2026-09-08-v3.41.36-resource-window.json`](evidence/2026-09-08-v3.41.36-resource-window.json); the invalid launcher-only report
must remain excluded.

Structural validation is being corrected by relocating existing method bodies:
acceptance counter restoration to its persistence mixin; cohort readiness queries
to `pipeline_readiness`; and periodic repair/parity loops to `repair_coordination`.
All seven moved methods are AST-identical. Public methods and lock/state ownership
remain unchanged. Activation argument parsing now precedes runtime discovery and
preserves the original arguments on Distrobox handoff.


### 2026-09-08 — Full regression validation

After the resource-accounting, module-boundary, and activation fixes, the full
backend command completed with **9,840 passed, 60 skipped, zero failures** using
`-W error`. The intentionally skipped environment-specific tests are not credited
as passed. The public request fairness regression now uses a controlled limiter
clock and a real overall timeout; independent pacing tests remain in place.

Frontend validation completed with **2,936 tests passed**, `tsc --noEmit` passed,
and `npm run lint -- --max-warnings=0` passed. Shared selector options and game
sprite data were moved verbatim out of React component modules; the reader's
keyboard effect now names its TTS dependencies explicitly. These changes close
the observed regression/lint failures, not the outstanding production coverage,
paired-decision, canary, and rollback acceptance gates.


### 2026-09-08 — Per-bot capture requirements

Production remains on v3.41.36. After an independently observed manager restart
at 2026-09-09 00:28 UTC, fresh evaluations resumed but broad history warm-up
remained incomplete. At 01:25 UTC bot 42 completed 11 of 161 eligible pairs
(including one policy suppression); bot 65 telemetry still preceded the restart
and cannot be credited as fresh progress. Deal 3655 remained open on account 1.
The empty post-restart scheduler queue is not evidence that the prior backlog
root cause was fixed.

Inspection found fresh capture merged the requirements of every bot sharing a
product/close, contradicting the per-bot snapshot requirement above. Four failing
regressions reproduced a ready bot being blocked by a second account's deeper
lookback or extra timeframe, for both the same user and a different user. Capture
now selects each subscription's own requirements through the same snapshot helper
used by durable replay. Tests also verify the waiting account can evaluate after
its own history becomes ready, without enlarging the first account's snapshot.
Account-scoped reservation, subscription revalidation, and readiness checks remain
in force. This correction does not itself establish production history coverage,
paired decision agreement, paper/real canary acceptance, or rollback completion.

Validation: the complete streaming suite passed **1,429 tests with no skips**
using local Redis and `-W error`, including the 5,000-route capture burst.
Registry, file-size, and import checks passed (10 tests), changed Python files
passed flake8, and the account-isolation/regression review found no blocker.
The earlier sandbox run's 99 skips are superseded by this complete run.
