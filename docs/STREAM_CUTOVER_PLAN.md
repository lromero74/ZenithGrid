# Stream cutover plan (decision D, stage B)

Goal: Rust `zenith-stream` becomes the only market-data stream. The Python
trader stops its own websocket/pipeline and consumes Rust's finalized candles.
This can remove Python stream work and avoid repeating the long quote warmup
after trader restarts, once the feed is fresh, compatible, and safe to own.
See [MODULAR_SERVICES.md](MODULAR_SERVICES.md).
Production host moves and failbacks follow the canonical
[host-switch checklist](PRODUCTION_HOST_SWITCH.md).

## Current status (2026-10-24, production check around 10:24–10:30Z)

The producer and consumer contracts have already been implemented; this work
is at validation and cutover gating, not initial implementation:

- **Shared REST coordinator candidate:** the feature worktree adds a
  default-off Redis coordinator for Python and Rust candle REST calls and
  product-catalog lookups. Both processes must explicitly enable
  `ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED` against the same Redis database;
  local owner budgets remain active. The candidate has not been enabled or
  verified across both processes, so G0 remains blocked.

- Rust `CloseFeed` publishes ordered close/amend records from
  `backend-rs/src/stream/close_feed.rs`, wired into the stream service. Rust
  producer tests are in `backend-rs/tests/close_feed.rs`.
- Python `ExternalSourceConsumer` and external-source supervisor mode are in
  `backend/app/market_stream/external_source.py` and `supervisor.py`. Tests in
  `backend/tests/market_stream/test_external_source.py` cover restore-then-
  follow, internal/external candle state equivalence, sequence/generation
  changes, stale-feed blocking, and recovery. External mode defaults off.
- Production Rust stream remains paused. Around 10:24Z its health key
  `zenith:market-stream-rs:health` was missing. The closes stream had XLEN
  23,533, but its last entry was `2026-10-24 00:42:07.292Z` (about 9.5 hours
  old at the check). A present history is not proof of a live close feed.
- Python had 3,116 required series. Sample histories differed materially:
  1INCH had 170 vs 151 candles on 15m, 1,460 vs 1,448 on 1m, and 0 vs 100 on
  1d. Cross-backend parity is not established; keep Rust stream paused.
- The trader was active at about 90.5% process CPU around 10:24Z. Warmup
  advanced from 21.6% (888/3,068 ready) at 10:30 to 24.7% (930/3,065 ready)
  at 10:34, still incomplete. At 10:34 `/api/health` reported a 300/minute
  REST budget and zero rate-limit events; this does not by itself establish a
  shared cross-process physical request budget.
- At 10:34 stream-execution health reported 1,650 target routes, 255 active,
  1,724 renewal losses, zero handback failures, and alerts for incomplete
  routes and ownership failures. Lease-loss logs continued around 534/minute.
  Bot 42's durable MEGA-USDC THREE_MINUTE record still showed `engine=stream`,
  epoch 200, updated at 10:08:04Z, while its lease TTL was -2. The cause is
  undetermined; this is not evidence that Rust would fix the ownership
  discrepancy.

The initial comparison below is historical only, not a current parity result.
The release tag's 400ms Python close-sweep cadence and checkpoint-planning
changes do not make Rust stream cutover ready.

## Implemented feed contract

1. **Rust close feed.** Rust appends finalized closes and candle amendments to
   `{namespace}:closes` as a bounded Redis Stream. Entries carry version,
   kind, product, timeframe, encoded candle, producer generation, and
   generation-local sequence. Candle histories remain the consumer's restore
   source. The Rust producer queues and flushes feed entries only after the
   matching candle-history write is durable.
2. **Python external source mode.** With
   `ZENITH_MARKET_STREAM_SOURCE=external`, the trader restores its `CandleStore`
   from Rust histories, records the feed tail before restore, then follows the
   close feed and invokes the existing evaluation hooks. Sequence gaps or
   producer-generation changes trigger restore; stale producer health or
   unapplied required closes fail closed by blocking affected evaluations.
   The default remains Python's internal stream.
3. **Health and namespace.** The consumer reads producer health and feed state
   from the configured Rust namespace (production default
   `zenith:market-stream-rs`). A production cutover must ensure exactly one
   writer owns the primary namespace at a time and preserve a safe return to
   Python's internal source.

## Gates (all required before advancing)

| Gate | Evidence required | Current status |
|---|---|---|
| G0 Shared request ownership and live feed | One cross-process physical Coinbase REST budget for Rust and Python repair/finalization; fresh producer health and advancing close-feed entries; no 429s or duplicate ownership | **Blocked**: Rust health key missing and feed's latest entry was about 9.5h old; shared physical budget not established. Stream-execution ownership is also degraded (1,650 target / 255 active routes, renewal losses, unresolved bot 42 durable-state/lease-TTL mismatch); diagnose without presuming root cause. |
| G1 Candle agreement | `compare_stream` OHLCV agreement >=99.5% on every timeframe over 24h steady state; explain each remaining mismatch | **Blocked**: sampled histories disagree; parity not proven |
| G2 Feed correctness | Existing producer/consumer tests cover close/amend equivalence, restore, sequence and generation recovery, and stale-feed blocking; verify the exact configurations and test evidence for the release | Implementations and tests exist; gate evidence still must be reviewed on the candidate configuration |
| G3 Paper canary | External mode on a paper-only trader for 48h: same signals/orders as internal mode within tolerance and zero stale evaluations | **Not started** |
| G4 Rollback drill | On paper, switch external to internal and back; measure warmup cost and prove no double-writer interval | **Not started** |
| G5 Live | Live-account cutover after prior gates; keep Python stream available for one release as rollback | **Not started** |

## Next steps

1. Resolve the shared cross-process physical REST budget and restore fresh Rust
   producer health plus advancing close-feed writes before considering
   consumer activation.
2. Compare aligned Python/Rust history windows for required products and
   timeframes; explain the 1INCH count differences and meet G1 for 24h.
3. Review existing producer/consumer tests and run required gates on the exact
   candidate when authorized; do not recreate already-present components.
4. After G0–G2 pass, perform the 48h paper canary, then the rollback drill.
   Only then evaluate live cutover.

The operational recovery step is to keep Rust stream paused while its health,
feed freshness, candle agreement, and shared request ownership are unproven.
Any later cutover must have an explicit external-to-internal rollback procedure
and must not allow two writers to the primary namespace.

## Historical baseline (2026-10-03)

The first `compare_stream.py` reading, taken about eight minutes after both
streams restarted and therefore warmup-skewed, reported OHLCV matches of
ONE_DAY 97%, ONE_MINUTE 88%, THREE_MINUTE 82%, FOUR_HOUR 78%, ONE_HOUR 75%,
FIFTEEN_MINUTE 65%, and FIVE_MINUTE 59%. Rollups were worst, mostly on volume.
This old sample is not evidence for the current G1 result.
