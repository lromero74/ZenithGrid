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
| G1 Candle agreement (G1a correctness vs Coinbase; G1b decision equivalence is a placeholder) | `g1_recorder verdict` PASS over 24h steady state on the frozen bars below; explain each remaining mismatch | **Blocked**: sampled histories disagree; parity not proven |
| G2 Feed correctness | Existing producer/consumer tests cover close/amend equivalence, restore, sequence and generation recovery, and stale-feed blocking; verify the exact configurations and test evidence for the release | Implementations and tests exist; gate evidence still must be reviewed on the candidate configuration |
| G3 Paper canary | External mode on a paper-only trader for 48h: same signals/orders as internal mode within tolerance and zero stale evaluations | **Not started** |
| G4 Rollback drill | On paper, switch external to internal and back; measure warmup cost and prove no double-writer interval | **Not started** |
| G5 Live | Live-account cutover after prior gates; keep Python stream available for one release as rollback | **Not started** |

### G1 recorder and verdict (G1a, schema v4)

**Definition.** G1 is split. **G1a (this section) = candle correctness against Coinbase**,
measured by `deployment/rust/g1_recorder.py` (stdlib + redis-py; reads Redis with LRANGE/GET
only; its only network use is the PUBLIC Coinbase candles endpoint inside `run`, never the
authenticated shared REST budget). **G1b = decision equivalence** (do Rust-built and
Python-built candles produce the same strategy signals): NOT implemented; the extension
point is `g1b_decision_equivalence` in the module (TODO). G1b does not gate anything yet.

```bash
python3 g1_recorder.py run     --out /var/lib/zenithgrid/g1.jsonl --interval 300 --truth-interval 3600
python3 g1_recorder.py sample  --out g1.jsonl [--with-truth]       # one sample
python3 g1_recorder.py verdict --in g1.jsonl --hours 24            # exit 0 pass / 1 fail / 2 insufficient,
                                                                   # refused or EXPERIMENTAL
```

**Why the original 24 h G1 was invalid (verified facts).** (1) Both builders build only 1m
from ticks and roll 3m/5m/15m/1h/6h/1d up from 1m (Coinbase-native slow candles only behind
`STREAM_NATIVE_CANONICAL`, off in prod). (2) Candles compared shortly after close were caught
mid-finalization: an AVAX 15m volume read 8,972 in Rust at sample time and 7,240.74 later,
equal to Python and to Coinbase's native 15m. (3) Coinbase's own 1m candles sum to about
26-28% MORE volume than its native 15m, so the oracle must be Coinbase's candle of the same
native timeframe, never a roll-up of Coinbase 1m. (4) The expected series set changed
mid-run (466 -> 252) when bots were stopped, mixing populations. (5) The examples were the 20
newest-start mismatches per timeframe (alphabetical tie-break), so age and concentration
were unmeasurable. (6) `x` = synthetic (no-trade fill), `xn`/`xt` = synthetic/total child
counts, `e` = exchange-native; the old `n == 0` canonical test cannot tell native from
REST-rolled candles.

**DELIBERATE REDEFINITION (advisor consult, 2026-11-10).** The Python incumbent is not a
valid oracle: ground truth showed it is often wrong against Coinbase (1m volume TRUMP py 66.1 vs
Coinbase 6.45 with Rust exact; 1d Python off 0.2-1.6% with Rust exact), so a correct Rust can
never pass an exact-equality-to-Python gate. Rust-vs-Python agreement and the clock-hour rule
are therefore INFORMATIONAL: reported per timeframe as `incumbent_divergence` (pooled
agreement, divergence, worst hour, causes, by age bucket and provenance) and never add a fail
reason or change the exit code. **G1a pass is NECESSARY, NOT SUFFICIENT for the flip:** the
incumbent divergence figure is the input to G1b (decision/signal equivalence, still a stub),
because the Python trader would see candles that differ from today's by that amount.
**Expect G1a to FAIL on 5m, 15m, 1h and 6h** until native-canonical slow candles are wired in
Rust (and enabled in Python): both builders roll those timeframes up from 1m
(`STREAM_NATIVE_CANONICAL` is off) and they measured 0.1-0.9% away from Coinbase's native
candles. That failure is real, not a recorder defect.

**Pass bars (frozen in the module before any data; flags may only tighten them).** Relaxing
one needs `--experimental`, and then the verdict prints EXPERIMENTAL and exits 2 whatever the
result. Over the window (default 24 h; at least `MIN_SAMPLES` = 200 samples spanning >= 95%
of it; no recording gap; series universe constant):

