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

### G1 recorder and verdict

`deployment/rust/g1_recorder.py` (stdlib + redis-py, read-only: LRANGE/GET only, no
Coinbase calls) turns G1 into a measurable 24h verdict. It reuses the loaders in
`compare_stream.py`.

```bash
python3 g1_recorder.py run --out /var/lib/zenithgrid/g1.jsonl --interval 300   # SIGTERM-safe loop
python3 g1_recorder.py sample --out g1.jsonl                                    # one sample
python3 g1_recorder.py verdict --in g1.jsonl --hours 24                         # exit 0 pass / 1 fail / 2 insufficient
```

Redis URL: `--redis-url` or `REDIS_URL` (default `redis://127.0.0.1:6379/0`).
Agreement per (product, timeframe): matching OHLCV candles / union of candle starts in
either stream, inside the common window `[max(first starts), min(last starts)]`, so a
candle present in only one stream counts as a mismatch but warmup-depth tails do not.
Non-canonical candles are included; canonical-only pooled figures are reported too.
Pass = every timeframe has pooled agreement >= 99.5% (`--min-pooled`) AND no single
sample below 97% (`--min-sample`). Exit 2 (fail closed) when there are fewer than
`--min-samples` (default 200), the sampled span is under 95% of `--hours`, or the
newest sample is over 30 minutes old. The report lists per-timeframe cause counts
(`missing-in-rust`, `missing-in-python`, `price-differs`, `volume-differs`) and the top
`--top` (default 20) recurring (product, start) mismatches with both candles. These
definitions are pending Louis's confirmation; every threshold is a flag or constant.
Each sample reads only the newest `--tail` (default 120) candles per series.

**Coverage rule.** Every sample also records, per timeframe over all required series,
`series_expected`, `series_missing_rust`, `series_missing_python`, `series_no_overlap` and
`series_both_empty` (reported only). Coverage = 1 - (missing_rust + missing_python +
no_overlap) / (series with data on at least one side); it must be >= 99.5%
(`--min-coverage`) per timeframe, so a product Rust never subscribes to cannot hide behind
the candle agreement figure. A required timeframe with no comparable candle in the window
fails with reason `never compared`. Old v1 sample lines (no coverage fields) are still
read; if no sample in the window has them the verdict is `insufficient`.

**Stalls and recording gaps (fail closed).** Per series, a stalled stream cannot hide
behind the common window: if the two newest candle starts differ by more than
`--max-lag-intervals` (default 3) timeframe intervals, or either newest start trails the
sample time by more than that plus one interval, the series is `series_lagging` (a
coverage hole) and the leading stream's candles beyond the other's newest start are added
to the union as mismatches (`lag_candles`). Rust trailing by one interval (normal close
lateness) is healthy. The verdict is `insufficient` if two consecutive samples are more
than `--max-gap-seconds` apart (default max(3 x median gap, 1800 s); reason `recording gap
of Xh at <ts>`) or any hour bucket of the window has no sample (`no samples in hour N`).
Series with data on neither side are excluded from "expected" by design (reported as
`series_both_empty`). Two recorders appending to one file are not supported (the gap check
does not dedupe); `run` takes an `flock` on `--out` and a second recorder exits 2.
Samples are v3 (v1/v2 lines stay readable). Each sample loads and aggregates `--chunk`
(default 250) series per Redis pipeline and frees the raw lists before the next chunk;
measured by the reviewer at chunk=250: 3.15 s per sample, +184 MB peak RSS, concurrent
Redis PING max 41 ms (the all-at-once load was about 0.5 GB with a long head-of-line stall). The recorded output is identical for any chunk size.

**Limits and fail-closed rules.** Lag tolerance of <= 3 intervals is by design. When both
streams stall together on a slow timeframe (for example ONE_DAY) it is only detected once
the newest candle trails `now` by more than max-lag + 1 intervals. A timeframe name the
recorder does not know (`TF_SECONDS`, a copy of `candle_utils.TIMEFRAME_MAP` guarded by a
drift test; ONE_MONTH is the app's 30-day approximation) is counted as a lagging hole and
fails with reason `unknown timeframe X`. Any windowed sample recorded by an older recorder
(v < 3, no lag fields) makes the verdict `insufficient` ("N samples predate lag detection;
start the 24h run on a fresh file"); such lines are still readable. The flock covers `run`
only: a manual `sample` on the live file bypasses it, so never run one against that file.

**Known property of "pooled".** Each sample reads the newest `--tail` candles (default 120),
and samples are 300 s apart, so pooled agreement is not a count of unique candles. A 1m
candle stays in the tail for 2h and is counted in about 24 samples; a 5m candle in about
120; 15m and longer timeframes hold their 120 candles across essentially every sample
(about 288 per 24h), so the same recent candles are re-counted each time. Persistent
mismatches are therefore weighted by how long they remain in the tail.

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
