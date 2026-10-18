# Stream cutover plan (decision D, stage B)

Goal: the Rust stream service (`zenith-stream`) becomes the only market-data
stream; the Python trader stops running its own websocket/pipeline and
consumes Rust's finalized candles. Payoff: trader releases no longer cost the
~2-3h quote warmup, and one event loop no longer has to both stream and
evaluate (see MODULAR_SERVICES.md). Drafted 2026-10-03.

## Where we are

- Rust shadow (`zenith:market-stream-rs:*`) runs beside Python on fedora:
  websocket ingest, canonical REST finalization, repair coordination, and
  descriptor-based incremental checkpoints (rust-0.9.26).
- Python owns evaluation. Its stream feeds the in-process `CandleStore`
  directly; the Valkey candle histories are restart checkpoints only. There is
  **no cross-process close notification** today, so "read Rust's keys" is not
  enough: the trader also needs to know *when* a candle closed.
- `compare_stream.py` measures shadow agreement. First reading (2026-10-03
  02:59Z, both streams ~8 min after restart, so warmup-skewed): OHLCV match
  ONE_DAY 97%, ONE_MINUTE 88%, THREE_MINUTE 82%, FOUR_HOUR 78%, ONE_HOUR 75%,
  FIFTEEN_MINUTE 65%, FIVE_MINUTE 59%. Rollups are worst, mostly on volume.
  Must be re-measured at steady state before anything else.

## Contract to build

1. **Close feed.** Rust appends every finalized close (canonical, after
   REST finalization) to a Valkey stream, e.g. `zenith:market-stream:closes`
   (XADD, `MAXLEN ~` bounded), fields = the same candle encoding the histories
   use plus `seq`. Rust also keeps writing the histories (restore source).
2. **External source mode in Python** (flag, default off;
   `ZENITH_MARKET_STREAM_SOURCE=external`): the trader skips its websocket,
   pipeline, repair and finalizer; on start it restores `CandleStore` from the
   histories (existing restore path), then consumes the close feed with a
   persisted last-id (XREAD BLOCK), applying each close exactly as its own
   pipeline would and triggering the same evaluation hooks.
3. **Health and fail-closed.** Feed lag (now - last close), gaps in `seq`,
   and Rust health are surfaced in `zenith:market-stream:health`. If the feed
   stalls past a threshold, evaluation for affected series is blocked (same
   rule as today's "evaluation snapshot blocked"), never run on stale data.
4. **Namespace.** At cutover Rust writes the primary namespace
   (`zenith:market-stream:*`) and Python's stream is off. Shadow namespace is
   retired. Only one writer per namespace at any time (enforced by a lease, as
   the trading-leader lease does for traders).

## Gates (each must hold before the next step)

| Gate | Evidence |
|---|---|
| G1 Agreement | compare_stream OHLCV >= 99.5% on every timeframe over 24h steady state; every residual mismatch class explained (e.g. Python-side defects fixed in v3 first, never mirrored) |
| G2 Feed correctness | golden test: Python consuming a recorded Rust close feed builds a CandleStore identical to its own pipeline's on the same frames; seq-gap and restart-resume tests |
| G3 Paper canary | external mode on a paper-only trader instance (demo accounts 7/8/9) for 48h: same signals/orders as the in-process stream within tolerance, zero stale evaluations |
| G4 Rollback drill | flip external -> internal and back on paper; measure warmup cost and confirm no double-writer window |
| G5 Live | live accounts switch; Python stream code stays one release as rollback; then removed |

## Steps

1. Re-measure compare_stream at steady state (cheap; next).
2. Close down G1: explain and fix each mismatch class (start with rollup volume).
3. Rust close feed + Python external-source mode (TDD, goldens), shipped dark.
4. Paper canary (G3), rollback drill (G4).
5. Live cutover (G5); then delete Python stream ingestion.

Rollback at every step: unset the flag and restart the trader (costs one warmup).
