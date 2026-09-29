# HANDOFF — plan, state, next steps

**Read this first if you are picking up work on ZenithGrid** (Claude, Codex,
Hermes, or anyone else). It says what we are trying to do, what is done, what
is in flight, and what to do next.

## Keep this file current (required)

Whoever works on the project updates this file **as they go**, not only at the
end: when you finish, start, or abandon a piece of work, when prod changes, and
before you stop (out of tokens, session ending, handing over). Edit the
sections in place (State, Done, In flight, Next, Known issues), date entries
as `YYYY-MM-DD`, and delete things that are no longer true. Commit it with the
work it describes (docs-only changes can go straight to `release/v3.x` via a
short branch, then forward-merge to `main` — see CLAUDE.md "Release Lines").
If this file and reality disagree, fix the file.

## Goals (owner: Louis)

1. **Keep prod trading.** Trading must actually be happening; stream warmup
   must complete. This outranks everything else.
2. **Harden the web app** against more users and bad actors (the only
   internet-facing surface is the Cloudflare tunnel's hostnames; see Known
   facts). Don't get us blocked (no scanning our own domain through
   Cloudflare, don't exhaust Coinbase limits).
3. **Move the backend to Rust** with feature parity, full TDD, and prod
   deployment (plan: `docs/RUST_MIGRATION_PLAN.md`). Strangler migration:
   Python v3 keeps serving; Rust takes routes and the market stream piece by
   piece, proven by differential parity tests.

## How work is done here (Louis's rules, 2026-09-27)

- The orchestrating agent plans, delegates specified coding to cheaper agents
  (Sonnet for real code, Haiku for mechanical work), reviews, verifies,
  integrates, documents. Agents work in their own worktree, state their base
  branch explicitly, never commit/push/deploy, never spawn sub-agents, and
  report back. At most 4 at once. Clean up worktrees/branches after merging.
  Cheapest correct way wins (a script beats a polling agent).
- Test the critical path chosen by code: `python3 scripts/select_tests.py --run`
  (docs/CRITICAL_PATH_TESTING.md). Full suite on demand (`--full --run`).
- Deploy success = prod is trading + warmup completes + the change is seen
  working. After any restart that resets warmup, run
  `python3 scripts/watch_warmup.py` in the background until it exits 0.
- Bugs found while porting are fixed in v3 first, then Rust matches.
- Details: CLAUDE.md ("How work gets done here", Release Lines, Critical
  Rules) and AGENTS.md.

## State (2026-09-28 18:35 UTC)

- **Prod** (fedora.local, per-service user units under `zenithgrid.target`,
  deploy with `deployment/zgctl.py deploy vX.Y.Z --yes`): **v3.57.7**
  holding since 17:01 UTC (~1.5 h): both `/api/health` roles report the
  tag, trading continuous (100+/10 min at peak), trader CPU ~63% with no
  stall signature, zero 429s, `capture_pending` near 0, no
  blocked-snapshot flood. The release did its job.
- **Warmup is NOT complete and may stay that way a while**: it oscillates
  76–94% (ready ~2.6–3.0k/3224) on feed reconnect churn — roughly one
  source reconnect every ~90 s spread evenly across all 12 shards
  (telemetry `reconnects` 27→41 in 20 min; all shards stay connected).
  Each burst opens hundreds of live gaps; repair defers/parks ~300 and
  drains slowly. `watch_warmup.py` attention-exited 5x on live_gaps; the
  tight restart loop was stopped — re-run it any time for the safety net
  (its exit-4 backlog alert is the real stall detector and has stayed
  quiet). Completion is gated on feed stability, not on v3.57.7.
  Rust: **rust-0.9.0** (16/394 routes on Rust behind nginx; shadow market
  stream `zenithgrid-stream-rs` with canonical finalization + repair loop,
  writing `zenith:market-stream-rs:*` only).
- **Branches:** `release/v3.x` (prod line), `main` (v4/Rust trunk),
  `feature/rust-stream` (active Rust stream work, merges into `main`),
  `archive/python-backend-v3.54.1` (frozen). Nothing else should exist on
  origin.

## Done recently

