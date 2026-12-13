# v5 worktree handoff

Local branch `feature/v5` explores improvements from the v4 trunk. See the worktree's
ignored PURPOSE.md for measurements and test evidence. RC2 shipped oscillator rendering. RC3 improves mobile launch, chart sizing and dialog scrolling. RC3 still showed a 59 CSS pixel top gap on cold landscape launch. RC4 discounts the duplicated inset. RC4 changed the color but left the gap. RC5 measured portrait at startup, then landscape at 932×371. RC6 watches the first eight seconds for that change and retries once. Check the local launch and current dimensions under About on the physical phone. The v3.70.22 backend and database remain in place. Verify the frontend tag and SHA in /build-info.json independently of backend health.

Keep Coinbase demand bounded. Charts now skips hidden and overlapping polls and backs off
on 429 and 5xx responses. The cooldown applies to one mounted chart. The latest candle summary uses the existing history. A failed refresh keeps the last matching data visible with a warning. Before wider rollout, replay
concurrent clients against a mocked paginated candle service and measure aggregate requests
alongside simulated trader warmup. Check Python and Rust stochastic windows separately
before treating chart values as signals.

## Rust and chart checkpoints

- `beb3db061` corrects chart sample alignment, reuses timestamp formatters and slows polling after errors.
- `e6d8b90a1` shares identical in-flight public candle requests across four chart consumers in one browser context. Completed results and account-specific overlays stay outside the shared map.
- `f938819d5` awaits Rust cooldown feedback before releasing a backfill slot. Indexed lookups replace history scans on duplicate replay and gap baseline selection.
- The Rust native chart history reader lives in `backend-rs/src/stream/backfill/native_history.rs`.
  It requires permit and feedback callbacks, limits a 1,000-row read to four pages and stops on a 429.
  Python reference cases live in `TestFetchNativeCandlesPaged`. Run the Rust cases with
  `cargo test --lib native_history` in `backend-rs`.

The reader has no HTTP route yet. Before wiring it, assign a coordinated chart request budget
that preserves trader capacity. Verify per-page permits under simultaneous warmup and chart
reads, coalesce identical cache misses, and cover native gap fill, synthetic intervals,
response shape and errors with route parity tests. Keep the route ledger unchanged until then.
The ledger at the branch base counts 312 verified routes and 93 portable routes left.
