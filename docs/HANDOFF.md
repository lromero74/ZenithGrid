# v5 worktree handoff

Local branch `feature/v5` explores improvements from the v4 trunk. See the worktree's
ignored PURPOSE.md for measurements and test evidence. No release or deployment.

Keep Coinbase demand bounded. Charts now skips hidden and overlapping polls and backs off
on 429 and 5xx responses. This applies to one mounted chart. Before wider rollout, replay
concurrent clients against a mocked paginated candle service and measure aggregate requests
alongside simulated trader warmup. Check Python and Rust stochastic windows separately
before treating chart values as signals.