- 2026-09-28 v3.57.7: capture CPU round 2 — one shared validated window
  per (product, as-of end) from the union of subscriptions' lookbacks,
  sliced per subscription via `StreamCandlePipeline.narrow_snapshot`
  (new `pipeline_narrowing.py` mixin; `build_as_of_series` is the single
  authoritative series/blocked-reason builder). Proves itself with a
  500-product / 2,000-subscription varied-lookback test plus a
  narrow==direct equivalence test. Also: `watch_warmup.py` exits 4 on a
  growing/huge capture backlog; restart gaps get 20 min grace. The v3.57.6
  trader sat at ~69% sustained CPU while still trading — this release is
  the remedy; confirm CPU drops after deploy.
- 2026-09-28 v3.57.6: close capture no longer saturates the trader's CPU
  (per-batch shared snapshots, bounded history slices, event-loop yields) —
  this halted live trading three times on 2026-09-27; WebSocket origin check
  and per-connection message rate limit; CORS wildcard guard; Permissions-Policy.
- 2026-09-28 nginx: CSP enforced (after a clean Report-Only run), HSTS,
  Permissions-Policy; ZenithGrid server block listens on loopback only.
- 2026-09-27 v3.57.5: security hardening (anonymous market-data input checks,
  reset/verify token attempt limits, static-file containment, news-image
  redirect re-validation, Telegram webhook rate limit, vulnerable dependency
  upgrades). v3.57.4: a conflicting journal entry no longer stalls an
  account's evaluation. v3.57.2/.3: warmup budget fixes (stuck live gaps
  back off; one canonical confirmation per market per minute).
- Tooling: `scripts/select_tests.py` (+ aggregate tests, discovery guard,
  `--verify`), `scripts/watch_warmup.py`, `zgctl deploy` installs changed
  Python requirements.
- IDOR / tenant-isolation audit of authenticated routes: no gaps.
- 2026-09-28 Flaky spoofed-XFF limiter test fixed (test used the real wall
  clock; now a fake clock). Resolver confirmed deterministic.
- Rust: REST canonical side ported and wired into the shadow stream
  (backfill, budget, finalizer, repair coordination, repair loop).

## In flight