- Series coverage >= 0.995 (`MIN_COVERAGE`): Rust must have the series. Candles Python has in
  the settled common window that Rust lacks must be <= 0.5% of that window per timeframe
  (`MAX_RUST_MISSING`; reason "rust missing X% of python's settled candles"); candles only Rust
  has stay informational. (Rust-vs-Python exact agreement is informational only, see above.)
- Adequate universe: >= 100 distinct products (`MIN_PRODUCTS`) and >= 100 series per native
  timeframe (`MIN_SERIES_PER_TF`) in every sample, else insufficient (prod had 466 series at
  start, ~251 products per timeframe). The universe must also be constant over the window.
- Window `--hours` >= 24 (`MIN_HOURS`); shorter is EXPERIMENTAL. On the CLI, `--now` and a
  `--max-gap-seconds` above 1800 also mark the result EXPERIMENTAL (exit 2) because they defeat
  the staleness and recording-gap checks.
- Ground truth, for each timeframe Coinbase serves natively (1m, 5m, 15m, 1h, 6h, 1d; 3m, 10m
  and 4h have no native candle and are skipped): at least 100 candles scored
  (`MIN_TRUTH_COMPARED`, else insufficient); Rust within 1 price tick on o/h/l/c
  (`TRUTH_PRICE_TICKS`) and 0.1% on volume (`TRUTH_VOLUME_REL`) of Coinbase's candle of the same
  timeframe in >= 0.995 of them (`TRUTH_MIN_AGREE`); and Rust >= Python - 0.5 pp
  (`RUST_VS_PY_MARGIN`) on the same candles.
- Recorder parameters weaker than the constants (`--settle-*`, `--max-lag-intervals`) mark the
  verdict EXPERIMENTAL.

**Settled candles.** A candle counts only once it closed at least `SETTLE_1M_SECONDS` = 600
(1m) or `SETTLE_PERIODS` = 2 candle periods (slower timeframes) ago; younger candles are
excluded from pass/fail and only counted (`live`). The informational Rust-vs-Python agreement is over the common window of the
two streams: matches / union of settled starts; a settled candle in only one stream counts as a
mismatch there.

**Recorded per sample (v4).** Counters by candle-age bucket (<10m, 10-30m, 30-60m, 1-6h, >6h)
for matches / price_diff / volume_diff / missing; provenance per side (native `e`, synthetic
`x`, partial `xn>0`, rest `n==0`, live) in counters and examples; price differences in ticks
(tick = 10^-d, d = most decimals in the candles' o/h/l/c strings, a documented heuristic) with a
0 / 1 / 2-5 / 6-20 / >20 histogram; a seeded RANDOM reservoir of mismatches (`--examples`,
`--seed`) with age and both candles; convergence tracking of up to 200 candles that mismatched
at first sight, re-compared each sample, time-to-agreement or still-open after
`--convergence-hours` persisted in `<out>.convergence.json`; the two lag rules counted
separately (`series_lag_stale`: newest candle trails now by > `--max-lag-intervals`;
`series_lag_diverged`: the streams' newest candles differ by more than that); and
`series_expected` plus a stable `universe_hash` of the expected series set.

**Ground truth inside `run`.** Once per `--truth-interval` (3600 s): up to `--truth-per-tf`
(20) random settled candles present in both streams per native timeframe, at most
`--truth-max-requests` (80) public requests per round about 0.3 s apart; a 429 or any error
ends the round and is recorded. Rust-vs-Coinbase and Python-vs-Coinbase agreement are reported
on the same candles, per timeframe and per provenance class.

**Verdict rules.** `verdict` refuses samples that are not schema v4 or that mix versions
(exit 2, start a fresh file). It evaluates the longest window with a constant universe hash and
is insufficient (exit 2) with a clear reason when that window is shorter than 95% of `--hours`;
`--allow-universe-change` evaluates the whole window but marks it EXPERIMENTAL. It is also
insufficient when the newest sample is over 30 minutes old, when consecutive samples are more
than `--max-gap-seconds` apart (default max(3 x median gap, 1800 s)), or when an hour bucket has
no sample. `run` takes an `flock` on `--out`: one recorder per file. Each sample loads and
aggregates `--chunk` (default 250) series per Redis pipeline and reads only the newest `--tail`
(default 120) candles per series.

**Not exchange-validated.** 3m, 10m and 4h have no native Coinbase candle; the verdict output
says so (`validated_against_exchange: false`, `not_exchange_validated`, and a human-summary
line), and a PASS lists them. The tick heuristic can be up to ~10x looser than the exchange's
true tick when prices have trailing zeros.

**Limits.** Truth candles are drawn from the newest `--tail` candles, so 6h/1d truth needs
2+ candle periods of history; repeated rounds can re-pick the same candle (not independent).
The tick size is inferred from price strings. Timeframes with no native Coinbase candle
(3m, 10m, 4h) get stream agreement only.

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
