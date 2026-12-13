# v5 worktree handoff

Local branch `feature/v5` explores improvements from the v4 trunk. See the worktree's
ignored PURPOSE.md for measurements and test evidence. Frontend RC6 (d5b9c8516) is live.
On RC5 the iPhone reported 430×873 before switching to 932×371 with both offsets
zero. RC6 watches the initial eight seconds for that transition and retries once.
Check the launch and current dimensions under About before rotation. Native
iPhone recovery is still unconfirmed.
Installer builds need Windows CI.
The dependency ports include #48 through #54. SQLx still resolves rsa via optional MySQL in
the lockfile. It was absent from the selected PostgreSQL build on macOS and Linux. The v3.70.22 backend and database remain in place. Verify the frontend tag and SHA in /build-info.json independently of backend health.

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

## Linked report responses

Rust goal list, plain create, and update responses include the link group,
same-owner linked account IDs, and whether linked definitions and expense
items match. Account-filtered lists keep their account's expense totals.
Schedules report the same link metadata and compare their goal links and
recipients while ignoring run timestamps. Schedule writes persist the AI
provider fallback preference. Single goal and schedule deletes return an empty
`deleted_linked_ids` list.

The linked report routes stay pinned to Python. Goal creation with
`link_account_ids`, linked deletion, and standalone link and sync actions
still need Rust implementations. Before porting linked deletion, address the
Python singleton cleanup for goals and schedules. It looks up group IDs
without filtering by owner, so a collision can clear another owner's link.

## AI provider status

Rust reads the persisted AI drift monitor snapshot for the status endpoint.
Credential flags remain scoped to the signed-in user. The handler reads
settings and returns the stored status without contacting providers.

## Rust parity follow-up

The first full comparison exposed 26 differences. Check provider status, bot list
and detail, the voice catalog, and position settings together. Rust now recommends
a budget after a safety-order edit. Only an explicit resize applies the change.
Bot metadata uses the authorized owner and link group. An ownerless bot cannot
expose sibling account IDs. Before changing Python, review its handling of two
legacy ownerless rows sharing a link group. No new Rust traffic is enabled.