- **Parked-gaps policy (needs Louis's call)**: ~300 series sit in backed-off
  live gaps that repair never confirms. Either they are unfillable
  (delisted feeds, missing exchange history) and `watch_warmup.py` needs an
  `--allow-unready` policy, or repair's throttle/backoff needs revisiting
  so they actually drain. Until then, warmup's completion bar may be
  unreachable while prod trades fine.
- Stopgap if trading stalls: capture evidence first (`py-spy dump` of the
  trader into a throwaway install, several samples, plus CPU), then restart
  the trader (`zgctl.py restart trader --yes`).
- **Prod v3.57.8 holding** (deployed 2026-09-28 ~23:39 UTC via
  `zgctl.py deploy v3.57.8`; web restarted, trader untouched, warmup
  survived; 51 trades/10min after). Header changelog now serves
  plain-language CHANGELOG.md bullets instead of raw git subjects
  (verified live; retroactive, no history rewrite). Trading continuous,
  trader CPU ~63-67%, zero 429s, `capture_pending` ~0. Warmup oscillates
  76-94% on feed reconnect churn (~1/90s across 12 shards; environmental,
  not release-gating). Prior: v3.57.7 capture-CPU round 2
  (`StreamCandlePipeline.narrow_snapshot`).
- **Rust route ports, reports + tournaments/templates merged** (on
  `feature/rust-stream`, pushed d8ca311e): reports (a592b360: 23 handlers,
  110 scenarios; `POST /api/reports/preview` stays python-only) merged
  clean; tournaments/templates (534cf9f6: 15 handlers, 115 scenarios;
  new jbody `req_list_of_str_min`/`opt_list_of_str`) merged with one
  trivial mod.rs conflict (adjacent `.merge()` lines). Two reports.rs
  `ApiError` literals needed `retry_after: None` (same as news fix).
  Full merged-tree parity **820 passed, zero failures**; ledger at
  **161/394**, fmt/clippy/cargo/flake8 clean. Both agent worktrees
  removed after integration. Flake lesson: two pytest runs sharing one
  parity cluster corrupt each other's DROP/CREATE clones — one cluster
  per runner, always. Next: cut rust-0.9.x shadow release
  (checkpoint-isolation fix already merged), re-measure
  `compare_stream.py` OHLCV parity.
- **Next route batches: bots done, positions/accounts redoing**
  (2026-09-28/29): bots-detail finished 27 routes, parity green —
  checkpointed by orchestrator to `rust-port/bots-detail` (da36064b),
  awaiting integration. Positions (14 routes) and accounts (14/22; other
  8 need a live signed exchange client absent in Rust) both finished and
  reported green, but their isolated workspaces were auto-cleaned BEFORE
  integration and the uncommitted work was LOST. Lesson: agents never
  commit, so the orchestrator must snapshot landing work to the agent
  branch immediately (as done for bots) — redo agents briefed for both
  (`rust-port/positions-detail2`, `rust-port/accounts-remainder2`,
  clusters 55452/55453). 233 routes remain minus bots-27 pending merge.
  rust-0.9.3 (local_today + fernet rustcrypto) tagged, ship re-running
  after a contention-flake on the shadow e2e gate test (passes alone).

## Next (in priority order)

1. If trading stalls again: capture evidence first (`py-spy dump` of the
   trader into a throwaway install, several samples, plus CPU), then restart
   the trader (`zgctl.py restart trader --yes`) and fix the cause.
   Restart discipline (Louis, 2026-09-29): only the services a release
   requires, in dependency order — a trader restart resets the day-long
   quote warmup. Persisted candle history is required work (see
   docs/RUST_MIGRATION_PLAN.md "Post-v4 roadmap"): warmed candles go to
   durable storage so restarts resume instead of re-downloading.
2. Set `ENVIRONMENT=production` in prod `backend/.env` (currently unset, so
   the app runs its "development" defaults; the CORS guard only enforces in
   production). Low risk; do it with a quiet deploy.
4. Warmup indicator: widen the "awaiting confirmation" window (~6 min) and
   count very new listings as complete once they hold all available history,
   so "complete" is reachable (display only; see the 2026-09-27 analysis in
   git log / CHANGELOG v3.57.3).
5. Security follow-ups: refresh-token rotation with reuse detection (needs a
   design); replace python-jose (pulls unfixable `ecdsa`); WebSocket
   connections-per-IP cap; app-level request body limit.
6. Rust: order history + accounts + blacklist/alerts/automation + MFA +
   invitations/chat + news + reports + tournaments/templates merged
   (ledger 161/394, pushed d8ca311e; full parity 820 green).
   Then measure shadow-stream OHLCV parity with `compare_stream.py`; then
   Python's external-stream-source mode (paper first) and the stream cutover.
   See docs/RUST_MIGRATION_PLAN.md "Execution status".
7. Hygiene: remove unused `reports_crud_router._get_user_goal`; the blocking
   `git fetch` in `build_changelog_cache()` at startup.
8. Rust signed exchange client (tracked debt): live budget aggregates on
   bots routes + 8 python-side accounts routes need one. Until it exists,
   the live smoke carves out the three budget fields (math proven by
   parity on paper accounts) — see deployment/rust/live_parity.py.

## Known facts (don't re-investigate)

- Internet exposure: IPv4 is carrier NAT; the T-Mobile gateway drops inbound
  IPv6 (verified 2026-09-27). Only the Cloudflare tunnel's routed hostnames are
  public. LAN exposure is not a concern for Louis now.
- Public Coinbase REST is per-IP; Python's stream budget is 300/min with a
  5 req/s pacer; the Rust shadow uses at most 48/min.
- Dated deadline: 2027-10-03, google.api_core starts warning on Python 3.12
  (docs/TECH_DEBT.md) — move to Python 3.13 before then.
- An uncommitted campaign banner (`frontend/src/App.tsx`,
  `frontend/src/config/campaign.ts`, flag off) sits in the Mac checkout; it is
  Louis's call, not ours — leave it alone.
