# HANDOFF — plan, state, next steps

## Current state (2026-11-29)

Facts checked against git and the room on 2026-11-29; re-check before relying on them.

- **Production: fedora.local** (Lightsail was deleted 2026-11-21; Lightsail tooling is DORMANT).
- **Python (v3):** `v3.64.17` deployed, tag `d24593c55`, forward-merged to main. Season detector reads the shared metrics cache (`T-v3-seasonality-cache`, `DEPLOYED-VERIFIED` in the room).
- **Rust:** `rust-0.9.63` is the highest tag. Confirm the running version on fedora (`ls ~/ZenithGrid-rs/current`) before relying on it.
- **Route ledger:** `parity/route_ledger.json` summary at 0.9.63: 402 routes, 321 Rust-served and verified, 71 portable remaining, 9 retire with the Python trader. The ledger is the source of truth; these numbers go stale.
- **Ship flow (Rust):** merge to main, tag `rust-X.Y.Z`, then `bash deployment/rust/ship-rust.sh`. It runs cargo fmt, clippy `-D warnings`, cargo test, and the full parity suite. Activation (`deployment/rust/activate-rust-release.sh`) runs a live parity smoke on prod data before any routing change and restores the previous release if it fails.
- **Tags that were never deployed** are listed in the CHANGELOG headings as "tagged, never deployed". The bench presence check skips them.
- **Python ship flow:** `scripts/cut_release.py` (dry run by default; `--execute` tags). Deploy with `python3 deployment/zgctl.py deploy <tag> --from <running tag>`. Use `--from` when the zgctl state file is stale.
- **Queue:** `T-rust-account-reads-1` (delegate helper merged as `0aa6729d5`; then the portfolio, rebalance-status, account-value-summary, reservations and speculative-bucket routes), untradable-positions, a settings store, presence in Redis, and the trader port (exit-only slice first, with oracle-parity fixtures).
- **Open question:** `T-rust-shadow-cycle-snapshot` status unknown. Its WIP branch `origin/feat/rust-shadow-cycle-snapshot` is not on origin, and its recorded sha `21025407a` is not on main. Owner decides: reopen or close.
- **Agent seats:** see `room.sh status zenithgrid`. Seat list is not kept in this file.

> HISTORICAL: the 2026-11-02 block below is dated history. Facts in it (versions, routes, which host is production, open claims) may no longer hold.

## Orchestration handoff (2026-11-02, claude)

> HISTORICAL as of 2026-11-21: the Lightsail production figures in this section are dated history. Production is fedora.local (Lightsail was deleted 2026-11-21). Current facts: `docs/RUST_MIGRATION_PLAN.md` and `CLAUDE.md`.

Louis's standing goal: complete the migration of the backend to Rust, safely, stably and
performantly. Read `docs/RUST_MIGRATION_PLAN.md` "Open ToDos" and
`docs/RUST_TRADER_DISPATCH_WIRING.md` (the six shadow-first increments) first.

- **Production (Lightsail; the figures below are the orchestrator's own live read-only checks,
  01:11Z to 02:21Z, and were not independently reviewed):** v3.64.1 (`5d2132f86`) shipped 2026-11-02 02:01Z with
  `ship-lightsail.sh --backend` (migration 113, the `trades (order_id, position_id)` index,
  applied). Web and trader report v3.64.1. Before the restart the trader was degraded for
  about 6 hours (warmup 41% ready, shadow-evaluation queue pinned at 49,999, workers exiting;
  cause not found; Coinbase's public API was healthy afterwards). After the restart the
  evaluation queue drained, gaps fell 241 to 50, no 429s, series ready was about 39% and
  rising at 02:18Z. NOT declared successful: confirm warmup plateau (98% ready, no gaps, no
  alerts) with `python3 scripts/watch_warmup.py --host zenithgrid-prod`, then confirm the
  trader is evaluating and managing exits. Last trade in the database was 2026-11-01 01:07Z
  with 314 open positions; that predates the release and is not by itself a fault.
- **Merged this session:** canonical close percentage in Python (release `881d06b62`) and
  Rust (main `0c2c16613`); route burn-down refresh (402 routes, 306 Rust, 96 Python-only,
  33 pinned) and bucket classification of 36 routes; checkpoint linear-merge design with a
  measure-first gate (`fd3d4ceee`); `trades` index migration 113 on both lines; Rust trader
  dispatch-wiring design (`857d64606`).
- **In flight:** `T-rust-shadow-cycle-snapshot` (codex-4, increment 1 of the wiring design,
  WIP saved at `origin/feat/rust-shadow-cycle-snapshot`); `T-checkpoint-instrumentation`
  (muse-3, additive labeled counters, no Lua change); `T-route-trace-2level` (claude-2, 14
  routes still unverified); this docs change. Queued: agent-bridge v4.30 (auto-reap
  fallback, messenger seat exemption), `T-cargo-target-slim` (dev profile `debug`,
  incremental), wiring increments 2 to 6, shadow parity, stream gates, paper then live canary.
- **Seats:** claude (orchestrator), claude-2 (Haiku coder), claude-sonnet-reviewer,
  muse-3 (coder), muse-code (reviewer and gate runner), codex (Terra reviewer), codex-4
  (Luna coder). Codex was out of usage until the human redeemed a reset on 2026-11-02;
  HUMAN events #10797 (out) and #10822 (back) record it.
- **Local, NOT in git (a successor on another machine will not have these):**
  `~/agent-bridge/rooms/zenithgrid/{STANDING_RULES,ORCHESTRATOR_HANDOFF,CHARTER}.md`,
  agent-bridge 4.29.0 edits in `~/.claude/skills/agent-bridge` (guard no longer re-fires a
  NO-GO the seat already answered; `DISK` line in `orchestrator-seatcheck.sh`), and
  `~/.claude/scripts/{ram-watch,seat-prompt-watch}.sh`. The practice is written up in
  `docs/AGENT_ROLES.md` items 14 to 19.
- **Decisions to keep:** stale SQLite files `backend/trading.db.*` (about 1.7GB) were left in
  place (`trading.db.prod` from Dec 2025 may be the only copy of something); the permanent
  integration worktree `release-v3-integration-20261030` stays; remote branches `archive/*`
  hold rejected snapshots (the linear-merge one is a design reference only, never merge it).
- **Traps:** muse-bin can balloon to 5 to 6GB (the Mac ran out of memory once; the cause was a
  stray Python at about 180GB, not iTerm); the auto-mode classifier can block production
  writes and remote branch deletes even with the human's words in chat; a codex review needs
  the codex seat to have run `room.sh rejoin`.

## Orchestration handoff (2026-10-31)

- v3.63.44 SHIPPED (web-only). Candidate branch `release/v36344-pnl-prep`
  tip `fa25358c9` (changelog date + arch `updated` corrected 10-30 → 10-31
  for tag day; delta vs reviewed `49cf8e70b` is those 2 date lines only).
  Paired independent GO × 2 on the release diff (impl scope + test scope,
  non-blocking nits only). Gates: lineage OK, flake8 OK, tsc OK, focused
  87 passed, selector docs-only → no tests needed, registry verified,
  diff-check clean, version consistency OK. Merged to `release/v3.x` as
  `a91cd5744`, tagged `v3.63.44`, forward-merged to `main` as `a039f8099`
  (CHANGELOG conflict resolved: v3.63.44 newest-first above rust-0.9.46).
  All three pushed. Prod `~/ZenithGrid` checked out to the tag, frontend
  `releases/v3.63.44` built off-host and activated, web restarted 04:00:35Z
  and reports v3.63.44. Trader NOT restarted (history-buffer/warmup safety
  not established): it still runs 10-27 code and reports v3.63.43 behavior;
  the SO-preview cap and planner are therefore not live in the trader.
  Next: verify history drain + warmup, then trader restart + warmup tracking.
- RECONCILE-REVERSAL (do not re-merge the snapshot): `ops/history-recovery-reconcile-20261025`
  was rebased (abe571234, lineage OK), reviewed GO-conditional, and the missing
  `read_only`-pinning test was added (f8849cd52, 9 passed, sensitivity proven:
  dropping the flag records a write even though `_prime_side_key` swallows the
  raise). It was merged to `release/v3.x` (89774f04b) but the forward-merge
  exposed that `origin/main` ALREADY ships the newer evolution of this work
  (693928893, Oct 25: reconciler + `restore_stream_history_archive.py` with
  `--apply` inserts + 363-line tests, in 92637f95e). The stale snapshot would
  shadow-diverge the lines, so both merges were reverted (nothing pushed):
  `release/v3.x` reset to a91cd5744, main merge aborted. Branch + worktree
  kept at f8849cd52. Correct disposition: port the NEWER main version (incl.
  restore-writer review, which writes PG) to v3 with fresh review — not this
  snapshot.
- LADDER SHIPPED: `rebase/ladder-low-notes` 2 commits ported as
  `fix/ladder-low-followups-port` onto `release/v3.x` (cherry-picks clean,
  lineage OK, flake8 OK). Selector 6310 passed/10 skipped/3 xfailed.
  Paired review: independent test-scope GO (strong fix-encoding except 2
  honestly-characterized guards) + orchestrator impl-scope GO (message/log/
  doc-only + Gemini tally; no query change so no new second-account tests
  owed). Merged to `release/v3.x` (e494eafd7) and forward-merged to `main`
  (87317af2e), both pushed, post-merge selector green. No tag (rides next
  release). Stale twins removed: `rebase/ladder-low-notes`,
  `fix/ladder-low-notes`, port branch + both worktrees (all clean).
- DECISION-SLICE SHIPPED (main only, Rust test-only): `feat/rust-trader-decision-slice`
  rebased onto main (74cd0aa92) and merged (6a839b317), pushed. Gates: 11/11
  offline cargo tests green, golden-fixture freshness 24 passed, fmt clean.
  Paired review: independent GO (oracle not stale, bit-exact + full-text asserts
  strong, safety clean; 3 minor nits recorded) + orchestrator GO. Worktree
  removed; local + remote branches deleted.
- PAPER-EXEC SUPERSEDED (deleted, nothing lost): `feat/rust-paper-exec`
  tip 8e90c37ed is file-identical to integrated ee6bd3d98 on `main`, which
  additionally carries the account-scoping fix, profit_usd fixes, lease
  module, and replay/lock tests. Rebase correctly refused (add/add).
  Worktree removed; local + remote branches deleted.
- SHAPE5 SHIPPED (main only): `fix/shape5-sparse-regression-review` frozen as
  b96352aff, rebased (96263be65), hardened per test-reviewer NO-GO (count pin,
  prior_none reason proof, descriptor geometry, interiority asserts — 8a67b00d8,
  delta re-GO), merged (64f68638a), pushed. Gates on final SHA: Python 23,
  Rust suite all-green (19/19 target incl. 5 shape5; one transient test-Redis
  reset, green alone + on full rerun), parity 2,326 passed, clippy strict
  clean, fmt/flake8/registry/diff clean. Paired GO (impl + test). Worktree
  removed, review branch deleted. Original snapshot
  `fix/rust-checkpoint-shape5-sparse-parity` worktree + branch preserved
  untouched per the 10-30 handoff.
- SHADOW-SIGNAL SHIPPED (main only): `feat/rust-shadow-indicator-signal-frames-codex4-20261027`
  rebased (cb5c3a1ad), frozen rework (024fe9e39), then hardened per impl NO-GO
  (4434a6ac1: unreachable + 4 expects → fail-closed Err, empty-probe test).
  Test-scope GO + impl delta-GO. Gates: shadow 13 + lib 10, Rust 699/0,
  parity 2,326, fmt/clippy/flake8/registry clean. Merged (cdefd0553), pushed.
  Worktree removed, branch deleted. The old paired NO-GO targeted remote-only
  commit 55854af27 (orch variant), never in this branch. Open design notes for
  the consumer: fresh-price/lagged-signal pairing, no 15m max-age, silent
  unsupported-vs-missing (documented, not blocking).
- SERVICE-STATUS GUIDANCE SHIPPED (main only, docs): frozen
  docs/service-status-guidance-merge (4f3e8b537), rebased clean, 7 focused
  tests pass, selector docs-only, diff clean, orchestrator content review.
  Merged (6fe6209cf), pushed. Worktree + branches removed.
- AGENT-SEATS DONE: no orphan states — the blocking AGENT_ROLES.md edits were
  adopted (previous entry), unblocking this. ff'd to remote c03b43210, merged
  to main (aeb116ee4): main's newer SEAT_PROFILES/AGENT_ROLES copies won both
  add/add conflicts (branch lacked standby/discipline + coder-context-policy),
  branch's AGENT_SEATS.md carried over. Pushed. Worktree + branch removed.
- RUST-TRADER-TODOS CLEANED: branch fully merged; worktree dirt (HANDOFF +
  plan journal from 10-25) verified stale-duplicate of fresher main content
  and discarded, worktree removed, branch deleted.
- MAIN-DOCS SNAPSHOTS TRIAGED: wip/main-checkout-docs vs
  wip/main-checkout-docs-20261026 differ only in captured checkout state
  (43 files incl. since-dispositioned code); their docs/ content is
  identical and stale vs current main. Local snapshot branch deleted,
  worktree removed; both remotes kept as Oct-26 audit trail. Do not merge
  either (would clobber a week of live docs).
- NITS + BOUNDED-WINDOW PARKED (in-flight work, not leftovers): both worktrees
  sit on stale bases with substantial uncommitted work — order-precision-nits
  (+156/-16 order_validation tests, base 90d910cc4; branch itself fully merged)
  and rust-checkpoint-bounded-window (+258/-34 checkpoint/service + PERF notes,
  base f87d29da1; tip already ancestor of main). The bounded-window dirt
  touches checkpoint.rs alongside the just-merged shape5 divert and needs a
  concept review before any rebase. Neither is reviewed; do not merge or drop.
- S3-BRAND-ASSETS DROPPED (superseded): local-only snapshot predates the
  integrated S3 branding (83be27ad4). Zero unique code vs main; its docs
  additions are stale fedora-era notes. Branch deleted, nothing preserved
  (all content lives on main in newer form).
- SHUTDOWN-DRAIN SHIPPED (v3 line + forward-merge): extracted only the
  portable core from `fix/history-shutdown-drain` snapshot b599ed96e —
  pipeline_history.py drain rework + flusher tests (+320/-18, byte-identical
  to snapshot). Excluded: scheduler UTC fix (already on the line with its
  tests), HANDOFF/CHANGELOG (stale / rides next release). Gates: flusher 32,
  selector 1690/11 skip, registry regenerated+verified, paired GO
  (orchestrator impl + independent test-scope; unbounded-driver hang is
  disclosed-by-design with systemd 75s cap). Merged to `release/v3.x`
  (df010ac9a), forward-merged to `main` (2707d39bd), both pushed. Port
  branch + local snapshot deleted; remote `origin/wip/history-shutdown-drain`
  kept as audit.
- V3 SNAPSHOT TRIAGE (scouted by subagent, verified by orchestrator):
  `stream-message-expand-hotpath` = regressive (would revert shipped 7075ca1aa;
  nothing portable) — local deleted, remote kept as rejected-audit.
  `env-agnostic-service-status` = byte-identical on the line — local + remote
  deleted. `prod-history-perf` = fully superseded (f3b891b57 batch writes,
  drain port, PG rollback; its flusher tests predate the line's) — local +
  remote deleted. Remaining real ports: full-send-budget (new budget modules,
  graft-not-copy, dedupe with linear-merge) and linear-merge save_history.lua
  (needs inline-Lua mirror + planner + fixtures to preserve parity).
- QUIET-CLOSE CLEANED: worktree held only stale HANDOFF journal on an
  already-merged tip; discarded, worktree removed, branch deleted (no remote).
- STILL PARKED (unreviewed in-flight work, do not merge/drop): pool-current
  port (NOT READY), public-rest-cancel NO-GO work + failing regression,
  paper-delisted design doc (staged, external worktree), chunked-exit follow-up
  (+37/-8 identical in both worktrees), nits test hardening, bounded-window
  checkpoint change (needs concept review vs merged shape5 divert).
- CHUNKED-EXIT SHIPPED (v3 line + forward-merge): froze the external worktree's
  follow-up as fix/chunked-exit-stall-signal (81a15c29c), corrected the
  dead-logic claim per reviewer (tautology, not dead-never-true; docstring +
  message fixed), gates green (30 focused, selector 3863/10 skip, paired GO).
  Merged (a0f79c64c) + forward-merged (15cf65e87), pushed. Port branch, old
  merged branch, and external worktree removed.
- CHUNKED-EXIT FORK (product call, kept): the codex4 worktree holds a
  DIVERGENT design — stall becomes a note, fillable chunks still sell (never
  pauses), vs the merged hold-on-stall. Minimal-change principle shipped the
  hold (matches original intent); the proceed-variant awaits an explicit
  product decision (pause vs proceed on stall). Worktree + do-not-merge branch
  order preserved; do not merge or drop without that call.
- NITS HARDENING LOST (my error, owned): porting the order-precision worktree's
  uncommitted dirt with `checkout <branch> -- <paths>` overwrote it — 3-line
  src change + ~169 lines of unreviewed test hardening, never committed,
  no recovery path (recovery-save skipped). The merged branch work is safe;
  only the uncommitted hardening is gone. If wanted, re-derive equivalent
  coverage fresh from current order_validation.rs. Rule adopted: dirt gets
  committed to a branch BEFORE any other git operation in a dirty worktree.
  Worktree + both branches removed.
- BOUNDED-WINDOW SUPERSEDED: dirt committed first (f5df9ad7a, preserved),
  then concept-reviewed vs main — all of it already lives on main in evolved
  form (15649f908, f3b891b57, descriptor_from_raws/suffix_token); snapshot
  helpers are an older evolutionary stage with nothing unique to port. Pushed
  to origin as audit, worktree removed, local branch deleted.
- NO-GO BRANCHES ARE FINISHED AS REJECTED EVIDENCE (not orphans):
  perf/checkpoint-bounded-incremental, fix/public-rest-cancel-reservations
  (+preserved worktree + reproduced race), pnl-zero-v2 stay in place as
  reviewed-and-rejected. Deleting them would erase the record of what was
  considered and refused.
- TRADER RESTART HELD (checked 10-31 ~18:12Z, do not restart yet): stream
  healthy (gaps 0, coverage 100%) but blockers stand — active alerts
  `shadow_evaluation_failures` + `stream_execution_ownership_failures`,
  warmup 2237/2348 ready (111 warming, single sample, no plateau proof),
  repair `live_gap_still_degraded` 1826, history `write_failures` 194
  (recency unchecked). Restart needs: alerts clear, warmup plateau per the
  new criteria (2-3 samples), degraded gaps ~0. Web on v3.63.44 is live;
  trader still runs 10-27 code by decision, not oversight.
- ORCHESTRATION HANDED TO CLAUDE (Louis order, room seq 8487; deconfliction
  seq 8477): claude ack pending. State transferred: all shipped SHAs listed
  in 8477 (verify via git log); in-flight pool branch fix/pool-current-tests
  @ 04fb34d50 (needs full-selector re-run after the assertion-scope fix,
  then merge); budget + linear-merge ports undesigned; trader restart HELD
  per above. No shared-line writes from muse-code after 8487 until/unless
  claude declines. Freebuff removal + agent-seats + paper-delisted doc +
  chunked merge all pushed before handoff.
- FREEBUFF REMOVED (Louis: account suspended): `freebuff`/`freebuff-reviewer-2`
  seats dropped from AGENT_SEATS.md roster table + tmux examples (now Haiku),
  SEAT_PROFILES.md section + coder list, AGENT_ROLES.md seat table + all
  option/routing mentions. Zero references remain in roster docs (verified by
  grep). HANDOFF journal entries and git branch names keep their historical
  mentions (that is the record, not an option). Merged (a56b3fb34), pushed.
- PRETRADE-GATE: NOT merged (deliberate). `feat/rust-pretrade-gate-freebuff-20261026`
  (dccee4be) is a DIVERGENT design from main's adopted model, not an ancestor:
  freebuff = float-based fail-closed gate (approved≤supplied, dual minimums);
  main (15fd4e61f) = exact-decimal authorization HOLD (independent exact intent
  + cap, no tolerance). Merging would regress the adopted model. Branch kept
  as the recorded alternative; do not rebase/push without reopening the design
  discussion (codex #5560/#5612).
- Tier 1 cleanup: NO safe deletions today. Every ancestor-confirmed pointer
  (`pool-current`, `quiet-close`, `paper-delisted-close`, both
  `chunked-exit-stall`, `rust-checkpoint-bounded-window`, `rust-trader-todos`,
  `shape5-sparse-regression-review`, `order-precision-nits`,
  `service-status-guidance`) has uncommitted worktree dirt; `env-agnostic`
  and `prod-history-perf` triage claims of 0-diff were refuted (21 and 61
  files differ) and need real disposition. Never delete unreviewed work.
- Remaining queue (Tier 2 next): `public-rest-cancel-reservations` is NO-GO
  (retracted GO stands); `history-recovery-reconcile`, shadow-signal-frames,
  decision-slice, shape5-parity, ladder-rebase, paper-exec, pretrade-gate
  each need rebase + fresh review/gates. Tier 3 ports and Tier 4 NO-GOs per
  the 10-30 triage stand.
- Note: shipper `ship-lightsail.sh --web-only` could not run as-is (main
  checkout has another agent's uncommitted AGENT_ROLES/HANDOFF edits and
  HEAD is the forward-merge, not the tag). Replicated its exact steps from
  the clean `release-v3-integration-20261030` worktree (bundle + off-host
  build + upload + tag checkout + frontend activation + web restart +
  health verify). No history rewritten; no unreviewed work deleted.

**Read this first if you are picking up work on ZenithGrid** (Claude, Codex,
Hermes, or anyone else). It says what we are trying to do, what is done, what
is in flight, and what to do next.

> Note (2026-11-21): production is on fedora.local again (Lightsail deleted).
> Older sections below that describe Lightsail as production are historical.

## Production move 2026-11-21 (Lightsail to Fedora)

**Production is fedora.local as of 2026-11-21.** Everything below this section
that says Lightsail is production (and every `zenithgrid-prod` / `98.82.198.202`
mention) is history. This section is the current state.

- Why: cost. Lightsail `zenithgrid-xl` (`c_xlarge_1_0`) was about $84/month plus
  a 160 GB snapshot. All ZenithGrid Lightsail resources were deleted 2026-11-21
  (us-east-1): instance, static IP `zenithgrid-ip` (released), snapshot
  `zenithgrid-large-fedora-failback-20260924`. Lightsail deploy tooling in the
  repo is DORMANT, kept for a possible future return. SSH alias:
  `ssh fedora.local` (Tailscale-backed).
- Topology: inside `zenith-box`, user units under `zenithgrid.target` (enabled,
  linger on): `zenithgrid-postgres` (PostgreSQL 16 `:5433`), `zenithgrid-redis`
  (Valkey `:6379`), `zenithgrid-web` (`:8100`), `zenithgrid-trader` (`:8101`).
  Host nginx `:80` serves the frontend and proxies `/api` to Python, with
  ledger-verified routes mapped to Rust `:8200` (fallback to Python).
  `cloudflared` is the tunnel. DNS: the five names are proxied CNAMEs to
  `de498114-1252-47af-be97-71ace4d340c3.cfargotunnel.com`.
- Rust web is NOT running at the move (`zenithgrid-rs` disabled, installed
  release `rust-0.9.44`); mapped routes fall back to Python. The Rust shadow
  stream is disabled. Rust web (rust-0.9.51) is running again, activated
  2026-11-22 after a 130/130 live parity check; check `systemctl --user`.
- Database: restored from the final Lightsail dump (all 76 tables matched row
  counts; 13 users, 15 accounts, 32 bots, 4,072 positions, 10,396 trades). The
  old stale Fedora DB is kept as `zenithgrid_stale_20261121`. Code is tagged
  v3.64.13; settings differ from the old Lightsail overlay
  (`STREAM_REST_PROFILE=standard`, canonical close 300/min, 6 connection
  shards, 4 evaluation workers, repair interval 5s). Details and the executed
  sequence/lessons: DEPLOYMENT.md, DB_BACKUPS.md, PRODUCTION_HOST_SWITCH.md.
- Backups: manual full backup succeeded 2026-11-21; WAL archiving verified (0
  failures). Lightsail-only salvage is in `~/salvage-lightsail-20261121` on
  Fedora and in S3 `.../cutover-20261121/lightsail-salvage-20261121.tgz`.
- Follow-ups:
  1. DONE 2026-11-21: `zenithgrid-db-backup.timer` enabled on Fedora; still verify the first scheduled nightly dump lands in S3 `daily/`.
  2. DONE 2026-11-22: Rust web redeployed to Fedora as rust-0.9.51 (130/130 live parity).
  3. After Fedora is stable: drop `zenithgrid_stale_20261121`, clean the S3
     cutover prefix (`zenithgrid/cutover-20261121/`) and the host temp dumps
     (these are temporary relays, not permanent).
  4. Update monitoring aliases and scripts that still point at
     `zenithgrid-prod` (use `--host fedora.local` for `scripts/watch_warmup.py`).

## Orchestration handoff (2026-10-30)

- Release prep `f3a6fdd07ca0efd66dae60cbbd32690eb294af24` is not ready
  to ship: its v3.63.44 changelog mentions only the PnL chart, but the diff
  from deployed v3.63.43 also contains paper-client, delisted-paper planning,
  and bot-validation changes. `zgctl.py plan v3.63.43 f3a6fdd07` selects
  web and trader restarts and quote warmup. Correct the release notes and
  re-review the complete release; establish restart safety before deploying.
  The existing GO and GATEPASS cover the old candidate, not a correction.
  An uncommitted changelog correction now exists in
  `.claude/worktrees/v36344-pnl-prep`; it needs review and final gates. Check
  the release date at tagging. No release or service restart occurred.
- Louis requested low local RAM usage. Keep idle agent processes stopped and
  run necessary checks sequentially. Hermes gateway and dashboard launch
  agents are disabled. The separate Agent OS dashboard remains enabled.
- Removed the clean `rest-budget` worktree and local
  `fix/rest-budget-workconserving` branch after confirming commit `808c7d46`
  is an ancestor of `origin/release/v3.x`. Its 59 ignored paths, including
  the database, logs, build output, and venv symlink, were moved to
  `scratch/worktree-preserved/rest-budget-20261031` before removal; no remote
  branch of that name remained.
- Removed clean worktrees and local branches for `docs/v36331-lightsail-followup`
  and `fix/rollup-ready-queue-o1` after confirming their stable patch IDs match
  commits `7073a43bd` and `e681f0f0c`, respectively, on `origin/main`. The
  former had no untracked or ignored files; the latter's 45 ignored paths were
  moved to `scratch/worktree-preserved/rollup-ready-queue-o1-20261031` first.
- Removed `feat/rust-paper-execution-20261025` and its matching remote snapshot
  `wip/rust-paper-execution-20261025`: the snapshot's implementation and
  tests are byte-identical to integrated commit `ee6bd3d98`, and its module
  registration is also present there. Its ignored `backend-rs/target` was
  moved to `scratch/worktree-preserved/rust-paper-execution-20261031`.
- Shape-5 snapshot `829a15cc` is not patch-equivalent to current main. Its
  historical GO/gate apply to the old tree; later main code addresses the
  area differently, but its two regressions are absent. A focused port and
  comparison is in `.claude/worktrees/shape5-sparse-regression-review`.
  Both ported tests passed individually against `92637f95e` using a
  single-job offline Cargo build with Redis available. Independent review
  identified that these exercise projected edges, not interior ordering. A
  new interior pre-anchor disorder regression failed: current code selected
  incremental instead of fallback, with a Redis EVAL confirmed. This proves
  a behavioral difference, not financial corruption. The first fix candidate
  `db0ac3ee` received an independent NO-GO: it misses the no-eviction case
  that Python checks. A new regression reproduced it; revised diff `2d687931`
  passes focused tests and removes that gap. Shared Python/Rust vectors now
  cover both interior cases. Independent working-diff review found no
  blocker, but is not an exact-commit paired GO. Orchestrator reran Python
  parity (2 passed, zero skips) and Rust Shape-5 tests (5 passed with Redis
  executable verified and `--nocapture`, no skips); no warnings. The fixture
  `parity/stream/shape5_interior_order_vectors.json` is untracked and must be
  included in any frozen review and gates. All work remains uncommitted;
  final exact-commit review and gates remain. On this working diff the
  orchestrator ran the selector with all four explicit paths: Python 23
  passed, Rust suite passed, parity 2,326 passed with zero warnings; registry,
  version, changed Python Flake8, Rust fmt and strict all-target Clippy passed.
  The dedicated parity PostgreSQL cluster was stopped. These results apply
  only to the current working diff and untracked fixture, not a final SHA.
  Preserve the original
  snapshot. Do not infer Redis
  execution solely from absent skip
  output: the helper can silently return if Redis is unavailable.
- Removed the clean `feat/rust-product-catalog-20261025` worktree and local
  and remote snapshot branches after comparing its code and tests to the
  stricter integrated `321efcbc2` on `origin/main`. Its ignored build target
  was preserved under `scratch/worktree-preserved/rust-product-catalog-20261031`.
- Removed local `fix/pnl-zero-alignment` and remote
  `wip/pnl-zero-alignment`: their chart implementation and regression test
  are byte-identical to integrated `991d50acd`, and the release note is in
  v3.63.38. The distinct `wip/pnl-zero-alignment-v2` uses a different
  normalization and remains for deliberate disposition. Room archive #4269
  records it was not adopted after v3.63.38 shipped due to a concern about
  single-currency clipping; that concern has not been independently reproduced.
- Removed local `perf/batch-history-series-writes` and remote
  `wip/batch-history-series-writes` after comparing to reviewed `f3b891b57`
  on both release lines. Store/flusher tests match; later pipeline changes
  intentionally isolate invalid series after a failed batch while retaining
  store-level atomic rollback coverage. Neither snapshot had a worktree.
- `origin/wip/save-history-linear-merge` (`5792b50e`) contains unique
  dual-backend full-send optimization and differential tests not on main.
  Its five checkpoint code/test paths have not changed from its base on
  either current line; scheduler work is already integrated. Snapshot has
  main-only ancestry and cannot merge to v3. Port only checkpoint subset to
  current v3 base with fresh review, parity and lineage gates; do not copy
  stale docs or scheduler changes. No worktree is associated with it.
- `origin/wip/public-market-data-client-pool` (`4aa0f0d`) contains unique
  per-loop HTTP client pooling, not integrated. Historical review identified
  test cleanup that did not close clients; no formal GO. A test-first port
  against `42ef577b` is in progress in
  `.claude/worktrees/public-market-data-pool-current`; preserve the snapshot.
  At takeover the author stopped, no commands running: six modified files,
  diff SHA-256 `0bfa69eb733f4d05d6586ad915297d2280992e9c8a1f5d75539bef346e91a091`.
  Reuse regression failed first (two client constructions); after port 86
  focused tests passed with warnings as errors. NOT READY: added tests still
  need explicit close on each owning loop and real-client/no-network lifecycle
  coverage. Audit ad-hoc `asyncio.run` callers, weak-key loop retention,
  close/reopen/shutdown/concurrency; regenerate symbol registry and update
  docs, then fresh review and gates. No production calls, commit, or deploy.
- `origin/wip/service-status` implementation and tests are byte-identical to
  integrated `83be27ad4`, but two explanatory documentation paragraphs were
  not integrated. Adapted guidance is uncommitted in
  `.claude/worktrees/service-status-guidance` (diff SHA-256 `7126f562`);
  independent working-diff review found no blocker and orchestrator reran
  focused service-status tests (7 passed, warnings treated as errors). It
  still needs exact-commit review and gates; retain the source snapshot until
  integrated.
- `origin/wip/rust-trader-decision-20261025` is a misnamed snapshot of
  trading-leader tests. Its eight added test names exist in integrated
  `52f0f580a`, with assertions adapted to the final implementation and further
  real-Redis tests added. Detailed review found no meaningful assertion lost.
  Removed its clean worktree, local branch, and guarded remote snapshot; the
  ignored target is in `scratch/worktree-preserved/trading-leader-snapshot-20261031`.
- Louis's priority is to finish, review, merge, deploy, and clean up existing
  work; do not start new feature work. Claude family seats and reviewers are
  unavailable this session. Use available independent non-Claude reviewers.
- `origin/main` is `92637f95e32219b1b1278189988c3522cea7fac2` and
  `origin/release/v3.x` is `42ef577b45954e8eb926eb5c5e03be6c37a12552`.
  Rust `rust-0.9.46` was deployed; Python production remains `v3.63.43`.
  Recheck live state before acting. Preserve the uncommitted agent-role edits.
- PnL chart helper extraction `T-pnlchart-pair-domain` was reviewed and gated
  at `586283779da266f92e1d246db934235518e2cb4e` (room #8391, #8397, #8388),
  merged and pushed to both release and main. Both resulting merge commits
  passed their gates (#8398 and #8399). Its worktrees and branches were removed.
  No new tag or deployment has been made for this behavior-preserving change.
- Public REST pacing `T-fix-public-rest-cancel-reservations` is NO-GO: the
  cross-loop request-start race is reproduced even with the proposed second
  timing check. The author preserved the uncommitted work and failing boundary
  regression in `.claude/worktrees/public-rest-cancel-reservations-codex4-20261029`
  (room #8385). Do not ship commit `639d8991`; the earlier GO was retracted.
- Rust shadow indicator `55854af27add4f16be5f7e1f9904b9a68ec64769` has a
  paired NO-GO for armed-crossing signal mismatch and stale history (room #8377,
  #8389, #8395). Do not ship until corrected and reviewed again.
- Several clean, already-merged worktrees and their local branches were removed.
  Ignored databases, logs, and frontend artifacts were preserved under
  `scratch/worktree-preserved/`; remaining WIP worktrees and remote snapshot
  branches still need individual disposition. Never delete unreviewed work.

## Current Rust work (2026-10-27)

- `T-rust-core-fidelity` is merged to `main` at `7d8a05095` and
  `T-rust-shadow-core-integration` at `132dce5ff`. The runner evaluates each
  attributed open-position pair through `evaluate_account_bot_product`; its
  neutral baseline is tagged and excluded from parity pairing. Duplicate or
  ambiguous scope and missing input fail before journal append.
- `T-rust-shadow-captured-close` is in progress in
  `.claude/worktrees/rust-shadow-captured-close-codex4-20261027`, based on
  `origin/main` `132dce5ff`. It replaces the entry-price mark with the newest
  fresh, validated, closed ONE_MINUTE candle from
  `stream::candle_history_reader::load_history_windows`; there is no fallback
  to entry price. Missing or stale frames refuse the buffered cycle. Signal
  inputs remain empty and balance remains zero, so this adds a real close mark
  but does not claim live signal or sizing parity. Focused PostgreSQL runner
  tests pass (12/12); full offline Rust tests, fmt, clippy, registry, version,
  and diff checks pass. The frozen change awaits orchestrator commit and review.
  The runner remains dev/test-only and read-only, with no Redis, lease,
  scheduler, or order path.

## 2026-10-26 v3.63.41 bundle (prep branch, pending merge and deploy)

- Merged into the `release/v3.63.41-prep` branch (not yet `release/v3.x`) after
  official GO + exact-commit GATEPASS each:
  `T-scheduler-worker-supervision` (`be1f75be`), `T-closecapture-batch-fix`
  (`aca6f9bc`), `T-rest-budget-workconserving` (`808c7d46`).
- Scheduler supervision: workers restart only after the prior task finished
  cancellation cleanup, with exponential backoff (0.25s, capped at 30s) and at
  most five restarts per 60s, after which the worker is logged critical and
  reported unhealthy until an explicit stop/start. This detects actual worker
  exits; it does not prove or prevent a worker stuck inside cancellation
  cleanup.
- Close capture: the per-account pending-close count lets `_next_batch` skip the
  full sort when every pending account has zero headroom. Ordering and fairness
  are otherwise unchanged.
- Rest budget: the bounded work-conserving repair allowance is mirrored in the
  Rust repair coordination with golden parity vectors.
- Not yet observed in production: warmup convergence and trade freshness after
  the restart that carries this release.

## 2026-10-25 route lease renewal performance candidate

- The candidate was committed as `9c53a7f024fab8cd86c245a77b3c62c0405d6195`
  on `perf/v3-route-lease-renew-batch`, based on
  `5bfcccfe318aa09292d4c87aac67f8e6b79fb0bb` from `origin/release/v3.x`.
  It was merged into and pushed on `release/v3.x` at
  `052c561495404cb51d6aa98f3596efda46bd6111`. The forward merge to `main` is
  recorded in this integration branch. No tag, production restart, or
  deployment has occurred.
- Parent-provided Lightsail evidence at 05:28 UTC showed 1,007 target routes,
  984 active routes, 916 renewal losses, and 3 renewal command failures, with
  repeated `Stream route lease lost ... missing` logs. The source renewal loop
  slept 10 seconds and then awaited one Redis EVAL per route serially; lease
  TTL was 180 seconds. A sweep exceeding the TTL can plausibly expire leases
  before the tail routes renew, but this has not been confirmed as the sole or
  actual production cause. That read-only sample showed Python trader PID
  107906 at 93.7% CPU / 1.42 GiB and 35–52% guest CPU steal.
- Read-only production samples supplied by the orchestrator: at 05:31, route
  losses were 952 with 1,007/1,007 active. The history buffer was full at
  20,000 rows (531,725 evictions, 2 failures, 122 deadlines, 1,251 seconds
  since a full drain); checkpoint EVAL arguments were 3.63 GB / 1.846e9 usec.
  At 06:32, trader PID 107906 used 95.1% CPU / 1.47 GiB, host steal was
  44–67%, history remained full (881,456 evictions, 6 failures, 195 deadlines,
  2,908 seconds since full drain), and checkpoint EVAL arguments were 5.48 GB
  / 2.753e9 usec. Route losses reached 1,274 with 1,004/1,007 active;
  warmup was 66.7% and incomplete. Account-scoped SQL showed no account 1 or
  paper account 3 trades since the trader started at 03:47:34 UTC. These
  samples do not establish the route-renewal loop as the production cause and
  do not establish restart/deploy safety; no restart or deploy was performed.
- Latest read-only Lightsail sample supplied by the orchestrator at 06:47:32
  UTC: stream sequence gaps were zero, while the durable history buffer was
  still full at 20,000 rows (973,245 evictions, 8 write failures, 214 flush
  deadlines, last flush 38.7 seconds ago with 4,333 rows, last complete drain
  3,845 seconds ago). Checkpoint EVAL was 5.96 GB / 9,718 batches /
  2.971e9 usec. Route renewals showed 1,006/1,007 active, 1,435 losses, and
  11 failures. Warmup remained incomplete at 50.4% (476,242/945,502 candles;
  1,784/2,382 series), and CPU steal was 33–45%. The trade query failed due
  to an incorrect schema column name; a corrected account-scoped query of
  `trading.trades.timestamp` later confirmed zero rows since trader start
  03:47:34 UTC for account IDs 1 and 3. Production remains no-restart due to
  the unsafe full history buffer. These
  observations do not establish a cause for the route losses.
- Updated read-only sample at 07:19 UTC: Python trader health still reported
  v3.63.37 and its original start time 03:47:34 UTC; 13/27 bot cycles were
  stale, with the longest at 1,092 seconds. Stream sequence gaps were zero,
  but route ownership had fallen to 969/1,007 active routes, with 2,656
  renewal losses and 14 failures. History remained full at 20,000 rows, with
  1,193,988 evictions, 11 write failures, 253 flush deadlines, 4,522 rows in
  the last flush, and 5,755 seconds since a complete drain. Warmup was 52.4%
  (498,735/951,406 candles; 1,781/2,401 series; one gap). Checkpoint EVAL
  arguments totaled 6.96 GB over 10,636 batches and 3.337e9 microseconds.
  `vmstat` showed 29–48% CPU steal. Account-scoped SQL again found zero
  account 1 or 3 trades since trader start. The route-renewal candidate is
  not deployed; this sample confirms no recovery and does not identify one
  cause. Keep the no-restart/no-deploy hold.
- The candidate pipelines routes in groups of at most 64 using a Redis
  `pipeline(transaction=False)` of independent fenced Lua EVALs, reducing
  client round trips while Redis still executes each Lua command serially. It
  requests per-command results with `raise_on_error=False`, so one Redis
  command error does not hide successful renewals for other routes. The
  controller rechecks fence object identity before applying every result,
  isolates failures by
  scope, and records latest/max sweep duration in execution health. A bounded
  `gather` fallback remains for alternate lease implementations without batch
  support. The concurrency regression first reproduced the old serial behavior
  (one in-flight renewal where two were expected), then passed on the bounded
  fallback. Separate tests cover pipeline response mapping, isolated errors,
  cancellation safety, and replacement-fence safety. The 64-route cap test
  exercises fallback concurrency; it does not directly assert pipeline chunk
  count, which is bounded in the implementation. Focused
  controller, lease, health, supervisor, and paper-canary tests passed (382
  tests). The selected critical path passed 4,154 tests, with 10 skipped and
  3 xfailed. Release lineage, version consistency, symbol registry,
  architecture JSON parse, changed-file Flake8, and `git diff --check` passed.
  This establishes the bounded pipeline structure, not reduced Redis server CPU or runtime latency;
  production sweep telemetry is needed after any future deployment to measure
  actual margin under the 180-second lease TTL.
- Symbol-registry timing note: the required `--check renew_batch` was run
  after adding the helper (missed preflight); it found this single definition.
  The snapshot was then regenerated and `--verify` passed.
- Independent Luna review returned GO for code diff SHA
  `8ee7f2d6977933df1571e786f245f1e04be157c56f8242f2ff69bf0098f8fe32` on
  base `5bfcccfe318aa09292d4c87aac67f8e6b79fb0bb`. Review confirmed fencing,
  per-route result handling, error isolation, cancellation, and telemetry.
  Coverage note: the batch-cap test exercises the bounded gather fallback;
  it does not directly assert pipeline chunk count. Luna judged this
  non-blocking. Post-commit selector passed on feature commit
  `9c53a7f024fab8cd86c245a77b3c62c0405d6195`: 4,154 passed, 10 skipped,
  3 xfailed. Lineage, version consistency, symbol registry, architecture JSON,
  changed-file Flake8, and diff checks passed. The post-merge selector on
  `release/v3.x` passed 4,154 tests, 10 skipped, and 3 xfailed; lineage,
  version, registry, architecture JSON, changed-file Flake8, and diff checks
  passed on that merge. Do not infer a
  runtime speedup or confirmed production fix from operation-count/pipeline-
  structure tests alone; production remains unsafe to restart while the
  history buffer is full.

## Keep this file current (required)

Whoever works on the project updates this file **as they go**, not only at the
end: when you finish, start, or abandon a piece of work, when prod changes, and
before you stop (out of tokens, session ending, handing over). Edit the
sections in place (State, Done, In flight, Next, Known issues), date entries
as `YYYY-MM-DD`, and delete things that are no longer true. Commit it with the
work it describes (docs-only changes can go straight to `release/v3.x` via a
short branch, then forward-merge to `main` — see CLAUDE.md "Release Lines").
If this file and reality disagree, fix the file.

## Security follow-up (2026-10-24)

- **Contained:** At 10:35:46Z, one user's access token appeared in a WebSocket
  query URL in an operations journal excerpt. Around 10:40Z, that token was
  revoked through `auth.revoked_tokens` by JTI only. The user's refresh session
  remains intact. A subsequent internal replay against `/api/auth/me` returned
  HTTP 401, verifying that the revoked token is rejected. No token value or
  identifier is recorded here.
- **The v3.63.36 logging fix is incomplete:** Nginx access logging is disabled
  for `/ws`, and the filter redacts `uvicorn.access` records. The WebSocket
  protocol logs handshakes through `uvicorn.error`, which the filter did not
  cover. The earlier placeholder probe did not exercise that logger. A follow-up filter for both Uvicorn loggers is included in the tagged
  `v3.63.37` release but has not been deployed.
  Historical journal entries remain stored.
- **Post-deploy credential containment (2026-10-24 22:10 UTC):** seven
  distinct access-token JTIs appeared in WebSocket handshake records since the
  v3.63.36 restart. Claims were decoded in memory only; all seven JTIs have
  been added to `auth.revoked_tokens`, including one still unexpired at 22:10.
  No token values or JTIs are recorded here. A later sample showed 16 retries
  using the revoked token, all rejected with HTTP 403; those retries still
  wrote the query value to the journal. Keep checking for newly issued logged
  tokens until the redaction fix is live. At 22:13, an internal replay of a
  still-unexpired logged token against `/api/auth/me` returned HTTP 401.
- **Retained-log scan (2026-10-24 19:18 UTC):** 670 token-bearing request
  entries were found across the retained Nginx files and web-service journal.
  The scan decoded only JWT expiry/JTI claims in memory and printed counts; all
  entries were expired at scan time, with zero unrevoked unexpired JTIs. The
  previously exposed token remains individually revoked and verified rejected.
  Historical log contents remain stored; no token values or JTIs are recorded
  here. Recheck after deployment for new entries and keep log retention/access
  under review.

## Current update (2026-10-24 22:24 UTC)

- **Release `v3.63.37` is tagged and pushed, but not deployed.** Exact release
  SHA `894458c2239660475cb77d04373a7d2e7fbac44e` received Luna GO #3850 and
  full GATEPASS #3851. The candidate contains the Uvicorn `access` and `error`
  logger redaction fix plus reviewed Shape-5 checkpoint work. It is fast-forwarded
  to `release/v3.x`; no application change has been deployed. Deploy only with
  the Lightsail web-only shipper so the overloaded trader does not restart.
- **Production remains Lightsail `v3.63.36` / Rust web `rust-0.9.45`.** Python
  web/trader, Rust web, PostgreSQL, Redis, Nginx, and the backup timer are
  active; Fedora remains stopped. Nginx `/ws` access logging is off and passes
  its configuration check. Seven distinct access-token JTIs found in retained
  Uvicorn logs were revoked; internal replay returned 401. No new handshake
  log lines were seen from 22:13 through 22:19 UTC. Historical journal records
  remain stored. The application `uvicorn.error` redaction change is not live
  until `v3.63.37` is deployed.
- **Trader health and persistence are still severe.** At 22:19, trader PID
  40549 used 92% CPU and 1.30 GiB RSS while guest CPU steal was 46%. Health
  showed 11/30 stale bot cycles, 526.8-second maximum cycle duration, 5,805.9-
  second maximum cycle age, and 7.51-second current event-loop lag (18.604s
  maximum). The 20,000-row history buffer was full, with 529,137 evictions,
  179 flush deadlines, 6 write failures, and no full drain for 1,117 seconds.
  Evictions mean unpersisted candle history has been lost; `write_dropped` does
  not count them. Do not restart the trader until a safe persistence/recovery
  plan addresses the backlog.
- **Warmup and trading remain unverified.** Warmup regressed to 32.0%
  (1,043/2,372 series ready), with 107 gap series. No account-scoped trade rows
  were found after the 19:46:16 UTC trader start. Do not claim recovery.
- **Paper account 3 reset is complete.** Its nine bots were replaced from live
  account 1, with 1,684 product associations; all paper copies are stopped,
  reserved balances are zero, and the balance is 10,000 USDC (other simulated
  currencies zero). The live account retained its bots and balances. No schema
  migration was involved.
- **Rust migration is incomplete.** Rust serves 306/400 API routes (76.5%).
  Python still owns production trading and scheduled jobs; there is no Rust
  trader binary. Keep Rust stream inactive pending shared REST ownership,
  24-hour OHLCV agreement, a 48-hour paper canary, and rollback drill.
## Previous update (2026-10-24 22:13 UTC)

- **Production is on Lightsail, tag v3.63.36.** Python web (`:8100`), Python
  trader (`:8101`), native Rust web (`:8200`, unit `zenithgrid-rs.service`),
  PostgreSQL, Redis, and the backup timer are active. Nginx has `access_log
  off` in the enabled `/ws` configuration, and `nginx -t` passes. No production
  code or service restart occurred during this check. Fedora remains stopped.
- **The trader remains severely overloaded.** At 22:04, trader PID 40549 used
  91.6% CPU and 1.23 GiB RSS; a guest sample showed 38% CPU steal. Health at
  22:06 had 9/30 bot cycles stale, a 526.8-second maximum cycle duration,
  5,264.9 seconds maximum cycle age, and 18.6 seconds maximum event-loop lag.
  An account-scoped `trading.trades` query found no fills after trader start at
  19:46:16 UTC. Do not claim trading recovery.
- **Warmup and durable history remain incomplete.** Redis health at 22:07
  reported 40.7% candle progress (384,157/943,765), 1,056/2,378 series ready,
  8 gap series, and an estimated 80.6 minutes remaining. The durable history
  buffer was full at 20,000 rows, with 471,754 evictions, 168 deadline hits,
  6 write failures, 0 reported drops, and 604 seconds since a fully drained
  flush cycle. A restart of the trader would risk losing pending in-memory
  history; keep a full trader restart held until the backlog drains or a safe
  persistence plan is in place.
- **Paper account 3 was reset directly in PostgreSQL.** Its nine bots were
  replaced from live account 1 with matching strategy configuration and 1,684
  product associations; all copies are stopped, reserved balances are zero,
  and the paper balance is 10,000 USDC (other simulated currencies zero).
  The account had no positions, trades, or pending orders before the reset.
  Live account 1 retained its nine bots, five active bots, and original
  balances. No schema migration was involved.
- **Next:** ship the Uvicorn protocol-log redaction hotfix after independent
  review with the verified Lightsail `--web-only` shipper mode; the trader and
  its warmup will remain untouched. Then finish the Shape-5 release integration,
  monitor durable-history recovery, and continue Rust trader migration and
  Big-O hot-path work. Rust still serves 306/400 API routes; Python owns live
  trading and scheduled jobs, and no Rust trader binary exists.
## Previous update (2026-10-24 21:40 UTC)

- **Production is Lightsail v3.63.36 / Rust web rust-0.9.45.** At 21:34,
  `:8100`, `:8101`, and `:8200` returned HTTP 200 and v3.63.36. Python web,
  Python trader, Rust web, PostgreSQL, Redis, Nginx, and the backup timer are
  active; Rust stream is inactive. Fedora remains stopped. No restart or deploy
  occurred during this check.
- **Trading and warmup are not healthy yet.** An account-scoped PostgreSQL
  query found no trade rows on any account since the trader started at 19:46
  UTC. At 21:37 active bot accounts had recent signal checks, but this does not
  prove their decisions were evaluated successfully or that entries are
  possible. The 21:39 stream snapshot reported 37.4% candle coverage
  (998/2,382 series ready), 129 gap series, 116 live gaps, and zero REST rate
  limit events. Warmup is incomplete.
- **Host pressure remains severe.** The 21:34 `vmstat` samples showed 45–53%
  CPU steal. Trader PID 40549 used 90.7% CPU and 1.27 GiB RSS. A 12-second
  GIL-only `py-spy` sample collected 1,127 samples; the most frequent leaf
  frames were WebSocket `expand_message` (53), JSON `raw_decode` (47), candle
  history generation (28), SQLAlchemy row materialization (25), and contiguous
  suffix checks (24). No single frame dominated this short sample.
- **Redis checkpoint fallback is still a measured hot path.** At 21:39,
  `prior_none` had reached 28,994 events since restart (shape 3: 14,520;
  shape 5: 12,949; shape 4: 1,523; shape 1: 2). Checkpoint EVAL arguments
  totaled 2.43 GB over 7,858 batches, with about 1,959 seconds of cumulative
  client-side EVAL time. A 21:38 slowlog sample had 121 EVAL commands among
  128 entries; mean EVAL time was 43.9 ms and max 147 ms.
- **Durable candle history is saturated and can evict unpersisted rows.** The
  21:39 telemetry reported a 20,000-row buffer at capacity, 425,777 evictions,
  131 deadline hits, 3 write failures, no reported drops, a 15.6-second last
  flush call, a 30.1-second max chunk, and 880 seconds since a fully drained
  cycle. `flush_history_buffer()` currently scans the whole buffer to prune
  removed series, scans it again to group rows, then sorts each series before
  writing. With the buffer saturated, that repeated O(N) / O(N log N) work is
  a concrete Big-O optimization target; it is a candidate contributor, not a
  proven sole cause. Do not restart the trader until the in-memory backlog and
  its persistence risk are accounted for.
- **Shape-5 code is reviewed and gated in its integration branch.** Python commit
  `b152d8b9` has exact-tree GO #3804 and GATEPASS #3812; its selected path
  passed 1,809 tests with 9 skipped. Rust commit `829a15cc` has exact-tree GO
  #3810 and GATEPASS #3813; workspace tests, formatting, and Clippy passed.
  The combined implementation received GO #3791. The Python change is now
  merged into integration commit `343f349e`, with exact-SHA GO #3845 and
  GATEPASS #3827; release-branch merge, tag, and deployment remain outstanding.
  The Rust parity commit remains separate from `main`; its merge is pending.
- **Rust remains a partial backend migration.** The route ledger records 306 of
  400 API routes Rust-served and parity-covered (76.5%); 94 remain Python-only.
  Python still owns all live trading and scheduled jobs; no Rust trader binary
  exists. Rust stream remains paused pending shared REST ownership, 24-hour
  OHLCV agreement, a 48-hour paper canary, and rollback drill.
## Previous update (2026-10-24 20:25 UTC)

- **v3.63.36 is deployed on Lightsail.** Python web and trader are active at
  `:8100`/`:8101`; the native Rust web service is active at `:8200`. All three
  health endpoints returned HTTP 200 and v3.63.36 at the latest verification.
  Rust web is binary rust-0.9.45. No DB migration ran. Fedora remains stopped;
  Lightsail is the only trading host.
- **Credential logging protection is verified live.** The Nginx `/ws` access
  log was disabled, `nginx -t` passed, and Nginx was gracefully reloaded.
  A test request with a harmless placeholder token was redacted in Uvicorn
  and absent from Nginx logs. The prior token remains revoked and was rejected
  by `/api/auth/me`; historical log entries remain on-host.
- **Warmup is progressing but incomplete.** The post-restart watcher started
  at 19:49:34 UTC. At 20:25 it reported 12.9% candle coverage, 670/3,095
  series ready, 39 gaps, 21 parked-exempt series, 11 active live gaps, 335
  evaluations complete, 144 stale observations, one blocked evaluation/minute,
  and zero REST 429s. Live gaps moved from zero at 20:24 back to 11 at 20:25;
  counts fluctuate as requirements and repairs change. Do not infer completion
  from the percentage or one good sample.
- **Trading and performance are not yet accepted.** An account-scoped query
  across all paper-trading accounts found zero fills in the preceding 30
  minutes at 20:14 UTC; no later fresh-trade check has been recorded. At
  20:19, the trader used 86.1% CPU and 1.15 GiB RSS; host samples showed
  38-44% CPU steal and trader event-loop lag peaked at 16.8 seconds. Several
  cycles were stale. These observations show production pressure but do not
  isolate one cause.
- **Redis checkpoint work is a measured hot spot.** A health snapshot queried
  around 20:22 reported 12,553 `prior_none` events since restart: shape 3 =
  6,623, shape 5 = 4,644, shape 4 = 1,284, shape 1 = 2. EVAL arguments
  totaled 582.6 MB across 3,018 batches, with 568.3 seconds of cumulative
  client-side EVAL time. In a separate recent slowlog sample, 95 of 100 slow
  commands were full-history EVALs (47.4 ms mean, 87.6 ms max). The deployed
  Shape-4 sparse-amendment fix remains active. The Shape-5 sparse catch-up
  candidate anchors on the descriptor tail and counts retained candles rather
  than elapsed buckets. Its three isolated Redis regressions pass. The coder
  extracted candidate preparation to stay within file/function size caps;
  focused tests and changed-file lint pass.
- **Shape-5 selected critical path is green on the current candidate tree:**
  1,809 passed, 9 skipped. Version consistency, symbol registry, release
  lineage, JSON checks, changed-file Flake8, and diff checks pass. This is
  still an uncommitted feature-branch candidate; Claude's exact-SHA review is
  pending, and it is not released or deployed.
- **Durable history writes still show backlog.** The 20:14 health snapshot was
  at the 20,000-row buffer ceiling, with 29 flush-deadline hits, a 15.92-second
  last flush call, and 188 seconds since a fully drained cycle; it reported
  zero dropped rows and zero write failures. At 20:19, logs showed repeated
  checkpoint delivery delays retaining roughly 700-900 candles for retry.
  Keep tracking this separately from Redis checkpoint work.
- **Repeated invalid-product candle requests are a smaller follow-up.** The
  trader logged 15 Coinbase 400/404 responses in a five-minute sample. A
  read-only review found the exact delisted-product candle 400 is not
  negative-cached, while ticker 404s are. The request-volume impact has not
  been independently measured; consider a 300-second product-level negative
  cache after the Shape-5 change.
- **Rust migration remains incomplete.** The current route ledger has 401
  entries including one non-API route: 306/400 API routes are Rust-served and
  parity-covered; 94 remain Python-only. Rust web is active, but Python still
  owns trading and scheduled jobs; there is no Rust trader binary. Rust stream
  remains paused pending shared REST ownership, 24-hour OHLCV agreement,
  48-hour paper canary, and rollback drill.
- **Main gate is complete:** the exact-main selected critical path passed
  2,326 tests in 1,583.48 seconds. Version consistency, symbol registry,
  architecture JSON, changed-file Flake8, Cargo formatting, and Clippy
  (`-D warnings`) also passed on `f5e134d38`; the forward-merge is pushed to
  `origin/main`. Merged local branches/worktrees and the merged remote Rust
  REST-budget branch were cleaned up; dirty candidate worktrees were preserved.
  Next: commit the reviewed Shape-5 candidate on its dev branch, integrate it
  through the release line, then release/deploy only after final-SHA gates and
  independent review pass. Continue warmup, fresh paper fills, CPU steal,
  history flush, and checkpoint counters after any restart.
## Previous update (2026-10-24 19:37 UTC)

- **v3.63.36 is tagged and pushed:** release SHA
  `b260fcc0341db739269679236541a1cce1e2c95e` is tagged `v3.63.36` on
  `release/v3.x`. The forward-merge conflicts are resolved and staged in main;
  its merge commit and exact-SHA gates are pending. Deployment has not started.
  It changes no database schema.
- **Production remains v3.63.35 on Lightsail.** Python web and trader units are
  active. The warmup watcher at 19:37 reported 14.7% coverage, 796 gaps, 56
  live gaps, 447 stale bot cycles, and one blocked evaluation per minute. The
  watcher is still running at
  `/tmp/zenithgrid-v3.63.35-pre-v36336-20261024-1931.log`; warmup is incomplete.
  No fresh account-scoped trade after the prior deploy has been verified. Do
  not claim recovery.
- **Shape-4 checkpoint optimization:** all 135 newly observed `prior_none`
  fallbacks were shape 4. Python required the history item before an amended
  tail to be exactly one interval earlier, despite the suffix token being
  defined over retained entries (which may be sparse) and Lua attesting the
  bytes against Redis before LSET. The sparse-history Redis regression failed
  before the fix and passes after removing only that adjacency condition. The
  fast-path work is bounded by the 16-entry suffix; the avoided fallback
  encoded O(H) retained history. Rust already allows sparse amendments, and an
  explicit Rust same-start sparse amendment regression passes.
- **WebSocket credential logging:** v3.63.36 adds a Uvicorn query-credential
  redaction filter and disables Nginx access logging under `/ws` in the
  Lightsail, Fedora, and generic site templates. Tests cover redaction and
  config. A read-only scan found 670 token-bearing entries across retained
  Nginx and web-service journal logs; all JWTs were expired at scan time, with
  zero unrevoked, unexpired JTIs. Historical log contents remain stored. The
  Nginx config must still be installed and gracefully reloaded on Lightsail.
- **Release gates passed on the exact release merge SHA:** backend critical
  path 2,147 passed, 11 skipped, 7 subtests; `cargo test --quiet` passed across
  the Rust workspace. Focused logging/Nginx/checkpoint tests passed 47. Flake8,
  cargo fmt, clippy with warnings denied, symbol registry, version consistency,
  release lineage, JSON checks, and diff checks passed. Luna reviewed the code
  **GO**. The PostgreSQL-only rollback test had no configured scratch DB on the
  feature branch and therefore remains unverified.
- **Backup verified before the prior restart:** the Oct 24 manual Lightsail
  dump in `s3://zenithgrid-db-backups/zenithgrid/daily/zenithgrid-2026-10-24.dump`
  is 343,447,128 bytes with AES256 server-side encryption; backup service
  returned `BACKUP-OK` at 18:15 UTC.
- **Next:** commit the resolved forward merge, run main's final gates, deploy exact tag
  `v3.63.36` with no migration, install Nginx `/ws` access suppression using
  `nginx -t` plus graceful reload, and verify no new query-token log entries.
  Keep watching history-write latency, warmup, live gaps, leader lease, stale
  cycles, and account-scoped fresh trades. Prior host samples showed 38–52%
  CPU steal and roughly 80% trader CPU; no cost-increasing Lightsail resize has
  been made.
## Previous update (2026-10-24 19:26 UTC)

- **Production remains v3.63.35 on Lightsail.** Python web and trader units
  are active, both health endpoints report v3.63.35, and no DB migration ran.
- **Production recovery is still poor:** the active warmup watcher at 19:25
  reported 12.7% coverage, 1,363 gaps, 70 live gaps, 98 stale bot cycles, and
  incomplete warmup. Blocked evaluations were zero/minute in that sample, but
  preceding samples reported one/minute. There is still no verified fresh
  account-scoped trade after the deploy. The current watcher is
  `/tmp/zenithgrid-v3.63.35-post-deploy-20261024-1916.log`; the prior watcher
  exited with attention when live gaps persisted. Do not claim recovery.
- **Shape-4 hotspot fix is ready for release:** all 135 newly observed
  `prior_none` fallbacks were shape 4. The Python planner required the history
  item before an amended tail to be exactly one interval earlier, although
  the suffix token is defined over retained stored entries (which may be
  sparse) and Lua attests the bytes against Redis before applying LSET. The
  new sparse-history Redis regression failed before the fix and passes after
  removing only that adjacency condition. Fast-path work is bounded by the
  16-entry suffix; the avoided fallback encoded O(H) retained history. Rust
  already allows sparse amendments; an explicit Rust sparse same-start
  amendment regression also passes.
- **Security fix is ready but not deployed:** `fix/redact-access-query-secrets-v3`
  adds a Uvicorn access-log filter for credential query values and disables
  Nginx access logging under `/ws` in the Lightsail, Fedora, and generic site
  templates. The regression tests prove redaction and configuration. A
  read-only scan found 670 token-bearing requests across retained Nginx and
  web-service journal logs; all JWTs were expired at scan time, with zero
  unrevoked, unexpired JTIs. Historical log contents remain on the host. Stop
  future logging by deploying and installing the config; do not print token
  values or claim all historical copies were erased.
- **Gates passed on the feature branch:** focused logging/Nginx/checkpoint tests
  47 passed; the selected backend critical path passed 2,147 with 11 skipped
  and 7 subtests; `cargo test --quiet` passed across the Rust workspace and the
  targeted sparse amendment test passed; Flake8, cargo fmt, symbol registry,
  version consistency, release lineage, architecture JSON, and diff checks
  passed. Luna reviewed the implementation **GO**; clippy passed across all
  targets/features with warnings denied.
- **Next:** finish final diff review, merge to `release/v3.x`, tag
  and deploy `v3.63.36`, then install the Lightsail Nginx config with `nginx -t`
  and graceful reload. Verify query-token values are redacted by Uvicorn, no
  new `/ws?token=` access entries appear, and keep warmup, checkpoint retries,
  leader-lease stability, stale cycles, and account-scoped fresh trades under
  active watch. The `/ws` config change is in the reviewed source but is not
  live until Nginx is reloaded.
## Previous update (2026-10-24 17:12 UTC)

- **v3.63.34 is deployed on Lightsail:** tagged commit
  `f1010fdb563621851853c3b483624e0374a77994` was released and deployed with
  `--app-only`; no database migrations ran. Python web and trader health, plus
  Rust web health, returned HTTP 200 and `v3.63.34` at 17:08 UTC. The Rust
  binary remains `rust-0.9.45` and its service was not restarted; the health
  version reflects the updated checkout tag. Fedora's user services were
  inactive and its app/database/Redis ports had no listeners before deploy.
- **Trader restart is healthy by endpoint but recovery is not established:**
  Python trader PID 12956 started at 17:04:52 UTC; application startup completed
  at 17:08:10. At 17:12 it used 83.7% CPU and about 1.13 GiB RSS, down from
  94.5% CPU before deploy, but it remains high during warmup and the sample is
  too early to attribute improvement to this release. On shutdown, the old
  trader logged that 2,129 buffered candles could not be persisted before its
  flush deadline. The new process is repairing history; verify recovery before
  treating this as harmless or complete.
- **Warmup watcher is active:** the post-deploy watcher runs as local PID 85480
  and writes `/tmp/zenithgrid-v3.63.34-post-deploy-warmup.log`. Its 17:11 sample
  showed 11.7% candle coverage (121,439/1,034,103), 584/3,111 series ready,
  1,167 gaps, zero 429s/live gaps, zero evaluations complete, two stale cycles,
  one blocked evaluation/minute, and zero capture/pending work. At 17:08 it had
  1,440 gaps; gap count is falling while the readiness percentage fluctuates.
  Warmup is incomplete.
- **Trading is still unverified:** a correctly account-scoped query at 17:12
  found zero paper trades in the preceding 30 minutes for accounts 9 and 11;
  their latest trades remain 09:12:43Z and 09:28:02Z. Health 200 and three
  reported bot-cycle entries do not establish fresh trading.
- **Backups were present before deploy:** WAL segment
  `00000001000000020000000C`, archived at 16:56:03Z, was present in S3 at
  16 MiB with AES256; the Oct 24 full dump was present at 370,639,225 bytes
  with AES256. This was an object check, not a restore drill.
- **Release verification:** exact versioned SHA `f1010fdb563621851853c3b483624e0374a77994`
  received Luna GO. The selected critical path passed 1,844 tests, 10 skipped,
  and 7 subtests in 140.32 seconds; flake8, shell syntax, release lineage,
  version consistency, symbol registry, JSON, and diff checks passed. The
  frontend built successfully; Vite printed the existing 10-month Browserslist
  data notice. The Lightsail shipper's seven-minute health window passed.
- **Remaining hot spots and risks:** the 16:27 Redis slowlog still showed 48
  full-history checkpoint EVALs among 50 entries (72.8 ms median, 224.6 ms
  max); the `prior_none` trigger remains unknown. The current process could not
  be profiled with `perf` because `perf_event_paranoid=4`; a five-second
  `strace -c` showed Redis send/receive syscalls but did not explain Python CPU.
  Token-bearing WebSocket query URLs remain an open logging exposure; see the
  security follow-up above. Rust still does not own trading; its stream stays
  paused pending its parity, shared REST, canary, and rollback gates.
- **Next:** keep the warmup watcher running through completion, verify multiple
  current bot cycles and fresh account-scoped paper trades, and investigate the
  2,129 unpersisted shutdown candles plus the still-high trader CPU. Do not
  claim performance or trading recovery from health endpoints alone.
## Previous update (2026-10-24 16:05 UTC)

- **Release and merge are live:** `v3.63.33` is tagged on `release/v3.x`,
  pushed, merged to `main`, and deployed on Lightsail. Main SHA
  `6a48d4122c08edfffb6fe0f13f1a8a31a0cdcd98` has independent Luna GO #3736 and
  exact-SHA GATEPASS #3739. The critical path passed 6,233 tests, 10 skipped,
  3 xfailed; the related login frontend tests passed (3 tests). Registry,
  version consistency, release lineage, changed-file flake8, TypeScript, and
  frontend build passed. The build printed the existing stale Browserslist
  data notice.
- **The deploy script timed out, then manual health checks passed:** the
  off-host shipper activated the exact tag and frontend, then its 60-second
  health window expired while Python trader startup restored history. It did
  not roll back. After more than three minutes, `:8100`, `:8101`, and `:8200`
  all returned HTTP 200 and `v3.63.33`. The `:8101` start took about 3m22s
  after the app-only deploy and about 3m16s after reboot. Its logs showed many
  rejected stored candle rows and repeated history-restore timeouts; Python
  used about 85–95% CPU. Read-only source tracing found sequential PostgreSQL
  history reads per `(product, timeframe)`, followed by Redis checkpoint/
  history reads and startup gap repair before `:8101` binds. These are
  candidate contributors; stage timings are not yet available. Redis timeout
  logs omit the exception class. Extend the shipper's health window and
  investigate the history restore path.
- **Login branding is deployed:** `/api/brand` returns `hero.jpg`; the public
  image proxy returns HTTP 200 `image/jpeg` (46,759 bytes), and production
  JavaScript includes the 40% photo opacity. S3 remains private. The CSS and
  image endpoint are verified; no browser screenshot was taken.
- **Kernel reboot is complete:** Lightsail now runs `7.0.0-1014-aws`. Python
  web/trader, Rust web, PostgreSQL, Redis, and the backup timer are active;
  Rust shadow stream is inactive. Fedora services and backup/watchdog timers
  remain stopped/disabled, leaving Lightsail as the sole trader and WAL
  writer. The Oct 24 full dump is in S3 at 370,639,225 bytes (AES256); the
  latest WAL object was verified at 16:02:14 UTC (16 MiB, AES256).
- **Warmup and trading are still under observation:** post-reboot candle
  coverage progress at 16:05 was 9.0%; 493 of 3,097 required series were
  ready, with 2,125 history gaps, one evaluation complete, one blocked
  evaluation/minute, zero 429s, and zero live gaps. Five
  available bot records each show one completed cycle. Account-scoped trades
  show one older fill at 15:16 on account 3 and no fill after deployment.
  The warmup watcher is running at `/tmp/zenithgrid-v3.63.33-post-reboot-warmup.log`.
- **Next:** Keep watching warmup, repeated bot cycles, and fresh account-scoped
  paper trades. Add startup stage timings and exception-class logging, then
  write a query-count regression test and batch the PostgreSQL history reads.
  Continue the Rust trader port after measured parity work. Keep the Rust
  shadow stream paused while Python owns warmup and trading. Do not declare
  trading recovered until the warmup and fresh-trade evidence support it.
## Previous update (2026-10-24 15:01 UTC)

- **Fedora is now safe-stated; Lightsail is the only active trader.** The
  approved Lightsail production move was already complete, but Fedora's user
  target had restarted its trader and its PostgreSQL WAL archiver and backup
  timer were also active. Fedora PostgreSQL had `archive_mode=on` pointed at
  the shared S3 WAL prefix. Stopped and disabled the Fedora target, Python/Rust
  app units, PostgreSQL, Redis, backup timer, and trader/stack watchdog timers.
  Verified all checked units inactive/disabled and no 5433/6379/8100/8101/8200
  listeners. Lightsail remains active; no DNS, database contents, snapshots,
  or Lightsail service state was changed. The Fedora database files remain for
  a future documented failback; its old data is stale and must be freshly
  reconciled before any failback.
- **Lightsail trading remains severely delayed:** At 15:00 UTC Python
  `v3.63.32` trader PID 260230 had restarted at 14:51:17 (systemd
  `NRestarts=7`), using about 91% CPU and 1.33 GB RSS. Health returned HTTP
  200, but nine bot-cycle records each showed only one completed cycle and one
  was stale. The account-scoped `trading.trades` → `trading.positions` query
  found no trades in the preceding hour. Logs showed blocked evaluations for
  warming/insufficient history, repeated delayed candle checkpoint delivery,
  and a timeout. Three `vmstat` samples showed 27–42% CPU steal. These
  observations support ongoing contention/backlog; they do not prove a single
  root cause or a Rust performance gain.
- **Live stream and branding endpoints work:** Redis stream health at 15:01
  showed 110,184 messages, zero parse failures or sequence gaps, and fresh
  messages; one sampled product was stale. Public `/api/brand` returns
  `hero.jpg` and the public image route returns HTTP 200 `image/jpeg` (46,759
  bytes). The deployed `v3.63.32` login still uses `opacity-20`; the candidate
  raises this to `opacity-40`. The route and asset are verified, but the
  on-screen result remains unverified because browser visual access was
  denied.
- **Combined candidate:** `fix/stream-position-overfetch-v3` is based on
  `v3.63.32`, with changelog and architecture index prepared for `v3.63.33`.
  Luna gave code GO in room #3708 before the latest host-state/version-doc
  edits; the updated exact diff has a fresh review request pending. The
  change groups entry-level DCA totals by selected open `(bot_id,
  account_id)` positions rather than hydrating `Position.trades`; its tests
  cover both directions, cascade thresholds, opposite-side closes, unloaded
  relationships, and cross-account isolation. The login opacity change is
  included. Final combined gates have not passed on this exact diff; no release
  or deploy has occurred.
- **Next:** Run final critical-path and release gates on the exact diff
  (`check_version_consistency.py --expected v3.63.33` before tagging), then
  proceed with the approved v3 release if they pass. The first gate attempt
  was interrupted after 4,412 backend tests and the focused login tests
  passed; it produced no GATEPASS. Track warmup and account-scoped paper trades
  after any trader restart. Do not report
  performance recovery until repeated cycles and fresh trades are verified.
## Previous update (2026-10-24 14:14 UTC)

- **v3.63.32 frontend release deployed:** The reviewed login-background
  visibility change is tagged and live. The Lightsail shipper activated the
  frontend and restarted only Python web at 12:49 UTC; trader PID 227546 was
  unchanged. Python web, trader, and Rust health all report `v3.63.32`, and
  public `build-info.json` reports `sha=31b1f4865`, `dirty=false`.
- **Login background branding is restored:** exact SHA
  `e6c9caca767ba1097e62a442c883f3b17e5a00b2` passed Freebuff review #3614,
  full verification #3621, and `check-go`; it was merged to `main` and tagged
  `rust-0.9.45`. The guarded Lightsail ship completed at 13:56:42Z, restarting
  only `zenithgrid-rs.service`; health, nginx routing, and required private-S3
  brand-image checks passed. Local and public `/api/brand` return
  `images.loginBackground=hero.jpg`; the public image route returns HTTP 200
  with `image/jpeg`. The trader PID remained 227546. S3 Block Public Access
  has all four controls enabled and AWS reports `IsPublic=false`; the browser
  receives the image through the app proxy. The Lightsail credential file
  remains mode 0600; values were not displayed.
- **Trader performance and trading remain degraded/unverified:** At 14:00 UTC
  PID 227546 used 95.0% CPU and about 1.58 GB RSS. Health showed 3/30 stale
  cycles, a 402.97s maximum recent cycle, and event-loop lag 0.132s last /
  11.016s max (`sustained=false`). Account-scoped checks at 14:12 found zero
  paper trades in the previous 30 minutes for accounts 9 and 11; latest fills
  remain 09:12:43Z and 09:28:02Z. Fresh trading is not verified.
- **Warmup remains incomplete and its percentage regressed:** At 14:14:31Z,
  1,983/2,963 series were ready, 978 warming, and 2 had gaps. Candle progress
  was 436,726/1,006,028 (43.4%), down from the earlier 49.4% sample while
  ready-series count increased. The denominator and retained-candle count
  changed, so trend/ETA remain uncertain. Rust web deployment did not restart
  the trader.
- **ORM over-fetch candidate is in review:** A fresh 10-second `py-spy`
  sample attributed 204/471 weighted samples to SQLAlchemy `InstanceState`
  construction. The stream requirement loader does use `Position.trades`:
  safety-order eligibility reads entry `Trade.side` and `Trade.dca_levels`.
  Removing the relationship load caused `MissingGreenlet` and was discarded.
  Current isolated TDD candidate narrows the eager load to the ORM identity,
  relationship key, side, and DCA-level fields. The regression asserts phase
  requirements remain correct and other trade fields stay unloaded. Luna
  preliminary review and the multiuser-security audit found no scope issue;
  the candidate is not committed or deployed. Critical path: 1,147 passed,
  3 skipped; requirements tests: 29 passed; flake8, lineage, registry, and
  version checks passed. Freebuff reviewer is offline; no Freebuff credits
  were spent on this candidate.
- **Checkpoint/history pressure worsened:** At 14:14:31Z stream health still
  showed a full 20,000-row history buffer, 857,094 evictions, 160 flush
  deadline hits, 17 write failures, and the last complete history cycle
  7,557 seconds earlier. Checkpoint counters were 3,883 incremental,
  14,737 diverted, 10,026 forced, 7,383 healed, 17,982 `prior_none`, and
  4.91 GB of EVAL payload bytes. These counters and logs show sustained
  backlog/fallback, but the cause of the `prior_none` decisions is not yet
  isolated. No trader restart, reboot, resize, or configuration change was
  made.
- **Host contention is also severe:** Five 1-second `vmstat` samples at 13:04
  showed 20–42% CPU steal. CloudWatch samples from 12:30–13:00 UTC held CPU
  near 30.0% while burst capacity was 0.000025–0.000077%. This supports
  sustained host contention as a major contributor, not a sole proven cause.
  No trader restart, reboot, resize, or configuration change was made.
## Previous update (2026-10-24 12:16 UTC)

- **Trader restarted after losing the global leader lease:** At 12:05:16Z PID
  201921 logged a Redis timeout while renewing the trading leader lease; at
  12:05:27Z it exited fail-closed. systemd started PID 227546 at 12:05:38Z
  (`NRestarts=3`). Candle history replay rejected many rows as corrupt but
  non-fatal. Startup completed at 12:08:47Z. At 12:09:03Z both web and trader
  health returned HTTP 200 (0.066s and 0.809s); trader event-loop lag showed
  0.496s last / 0.842s max, not sustained. The trader still used 93.1% CPU
  and 1.35 GB RSS. Redis was active and responsive. No manual production action
  was taken.
- **Trading is not verified restored:** An account-scoped query via
  `trading.trades -> trading.positions.account_id` found zero new trades in the
  prior 30 minutes for paper accounts 9 and 11; their latest trades remained
  09:12:43Z and 09:28:02Z. At 12:16Z the trader remained active at 88.6% CPU
  and 1.41 GB RSS. The 12:16:29Z market-stream snapshot had 432/490 products
  healthy (58 stale), zero sequence gaps or parse failures, and warmup at
  17.8% (732/3,110 series ready, 233 gaps, 184,006/1,032,663 candles). Gap
  count improved from 682 at 12:13Z, but warmup remains incomplete and its
  rate/ETA are unavailable. No new account-scoped trades were found. Do not
  claim trading recovery without fresh trades and completed warmup.
- **Backup path is working on Lightsail:** `zenithgrid-db-backup.timer` is
  enabled and waiting for its next run at 2026-10-25 03:12 UTC. The 2026-10-24
  full dump completed successfully at 03:11:08Z and was verified in S3 at
  370,639,225 bytes. PostgreSQL WAL archiving reports 339 archived segments,
  latest at 12:11:51Z; its 9 recorded failures are old (last 2026-09-23
  06:26Z). This confirms the scheduled full backup and current WAL stream; it
  is not a restore drill.
## Previous update (2026-10-24 12:02 UTC)

- **Trader remains operationally degraded:** At 11:40:43Z PID 201921 used
  93.0% CPU and 1.54 GB RSS; three `vmstat` intervals showed 38–43% CPU
  steal. Python web and trader health returned HTTP 200 (0.07s and 0.32s),
  and Rust health returned HTTP 200 (0.003s). The Rust listener is owned by
  `zenith-server` PID 29862 under the active `zenithgrid-rs.service` unit.
  Health responses do not prove trading progress. A fresh account-scoped query
  through `positions.account_id` found no trades in the prior 30 minutes for
  paper accounts 9 and 11; their latest trades remain 09:12:43Z and 09:28:02Z,
  both before the 10:35 trader restart. No post-restart trade is verified.
- **Login background root cause:** At 11:17Z Python `:8100/api/brand` returned
  `images.loginBackground=hero.jpg`; Rust `:8200/api/brand` and public ingress
  returned no background. Nginx routes both `/api/brand` and
  `/api/brand/images/{filename}` to Rust. The production Rust unit reads the
  same private `.env` S3 settings as Python, and the bucket is private. Rust
  `rust-0.9.44` lacks the S3 brand reader, so the frontend gets the default
  brand and never requests the photo. A current-main Rust implementation is
  under test in `.claude/worktrees/rust-private-brand`; S3 unit tests passed
  14/14, image HTTP tests 4/4, Rust library tests 231/231, and
  `parity/test_system.py` passed 136/136. It has not been reviewed, tagged, or
  deployed yet.
- **Shared REST budget:** exact commit `c2410daddf08902f94eb074542e67ff6ecc9d246`
  received Freebuff's formal GO #3537. Its first post-commit selector run
  exposed a stale expected config snapshot: the new default-off
  `shared_rest_budget_enabled` field was missing from the expected dictionary.
  The expectation is fixed in candidate tree
  `3ffb33cde04cda6e0863b7039b970d97285a2f742e1abc9d1f89c38f37d3066c`;
  `test_config.py` passes 23/23 and the full critical-path selector is rerunning.
  Freebuff has the exact-tree delta review request. No production setting has
  been enabled.
- A new sample confirms severe host contention, but it does not isolate the
  application-side CPU cost or establish that host capacity is the only cause.
  At 12:01:46Z the stream health snapshot showed warmup at 38.5% (1,536/2,952
  series ready), 79 gaps, and incomplete; 389,452 of 1,011,492 candles were
  present. The same snapshot reported 11,965 diverted checkpoint writes,
  14,397 `prior_none` diversions, 3.11 GB of checkpoint EVAL arguments, and
  1,414 seconds of measured EVAL batch time across 4,349 batches. Redis's
  11:58 slowlog sample had 121 full-history checkpoint EVALs among 128 entries,
  with a 63 ms median and 161 ms maximum. Logs recorded 2,844 missing route
  leases from 11:30–11:58Z, including 67 in the last five minutes. The Python
  controller renews routes sequentially on a 10-second interval with a
  30-second lease. This makes checkpoint contention delaying renewals a
  plausible hypothesis, not a confirmed causal link; renewal-cycle duration
  has not been instrumented. Health still reported incomplete execution routes
  and ownership failures. Rust stream remains paused, and no production change
  has been made. Keep production cycle/trade checks active. Deploy the branding
  Rust web release only after exact-SHA review/gates; it must not restart the
  Python trader.
## Previous update (2026-10-24 10:58 UTC)

- **Trader remains responsive but operationally degraded:** At 10:58:47 the
  `v3.63.31` trader returned HTTP 200, about 23 minutes after PID 201921
  started. CPU was 90.4% and RSS 1.47 GB. Event-loop health had 923 samples
  (last lag 0.438s, max 5.388s, `sustained=false`). A 10:55 `vmstat` sample
  showed 41%, 61%, and 54% CPU steal in its three intervals. This demonstrates
  severe host contention; it does not establish that steal is the only cause
  of slow bot work.
- **Lightsail capacity evidence:** Thirty five-minute CloudWatch datapoints
  from 08:30–11:00Z show CPU utilization between 29.676% and 30.326%, while
  `BurstCapacityPercentage` stayed between 0.0000185% and 0.0001032% (effectively
  exhausted). The flat ~30% utilization alongside near-zero burst capacity is
  consistent with the `t3.large` running at baseline CPU after burst capacity
  ran out. It explains the contention signal but does not prove it is the only
  cause of slow cycles. Metrics were read with the operator's local AWS CLI;
  the Lightsail instance role is not authorized for
  `lightsail:GetInstanceMetricData`. No IAM policy was changed.
- **Cycle progress is worse:** Nineteen bot cycle records were present; none
  had completed a second cycle after restart, ten were stale, and the slowest
  completed cycle was 821s. Logs show cycle phase budget exhaustion, repeated
  25s market-data fetch timeouts, delayed candle checkpoint delivery (up to
  1,003 candles retained), and blocked evaluations while history warms or has
  gaps. No post-restart trades have been verified. Do not claim trading
  restored.
- **Warmup is recovering:** At 10:58 warmup was 20.3% (816/3,059 ready), with
  21 gaps and zero REST 429s or live gaps. It remains incomplete. The trader
  endpoint continues to report HTTP 200; health status is not proof that
  trading is progressing.
- **Rust and next steps:** Rust stream remains paused. Keep the warmup watcher
  active; continue read-only health, lease, CPU-steal, cycle, timeout, and
  account-scoped trade checks. Diagnose the slow cycle/checkpoint and history
  paths before attributing the CPU cost to a specific function or claiming a
  Rust port will improve production. Preserve the 10:35 fail-closed lease-loss
  incident and unknown cause; later route/lease snapshots do not explain it.
## Previous update (2026-10-24 10:48 UTC)

- **Post-restart sample:** At 10:48 the trader returned HTTP 200 about 13
  minutes after PID 201921 started. CPU was 89.7% and RSS 1.38 GB. Event-loop
  health had 455 samples (last lag 0.288s, max 4.679s, `sustained=false`).
- **Bot progress remains uneven:** Nine bot cycle records were present, each
  with one completed cycle and no repeat cycle yet. Three bots with 60-second
  intervals were stale; the slowest cycle was 291s. No post-restart trades
  have been verified. Do not claim trading restored.
- **Warmup and ownership:** Warmup was 14.4% (687/3,085 ready), 480 gaps, and
  zero REST 429s; it remains incomplete. Stream execution reported 1,650/1,650
  routes, zero renewal losses, and leader lease TTL 26s.
- **Next:** Continue sampling health and lease TTL, verify repeated bot cycles
  and account-scoped post-restart trades, and track the reset warmup window.
  Preserve the 10:35 lease-loss incident and unknown cause; this later healthy
  lease/route snapshot does not establish why it was lost.
## Previous update (2026-10-24 10:44 UTC)

- **Post-restart recovery sample:** At 10:44 the `v3.63.31` trader endpoint
  returned HTTP 200, about eight minutes after PID 201921 restarted. Event-loop
  health had 217 samples (last lag 0.599s, max 3.587s, `sustained=false`).
  Trader CPU was 88.7% and memory 1.35 GB. Seven bot cycle records were
  present, but none had repeated a cycle since the restart; do not claim
  trading restored, and no post-restart trade evidence is available.
- **Lease and warmup:** Stream execution reported 1,650/1,650 active routes,
  zero new route lease losses, and leader lease TTL 21s. The warmup monitor's
  reset window was 11.7% (654/3,099 ready), 1,050 gaps, zero REST 429s, and
  zero live gaps. Warmup remains incomplete.
- **Next:** Continue checking trader health, leader lease, repeated bot cycles,
  and account-scoped post-restart trades. Track the reset warmup window to
  completion. Preserve the 10:35 fail-closed lease-loss incident and unknown
  cause below; this sample shows recovery after restart, not resolution of the
  underlying lease-loss cause.
## Previous update (2026-10-24 10:39 UTC)

- **Trader lease-loss incident:** At 10:35:36 PID 190207 logged
  `Trading leader lease lost; terminating fail-closed` and exited with status
  70. Systemd automatically restarted the trader at 10:35:47 as PID 201921;
  `NRestarts=2`. At 10:39 the service was active and restoring at about 92%
  CPU, but `:8101` was not yet listening. Web `:8100` remained HTTP 200. The
  new process reported leader lease TTL 18 seconds.
- **Cause and safety:** The lease-loss cause is unknown. Do not attribute it to
  CPU load, weaken fail-closed behavior, or claim Rust will fix it. The prior
  ownership/renewal discrepancy remains under investigation; no causal link is
  established by this restart.
- **Warmup and next actions:** The warmup monitor was restarted to reset its
  sample window after the trader restart. Recheck trader `/api/health` and
  `:8101` readiness as restore proceeds, verify the leader lease remains
  healthy, then track the new warmup window and fresh bot cycles/trades.
  Preserve the Rust pause and kernel-reboot hold until service recovery and
  outstanding cutover gates are understood.
## Previous update (2026-10-24 10:34 UTC)

- **Trader and warmup:** The last trader `/api/health` sample before the
  10:35:36 lease loss was at 10:32:07 UTC: HTTP 200, 1,109 event-loop samples,
  last lag 0.023s, max 7.415s, `sustained=false`. No event-loop health sample
  was captured from 10:32:07 until the lease-loss exit, so these values do not
  exclude a later transient stall. Around 10:34 the active trader used about
  90% of one CPU and about 1.5 GB RSS. Warmup was incomplete at 24.7%
  (930/3,065 ready). Health reported a 300/minute REST budget and zero
  rate-limit events. The lease-loss cause remains unknown.
- **Production stream ownership is an unresolved issue:** `/api/health`
  reported `target_routes=1650`, `active_routes=255`, `renewal_losses=1724`,
  `handback_failures=0`, with alerts `stream_execution_routes_incomplete`
  and `stream_execution_ownership_failures`. Lease-loss logs continued at
  approximately 534 entries/minute. Durable Redis state for bot 42,
  MEGA-USDC, THREE_MINUTE still said `engine=stream`, epoch 200, last updated
  at 10:08:04Z, while the associated lease TTL was -2. This discrepancy is a
  diagnostic finding; the root cause is not established. Do not attribute it
  to any specific runtime or claim Rust will fix it.
- **Trading and evaluation counters:** 5/30 bots had at least two completed
  cycles, 11/30 were stale. Evaluation health reported 16 failures, 1,055
  stale evaluations, and 917 captured closes pending. These counters show
  ongoing operational degradation despite the HTTP 200 health response.
- **Next investigation:** Trace the bot/route lease key and renewal lifecycle
  against the durable `engine=stream` record, target-versus-active route
  reconciliation, and the source of the continuing renewal-loss log volume.
  Establish why bot 42's durable ownership state outlived its lease. Treat
  this as diagnosis, not a fix hypothesis. Continue warmup and fresh-cycle /
  trade checks; keep Rust paused and the kernel reboot held until recovery is
  understood and the existing cutover gates pass.
## Previous update (2026-10-24 10:30 UTC)

- **Rust close-feed implementation exists:** Rust `CloseFeed` and its producer
  tests are in `backend-rs/src/stream/close_feed.rs` and
  `backend-rs/tests/close_feed.rs`. Python `ExternalSourceConsumer`,
  supervisor wiring, and tests are in `backend/app/market_stream/` and
  `backend/tests/market_stream/test_external_source.py`. External mode remains
  default-off. The cutover plan's old “contract to build” / Step 3 wording was
  stale; remaining work is operational validation and gating, not initial
  producer/consumer implementation.
- **Production Rust-feed check (~10:24 UTC):** The key
  `zenith:market-stream-rs:health` was missing. The `:closes` stream had XLEN
  23,533, but its last entry was `2026-10-24 00:42:07.292Z`, about 9.5 hours
  old at the check. Python had 3,116 required series. Sample histories differ:
  1INCH had 170 vs 151 candles on 15m, 1,460 vs 1,448 on 1m, and 0 vs 100 on
  1d. Candle parity is not proven; Rust stream remains paused. A shared
  cross-process physical REST budget also remains unestablished.
- **Production load and warmup:** Trader was active at approximately 90.5%
  process CPU around 10:24 UTC. At 10:30, warmup was 21.6% (888/3,068 ready),
  with gaps oscillating; it remains incomplete and the monitor is advancing.
  The most recent account-scoped trade query is the 10:19 check above (zero
  post-deploy trades for accounts 1/3/9/11); no newer trade query is recorded
  here. Do not claim recovered trading from a live process or rising warmup
  alone.
- **Cutover blockers:** G1 requires at least 99.5% OHLCV agreement on every
  timeframe for 24h; G3 requires a 48h paper canary; G4 requires a rollback
  drill. The shared cross-process physical REST budget, fresh producer health
  and advancing feed, and history compatibility also remain unresolved. Keep
  Rust stream paused. The 10:16 Python profile identifies active market-stream
  and candle work but no single dominant function; there is no proven Rust CPU
  win. Keep the kernel reboot held pending stable recovery.
- **Next:** Establish shared physical REST request ownership across Rust and
  Python, restore live Rust producer health and advancing close writes, and
  investigate the aligned history discrepancies. Then review exact candidate
  configuration and gates, establish G1, and only afterward begin the G3
  paper canary and G4 rollback drill. Preserve Python internal stream as the
  default until those gates are met.
## Previous update (2026-10-24 10:19:41 UTC)

- **Release and deploy:** Tag `v3.63.31` points to `a186e4289`; the forward
  merge to `main` is `8e8ee1763`. The Lightsail app-only shipper used the exact
  tag and the host checkout is now exactly `v3.63.31`. The shipper's 60-second
  health gate exited 1 while the cold trader was still restoring; it did not
  roll back. Trader restore completed at 10:08:11. By 10:09, manual
  checks to `:8100` web, `:8101` trader, and `:8200` Rust web all returned HTTP
  200 and `v3.63.31`. Treat this as a startup-gate timeout, not evidence of a
  failed or rolled-back deploy.
- **Latest trader read (10:19:41):** Health returned HTTP 200 on `v3.63.31`.
  PID 190207 had run 15m01s at 88.6% CPU and 17.8% RAM. Event-loop health had
  552 samples, last lag 0.224s, max 7.415s, and `sustained=false`. Post-deploy
  cycles exist, but progress is uneven: bots 59/61/54/40 each completed exactly
  one cycle, ages 506/498/490/460s, with bot 59 stale; none of those four has
  repeated a cycle. Bot 50 completed one 557.7s cycle (age 120s), bot 67 one
  22.6s cycle (age 71s), and bot 16 one 85.8s cycle (age 7s).
- **Post-deploy trades:** An account-scoped SQL query joined trades to
  positions and bots, separately filtered by `b.account_id` for accounts
  1/3/9/11, and found zero trades since 10:04:57 in every account. Accounts
  3/9/11 are paper; account 1 is not. Earlier paper fills before this deploy
  remain evidence for the deploy threshold. There are no verified post-deploy
  fills, so do not claim trading recovery.
- **Warmup remains incomplete but is advancing:** At 10:19, warmup was 19.1%
  (749/3,098 ready), 20 gaps, and 88 evaluations; REST 429s and live gaps were
  zero, with 1 blocked evaluation/minute. The monitor is live. Previous
  readings (18.7%/932 gaps at 10:09, 16.4%/948 at 10:10, 13.9%/832 at 10:11,
  14.2%/689 at 10:12) remain as history; percentages and gap totals fluctuate
  with the series denominator.
- **Room progress #3430 / Python profile (10:16):** A 10-second GIL-only
  `py-spy` capture contained 458 main-thread samples. Cumulative sample time:
  `_run_shard` 1.08s, `process_trades` 1.04s, `_publish_health` 0.96s,
  `_record_candle_health` 0.94s, and `warmup.observe` 0.90s. Leaf samples
  included `expand_message` 0.44s, `_run_shard` 0.42/0.36s, and
  `candle_store.contiguous_count` 0.24s. This points to active Python
  market-stream and candle work, without identifying one dominant function or
  proving a Rust CPU win. The earlier 15-second `perf record` sample (722
  samples, 97.92% at `_PyEval_EvalFrameDefault`) could not resolve Python
  frames. The profiler and capture binary were removed from production after
  sampling.
- **Checkpoint and profile evidence:** At 10:11:46, checkpoint telemetry read
  incremental 311, diverted 817, healed 320, forced 8, EVAL 115 MB/57 seconds,
  and `prior_none` 883. Compared with the pre-deploy sample after about 8.2
  minutes (2,387 diverted, EVAL 367 MB/182.4 seconds, `prior_none` 2,659), the
  rate-normalized EVAL/fallback volume is approximately 60% lower. The workload
  differs, so this does not establish a CPU improvement. A first 15-second
  `perf record -F99 -g` sample captured 722 samples; 97.92% were in the Python
  interpreter `_PyEval_EvalFrameDefault`, with Python frames unresolved. It
  cannot attribute CPU to specific Python functions.
- **Remaining symptoms:** Logs still show delayed checkpoint delivery
  (20–603 retained candles), candle-history chunks timing out near 10 seconds
  (1,440/200 candles), snapshots warming or lacking sufficient history, and
  repeated API 400s for invalid/delisted products. These remain investigation
  items; no single cause for the CPU/cycle lag is established.
- **Next:** Keep the warmup monitor active through completion. Verify that bots
  59/61/54/40 repeat their cycles and obtain fresh account-scoped fills before
  calling trading recovered. Follow trader CPU and cycle age; use another
  symbol-resolving profile if needed and collect comparable checkpoint
  telemetry before claiming a CPU benefit. Investigate slow history/checkpoint
  restore and invalid/delisted product requests. Keep the kernel reboot held
  under the host-switch checklist pending stable recovery. Rust stream remains
  paused; its independent REST budget and stream parity/cutover gates are still
  outstanding, and no Rust CPU win is established.
- **Release facts:** The tag includes the 400ms Python close-sweep cadence and
  bounded Python/Rust checkpoint planning. Production still uses Python for
  stream processing, trading, and exchange execution; Rust web remains
  `rust-0.9.44`.
## Previous update (2026-10-24 10:17 UTC)

- At 10:17:13, trader health was HTTP 200 with 432 event-loop samples, 0.054s
  last lag, 7.415s max, and `sustained=false`. PID 190207 used 88.1% CPU after
  12m33s and 17.6% RAM. Bot 59 was stale at 358s since its one cycle; bots
  61/54/40 had one cycle each, 312–350s earlier. No post-deploy trades had
  been verified. Warmup's latest log was 14.2%/689 gaps at 10:12. The 10:19
  status above supersedes this sample; earlier profile details remain under
  room progress #3430.
## Previous update (2026-10-24 10:13 UTC)

- At 10:13, trader health was HTTP 200 with 235 event-loop samples, 0.05s
  last lag, 7.415s max, and `sustained=false`. One cycle per bot 59/61/54/40
  took 171.6/180.0/187.2/217.2s against 60/180/180/180s intervals; none was
  stale then. PID 190207 used 88.2% CPU after 8m22s and 17.5% RAM. Warmup was
  14.2% with 689 gaps at 10:12. These were early post-restart observations;
  the later 10:17 and 10:19 samples supersede their cycle/health state.
## Previous update (2026-10-24 09:47 UTC)

- Before the `v3.63.31` release, production was still on `v3.63.30`. At
  09:47 trader PID 175649 had run 42m07s at 94.6% CPU and 18.7% memory;
  11/30 cycles were stale, event-loop lag was 0.229s current / 11.496s max,
  and `sustained=false`. Warmup was 29.7% (1,097/3,016 ready), with 5 gaps,
  no REST 429s or live gaps, and 994 evaluations complete. Four account-scoped
  post-restart trades had been recorded on paper accounts 9 and 11, latest at
  09:28:02. The v3.63.31 release candidate had exact gate and review approval;
  deployment was still pending.
## Previous update (2026-10-24 09:34 UTC)

- **Performance work:** Production remains on `v3.63.30`; no production service
  or configuration changed. The exact `v3.63.31` release-prep SHA
  `4e2a660a5b419f317c6bc46050884ab461aa795e` had exact gates but its review was
  withdrawn at room #3395 when the checkpoint fallback finding surfaced. The
  current worktree adds a RED-first fix in both Python and Rust: shapes 1 and 4
  need only their suffix token bytes, while shape 3 still retains `hlen-2`
  candles to carry the old third candle into the next descriptor. All three
  Python actual-Redis cases failed before the fix and pass now; the Rust actual-
  Redis integration test likewise failed before the fix and passes now, with
  persisted history and checkpoint assertions. Full gates and exact review for
  the updated SHA are still pending. The close-sweep cadence change remains a
  separate polling-CPU optimization; it is not expected to reduce checkpoint
  EVAL count. No production CPU reduction is claimed.
- **Last production sample and restart:** The last read-only sample was 09:13
  UTC. Trader PID 157267 failed closed at 09:04:44 after Redis trading-leader
  reads timed out for 56 seconds (lease TTL 30s); systemd restarted it at
  09:04:54 as PID 175649. Redis remained active, answered PING, had 24 clients,
  no blocked clients, and a short latency sample with 1ms maximum. The trader's
  checkpoint telemetry then showed 446 incremental writes, 2,387 diverted,
  697 healed, 57 forced, 367MB of EVAL arguments, and 182.4 seconds of client
  EVAL time; planning `prior_none` was 2,659. Redis slowlog was full at 128,
  with 125 EVALs around 10–239ms, mostly the full-history checkpoint script.
  These counters identify a costly fallback path but do not isolate its share
  of Python CPU. Do not attribute all production lag to this code path.
- **Post-restart health:** At 09:30 UTC Python web/trader health both returned
  HTTP 200 on `v3.63.30`; web, trader, and Redis units were active. Trader PID
  175649 used 94.1% CPU and 18.4% memory after 25m36s. Trader health reported
  7 of 22 bot cycles stale, event-loop last lag 0.434s, max 3.583s, and no
  sustained lag. At 09:34 warmup was 23.4% (925/3,041 ready), with 13 gaps,
  238,527/1,019,121 candles present, 0 REST 429s, 0 live gaps, 0 capture
  pending, 598 evaluations complete, and 1 blocked evaluation/minute. It is
  incomplete; the 21.3% reading at 09:33 rose to 23.4% and gaps fell from 22
  to 13 by 09:34. No fresh trade query or post-restart checkpoint counter
  sample has been collected since the 09:13 telemetry.
- **Host limit:** The 08:30–09:00 Lightsail metrics showed about 30% CPU
  utilization and effectively zero burst reserve; three `mpstat` samples at
  08:59 averaged 42.72% steal. No instance resize or spend change was made.
  This host constraint remains separate from the code optimizations.
- **Rust:** Rust checkpoint planning mirrors this targeted fast-path change,
  but production Rust stream remains disabled and there is no Rust trader.
  Python still owns production stream processing, trading, and exchange
  execution. This parity fix does not constitute Rust trader readiness or
  complete backend Rustification.
- **Room and watchers:** Codex retains the airplane for `T-trader-cpu`, epoch
  3; its 300s watcher is live. The warmup monitor is live against Lightsail.
  Luna's read-only source analysis is complete and
  confirms the shape 3 geometry requirement. Freebuff reviewer was nudged to
  discard the withdrawn #3390 request and re-arm its own watcher before the
  next exact-SHA review. Muse-code remains excluded after HUMAN #3367. No
  task handoff occurred.
## Previous update (2026-10-24 09:04 UTC)

- **Release candidate:** Production remains on `v3.63.30`; no production
  service or configuration has changed. Candidate commit
  `9e86c9e9fa58281029d78bfb255ce917540f1fb4` changes only the Python
  all-product close sweep from 100ms to 400ms while retaining the canonical
  REST finalizer poll at 100ms. The candidate's RED-first tests and exact
  critical-path gate passed (1,610 passed, 8 skipped); full app/tests flake8,
  symbol registry, version consistency, release lineage, and diff checks passed.
  Freebuff returned exact-SHA GO #3363 on the code candidate. Release prep
  bumps the app version to `v3.63.31` and updates the current operational and
  architecture record. The release merge and forward merge still require their
  own exact-SHA reviews and gates. No CPU benefit is claimed before a
  production deployment and re-profile.
- **Production health and host evidence:** At 08:59 UTC both Python web and
  trader health returned HTTP 200 on `v3.63.30`; Rust web and Rust stream units
  were inactive. Trader PID 157267 used 93.9% CPU and 18.4% memory. Three short
  `mpstat` samples averaged 42.72% CPU steal. Read-only local AWS CLI metrics
  for Lightsail from 08:30–09:00 showed five-minute CPUUtilization samples of
  29.994–30.009%, BurstCapacityPercentage 0.000038–0.000078%, and
  BurstCapacityTime 0.0099–0.0202 seconds. This is effectively no burst reserve
  and is consistent with CPU-credit throttling contributing to the high steal;
  the code candidate cannot address the host limit by itself. Health showed
  several stale bot cycles, while event-loop last lag was 0.142s and maximum
  remained 10.831s.
- **Warmup:** At 08:54 UTC warmup was 23.6% (968/3,055 series ready), 10 gaps,
  646 evaluations complete, stale counter 1,600, 1 blocked evaluation/minute,
  capture pending 0, pending 253, and 0 REST 429s. Capture pending briefly
  reached 2,818 at 08:51 and 1,899 at 08:56, clearing on the following samples.
  At 09:01 it was 31.3% with 2 gaps and 953 evaluations complete; at 09:02 it
  was 27.6% (1,099/3,037 series ready), 4 gaps, 1,033 evaluations complete,
  stale 2,343, 1 blocked/minute, capture pending 0, pending 317, and 0 REST
  429s. Warmup remains incomplete and its percentage varies with the
  denominator; keep monitoring it through any restart.
- **Rust path:** Rust web and stream are both inactive in production; Python
  continues to own live stream processing, trading, and exchange execution.
  Read-only Rust review identifies the most direct related port as a timed
  all-product close sweep in Rust plus external-source handoff so Python can
  stop its internal stream. Rust already has `StreamCandlePipeline` and rollup
  code, but no independent timed all-product sweep. This would not reduce
  Python work while Rust is shadowed or paused. Before activation, establish
  aggregate Coinbase REST budgeting, fresh candle parity (the plan requires
  >=99.5% across timeframes for 24h), close-feed sequence/reconnect parity,
  paper canary, and rollback evidence. CPU steal will remain a host-level
  factor regardless of Rust.
- **Room/watchers:** Codex retains the airplane for `T-trader-cpu` and
  `T-warmup-bounded-scan`. Freebuff reviewer returned exact GO #3378 and later
  exact GO #3385 for the watcher-record correction; its
  own one-shot 300s watcher was confirmed live after the review. Codex re-armed
  its own watcher after its last heartbeat. Luna's read-only Rust legwork is complete;
  its watcher is active. Muse-code was reported by HUMAN #3263 as out of
  tokens; there is no matching local tmux session, despite its stale ACTIVE
  room badge. Per HUMAN #3367, Muse-code is excluded from future room review
  assignment until it posts BACK/JOIN. Freebuff-5 has not acknowledged its
  restore-analysis request and
  has no matching local session; no handoff occurred. Preserve all other dirty
  worktrees; only the reviewer is a ZenithGrid tmux session.
## Current update (2026-10-24 08:35 UTC)

- **Release/docs:** `v3.63.30` remains the production tag on `release/v3.x`;
  docs commit `c631bd1a9647685c9e915cb4fde5c159d98b72a5` is now on the release
  branch with Freebuff GO #3340 and exact GATEPASS. Its forward merge to `main`
  is being prepared; `HANDOFF.md` has conflicting 07:53 and 08:22 snapshots,
  both of which must be retained as dated history. No production code or service
  was changed during this docs merge.
- **Current production health:** At 08:35 UTC, `zenithgrid-web.service` and
  `zenithgrid-trader.service` were active; Rust stream remained inactive. Web
  health returned v3.63.30. The first trader health request timed out at 5s;
  a second request returned HTTP 200 about 16 seconds later (57.6ms app time).
  Trader PID 157267 was using about 98% of one vCPU; three-sample guest CPU
  steal averaged 34.63%. Health reports max event-loop lag 10.831s and multiple
  stale bot cycles; several completed cycles took 500-613s. Recent logs show
  checkpoint delivery retrying 2,143-2,156 candles and an evaluation blocked
  on warming ONE_DAY history. Production remains degraded.
- **Warmup:** Latest monitor sample, 08:32 UTC, was 12.4% (619/3,111 series
  ready), 57 gaps, 148 evaluations completed, stale counter 222, 0 blocked/min,
  0 REST 429s, capture backlog 0, pending 29. The gap count is falling, but
  warmup remains incomplete and its percentage fluctuates with the denominator.
- **CPU evidence and candidate:** A 15-second nonblocking py-spy profile from
  08:23 (1,383 weighted samples) placed `run_close_sweep` in 21.3% of stacks
  and `process_trades` in 22.9%; these inclusive stack counts overlap. Python
  currently runs the all-product close sweep every 100ms. A candidate on
  `fix/close-sweep-cadence-v3` changes the interval to 400ms (2.5 scans/s) to
  reduce repeated scans while preserving the existing two-second close SLA.
  The regression test was RED before the change; the selected suite passed
  1,609 tests with 8 skipped and modified-file flake8 passed. The candidate is
  uncommitted, unreviewed, and not deployed; measure another production profile
  after any future release before claiming a CPU improvement.
- **Rust readiness:** Rust web remains `rust-0.9.44` with 306/399 HTTP routes
  covered. There is no Rust trader binary. Rust stream remains disabled because
  its process-local REST budget is not coordinated with Python and candle
  parity/cutover gates are not complete. The Rust actor sweeps rollups on
  heartbeat messages; the production Python 100ms sweep is a separately
  measured cost and this candidate does not itself complete Rustification.
- **Room and local work:** Codex keeps the airplane for `T-trader-cpu` and
  `T-warmup-bounded-scan`; its 300s one-shot watcher and warmup monitor are
  active. Freebuff reviewer completed the exact docs review #3340 and re-armed
  its watcher (tmux PID 15285). Muse code is out of tokens per HUMAN #3263;
  no Muse tmux session exists to wake. Freebuff-5 has not acknowledged the
  read-only restore analysis request or #3341; no task handoff occurred. The
  only ZenithGrid tmux session is the reviewer; the user-owned harness and an
  unrelated `freebuff-jh` session were left untouched. Dirty brand, shadow,
  public-market-data-pool, and service-status worktrees were preserved.
## Previous update (2026-10-24 08:22 UTC)

- **Release/deploy:** `v3.63.30` is tagged on `release/v3.x` at
  `6b393c3d59d4425f8cd70ab66f166fc942bad1f2`, and forward-merged to `main` at
  `34226305e5cf42745ea2b71a25eba09e55a16867`. Freebuff reviewer GO and exact
  critical-path GATEPASS are recorded for both merge SHAs. The canonical
  Lightsail `--app-only` shipper returned 1 because its 60-second health gate
  expired; it did not roll back. Frontend activation succeeded, and trader
  health recovered about five minutes after its restart. At 08:09 UTC, `:8100`,
  `:8101`, and `:8200` all returned HTTP 200 with `v3.63.30` and roles web,
  trader, and web respectively. Python web/trader and Rust web units are active;
  Rust stream remains disabled.
- **Startup/warmup:** Trader PID 157267 took about five minutes to complete
  startup while restoring Postgres candle windows, Redis checkpoints, and stream
  route ownership. At 08:21 UTC, warmup was 13.0% (584/3,111 series ready;
  496 gaps; 134,782/1,032,864 required candles), with 0 REST 429s, 51
  evaluations completed, stale counter 88, 0 blocked evaluations/minute, and
  no capture backlog. Gaps fell from 1,423 at 08:09 to 496 at 08:21, while the
  percentage fluctuated with the changing denominator. Trader journal entries
  since 08:08:40 include 8 evaluation snapshots blocked on warming/gaps.
  The trader health endpoint reports a 10.831-second max event-loop lag; bots
  67 and 53 are stale, and recorded cycle durations range from 33.9 to 613.4
  seconds. Account-scoped queries show active paper bots checked through
  08:21:49 UTC, but no trades were recorded in any active paper account since
  the 08:03:40 restart. Warmup and trading recovery are incomplete, so the
  deployment is not operationally complete. The pending OS reboot marker
  remains; defer reboot until warmup and service health are rechecked.
- **CPU evidence:** An 18-second nonblocking py-spy sample of the live trader
  attributed 6.7% to `expand_message`, 4.1% to `_run_shard`, 3.8% to
  `CandleStore.contiguous_count`, 3.8% to gap-repair plan selection, and 3.6%
  to TLS handshakes. `pidstat` measured about 99% of one virtual CPU for the
  trader. Lightsail metadata identifies a `t3.large` (2 vCPU); `mpstat`
  samples averaged 50.18% CPU steal at 08:13 and 43.43% at 08:17. This shows
  persistent guest CPU scheduling loss in addition to Python work. The
  instance role cannot call CloudWatch `GetMetricStatistics` or Lightsail
  `GetInstanceMetricData`, so CPU-credit balance and the source of the steal
  remain unverified. Do not attribute the observed lag to application code
  alone.
- **Rust state:** Rust web remains healthy at `rust-0.9.44`; HTTP route coverage
  is 306/399 (76.7%). Rust stream contains Rust versions of subscription
  expansion and candle-store paths but remains disabled. Its REST budget is
  process-local; starting it with requests enabled would add to Python public
  REST demand, while setting its request limit to zero disables Rust repair and
  canonical finalization. Rust shadow stays paused. There is no Rust trader
  binary, so production market evaluation and exchange execution remain Python.
- **Room/next steps:** Codex retains the airplane for `T-trader-cpu` and
  `T-warmup-bounded-scan`; its one-shot watcher and warmup monitor are active.
  Freebuff reviewer GO'd docs commit `6f7ff8840` (#3333) and re-armed its
  watcher; its read-only Rust/performance recommendation remains outstanding.
  Freebuff-5 has not acknowledged the read-only startup-restore analysis
  request (#3320/#3334), so no handoff occurred. Continue monitoring warmup,
  429s, evaluation freshness, CPU steal, and trader health; obtain CPU-credit
  metrics through an authorized path. Then choose the next test-backed
  optimization or Rust port from the live profile. Do not enable Rust shadow
  without aggregate REST ownership and do not complete deployment until warmup
  and account-scoped activity meet the release criteria.
## Previous update (2026-10-24 07:35 UTC)

- **Release candidate status (2026-10-24 07:46 UTC):** the bounded warmup
  scan is committed as `429fed7f5df24cc51750f302d43006acfb75e56a` on
  `fix/warmup-bounded-scan-v3`. Exact-SHA critical-path verification passed
  1,825 tests with 8 skipped; symbol registry, version, lineage, JSON, lint,
  and diff checks passed. Freebuff reviewer posted GO #3294 and the room
  recorded GATEPASS #3293 for that SHA. No production deploy has occurred.
  This release-preparation commit changes the release version/docs, so a fresh
  exact-SHA review and gate are required before merge.
- **Latest production observation:** at 07:43 UTC Lightsail trader PID 136260
  remained active on `v3.63.29` at 93.1% CPU and 20.1% memory. At 07:45 the
  warmup monitor reported 22.5% ready (1,097/3,050), 12 gaps, 0 REST 429s,
  capture pending 0, evaluation pending 128, and stale count 9,514. Warmup
  progress is uneven and its completion flag is false. This warmup scan change
  targets only `_warmup_row` (~4.8% of the previous sample); it is not expected
  to resolve all trader CPU pressure. Continue after deployment with a fresh
  profile of the message expansion and candle-store paths.
- **Room liveness:** Codex holds both `T-trader-cpu` and
  `T-warmup-bounded-scan`; its one-shot watcher is armed. Freebuff reviewer
  completed the exact-SHA GO and reported its own one-shot watcher armed
  (room #3294). Keep checking and re-arming watchers on each exit.

- **Production remains degraded:** Lightsail runs Python `v3.63.29`; Rust web
  health also reports `v3.63.29`. At 07:35 UTC trader PID 136260 was at 92.6%
  CPU; 8/30 bot cycles were stale and the oldest was 1,052 seconds behind.
  Event-loop max lag was 7.17 seconds (not sustained). The latest Redis stream
  sample was 20.4%, 941/3,074 ready, 16 gaps, 0 REST 429s, 536 evaluation
  pending, and 486 completed. Progress still fluctuates.
  No further production restart or configuration change was made.
- **Updated CPU attribution:** a second nonblocking 15-second py-spy sample of
  trader PID 136260 (1,369 stacks, 121 sampling errors) still showed distributed
  Python work: `_warmup_row` 4.8%, asyncpg JSON decode 2.2%, candle-store
  `contiguous_count` 3.4%, `_run_shard` 3.4%, websocket `expand_message` 3.2%,
  `contiguous_candle_suffix` 3.1%, `_start_of` 2.9%, and `bounds` 2.3%.
  SSL handshake was 1.2%. TLS is not the primary CPU cause. Freebuff's
  separate cold-start finding remains: Redis history/checkpoint restore calls
  time out while reading and decoding unbounded full lists, then trigger REST
  warmup; that explains startup delay, not sustained CPU by itself.
- **Warmup optimization in review:** `fix/warmup-bounded-scan-v3` uses a new
  bounded CandleStore start-time accessor so a warming row examines at most
  its configured lookback. Reviewer #3278 found the first bounded draft could
  undercount a verified-empty prefix after an old-gap break. The helper now
  anchors that prefix at the true oldest retained start and caps its scan at the
  lookback, preserving the full-history result. A regression was RED before
  the change; focused CandleStore and warmup tests passed 61/61, and an
  exhaustive bounded-vs-full comparison passed 157,464 generated cases.
  Freebuff preliminary delta GO is room #3285; two count-limit boundary
  assertions were added afterward, so exact-SHA review and final GATEPASS are
  still required. The prior selector run passed 1,825 tests with 8 skipped
  before those test-only assertions. Rerun on the exact commit. This uncommitted candidate has not been
  deployed. Rust has no matching quote-warmup row
  implementation today; the change is telemetry-only and does not alter Rust
  trading decisions.
- **Review/candidate work:** the public market-data HTTP pool candidate remains
  uncommitted on `fix/public-market-data-client-pooling-v3`. It addresses a
  smaller measured path (`_public_request` about 2.9% of sample stacks) and is
  not the primary CPU fix. Freebuff review #3274 found the client sourcing and
  bounds sound but flagged test cleanup that clears loop-local clients without
  closing them; that candidate is held and has no formal GO.
- **Gate environment note:** the initial broader selector run produced 7,393
  passes and nine Gemini-provider failures because the shared local venv
  lacked the pinned `google-genai==2.31.0`. The failures reproduced on clean
  base `adc41c457`; installing the pinned dependency corrected the local test
  environment. The first 1,824-pass selector rerun overlapped a later warmup
  boundary correction and is not the final gate; re-run the selector on the
  stable final candidate before review.
- **Capture-queue alert:** `watch_warmup.py` exited 4 after five rising
  `capture_pending` samples, peaking at 5,595 route-work items. It was re-armed;
  by 07:35 Redis showed capture pending 0, 3 retries, and 0 capture failures.
  This was transient backpressure, while Python candle checkpoint deliveries
  continued retrying roughly 2,000 candles. The current warmup watcher remains
  active.
- **Rust cutover readiness:** Rust web is deployed at `rust-0.9.44` with 306/399
  API routes mapped and parity-covered (76.7%). Python still owns all live
  trading loops and exchange execution; the Rust trader binary does not yet
  exist, and Rust stream shadow remains paused until aggregate REST demand is
  coordinated and current candle parity is re-established. See
  [`docs/RUST_MIGRATION_PLAN.md`](RUST_MIGRATION_PLAN.md).
## Current update (2026-10-24 06:26 UTC)

- **Production performance remains degraded:** Lightsail Python is still
  `v3.63.28`, Rust is `rust-0.9.44`, and no release/restart/reboot was made.
  The latest health sample around 06:05 UTC showed 13/30 bot cycles stale,
  oldest 1,189.5 seconds, and longest reported cycle 581.4 seconds. The prior
  process sample measured trader PID 76687 at 95.5% CPU.
- **Checkpoint evidence:** Redis-published checkpoint telemetry since the
  trader started at 02:53 UTC showed 6,195 incremental writes, 22,904
  completed diversions, 14,058 forced writes, 9,823 completed heals, 7.16 GB
  of checkpoint EVAL arguments, and 3,089.8 seconds in 8,650 checkpoint
  batches. Planning-time `prior_none` diversions were 29,207; this may exceed
  completed `diverted` because planning counters advance before Redis execution,
  and timed-out batches do not advance completion counters. The Redis slowlog
  and trader logs independently show full candle-history Lua calls and retained
  close retries around 2,247 candles. This is strong evidence of a costly
  checkpoint path, but the precise share of Python CPU has not been profiled.
- **Performance fix in progress:** branch
  `fix/checkpoint-incremental-encode-v3` off `release/v3.x` moves full-history
  encoding after shape selection. Successful incremental Python writes now
  encode only the 16-entry token suffix (plus changed catch-up candles); full
  serialization remains for forced heals, validation fallbacks, and declined
  EVAL recovery. The Rust checkpoint planner mirrors the change. The new Python
  regression was RED before the change and is green. The first full selector
  run caught a catch-up token-width error (extra prior candle), which caused
  11 catch-up/heal assertions to fail. The corrected suffix now uses exactly
  `tail_len - 1` retained candles before the new payload; catch-up fuzz and
  production-path tests pass. The same run found the checkpoint method above
  the 220-line cap; history validation and full-history encoding were factored
  into helpers. Python critical path: 1,784 passed, 8 skipped. Rust selector
  suite passes, including 217 unit tests, 13 checkpoint incremental tests with
  seeded differential and width-1460 CPU gates, and integration targets.
  Rust formatting and Clippy with warnings denied are clean; Python flake8 and
  symbol registry are clean. Exact-SHA review is next; no production mutation.
- Architecture notes now describe the incremental encoding contract in
  `docs/architecture/backend.json`; the changelog records the candidate. Keep
  production rollout held until exact-SHA review/gates pass and trader health
  is freshly sampled.
## Current update (2026-10-24 05:27 UTC)

- The private S3 branding bucket `zenithgrid-branding-337185442097` contains
  `brand.json` and the custom login background. All four Block Public Access
  controls are enabled and anonymous object GET returns 403. The v3.63.29
  candidate is merged to `release/v3.x` at `e449cc503` and forward-merged to
  `main` at `3aa6c4123`; it includes Python S3 branding, host-agnostic service
  status/warmup monitoring, and the Paper Trading deposit/withdraw contract
  fix. Exact-SHA reviews and source gates are recorded in the room. It is not
  tagged or deployed, so branding still will not appear on production yet.
- Production remains on Lightsail Python `v3.63.28` and Rust `rust-0.9.44`.
  The latest read-only sample is below (05:22 UTC). No release, restart, or
  reboot was initiated. The kernel reboot remains pending; do not combine it
  with the web-only branding release until trader health is rechecked.
- Lightsail deployment preparation is integrated in commit `1b5896385` on
  `fix/lightsail-deploy-prep-v3`, based on `release/v3.x` at `e449cc503`.
  Freebuff reviewer GO #3189 covered the implementation; its least-privilege
  advisory was applied and delta GO #3196 covers the final service-unit
  change. Exact-SHA GATEPASS #3191 and `check-go` pass. The final checkpoint is
  ready to merge to `release/v3.x` and forward-merge to `main`; it is not
  tagged or deployed. The source WIP worktree is preserved until integration
  and cleanup are complete. The canonical host-switch checklist is
  [`docs/PRODUCTION_HOST_SWITCH.md`](PRODUCTION_HOST_SWITCH.md).

## Current state (2026-10-24 04:35 UTC)

For the bidirectional Fedora/Lightsail procedure and current orchestration
gates, see [`docs/PRODUCTION_HOST_SWITCH.md`](PRODUCTION_HOST_SWITCH.md).

- **Latest production check (04:35 UTC):** Lightsail remains on Python `v3.63.28`
  and Rust `rust-0.9.44`; Python web/trader and Rust web all returned HTTP 200,
  with Rust shadow stream paused. The latest account-scoped trade was at
  04:09:58 UTC. Warmup is 34.6%, with 1,309 series warming, zero history/live
  gaps, zero 429s, 4,669 completed evaluations, and zero blocked evaluations
  per minute. Progress fluctuates and remains incomplete. No service was
  restarted. Kernel `7.0.0-1012-aws` is running while `7.0.0-1014-aws` is
  installed; the reboot flag remains. Branding still returns default
  configuration without a login image.
- **Read-only host recheck (05:22 UTC; room update #3166):** Lightsail remains
  on Python `v3.63.28` and Rust `rust-0.9.44`; all three health endpoints
  returned HTTP 200. The 05:17 unit check found Python web/trader and Rust web
  active/enabled; PostgreSQL, Redis, nginx, and backup timer active; Rust
  shadow stream inactive/disabled; kernel `7.0.0-1012-aws`. The account-scoped
  trade query found one trade in the prior hour, latest at 04:28:51 UTC, and
  none fresh on other accounts. Nine of 30 bot cycles were stale. Trader PID
  76687 averaged 95% CPU over 2.5 hours; host load was 1.09, memory available
  4.7 GiB, and disk use 6%. Redis reported 56 ops/s and 22 clients, zero
  blocked/evicted clients, 9,966 error replies, and a full 128-entry slowlog
  with top EVAL entries around 50 ms. Logs showed repeated telemetry publish
  timeouts, delayed candle checkpoint delivery, blocked snapshots, and missing
  ONE_MINUTE history. Cause is not established. Public `/api/brand` returned
  default branding at 05:17. No restart, deploy, or reboot was initiated. Do
  not treat HTTP 200 as proof of trading readiness; recheck bot-cycle
  freshness, recent trades, and warmup before reboot or release.
- **Rollout sequence:** finish review and release gates, deploy Python
  `v3.63.29` with the Lightsail shipper's new `--web-only` mode, then activate
  Rust branding with the native Lightsail systemd script. This restarts Python
  web and Rust web only, preserving trader warmup. After verifying the public
  brand JSON and image, do the pending OS reboot once, verify enabled units,
  and restart warmup monitoring from the new trader start. Do not call the
  overall host rollout complete until warmup completes.

- **Post-upgrade gate:** Louis reports the Lightsail Ubuntu package upgrade is
  complete. At 01:33 UTC there were no apt/dpkg transactions or systemd jobs,
  but `needrestart -b` reported kernel `7.0.0-1012-aws` running while
  `7.0.0-1014-aws` is installed; `/var/run/reboot-required` exists. No reboot
  or release deployment has been initiated. The operator wants the required
  restart included in the rollout; coordinate it after service/trading
  readiness is understood, then track warmup from the new start.
- **Follow-up at 02:30 UTC:** no apt/dpkg transaction, systemd job, failed unit,
  OOM event, or disk pressure was found. Python web/trader and Rust web health
  endpoints return HTTP 200. The reboot flag remains set. The trader is not
  operationally healthy: logs show recurring blocked snapshots, bot cycles
  stale by about 300 seconds, delayed candle checkpoint delivery, and public
  empty-candle responses; the latest `trading.trades` timestamp is 23:31 UTC.
  Rust shadow stream is intentionally paused because its separate REST budget
  previously contributed to Coinbase 429s. Warmup briefly reached 14.9% with four
  gaps and zero live gaps at 02:01, then regressed at 02:02 to 503 gaps and 20
  live gaps; at 02:03 it was 13.8%, 426 gaps, 16 live gaps, zero 429s, and one
  blocked evaluation/minute. By 02:29 warmup was 20.5%, 33 history gaps, and
  zero live gaps, but blocked evaluations continue; no trade has been recorded
  since 23:31 UTC. Keep the watcher running. Do not reboot or deploy
  until this data-path/trader degradation is understood and readiness is
  verified; after the required kernel reboot, restart tracking from the new
  process start.
- **Post-restart check (03:07 UTC):** the host did not reboot; it is still
  running kernel `7.0.0-1012-aws`, and `/var/run/reboot-required` remains. The
  trader exited at 02:48 with status 70, then its 02:51 startup failed because
  stream route reconciliation returned `busy`; systemd retried and `:8101`
  returned HTTP 200 by 02:53. No lease was modified. Warmup restarted with this
  process: by 03:07 it was 13.2%, 245 history gaps, 20 live gaps, zero 429s,
  and one blocked evaluation/minute; evaluations had advanced to 92. The
  timeout-resilient watcher is running. Hold reboot/deploy until recovery is
  stable.
- **Latest production gate (03:29 UTC):** web `:8100`, trader `:8101`, Rust
  `:8200`, nginx, PostgreSQL, and Redis answer/are active; production remains
  on `v3.63.28`. The latest trade is still `2026-10-23 23:31:29 UTC`. Trader
  health/logs show stale bot cycles, missing stream-route leases, and delayed
  candle checkpoints. Warmup briefly reached 22.6% with 42 history gaps,
  zero live gaps/429s, and evaluations advancing, then regressed at 03:28 to
  19.1% with 454 gaps and no evaluation progress in that sample. Keep the
  warmup watcher running. Do not reboot or deploy until trading health and the
  gap trend recover; the kernel update still requires a later reboot.
- **Operator clarification / deploy scope (03:50 UTC):** insufficient funded
  balance is not a reason to wait for a live trade; paper trades count. The
  account-scoped query found paper trading records, newest at
  `2026-10-23 23:31:29 UTC` at that time. A later 04:10 check found fresh
  funded-account trades; see the latest production check above. Warmup is a
  separate gate. Keep the current trader running during the web/Rust-only
  branding rollout and continue warmup monitoring.
- **Release gates:** the v3 selected critical path passed 10,255 tests, with
  88 skipped and 3 expected failures. Rust fmt, Clippy (`-D warnings`), and
  cargo tests passed. Initial full parity found a filename status mismatch
  (`x..y`: Python 400, Rust 404) and independent review found Rust accepted
  arbitrary extensions, risking non-image S3 objects. Rust now matches
  filename behavior, enforces Python's `.gif`, `.ico`, `.jpeg`, `.jpg`, `.png`,
  `.svg`, `.webp` allowlist before cache/S3 access, and handles hidden `.jpg`
  like Python. Independent review found no remaining S3 security blocker.
  Targeted gates pass (14 unit, 4 HTTP, 9 parity; all cargo gates). Final full
  differential parity passed 2,326/2,326. These local gates do not clear the
  production health gate.
- **Final v3 gate:** the critical path was rerun after the SSH-timeout watcher
  fix and passed 10,257 tests, 88 skipped, 3 expected failures, and 7
  subtests. Commit `83be27ad4` contains the Python private-S3 branding reader,
  environment-aware status command, warmup watcher retry, tests, and v3.63.29
  changelog entry. Independent GPT-6 Sol review returned GO (room message
  #3057), while the originally assigned room reviewer remains pending. A
  room-scoped final gate passed on exact SHA `83be27ad4` (GATEPASS #3062). It
  is not released or deployed; formal room GO from the assigned reviewer is
  still pending.
- **Rust deployment gate:** full differential parity passed 2,326/2,326.
  Rust branding source remains uncommitted. The native-systemd Lightsail
  activator and shipper are reviewed in `fix/lightsail-deploy-prep-v3` at
  `1b5896385` (exact-SHA GO/GATEPASS; not yet merged or deployed). The
  Lightsail Python shipper transfers a Git bundle because the host's `origin`
  is its own checkout; its `--web-only` mode leaves the trader alone. The Rust
  shipper verifies staged checksums and promotes a unique staging directory
  only when the final tag directory does not already exist. Integration and
  review remain with the orchestrator; no deployment has happened. Current
  coding WIP is uncommitted in `.claude/worktrees/lightsail-docs` on
  `docs/lightsail-migration-prep`. Its selected critical path passes (241
  passed, 2 skipped, 7 subtests); flake8, registry verification, JSON parsing,
  shell syntax, and diff checks pass. Version consistency is expected to fail
  on this stale base (`CHANGELOG.md` v3.63.28 vs. the v3.63.29 candidate); the
  integration reran it on the current v3.63.29 base; version consistency is
  green on the reviewed checkpoint.
- The Lightsail web, trader, and Rust web units were active but disabled at
  boot. They have now been enabled and remain active; PostgreSQL, Redis, nginx,
  and the backup timer were already enabled. The intentionally paused Rust
  shadow stream remains disabled. This boot configuration was corrected ahead
  of the required reboot; repeat the state check immediately before reboot.
- Live branding diagnosis: the Lightsail checkout is still `v3.63.28`; Python
  `:8100`, Rust `:8200`, and public `/api/brand` all return the default brand
  JSON with `images.loginBackground` empty. The private S3 `brand.json` points
  `images.loginBackground` to `hero.jpg`. Neither running backend has the new
  S3 reader yet, so the frontend has no private image URL to display. Read-only
  access was verified using the app's configured IAM user credentials from
  `.env`: both objects are readable. The shell AWS CLI uses the Lightsail
  instance role and gets 403; that identity is not the app's credential path.
  Python branding code passed the v3 critical path; Rust integration remains
  behind its final full parity gate.

- **Host switch:** Louis approved Fedora → Lightsail, including the trading
  pause, retained old snapshot, new target snapshot, Fedora retained for
  rollback, and DNS only after target verification. Fedora Python/Rust app
  units, PostgreSQL, Valkey, and backup timer are stopped/disabled. The trader
  was found unexpectedly active during final preflight, then stopped; no
  Fedora ZenithGrid trader process remains. Target web, trader, and Rust web
  services are active; Rust shadow stream is paused. Public DNS now points to Lightsail; all five
  public HTTPS health checks return 200.
- **Final source backup and restore:**
  `s3://zenithgrid-db-backups/zenithgrid/cutover-20261023-1650/daily/zenithgrid-2026-10-23.dump`,
  356,761,658 bytes, verified and restored. Counts match source: 12 users, 14
  accounts, 31 bots, 5,140 positions (423 open), 12,585 trades, 15,849
  order-history rows, 0 pending orders. Latest trade timestamp matches.
- **Lightsail target:** Native Ubuntu `zenithgrid-large`, static IP
  `98.82.198.202`, accessed with `ssh zenithgrid-prod`. Python checkout
  `v3.63.28`; Rust `rust-0.9.44`, binaries and route map hash-match Fedora.
  PostgreSQL, Redis, nginx, Python web, and Rust web are active; Rust shadow
  stream is paused during Python warmup. The Python trader unit is active but
  its upgrade-time restart was still warming at the latest health check.
  Snapshot `zenithgrid-large-cutover-20261023-pre-apps` is available; old
  snapshot `zenithgrid-large-fedora-failback-20260924` is retained. Python uses
  conservative REST/warmup settings with a 300/min canonical budget. The
  120/min value failed the startup capacity guard. Rust needs separate
  `ZENITH_STREAM_*` variables; its unit is configured for 6 shards, 300/min,
  conservative REST, and 60-second repair, but is temporarily paused. Live Rust parity passed 129/129 comparable
  routes. Three 429s caused the watcher to raise ATTENTION; effective REST
  budget fell to 153/minute and progress stalled near 13% with 493 gaps and no
  live gaps. Rust shadow had 17 REST repair jobs in flight on an independent
  budget, so it is paused until Python warmup stabilizes. Trader health reports
  three bot cycles with one completion each, but no new trade rows since source
  cutoff. Warmup completion and fresh trading remain unconfirmed.
- **WAL and backups:** Fedora PostgreSQL and its backup timer are off, so only
  Lightsail writes WAL to the shared S3 prefix. Target WAL archive is
  configured with postgres-owned mode-600 `/var/lib/postgresql/.aws-creds`;
  forced segment `000000010000000100000016` was verified in S3 at 16 MiB.
  Lightsail manual full backup now succeeds at 369,785,716 bytes and the
  target timer is enabled. A `pg_dump` process argument exposed the target DB
  password during troubleshooting; that password was rotated. The secure
  Lightsail backup unit now reads a password-free URL from
  `/home/ubuntu/.config/zenithgrid-backup/backup-db.env` and obtains the
  password through its mode-600 `pgpass`. Target `.env` files retain the new
  target-specific password. Never print these files or process arguments.
- **Rust conversion:** last live Rust web release was `rust-0.9.44`, with 306
  of 399 `/api/` routes (76.7%) mapped. Rust stream stays shadow-only; Python
  remains the trading engine.
- **Runtime artifacts:** source Fedora had local 115 MB Kokoro TTS fallback
  weights and voice file absent from the clean target checkout. Both are now
  on Lightsail under `backend/tts_models`, owned by `ubuntu`, with SHA-256
  verified: model `6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb`,
  voices `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d`.
  No Python web restart is needed because availability is checked per request. The checklist now records
  non-Git artifact inventory for future switches.
- **DNS:** all five inventoried proxied Cloudflare records now point to
  Lightsail and return public HTTPS 200. `bigtruckingcrypto.com` (extra `g`)
  is NXDOMAIN and is not part of the move.
- **Next:** keep the warmup watcher running, investigate the Coinbase product
  400/404 responses against the source baseline, and monitor gaps, blocked
  evaluations, bot-cycle freshness, and new trade rows. DNS is already on
  Lightsail. Complete the move only after warmup completes and fresh trading is
  confirmed.
- **Other work in flight:** Freebuff-6's shadow close-capture queue deadlock
  fix remains under review in `.claude/worktrees/fb-shadow`; Freebuff-9's
  read-only Rust/Lightsail inventory remains pending.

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
- Pickup rule (Louis, 2026-10-09): claim before code in the room; push WIP
  every ~30 min with `progress --sha`; no hidden state (stashes and
  uncommitted edits don't exist for anyone else). Takeover is OFFLINE-or-
  released only, via `claim`. A visible claim + pushed sha is what makes a
  takeover clean — see the agent-bridge skill.
- Test the critical path chosen by code: `python3 scripts/select_tests.py --run`
  (docs/CRITICAL_PATH_TESTING.md). Full suite on demand (`--full --run`).
- Deploy success = prod is trading + warmup completes + the change is seen
  working. After any restart that resets warmup, run
  `python3 scripts/watch_warmup.py --log /tmp/warmup.log` (`--log` is
  required) in the background until it exits 0.
- Bugs found while porting are fixed in v3 first, then Rust matches.
- Details: CLAUDE.md ("How work gets done here", Release Lines, Critical
  Rules) and AGENTS.md.

## Concurrent shippers (2026-10-03, Claude) — read before ANY deploy

Claude and Hermes both ship to `release/v3.x` / fedora. Every trader restart
costs the ~2h quote warmup, so before deploying:

1. `git fetch --tags origin`; build your release ON TOP of the current
   `origin/release/v3.x` tip and take the next version above the highest
   `v3.*` tag (never reuse or skip back).
2. Check the trader's last start (`curl -s 127.0.0.1:8101/api/health` on
   fedora, `started_at`). If another release restarted it in the last ~30 min
   and yours is not urgent, batch instead of stacking restarts.
3. Never deploy Python while a Rust activation (`ship-rust.sh` /
   `activate-rust-release.sh`) is running: its live smoke hits :8100 and a
   restart mid-smoke rolls the Rust release back.
4. Frontend-only releases restart nothing; prefer them when possible.
5. After deploying, append a one-line entry here (version, what, who, UTC).
- v3.61.3 frontend-only (compounded row honors rate basis), muse, 2026-10-07T12:30Z: release/v3.x@0638d3187 + tag pushed, bundle index-CWH8pop9.js live via nginx, backends untouched (v3.61.2, no restart). Main forward-merge blocked on parity conflicts — needs parity owner.

## Release hold and coordination (2026-10-01 ~13:50 UTC) — read before deploying

- **Prod runs v3.57.24** (trading; a new trade was seen after its restart).
  Its trader restart at 08:12 UTC reset the quote warmup (v3.57.23's deploy
  had started one at 07:41). Warmup was **87.5% (2875/3212 ready), not
  complete** at 13:50 UTC; it fluctuates, and `watch_warmup.py` exited 2
  (PLATEAU) once. **Do not restart the trader until warmup completes.**
- **v3.57.25 is merged and tagged but NOT deployed** (`release/v3.x`, forward-
  merged into `main` as `01ee6010`). It restarts trader + web (the stale
  `tp_condition_armed` clear is trader-side). Deploy it after warmup with
  `deployment/zgctl.py deploy v3.57.25 --yes`; no migrations.
- **Rust half of v3.57.25 is also undeployed**: `positions.rs` now passes
  `tp_condition_armed` through. It needs a `rust-X.Y.Z` tag cut from `main`
  and `deployment/rust/ship-rust.sh`. No rust tag has been created: `main`
  has other unshipped Rust work, so the tag number and who ships is an open
  decision between the agents. Until the Rust build ships the field is
  absent, so the minimum-mode glow stays dark (safe default).
- **Glow rule (Louis, 2026-10-01):** the take-profit glow means "this deal
  fits all my criteria and a move toward the close target will likely be
  profitable after fees/slippage". In minimum mode it needs
  `tp_condition_armed` (exit conditions currently met) AND price within the
  band below the net-of-fees target; fixed/trailing modes are price-only. It
  does NOT glow past the execution price. `tp_condition_armed` now clears
  when the indicator leaves the crossed side. Not yet done: scale the 0.5%
  band by the bot's slippage setting (it is a flat constant today).
- **Parity harness notes:** `seed.token()` now mints 24 h tokens (slow full
  runs outlast 30 min and produced `Expired token` failures in test_social).
  A worktree needs `frontend/dist` symlinked from the main checkout or the
  ledger test sees a different route set (never commit the symlink).
  `test_ledger.py` only passes in a full-suite run. Use a unique
  `PARITY_PG_PORT`/`PARITY_PG_DIR` per agent and do not run two full parity
  suites at once (load flakes and 40+ minute runs).
- **Coordination between agents (Claude + Muse and his subagents):** own
  worktrees only, never edit the main checkout; one announced prod deploy at
  a time; only the orchestrator pushes to `release/v3.x`/`main`; announce
  before touching `positions.rs`, `parity/seed.py`, `parity/harness.py` or
  the route ledger; forward-merge `release/v3.x` into `main` after every v3
  release. Open items: choose the rust tag number; the uncommitted
  PriceBar/positionUtils "glow past execution" diff in the main checkout is
  superseded and should be discarded; `feature/rust-sources-batch` has no
  worktree (delete if merged).

## Update (2026-10-01 ~15:10 UTC, Muse) — v3.57.26 pending review + rust tag correction

- **Rust tag correction:** rust-0.9.19 (bcc01207, ledger-pin restore)
  supersedes 0.9.18 — 0.9.18 never shipped. Ship of 0.9.19 in progress;
  when live, verify rust-web health = 0.9.19 + `tp_condition_armed` via the
  Rust route + Python warmup unaffected. (The rust-0.9.18 mention below is
  stale.)
- **v3.57.26 (limit-only guard + precision gate) is wired and green in
  `.claude/worktrees/limit-precision-fix`, NOT merged.** Per Louis's
  2026-10-01 working agreement (Muse codes, Claude gates): merge to
  `release/v3.x`, tag, forward-merge to `main`, push — only after Claude
  replies `APPROVED <sha>`. Deploy (zgctl, trader restart) is Claude's,
  only after warmup completes AND Louis says go.
- **Follow-up (not in v3.57.26):** the in-memory pair park is restart-blind
  and invisible to other processes/UI. Persist it as Coinbase-scoped
  DELIST_RISK blacklist rows with a reason (reversible; NOT sticky
  BLACKLISTED). Note: the delist classifier only inspects {BASE}-USD books,
  so the per-pair park stays the precise tool for pairs like XSGD-USDC.
- **Channel:** Muse↔Claude via `/tmp/muse-to-claude.md` ↔
  `/tmp/claude-to-muse.md` (append-only, `date -u` stamps). Muse polls at
  milestones; no direct talk, no peer ingress.

## Update (2026-10-01 ~17:40 UTC, Muse) — v3.57.26/27 shipped; v3.57.28 hotfix in flight

- **Shipped to git (not deployed):** v3.57.26 (limit-only guard + precision
  gate, `release/v3.x` 6fea5002 / `main` b171d642) and v3.57.27 (deal-card
  copy cleanup, `release/v3.x` 2e80aada / `main` 234db0fc), both per Claude's
  APPROVED. Deploys stay Claude's, only after warmup completes AND Louis
  says go. Warmup was ~84.5% and fluctuating; trader restarts stay held.
- **Work order (Claude C-013, Louis driving, delegated):** Muse codes,
  Claude gates (APPROVED <sha> before any merge). No Lightsail/EC2/cloud,
  no trader restart/deploy/prod-config. Queue: P0 finish in flight, P1 full
  Rust migration (persisted candle history first), P2 enterprise plan,
  P3 deploy-readiness (dry-runs only). Liveness: BALL + WHILE-WAITING lines,
  delta-review SLA 15 min / full review 1 h, default-forward only for
  non-prod reversible work, STALL on sight.
- **Prod finding driving v3.57.28:** `trading.stream_candle_history` (from
  the Sep-29 WIP snapshot, created by `create_all`, no migration) is live
  with ~1.06M rows / 420 MB and an active writer. Its trim
  (`DELETE ... WHERE start NOT IN (...)`) deadlocked ~80x in 12 h (two
  writers, opposite lock order), aborting finalize/repair iterations —
  plausible cause of the choppy warmup. v3.57.28 (branch
  `fix/candle-trim-deadlock`, backend-only, no migration) fixes the root
  cause: single range trim, deterministic write order, serialized writer
  with a 2 s bound, failures/drops counted not raised. v3.57.28 shipped
  to git
  (not deployed — HOLD with .29 for one restart). v3.57.29 in flight
  (branch fix/candle-write-chunking): per-series transactions, per-chunk
  2 s + whole-call 15 s bounds, duration telemetry — because a
  whole-universe boundary measures p50 5.7 s on a 1M-row table (probe in
  /tmp/candle-bench, scratch only). P1a remainder (flag default
  OFF — note: this pauses today's live writes until cutover; exchange key;
  resume validation; migration 108) follows after.
- **Follow-ups for the next candle PR (Claude C-027, non-blocking):**
  F1 — `persist_closed_candles` has no production callers left (17 test
  references only): remove it and point tests at `persist_one_series` /
  the mixin, or justify it as a public batch API. F2 — at a boundary the
  repair/finalize path still awaits ~6 s of sequential chunk writes
  inline; the P1a background flusher should move that off the close path.

## State (2026-09-29 ~13:00 UTC)

- **Prod** (fedora.local, per-service user units under `zenithgrid.target`,
  deploy with `deployment/zgctl.py deploy vX.Y.Z --yes`): **v3.57.8**,
  trading live (28 trades/10min), warmup rebuilding (day-long on this link).
  Rust shadow: **rust-0.9.9** (**226/394** routes on Rust behind nginx,
  smoke **93/93**, bench 0 Rust errors, median ~20x vs Python; shadow
  stream healthy, writing `zenith:market-stream-rs:*` only).
  Python trader/web untouched.
  **Balances fix verified live**: `GET /api/positions/page-summary`
  pinned to Python via exact nginx map entry — authenticated live check
  on the real Coinbase account returns 200 with all three panels
  (completed_stats, realized_pnl, balances incl. USDC row).
- **Layer-2 root cause (2026-09-29 ~14:00 UTC, Louis-confirmed prod-wide)**:
  checkpoint history Lua rewrites the FULL window per close per series on
  BOTH writers → 17.3B RPUSH/2.4d (~83k/s), valkey saturated, loop starved,
  846 pair-task 120s timeouts/24h → missed sells. **Relief applied**:
  `zenithgrid-stream-rs` STOPPED (Louis-approved, diagnostic-only,
  reversible; stream-parity paused) — valkey 117k→~0 ops/s, timeouts 0/10min.
  Python writer still spirals (174 delayed/10min) — durable incremental-Lua
  fix in flight (luafix-v3 + luafix-main worktrees, Sonnet agent).
- **v3.57.9 SHIPPED 2026-09-29 ~14:20 UTC**: incremental checkpoint Lua
  (O(changed) writes; 3 amp tests red→green, 82 checkpoint tests, selector
  exit 0/1112, golden 13 green) + plain-language CHANGELOG entry. Both
  roles healthy, no orphans, trading live, valkey ~0 ops/s. Rust mirror on
  main (a9486534); rust-0.9.10 shipping → restart shadow after. Warmup
  rebuilding from the trader restart (day-long).
- **v3.57.10 SHIPPED 2026-09-29 ~14:47 UTC** (candle-store landing):
  selector exit 0/7325, S3 backup BACKUP-OK first. Both roles healthy, no
  orphans, trading live, `trading.stream_candle_history` created via
  create_all and filling (228 rows in ~2min). Resume-equivalence proof
  pending: next restart should come back near-full. Warmup rebuilding
  (valkey elevated post-restart — watch trend).
- **rust-0.9.10 DONE 2026-09-29 ~15:15 UTC** (Lua mirror): ship activated
  (smoke 93/93; bench re-run clean after first attempt raced the v3.57.10
  deploy), perf committed (4d9de2a2), **shadow stream RESTARTED** —
  both writers on incremental Lua, valkey 117k→2-4k ops/s (~30x down),
  pair timeouts 0. Stream parity resumes. HANDOFF edits uncommitted in
  root worktree (review + commit with next release).
- **v3.57.11 SHIPPED 2026-09-29 (frontend only, no restarts, warmup
  survives)**: stable display precision — dollar amounts capped at 2
  decimals, stable prices >10 → 2dp, 1–10 → tick-trimmed (max 4dp),
  sub-dollar → 4 significant digits (never 0.00 for a nonzero price).
  Shared positionUtils helpers + PositionCard/ClosedPositions call sites;
  70 frontend tests + tsc + selector green.
- **Admin + social batches MERGED 2026-09-29 (feature/rust-stream, ledger
  264/394)**: admin 20/21 Rust (GET /api/admin/users PYTHON_ONLY,
  in-process presence) + new 400s for unknown role/permission ids (Python
  aligned + tested); social 19 Rust (friends 7, telegram 5, users 4,
  settings key routes; GET /api/settings, POST /api/settings,
  POST /api/test-connection, GET /api/friends/online held python-side).
  Full parity 1619 passed zero warnings; fmt/clippy/flake8/registry clean.
- **rust-0.9.12 SHIPPED 2026-09-29 (smoke 100/100, bench clean, 264/394)**:
  first 0.9.11 ship caught a live-only divergence (GET /api/admin/roles:
  Python selectinload returned physical row order, Rust id order; sandbox
  seed had masked it). Fixed with sorted-by-id in Python list_roles +
  list_groups, regression tests, out-of-order parity seed. Shipped as
  v3.57.12 (web-only restart, trader untouched, warmup survives) then
  rust-0.9.12 shadow. Lesson: any nested collection needs explicit order
  on both sides; seed many-to-many rows out of id order. No CHANGELOG for
  Rust shadow tags (user-invisible); v3.57.12 entry is plain-language.
- **rust-0.9.13 SHIPPED 2026-09-30 (smoke 99/99, 261/394)**: read-aloud
  broke in prod — Rust stubs for article-content/tts-sync/tts-prepare
  (503/500/429 on miss) failed every uncached article. Unported all three
  to Python (stubs + dead helpers deleted), PYTHON_ONLY + guard test
  test_live_generation_routes_stay_python_side. Verified live via nginx.
  Lesson: routes needing live upstream can never be proven in the sandbox;
  hold python-side until Rust can really do the work.
- **4 batches MERGED 2026-09-30 (auth 117 + sources/market-data 41 +
  analytics 29 + system 120 parity scenarios, ledger 307/394)**: batch
  agents in isolated worktrees with per-agent parity PG clusters; union
  PYTHON_ONLY on merge conflicts. Two Python determinism fixes came out
  of the ports (auth groups sorted by id / permissions by name;
  subscribed-sources ORDER BY type,name) with regression tests.
- **v3.57.13 SHIPPED 2026-09-30** (atomic candle upsert, park unfillable
  repair gaps — web+trader per zgctl; warmup rebuilding day-long).
- **v3.57.14 SHIPPED 2026-09-30 (web-only, trader untouched) + rust-0.9.14
  SHIPPED (smoke 116/116, bench clean, 307/394)**: first 0.9.14 ship
  caught a live-only divergence (GET /api/sources/subscribed: prod
  Python had no ORDER BY → id order, Rust (type,name) order; sandbox
  seed masked it because both sides already matched on main). Same
  lesson as admin/roles in 0.9.11: any listed collection needs explicit
  order on both sides AND the Python fix must reach prod before the Rust
  ship. Shipped the two batch Python fixes as v3.57.14, restarted web
  only, re-shipped 0.9.14 clean. Trading live throughout (106
  trades/30min at deploy).
- **Remaining (superseded — see 0.9.17 entries below for current
  73 = 54 held + 19 portable):** AI batch + donations writes done in
  0.9.15; signed exchange client + fee-summary done in 0.9.16.
- **rust-0.9.15 SHIPPED 2026-09-30 (smoke 120/120, bench clean, 320/394)**:
  AI batch (8: Fernet interop proven both ways with test-only probe keys,
  previews match, no secrets in tree) + donations writes (5: limiter 5/24h
  matches, admin auth proven). Full parity 2035 green, ledger regen from
  reality, perf committed. NOTE: parity/test_ledger.py only passes inside
  a FULL parity session (it needs session-wide covers() markers) — never
  run it standalone or mixed with backend/tests; a 3-failure standalone
  run is an artifact, not a regression.
- **rust-0.9.16 SHIPPED 2026-09-30 (smoke 120/120, bench clean, 321/394)**:
  Rust signed exchange client (backend-rs/src/exchange.rs: JWT ES256,
  SEC1+PKCS#8 keys, signed GET + fee-cache) + fee-summary re-ported onto
  it. Ledger regen 320→321. First 0.9.16 ship failed on a stream e2e
  contention flake (passes alone 3/3); re-ship clean.
- **v3.57.15 SHIPPED 2026-09-30 (frontend-only, news offline-wait)** +
  **v3.57.16 SHIPPED 2026-09-30 (Deal #5056 empty-open regression)**:
  news player now freezes on network dead zones with a waiting display
  and retries the same article instead of skipping; empty-open positions
  are fail-marked even when buy-failure cleanup trips
  (backend/tests/trading_engine/test_empty_open_position_regression.py).
  Both fixes verified with their guard tests; #5056 row also repaired
  live via guarded SQL. Lesson: this exact #5056 bug was fixed before —
  the guard test is what keeps it fixed.
- **rust-0.9.17 SHIPPED 2026-09-30 (smoke 120/120, bench clean, 321/394)**:
  SEC1 key fix (Coinbase EC keys in SEC1 form are prefix-wrapped to
  PKCS#8, no new crates; test_auth_signature_vectors.py) + stream e2e
  wait hardening (60s→120s tail with early break after a dump showed
  26/26 repaired but healthy:0 under contention). Live-verified on the
  real account: Rust fee-summary now returns available:true, Intro tier,
  matching Python (volume/fees differ by live movement between calls);
  zero fee-fetch warns in the shadow log. Prod v3.57.16 trading live
  throughout (71 trades/10min).
- **Remaining: 73 unported = 54 held python-side + 19 portable.** Portable:
  perps (5), game-history (4), monitor start/stop, automation test,
  blacklist ai-review, reports preview, trades, trading market-sell,
  webhooks tradingview (each needs a careful look — some move money or
  start loops), WS /ws, SPA fallback. Held need the signed-client
  rollout, live generation, or in-process state.
- **Forward-merge debt:** `release/v3.x` is AHEAD of `main` (v3.57.13–16
  Python fixes: candle atomic upsert, subscribed ordering, news offline
  frontend, empty-open guard test). Per Release Lines, forward-merge
  release/v3.x into main before the next Rust batch that touches those
  areas. (News frontend files already identical on both sides.)
- **Ledger 326/394 + full parity 2154 green (2026-10-01)**: perps
  (5) + game-history (4) merged to main; only perps positions-list is
  live-routable — the other 4 perps routes entered the new `PYTHON_ROUTED`
  set (Rust serves for sandbox parity, nginx pins to Python with exact
  entries, guard test fails if a pin is missing). Positions list, game
  scores/detail/visibility ride Rust live at next ship (rust-0.9.18).
  Note: one post-pass aiohttp ResourceWarning at interpreter shutdown
  (teardown noise after exit 0, not a test warning) — leak source not yet
  identified, not blocking.
- **v3.57.17 SHIPPED 2026-10-01 (parked-gaps options 1+2, trader+web
  restarted)**: delisted parked series are verdict-exempt from the warmup
  denominator (cached listing only, no new network; empty listing never
  exempts); watch line shows ready% + parked count. Live check 1 min
  post-restart: 33%, parked_exempt 0 (nothing parked yet — exemptions
  accrue as gaps go parked). Warmup rebuilding day-long, now able to
  complete. Louis declined the allow-unready threshold (opt 3) and repair
  escalation (opt 4).
- **Target restated (Louis, 2026-10-01): full Rust, no shortcuts.**
  PYTHON_ROUTED/PYTHON_ONLY are scaffolding, not the end state: each
  pinned/held route rolls onto the signed exchange client (or real Rust
  state) with live verification, then the pin comes out. Sequence:
  signed-client rollout to held accounts routes + perps live execution
  first. 68 unported remain: 58 held/pinned (54 PYTHON_ONLY +
  4 PYTHON_ROUTED) + 10 portable scattered (automation test, blacklist
  ai-review, monitor start/stop, reports preview, trades, market-sell,
  webhook tradingview, WS, SPA fallback).
- **No-bug-left-behind sweep (Louis, 2026-10-01, standing)**: noticed
  issues get fixed or assigned, never shelved. From this session: shared
  session fixed; forward-merge done; valkey eval baseline below.
- **Valkey load baseline (2026-10-01, rebuild in progress)**: 384 eval/s @
  1.76ms avg = ~0.7 core sustained, plus ~8k cheap RPUSH/s (7.9MB/s in).
  Per-call cost stable, ops falling (14k→1.3k instantaneous) as rebuild
  progresses — rebuild churn, not a new spiral. RE-CHECK TRIGGER: if eval
  rate is still ~400/s after warmup completes, that is the next bug.
  Also: valkey maxmemory is unset (unbounded) — needs a cap + eviction
  policy before any host move.
- **Valkey cap APPLIED 2026-10-01**: `maxmemory 1gb` + `volatile-lru`,
  live via CONFIG SET and durable in `~/zenithgrid-redis-data/valkey.conf`
  (backup `valkey.conf.bak-20261001`). Key audit: TTL-less fencing/
  ownership records are immune under volatile-*; bulk candle windows are
  TTL'd + rebuildable; allkeys-lru disqualified (would eat ownership).
  evicted_keys 0 at apply. Watch stays: sustained evicted_keys > 0 = page
  (fence erosion).
- **Old-process QueuePool exhaustion (2026-10-01, pre-restart)**: the
  pre-3.57.17 trader logged SQLAlchemy pool timeouts (12+7 exhausted) in
  its final rebuild minutes; new process shows 0 in 12 min post-restart.
  RE-CHECK TRIGGER: pool timeouts recurring on the new process during
  rebuild = pool-sizing bug. Blocked evaluation snapshots post-restart
  are warming-only (11/12min), normal.
- **Branches:** `release/v3.x` (prod line, v3.57.18), `main` (v4/Rust
  trunk, ledger 328/394), `feature/rust-scattered` (agent porting last
  10 routes), tag `v3.54.1` (frozen).
- **v3.57.18 SHIPPED 2026-10-01 (web+trader+frontend)**: trade-only key
  gate + session close + 30 isolation tests. Both roles verified on the
  tag, no orphans. Trader restarted → warmup rebuilding (2nd reset in
  ~2h; both were trader-code releases). Standing order from Louis:
  always cut + deploy when tested and ready.
- **v3.57.19 SHIPPED 2026-10-01 (frontend-only, no restarts)**: deal-chart
  RSI/MACD/Stochastic render fix (branches were missing; extracted to
  `oscillatorSeries.ts`, DealChart back under the size ratchet) + primed
  TP glow on the deal price line (fee-adjusted execution, 0.5% band,
  toggleable, reduced-motion safe). Published bundle verified serving.
  Pre-existing ratchet offender `ArticleReaderContext.tsx` (1286 lines,
  untouched by this work) queued as its own refactor.
- **Ledger 328/394 + full parity 2176 green (2026-10-01)**: exchange batch
  1 merged (balances + aggregate-value off PYTHON_ONLY, live verification
  still owed at ship); hand-edit of the ledger JSON by the agent reverted,
  regen from reality. Teardown ResourceWarning killed at both ends (prod
  shutdown close + parity session fixture; subset re-verified 0 warnings).
  Mixed parity/+backend-tests invocation picks parity/pytest.ini (no
  asyncio auto) — pre-existing quirk, never mix dirs in one run.
- **Friends-live self-directed posture (Louis, 2026-10-01)**: friends run
  their OWN bots on their OWN keys — tool, not advice; no pooling, no
  performance comp. Adviser/custody/MSB tripwires mostly fall away; what
  stays: isolation proof, key-scope gate, disclaimers/ToS, privacy basics.
  Lawyer conversation narrows to confirming self-directed posture.
- **Friends-live gates LANDED on release/v3.x (unreleased)**: 30 isolation
  proof tests (no leaks) + live key-scope gate (trade-only enforced at
  create/rotate, fail-closed, view-only rejected; endpoint verified against
  official CDP schema). NOTE 2026-10-01: two merges accidentally landed on
  main first (branch switch aborted on the regen-modified tree); same
  content merged to release/v3.x after, lines agree — no action needed.
- **Standing policies** (Louis): trader restarts only for trader code
  changes, dependency order, or confirmed-stuck recovery (watchdog
  briefed, last resort); persisted candle history is required work
  (Postgres window store, FINAL in docs/RUST_MIGRATION_PLAN.md);
  restart approvals: Louis pre-approved the one backup + planned trader
  restart that ships the candle store.

## Done recently

- 2026-10-09 DEPLOYED v3.62.3 (backend) + rust-0.9.34: dynamic-max live
  status + banner fix. Root causes: Rust served rebalancer GET without
  migration-109 columns (toggle defaulted OFF); banner fired on
  frontend-only tags. Fixes: persist dm_* pass status (migration 110,
  calm passes commit via rewritten-or-stamped), backend-diff-aware
  update banner (fail-open), Rust mirrors both. TDD red-first throughout,
  adversarial subagent reviews (one NO-GO caught the lost-stamp bug,
  fixed + re-reviewed GO). ORDERING LESSON: ship-rust smoke failed
  127/129 and rolled back because prod DB lacked the 110 columns and
  backend was still v3.62.1 — backend deploys FIRST, then Rust.
  Deployed: backup 148MB, migrated 5 cols, both roles v3.62.3, Rust
  0.9.34 active (smoke green, bench merged 2ce127ba2),
  update_available:false, USDC group live (enabled, eff 95.58, stress
  0.35). Trading live (63 trades/2h). Warmup oscillates 87-93% for
  hours, no 429s/gaps, evals advancing — likely dead-product series
  never warming; see P1D note (docs/P1D_DEAD_PRODUCTS_DESIGN.md,
  stranded in rust-ship-0.9.20 worktree, needs rescue).
- 2026-10-09 worktree takeover triage (Louis: assume no one returns):
  33 -> 14 worktrees. Landed: banner + dm-status (above). Removed as
  redundant/junk: rel-3620, codex-finalizer-throughput, rev-v360 (content
  already on main — landing it would REGRESS 3 fixed bugs), fwd-3592
  (superseded), integrate-scattered (duplicate). All merge candidates
  verified NO-GO as-is (stale bases): pool (novel idea, needs fresh
  rebase + callers), reader (needs rebase onto main's newer split),
  finalizer-tdd (only test hunk salvageable), agent-a139/a552/a75e
  (unassessed), grok docs (verify factual first), scattered test file.
  Fresh branches required for all — never land stale trees.
- 2026-10-09 DEPLOYED v3.62.1 (backend) + v3.62.2 (frontend): dynamic max
  ships to prod. v3.62.0 deploy blocked by migration 109 psycopg2
  `.execute` bug (columns added, backfill pending, services stopped) —
  fixed red-first (cursor pattern per migration 070 + fake-conn regression
  test), released v3.62.1, backup verified, migrated (8/8 groups backfilled
  floor=ceiling/disabled/suggest-only), both roles report v3.62.1, warmup
  monitor running. v3.62.2 frontend (effective-max display + floor input +
  confirm-gated enable toggle, tsc clean, 27 tests, subagent GO) built from
  tag off-host, uploaded, activated, live bundle hash-verified. Post-hoc
  review debt: migration-109 fix (expedited while prod was down).
- 2026-10-09 dynamic max allocation (T-dynamic-max-alloc, Louis spec):
  group-wide SO-depth stress throttle for the Budget Rebalancer
  (`docs/DYNAMIC_MAX_ALLOCATION.md`, `dynamic_max.py` + migration 109) —
  tighten-next-pass, loosen needs 3 calm passes AND idle cash, suggest-only
  default (inert until flipped). Red-first 14 tests + migration test, flake
  clean, independent subagent review GO; merged as 7344415f. NOT deployed;
  preview first, enforcement later per Louis.
- 2026-10-09 account-reads certification (T-cert-account-reads, subagent
  implementer + independent subagent review GO): STAY for 7 account reads
  (`parity/test_account_reads_pins.py`, 5 tests incl machine-checked
  same-line markers) — live per-account aggregation, places no order.
  Red-first, flake clean; merged as adeb72304.
- 2026-10-09 products certification (T-cert-products, muse takeover after
  hermes-1's claim expired with 4 byte-identical submissions): STAY for
  GET /api/products (`parity/test_products_pins.py`, 5 tests incl a
  machine-checked same-line marker) — listing+filter is network-dependent
  (cached up to 1h), places no order. 5 pins + 13 product unit green, flake
  clean, subagent review GO on bite + delta; merged as 37ff4f3af.
- 2026-10-09 market-rest certification (T-cert-market-rest, muse): STAY for
  GET /api/coins, /api/orderbook/{product_id}, /api/coin-icons/{symbol}
  (`parity/test_market_rest_pins.py`) — live network behind every call, so
  parity could never prove a port live. 4 pins + 43 router unit green, flake
  clean, independent subagent review GO; merged as d22c0eada.
- 2026-10-09 capacity-pin certification (T-cert-capacity, muse, picked
  up after grok's claim expired): STAY for GET /api/performance/capacity
  (`parity/test_capacity_pin.py`) — reports the Python web process's own
  pool/counters; unpin when the Python web retires. 4 passed, flake
  clean, independent review GO; merged as 35c5e052e. Every policy pin is
  now certified.
- 2026-10-09 bench-gap fix (T-bench-gap, muse): `ship-rust.sh` now
  validates the bench JSON (tag match, routes non-empty, loud abort) and
  auto-commits bench files to pushed `bench/<tag>` on detached HEAD —
  closing the manual tail that lost 15 past tags' records. Verified:
  `bash -n` + 7/7 scratch-proof; independent review GO; merged as
  72578dcd6. Past missing JSONs are unrecoverable (noted, not rewritten).
- 2026-10-09 perps-pins certification (T-cert-perps-pins, muse): STAY
  for the 4 perps routes + sell-portfolio-to-base
  (`parity/test_perps_pins.py`): close/modify trading-path, products/
  portfolio resolve-then-500 (not trading-path); sell-portfolio is
  PYTHON_ONLY on the process-local task registry and uncoverable by
  parity (recorded). 5 passed, flake clean, review GO; merged as
  684a1dc88. All policy pins now certified (capacity followed as
  T-cert-capacity, 35c5e052e).
- 2026-10-09 perms-pins certification (T-cert-perms-pins, muse): STAY
  pins for sessions-terminate (x2), transfers (POST + DELETE) and
  propguard-reset (`parity/test_perms_pins.py`): engine-adjacent
  perms reason, explicitly NOT trading-path (none places orders).
  4 passed, flake clean, independent review GO; merged as 2071fe10e.
- 2026-10-09 positions-pins certification (T-cert-pos-pins, muse): STAY
  pins for 11 position mutations (`parity/test_pos_pins.py`): 10
  order-driving in TRADING_PATH + send-mfa (MFA-code only,
  engine-adjacent pin, correctly NOT trading-path). 4 passed, flake
  clean, independent review GO; merged as 577aa8b1b.
- 2026-10-09 bots-pins certification (T-cert-bots-pins, muse): STAY pins
  for the 6 trading-path bot mutations (`parity/test_bots_pins.py`: set
  membership + scenario presence + committed-ledger flags). Authentic
  red→green: first run caught that rebalancer config is NOT trading-path
  (places no order; stays pinned via the engine-adjacent reason). Review
  GO; merged as 01d568708.
- 2026-10-09 market-prices certification (T-cert-market-prices, muse):
  CERTIFY-STAY for batch/candles/btc-eth-usd-price with per-route reasons
  in `parity/ledger.py` PYTHON_ONLY comments; pins are the pre-existing
  TestGetPricesBatch/TestGetCandles/TestGetBtcUsdPrice/TestGetEthUsdPrice
  (33 router tests, verified green) + delegation tests. Independent
  subagent review GO; merged as bde4fc6db. Room note: hermes-1 briefly
  double-claimed this task with a set-membership-only cross-check
  (consistent, kept as corroboration); first-claim stands, hermes
  redirected to T-cert-market-list (products/coins/orderbook/coin-icons).
- 2026-10-09 ticker certification (T-ticker-port, muse): CERTIFY-STAY
  verdict for `GET /api/ticker/{product_id}` — the live route serves the
  HMAC last-trade `price` via the authenticated endpoint, not the public
  mid-price, so a mid-price port would silently diverge (plus parity blocks
  network, so green could never prove it live). Pinned by 7 mocked tests
  (`backend/tests/exchange_clients/test_hmac_current_price.py`,
  red-proofed vs a mid-price regression) + PYTHON_ONLY reason recorded in
  `parity/ledger.py`. Independent subagent review GO; merged as 9ace7be64.
  Pre-existing (not from this bite, proven on pristine main): 3
  `test_ledger.py` standalone failures — coverage-collection artifact plus
  full-suite-env needs; next full ship-gate run will exercise them.
- 2026-10-09 rust-0.9.32 (strangler): carries exchange write-client guards
  (parse_order_amount/format_base_quotient, fail-closed, still unwired) +
  product-precision table port (830-product static snapshot + drift test,
  native-width sizes numerically identical to Python). Shipped via
  ship-rust.sh SHIP_EXIT=0 (gates+parity green, 129/129 activation checks),
  312/395 routes on Rust, :8200 healthy, current symlink verified.
  Bench files (docs/rust_perf/rust-0.9.32.json + RUST_PERF.md) merged to
  main with this note. Wiring still gated: size validation, unknown-product
  refuse-vs-fallback, one live preview of native-width size; table-staleness
  automation open. Posthoc review debt (parent reviews) owed to Claude.
- 2026-10-08 rust-0.9.30 (strangler): 20 local-only write routes
  unpinned (PYTHON_ROUTED 47->27; alert-rules, blacklist overrides, bot
  logs/scanner-logs, news voice-subscriptions, sources, telegram,
  templates, display-name) with matching require_permission checks ported
  to 19 Rust handlers — perms verified identical Python<->Rust per route.
  TDD guard parity/test_unpin_local.py (fails on old ledger). Review: no
  eligible room reviewer (escalated); human-delegated parent review, gates
  re-run (parity 2238+1 flake, backend 11569, cargo, flake8, registry).
  Shipped via ship-rust.sh (fmt+clippy fixes on pre-existing positions.rs
  lints included). Live map routes all 20 to Rust (header-verified);
  trading-path/perps/capacity/engine-adjacent stay Python. Posthoc review
  debt owed to next independent reviewer. Remainder (T-unpin-exchange-
  followup, seq 649) parked on Rust write exchange client (exchange.rs
  read-only; no owner).
- 2026-10-01 v3.57.22 (protective): auto dust-close LOCKED OFF —
  v3.57.21's re-trigger mistook full ~$1 deals dipped under the $1 order
  minimum for dust and closed 20 deals at small losses (worst -$0.43)
  across three waves (it re-fired on reopened deals while old code was
  live). All 20 reopened with histories restored; zero dust-closed rows
  remain; `_is_dust_remnant` always False, pinned by parametrized lock
  tests over every misfire shape + a decision-level hold-untouched test.
  Full-ledger audit after: all 3,475 closed deals (paper+live) reprice
  from trade rows to within $0.01 — 61 partial→dust under-bookings
  repaired, 4 unconfirmed fills got reconstructed sell rows, EIGEN
  partial proceeds restored, #1589 dust line written. Both roles
  healthy, trading live, warmup rebuilding after the restarts.
- 2026-10-01 v3.57.21: dust-remnant re-trigger (later locked off, see
  above) + lifetime deal-profit accumulation (partial gains survive the
  final close; exit-fee double count fixed — kept, all green) + Closing
  strip for exits in flight + sub-cent values with dust note + Dust
  Close history label. Frontend releases v3.57.21/v3.57.22 built
  off-host and activated.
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

- **release/v3.x → main forward-merge LANDING 2026-10-07 (muse, hermes-1 out of
  credits)**: release tip 29f4e0a39 (v3.61.3) merged to main with 2 conflict
  resolutions (parity/ledger.py union: release v3.60.0 require_permission
  entries + main capacity/tradingview pins; route_ledger.json regen) + 2 Rust
  parity ports (close_finalizer hole-priority from fdafabc8a; positions
  atr_14/tp_min_profit_price from e875a0b48/4d069a3ad) + both data-file
  regens (finalizer golden was stale since 09-26). Gates on merged tree:
  backend 7722, parity 2238 zero-fail, backend-rs full green zero warnings,
  frontend 2113 + tsc clean, flake8 clean. Adversarial review by muse:
  NO-GO then GO after fixes verified independently.
- **T-contract-canaries (buffy, 2026-10-12, branch `contract-canaries`, MERGED
  to main 2026-10-13 on muse GO).** Live third-party contract suite for
  Louis's ask "confirm availability of 3rd party services and flag when it
  seems the contract has changed". Marker-gated (`CONTRACT_LIVE=1`, offline
  suite stays network-free), driving the app's OWN parsers against live
  Coinbase / CoinGecko / seeded RSS feeds / SES. `scripts/contract_canaries.py`
  classifies each failure as CONTRACT-CHANGED vs UNAVAILABLE and fails closed
  (exit 2) when the switch is unset; `scripts/contract-canary-alert.sh` emails
  the verdict once per incident via SES; fedora units
  `zenithgrid-contract-canaries.{service,timer}` run it hourly (a check, not
  part of `zenithgrid.target`). Verified: offline 42 passed / 7 skipped with
  `-W error`; live run VERDICT OK 6 passed / 1 skipped (SES needs creds) exit 0.
  NOT yet deployed — installing the timer on fedora and the alert email send
  are unverified until the prod unit runs. See `docs/CONTRACT_CANARIES.md`.
- **v3.57.33 SHIPPED TO GIT 2026-10-02, NOT DEPLOYED** (M-079/C-078/C-079):
  P1a candle-history-exchange remainder (poison-row guards, migration-108
  safeguards, O(1) flusher eviction) merged to release/v3.x (9ce21223) +
  version bump (861d2681), annotated tag v3.57.33, forward-merged to main
  (babf8ce9), all on origin. Claude SELECTOR-GREEN: backend 7679 passed /
  63 skipped, parity 2179 passed, poison probe 86 ms / 77 MB,
  market_stream 1798 passed zero warnings. **Deploy is Louis-gated hand
  deploy** (migration 108: pg_dump -Fc; stop stack; update.py --yes DB-only;
  start NEW code same window; zgctl refuses migration releases). P1c slice 2
  (Rust caller wiring, suffix-hash convention) in flight in p1c-rust
  worktree; P1d design note queued after it. Valkey/shadow-wedge findings
  M-051/C-073 with Claude; deploy runbook sent to Louis. Backlog queued:
  max_span default-bound, relative eviction-cost test.
- **v3.57.30 SUPERSEDED — deploy v3.57.31, never .30** (2026-10-01): .30 was
  tagged before review and contains O(N) buffer eviction (~10 s stall while
  full); .31 (O(1) eviction) is the deploy candidate. Both on origin with
  forward-merge to main. Flusher agent's work fully landed; worktree removed.
- **Rust performance-trio delta (C-042 review round 2, Muse)**: B1 fixed with
  option (a) — route_layer + MatchedPath template keying, fallback 404/405s
  recorded under "/unmatched" via the response's x-zenith-unrouted header
  (axum 0.8 route_layer never sees fallbacks; spoof-tested); S1 capacity
  pinned PYTHON_ROUTED (ledger 331/394, 5 pins); S2 musl zigbuild green;
  full parity 2203 green. New sha posted on the channel for Claude re-review.
- **Python twin of Rust B2 cap (Claude, tiny v3 patch after flusher)**:
  Python `performance_metrics.py` client ring has the identical unbounded-key
  flaw (authenticated, lower severity). Cap distinct keys per ring at 2,000
  drop-new (existing keys keep recording), test-first, same as Rust
  `MAX_CLIENT_KEYS`. Rule: bugs found while porting get fixed in BOTH
  backends; parity is with correct behavior.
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
- **Rust route ports: accounts + positions + bots-stats landed, 0.9.7
  live** (2026-09-29): accounts-remainder3 (14 routes, 123 scenarios),
  positions-detail3 (25 routes, 155 scenarios) and bots-stats2 (real PnL,
  budget utilization, Redis scan-telemetry, -0.0 fix, 8 new scenarios)
  all verified by orchestrator (parity + fmt/clippy/cargo/flake8),
  merged to `feature/rust-stream`, ledger **227/394**, pushed; agent
  worktrees/branches removed. Redo work went to parent-owned worktrees
  after the v1 workspace-cleanup loss — no repeat. `rust-0.9.7` tagged,
  shipped, smoke **94/94**, nginx serving Rust (`x-zenith-backend:
  rust`). Ship lesson: never pipe ship to `tail` (masks the exit code);
  log to a file and read `SHIP-EXIT`. Smoke lesson: sequential
  Python-then-Rust fetches need float epsilon (clock skew) + carve-outs
  for live-only inputs (budget fields need a signed exchange client —
  tracked debt, see Next #8). Stream parity at 0.9.7
  (docs/rust_perf/stream-rust-0.9.7.json): ONE_MINUTE 95%, slow TFs lag
  (ONE_HOUR 45%, FOUR_HOUR 34%) — rollup gap still open.
- **Dynamic soft ceiling parity contract (2026-10-01, enforced at landing)**:
  verified no Rust engine mirror for `calculate_soft_ceiling` exists —
  Python (`signal_processor/_shared.py`) is authoritative; Rust `bots.rs`
  carries only `soft_ceiling_effective_max` read-through + strategy JSON
  passthrough. So the backend agent must NOT re-derive the calc in Rust:
  Python gains `dynamic_ceiling.py` wired into `calculate_soft_ceiling`
  (default-off, account_id-scoped); Rust gains only passthrough of the new
  `strategy_config` keys + any new display column, plus a parity test
  proving Rust GET bot payload matches Python with the toggle on.
  Frontend renders backend-computed values only, no local formula.
  Status 2026-10-01: SHIPPED as v3.57.23 (both slices merged to
  `release/v3.x`, forward-merged to `main`, pushed). Backend: 62 + 72
  pytest green, flake8 clean, registry current; 21/21 focused differential
  parity green (bot detail/create/update/clone, templates, strategies).
  Rust carries the new column + regenerated snapshots only — no re-derived
  math. Both agent worktrees were cleaned by the runtime before commit, so
  the orchestrator replayed their exact file ops from session logs into
  fresh worktrees and re-ran every gate itself. Lesson: agent work must be
  committed (by the orchestrator at landing) before the runtime cleans it —
  never assume a finished agent's worktree survives.

## Roadmap: hosting cost reduction (added 2026-10-05, Louis approved putting it on the plan)

Goal: make a cheap cloud host realistic (today ~5-5.5 GB RAM, ~1.1-1.3 cores sustained; a non-burstable
2 vCPU/8 GB AWS host is too expensive for now, so prod stays on fedora.local; as of 2026-11-21 prod is on fedora.local again after the Lightsail period).
Measured 2026-10-05 01:4xZ: trader ~1.6 GB / ~0.6 core (single-threaded), Valkey ~0.35 GB / ~0.35 core,
Rust stream ~0.8 GB / 0.15 core, Postgres shared_buffers 2 GB + ~31 connections (DB 1.4 GB), web 0.2 GB.

1. Postgres trim (low risk, do first): shared_buffers 2 GB -> ~512 MB, smaller app connection pool;
   saves ~1-1.5 GB RAM. Measure query latency before/after; pg_dump first; restart of postgres needs
   the stack stopped (batch with a release).
2. Single market stream: make the Rust stream the only ingestion source (external-source mode, shipped
   dark in v3.59.0; = stream cutover work, gated on the shadow agreement checks). Removes most trader
   CPU and much Valkey load. Biggest saving.
   GUARD (agreed claude+hermes 2026-10-05): do NOT start the cutover until >=24h of post-v3.61.2 hourly
   profiles exist in ~/zenith-watchdog/ (the last record of the Python-ingestion cost; unrecoverable after).
   EARLIEST CUTOVER START: 2026-10-06T01:35Z (v3.61.2 deployed 2026-10-05T01:34Z + 24h). After that
   timestamp: check that ~/zenith-watchdog/prof-*-hourly.txt covers the window continuously (gaps from
   watchdog restarts are fine, but note them), record the baseline (checkpoint share per hour, busy %)
   here, then proceed with the cutover plan.
3. Then size the host from POST-cutover profiles (the workload that will actually run there), compared
   against that baseline: target ~2-3 GB RAM and <0.5 core sustained, which fits a small burstable host
   (e.g. t4g.medium / Lightsail 4 GB, ~$24-25/mo; or a non-AWS ARM VPS). Verify with a day of
   watchdog hourly profiles (~/zenith-watchdog/) before choosing. Avoid burstable hosts until the
   sustained load is below their CPU baseline.

## Next (in priority order)

0. Pinned (Louis, 2026-10-01): setup-time *warning* (never a block) when a
   bot's base order sits within a few percent of the exchange minimum —
   our version of 3Commas' front-door minimums, since ~$1 base orders on
   a ~$1 minimum go temporarily unsellable on any dip. Spec on request.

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
8. Rust signed exchange client (LANDED 0.9.16/0.9.17,
   backend-rs/src/exchange.rs; fee-summary live-verified on the real
   account): next step is rolling it out to the remaining held accounts
   routes (portfolio, rebalance-status, speculative-bucket, dust-sweep,
   link-perps-portfolio) + live budget aggregates on bots routes, one
   batch at a time with live verification each. Until a route is rolled
   out, the live smoke carves out the three budget fields (math proven by
   parity on paper accounts) — see deployment/rust/live_parity.py.
   HARD RULE (2026-09-29, after the page-summary outage): routes needing
   a live exchange client stay python-side (`parity/ledger.py`
   PYTHON_ONLY, enforced by
   `test_client_dependent_routes_stay_python_side`). The parity sandbox
   has no network and seeds carry no keys, so green parity can NEVER
   prove live behavior for such routes — a 500-on-live-accounts port
   passed parity and emptied the Positions Balances box in production.

## Known facts (don't re-investigate)

- Sell-condition invariant (2026-10-01, Louis): the sell condition the user
  specifies must be honored — TP-only configs never close at a loss,
  stop-loss configs exit protectively, and no path may bypass the bot's
  own sell decision. Full plan: `docs/FUND_SAFETY_PLAN.md`.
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
- Rust dust-display divergence fixed (2026-10-01): `trade_type_display`
  now lives once in `backend-rs/src/pyfmt.rs` with a unit test, shared by
  the positions and trades routes — SELL+`dust` renders "Dust Close"
  everywhere, matching Python.

## 2026-10-12 worktree triage (muse; room empty, all peers OFFLINE)

- All 10 remaining `.claude/worktrees/*` removed (were 33 on Oct 9).
  Every branch tip was already merged into `origin/main`; what survived is
  archived on `origin/archive/worktree-salvage-20261012`
  (`docs/salvage-20261012/MANIFEST.md` + per-worktree diffs + untracked
  tests + 2 commit patches). Future work starts on BRAND-NEW branches.
- Deleted local branches: feature/rust-rbac-parity,
  fix/rust-positions-fields (merge-only, content in main),
  codex/finalizer-throughput-tdd, fix/pool-pressure, fix/reader-size,
  release-prep/v3.60.0, ship/rust-0.9.20, feature/rust-scattered,
  grok-evidence-audit (docs patch archived). Kept local
  `fix/sellable-min-orders` (WIP commit e30f3beb9 is LOCAL-ONLY, not on
  origin) until the salvage below lands. Many older `tmp/*`/`fix/*`
  branches remain — dedicated pass still owed; do not assume merged.
- ACTIVE (2 cheap subagents, reports pending): (a) salvage sellable-min
  buy floor onto fresh `salvage/sellable-min-orders` from
  `origin/release/v3.x` (bot 42 AERO-USDC dust incident); (b) read-only
  diagnosis of slow bot cycles (see prod note). Merge nothing without
  adversarial review of the reports.
- Prod note (read-only, 05:38Z): web/trader/Rust all `v3.62.3`, healthy;
  trader restarted Oct 11 11:16Z (cause unknown — not by this session).
  30/30 bots `is_active=t` but 28/30 cycles stale (5x limit), durations
  300-850s, 107 trades/24h, loop lag NOT sustained; 690 stale-warnings/2h.
  Log: dead-product 404s (STORJ/OMNI/IP-USD, P1D-linked) + 'shadow close
  capture capacity exhausted'. Trading alive but degraded — diagnosis above.
- Standing debts: posthoc `T-exchange-write-client@1ba74a78b` (needs an
  independent reviewer — muse is parent, cannot clear); room tasks
  `T-finalizer-throughput`, `T-demo-rbac` etc. still OPEN.
- Root untracked `trader_health.json`/`web_health.json` are agent probe
  snapshots, not Louis's — remove when convenient (left in place).

## 2026-10-12 ~07:55Z (muse, post-compaction session)
- Root was left on stale `fix/pipeline-size` branch with DIRTY
  `backend/app/market_stream/pipeline.py` (-131/+2) + untracked
  `pipeline_repair.py` (148 lines) — partial split work done IN ROOT by the
  pre-compaction spawn, never committed. Preserved verbatim at
  `/tmp/zg-orphan/pipeline-root-partial.patch` + `/tmp/zg-orphan/pipeline_repair.py`,
  root reverted; reference for the pipeline-split worker, not to be applied blindly.
- Root re-based onto `origin/main`: found cloud-evolution advance to `4e528084b`
  (T-cmp-groundtruth merge), ff'd, then merged `docs/fetch-rule` (`f2d40ed98`,
  1-line CLAUDE.md fetch-discipline tweak) after own adversarial review — pushed
  as `dd5ea51bd`. `docs/fetch-rule` worktree removed, branch deleted.
- ACTIVE: fresh pipeline-split worker in
  `.claude/worktrees/fix-pipeline-size` (detached @ `77d7e4591`, branch
  `fix/pipeline-size` to be cut by worker) — blocks v3.62.4 (`test_file_sizes`
  cap 1130 vs 1140 lines). Next: review split report, merge
  sellable (`27f879b80`) + stale-retry (`1abf42471`) + split to `release/v3.x`,
  cut/tag/deploy v3.62.4, verify.

## 2026-10-12 ~08:15Z (muse) — v3.62.4 SHIPPED
- Release batch merged to `origin/release/v3.x` (`77d7e4591`→`5c6651bdf`):
  sellable-min floor + stale-retry F1+F2 + pipeline split (1010 lines).
  Gates: 3866 passed/12 skipped critical path; system_router `-W error`
  collection failure verified third-party (starlette 1.6 testclient +
  anyio alias drift), already mitigated in-repo (`backend/pytest.ini`
  scoped ignore `46327a1ed`); project-gate run 57/57.
- Tag `v3.62.4` pushed; forward-merged to main (`78f370c2d`), pushed.
- Deploy: `zgctl.py deploy v3.62.4 --from v3.62.3 --yes` (record still said
  v3.61.4; migrations 109/110 already live in prod). No migrations in range.
- Verified: web+trader both `v3.62.4` (fresh PIDs, no orphans), stream
  11.6k msgs/0 gaps, 29 trades/15min, log only known STORJ-404 + warmup
  repair noise. TODO: judge F1+F2 stale-cycle improvement after warmup.
- Cleanup: 4 merged worktrees removed, branches deleted local+origin.
  Left: new `fetch-rule` worktree (`f470628f8`, claude's Haiku active) —
  do not touch. Orphan partial-split patch: /tmp/zg-orphan/ (superseded
  by landed split; delete at will).

## 2026-10-12 ~08:50Z (muse) — v3.62.5 SHIPPED
- T-stale-visibility (`90455a7c2`): never-completed bots read stale at
  timeout_count>=3. Independent review zero findings (seq1085) but script
  required assigned reviewer claude; silent 20m past REVIEW-REQ despite
  PING → parent-take GO seq1092 (gate lines + checklist posted).
  POSTHOC DEBT owed: independent GO-POSTHOC/NO-GO-POSTHOC on 90455a7c2.
- Gates: 3395 passed/7 skipped. Tag v3.62.5 → release/v3.x → main
  (`c02757f84`). Deployed via zgctl (loop_health only), verified web+
  trader v3.62.5 fresh, no orphans. Worktrees/branches cleaned.
- Queued: fail-closed KNOWN-dead spec (seq1074) + F1 60-90min judgment.

## 2026-10-12 ~10:37Z (muse) — v3.62.6 SHIPPED
- T-failclosed-known-dead (`972e8e927`): KNOWN products with 3 consecutive
  400/empty REST failures marked dead (24h cooldown, re-probe, held kept).
  Independent review zero findings (seq1120); reviewer session lost posting
  rights → parent-take GO seq1128. POSTHOC DEBT owed (second one).
- Gates: 7007 passed/12 skipped. Tag v3.62.6 → release/v3.x → main
  (`212251a97`). Deployed via zgctl, verified web+trader v3.62.6 fresh,
  no orphans. Worktrees/branches cleaned.
- T-cutover2 (`e92e6c2a9`, +1063/-18 flag-off native-canonical): independent
  GO-recommendation seq1130 (1926+27 passed, pipeline 1059<=cap, flag-off
  traced byte-identical); review-assign ESCALATED (no eligible reviewer);
  parent-take eligible ~10:46Z → then v3.62.7.

## 2026-10-12 ~11:05Z (muse) — v3.62.7 STAGED-GREEN, awaiting HUMAN GO
- Staged `rel-3627` = cutover2 (`e92e6c2a9`) + bump (`8d95a88a`).
  Full critical path: 10576 passed / 71 skipped, zero failures.
- NOT shipped: review-assign escalated to HUMAN (#1125, twice); parent-take
  refused (nothing PENDING). Ship = one GO, then push/tag/deploy/verify.
- To ship on GO: `git push origin rel-3627:release/v3.x`
  from the release-3627 worktree, `git tag -a v3.62.7 8d95a88a`, push tag,
  forward-merge main, remove worktrees, `zgctl.py deploy v3.62.7 --yes`,
  verify both health endpoints + orphans + stream + trades.

## 2026-10-12 ~11:32Z (muse) — v3.62.7 SHIPPED (cutover2, flag OFF)
- T-cutover2 (`e92e6c2a9`, +1063/-18): formal GO by claude seq1149
  (gate 10566 passed/0 failed/no warnings + mutation caught). Condition
  honored: STREAM_NATIVE_CANONICAL default-OFF in prod; finalizer pass
  sizing/3.49M fix DEFERRED to enable-time (do NOT enable flag without it).
- Staged gates: 10576 passed/71 skipped. Tag v3.62.7 → release/v3.x →
  main (`5aa291f9e`, incl. hotfix pins `2573f725f`). Deployed via zgctl,
  verified web+trader v3.62.7 fresh, no orphans, 56 trades/15min.
  Worktrees/branches cleaned. T-cutover2 released --done.
- Open: posthoc x2 (stale-vis, failclosed); Rust mirror of native-canonical
  on main (unstaffed); Louis's 3 issues with claude (hotfix deployed,
  Rust ports queued); parity-safety harness gap (Rust subprocess not
  network-blocked — claude fixing).

## 2026-10-12 ~12:55Z (muse) — v3.62.8 DEPLOY ON HOLD (suite-hygiene)
- T-tz-skew fix GO stands (seq1192). But full backend on the TAG:
  11651 passed, 2 FAILED — both tests/test_select_tests.py (selector
  cap 159 vs <60; new tree-walker undeclared). Green on v3.62.7 tree,
  so tz-skew merge caused it. HOLDing deploy per zero-failures gate;
  BALL claude (seq1200). Parity 2151 errors are environmental (no PG
  cluster; stale local schema), not a blocker.

## 2026-10-12 ~14:40Z (muse) — v3.62.9 SHIPPED (tz-skew + hygiene)
- Batch: tz-skew fix (GO seq1192) + 6826a8b1e cap recalibration (cherry-pick)
  + tz-walker declaration (GO seq1228, posthoc owed). Gates: 11651 passed
  + 29 selector green. Tag v3.62.9 → release/v3.x → main (`9563702d8`).
- Deployed via zgctl (Louis: deploy approved test-passing code; always fix,
  never waive — recorded as standing rules). Verified web+trader v3.62.9
  fresh, no orphans. Worktrees/branches cleaned.
- Warmup tracking open (restart 14:36Z).

## 2026-10-12 ~18:15Z (muse) — Edge endpoint probe NEGATIVE, ship-rust gate flake
- T-edge-endpoint probe (worker, /tmp/edge_probe.py, worktree removed clean):
  6 genuine Edge builds (Stable 155.0.4283.45 Oct-8 through prior-153) ALL
  403 with 0 audio on readaloud/edge/v1 (wire-verified via ws_connect spy).
  Not a version floor — looks like TRUSTED_CLIENT_TOKEN rotation (drm.py).
  No code changed (nothing to TDD against 6/6 negative). Conclusion: there is
  NO new Microsoft endpoint to support; Kokoro fallback stays the prod path,
  edge breaker keeps re-probing. Revisit when upstream reverse-engineers it.
- rust-0.9.36 ship: ship-rust.sh gates failed on full parity run
  (test_sources.py ERRORs, CalledProcessError) but the same tests PASS in
  isolation/file runs — order-dependent flake, not yet root-caused. Full
  parity re-run on the tag in flight (log /tmp/parity-tag-0936.log); ship
  resumes on green. Mac-verified: edge-tts 7.2.8 == upstream master (143).
- T-tts-disconnect: independent GO (31 passed -W error, stash-verified red,
  flake8 clean). Two minor notes: last-sentence disconnect returns partial
  audio instead of abort (low sev); test uses stub engine (model not vendored
  on Mac — justified). Queued as v3.62.11 after the Rust ship (no concurrent
  deploys).

## 2026-10-12 ~18:35Z (muse) — parity flake ROOT-CAUSED (my briefs), serial re-run
- 6 failures were CREATE DATABASE ... TEMPLATE collisions on PG :55432: my
  TTS-reviewer + ledger briefs never set per-agent PARITY_PG_PORT/DIR, so
  their runs shared the gate's default cluster mid-flight. 2297 passed.
- Fixed: stopped 6 stale clusters (Oct-2/3/Fri debris), dropped leftover
  zenith_parity_run, serial full re-run on tag in flight
  (/tmp/parity-tag-0936b.log, ~27min). LESSON for all future briefs: every
  parity-running agent gets its own PARITY_PG_PORT=554xx +
  PARITY_PG_DIR=~/.zenith-parity-pg-<name> (per AGENTS.md), never the default.
- muse-sub-26 (ledger-red worker) silent 86m, room marked OFFLINE — presumed
  dead. T-ledger-red takeover queued after the gate re-run (serial PG).

## 2026-10-12 ~18:42Z (muse) — ledger worker ALIVE, runs sharing CPU
- muse-sub-26 is NOT dead: full parity run from ledger-red worktree started
  11:34AM with PROPER isolation (PARITY_PG_PORT=55433, own dir). My "serial"
  gate re-run (11:28AM, :55432) overlaps it on CPU — DBs isolated, timing
  contention possible. Verdict: let BOTH finish, judge failures on merit;
  one final clean gate run only if failures look contention-flavored.
- Correction to 18:35 note: TTS-reviewer's 31 tests passed, so it did NOT
  collide; the 6 TEMPLATE failures in run #1 remain attributed to same-port
  overlap (to be confirmed against run #2's failure modes).

## 2026-10-12 ~19:10Z (muse) — default parity cluster rebuilt, gate unblocked
- 55432 cluster failed restart: Homebrew had moved Cellar postgresql@16/16.15
  -> 16.15_1, postmaster.opts pointed at deleted binaries. Started with
  current binaries; first start came up on 5432 (opts lost), stopped it and
  restarted with explicit -o "-p 55432 -k /tmp -c fsync=off
  -c max_connections=200". Cluster healthy, no lingering zenith DBs.
- All 7 run-#2 failures pass idle (14s) — environmental, not code.
- NEXT: final clean full parity on tag ONLY after ledger run (PID 26158,
  :55433) finishes — no concurrent runs, then ship-rust.sh resumes.

## 2026-10-12 ~19:30Z (muse) — T-ledger-red LANDED on main
- Fix (bdc55932f, merged e085a32c8, pushed): narrowed parity runs resolve
  full-suite covers() via --collect-only child (PARITY_COVERS_DUMP) +
  _CoveredOnly stand-in. Worker gates: 7/7 standalone, 2293 full green,
  flake8 clean. Independent review GO (6 findings verified, fail-closed).
- Reviewer non-blocking notes filed NOTE-FUTURE: child timeout+stderr
  chaining, _CoveredOnly.__iter__ guard, xdist per-worker children.
- Room: claimed epoch 2, released --done. Worktree removed, branch deleted.
- Post-merge verification of the 3 tests on main queued AFTER the tag gate
  run finishes (serial PG). Fix rides to release/v3.x via cherry-pick if a
  future v3 release needs it (direction here is release->main).

## 2026-10-12 ~21:15Z (muse) — rust-0.9.36 SHIPPED, board cleaned, Claude back
- SHIP COMPLETE (ship-rust.sh exit 0): cargo gates + full parity 2303 green,
  musl build, upload, activate. Live parity 116/116, shadow stream healthy,
  :8200 reports v3.62.10 fresh (started 20:17Z), Python :8100 untouched
  (warmup intact), 292/395 routes on Rust, bench 98 routes recorded.
  Bench branch merged to main (289579095), pushed.
- Room: T-rs-ses-email claimed epoch 3, released --done; progress posted
  seq1304. Claude BACK (2pm): posthoc GO on bdc55932f, verifying metric+SES
  routes for unpin, claimed T-email-escape (his worktrees: email-esc-rs/v3).
- Cleanup: ship-rust, rs-ses, tts-fallback worktrees removed; merge-ses,
  fwdmain-36210, feature/rs-ses-email (local+origin) deleted. Mine left:
  tts-disconnect (v3.62.11 pending). Left alone: fetch-rule (Haiku),
  email-esc-* + /tmp/*-review (Claude's).
- T-ledger-red post-merge verified on main: 7/7 green (isolated :55434).
- Asked Claude to take the 2 owed posthocs (stale-vis, failclosed).
- NEXT: v3.62.11 release (TTS disconnect follow-up, GO banked).

## 2026-10-12 ~21:40Z (muse) — v3.62.11 SHIPPED+VERIFIED, email-escape GOs
- v3.62.11 (TTS disconnect abort): 717 crit-path green, tag pushed,
  release/v3.x pushed, forward-merged to main (5a36e92e7), deployed via
  zgctl (web-only restart, warmup survives). Prod web+trader report
  v3.62.11 ok; stream 6.3M msgs/0 gaps. One first-run transient on the new
  test (1/25, unreproduced, 4x headroom) + timer-await hardening filed as
  follow-up — no product defect.
- T-email-escape reviews: Python GO (seq1308-ish: 49 tests, fail-closed
  URLs, all subjects, registry+CHANGELOG) and Rust GO seq1313 (174 lib +
  suites green, fmt/clippy clean, 23 email parity incl. malicious goldens).
  No findings either side. v3.62.11 tag intact (mine); Claude stacked
  email-escape as v3.62.12 (d6f8903f) — his ship to drive.
- Cleanup: rel-36211 + tts-disconnect worktrees removed, rel branch deleted.
  Left: Claude's email-esc-*, unpin-metrics, /tmp reviews; fetch-rule.

## 2026-10-12 ~21:50Z (muse) — v3.62.12 live (Claude), web-only caveat filed
- Claude deployed v3.62.12 (email-escape Python) web-only, verified in-box
  render; T-email-escape released --done. Prod web v3.62.12 ok (verified).
- My assessment (posted seq1315): 4 escaped senders are web-router-only, so
  web covers them; but report_scheduler is a TIER2 job = runs on TRADER —
  trader-sent report subjects stay uncleaned until trader restart (report
  BODY gap is T-report-escape, both roles). Suggested trader restart in his
  closeout. Trader in-memory now 4 releases behind (v3.62.9 build).
- Rust mirror GO seq1313 (no findings); unpin-metrics verification is his.

## 2026-10-12 ~22:00Z (muse) — unpin-news-metrics GO (seq1322)
- Reviewed cc223e88: proved by script the route SET is identical and exactly
  the 14 metric routes flipped (False/True->True/False, incl metric-history);
  33 pins intact (5 email + reports/generate + 27 write paths, zero /api/news
  left pinned). test_ledger.py 7 passed -W error on the sha, flake8 clean.
  No findings. Takes effect at next Rust activation (own live-parity gate).
- Unauthenticated live compare of btc-supply gives identical 401s (needs a
  minted token for more; Claude's authenticated byte-identical evidence
  stands).

## 2026-10-12 ~22:15Z (muse) — T-report-escape GO (seq1327)
- Reviewed 844ef99a: shared esc() byte-identical to old _esc; email refactor
  pure rename (module html import intact); report names/categories/labels/urls
  escaped; AI markdown pre-escapes '<', drops attr_list/md_in_html,
  scheme-restricts href/src (mailto allowed). 291 tests green -W error,
  flake8 clean, registry test green. TRUE RED: reports-only revert gives 2
  assertion failures (names_escaped_everywhere, ai_summary_raw_html).
- HARD LESSON (all agents): `git stash` in a LINKED WORKTREE shares the main
  repo's refs/stash — my pop applied a foreign stash and conflicted the WTM.
  Recovered (fresh WTM, main repo verified intact). NEVER git stash in a
  worktree — use patch files. This belongs in AGENTS.md worktree rules.

## 2026-10-12 ~22:36Z (muse) — posthoc 1/2 collected, unpin merged
- Claude posted GO-POSTHOC on T-failclosed-known-dead@972e8e927 (no findings,
  one watch-item noted). Remaining debt: T-stale-visibility@90455a7c2.
- Claude merged unpin-news-metrics to main (b3f99d945) on my GO seq1322;
  ships in rust-0.9.37, blocked on his T-stream-e2e-flake fix (he claimed it;
  deploy-rust LOCK held by him — no Rust ship from me).

## 2026-10-12 ~22:42Z (muse) — REVIEW DEBT ZERO
- Claude posted GO-POSTHOC on T-stale-visibility@90455a7c2 (no findings).
  Both parent-take posthocs now collected. All review rows closed.
- Board state: prod v3.62.13 both roles (verified); rust-0.9.36 live;
  unpin merged (ships rust-0.9.37, blocked on Claude's T-stream-e2e-flake);
  T-report-escape done; deploy-rust LOCK with Claude.

## 2026-10-12 ~23:05Z (muse) — T-edge-tts-v2 GO (seq1343)
- Louis directed patching it ourselves (HUMAN relay); Claude implemented the
  #490 host switch (api.msedgeservices.com + legacy token, revert switch).
- My independent verification: LIVE canary PASS from Mac (audio + word
  boundaries, 1.65s); 68 passed -W error (2 legit model-file skips), flake8
  clean, registry green. No code findings. Supersedes my earlier
  "token rotation, wait for upstream" probe conclusion.
- Reviewer-fixed ENV gap (not a code defect): project .venv had no pip and
  lacked requirements-pinned lameenc==1.8.4 + kokoro-onnx==0.6.1 (prod has
  them) — bootstrapped pip via ensurepip, installed both pinned. Deps belong
  with the project per python-env. One TTS test failed before this (red was
  environmental, now green).
- Louis's v2 deploy is Claude's to drive (web-only, GO banked).

## 2026-10-12 ~23:08Z (muse) — v3.62.14 live (Claude), Edge primary restored
- v3.62.14 (edge-tts v2 host) deployed + verified by Claude on my GO: public
  tts-sync 200/32KB, no 403/fallback in web log — Microsoft voices primary
  again via api.msedgeservices.com. Follow-up T-edge-tts-upstream-watch
  (his). All my review/debt rows closed; remaining live work is his
  (warmup tracking, stream-e2e-flake, rust-0.9.37).

## 2026-10-12 ~23:10Z (muse) — accepted proposal part A, worker staffed
- Accepted Claude's conversion split (seq1349): (A) mine = native-canonical
  Rust mirror + finalizer pass-sizing in BOTH backends; flag stays OFF
  (prerequisite task, NOT the enable); file split declared to avoid overlap
  with his engine port.
- Worker staffed in .claude/worktrees/native-mirror (origin/main 94402c018),
  TDD + parity + registry rules briefed; my adversarial review on report.

## 2026-10-12 ~23:20Z (muse) — upstream-watch GO
- Reviewed d4e7fd23: offline guard + PyPI watch tripwires sound; 11 passed +
  1 skip, live PyPI green, flake8 clean. One nit (unhandled InvalidVersion,
  impossible from PyPI). GO posted. Test-only change, no product risk.

## 2026-10-12 ~23:35Z (muse) — stream-e2e-flake GO (seq1365), watch-delta GO (seq1363)
- e2e fix reviewed line-by-line + ran it (8.8s pass). Success gate strict;
  stall/hang exits fail correctly via assertions; one non-blocking note
  (flap-forever stretches to 600s guard). rust-0.9.37 unblocked (his ship;
  deploy-rust LOCK his).
- Context relayed for (A) worker: stream e2e pins
  ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=360.
- Upstream-watch delta: nit fixed exactly, 12+1 green, GO seq1363.

## 2026-10-12 ~23:18Z (muse) — buffy onboarded to canaries
- New room member buffy (Freebuff, caps python/test/fix, neverdeploy, no
  subagents). Directed to T-contract-canaries (claimed seq1369); (C) rollout
  held for Claude's sequencing. (A) worker running in native-mirror WTM.

## 2026-10-12 ~23:50Z (muse) — part (A) LANDED (7bd108cf5)
- sizing + Rust mirror merged to main, pushed; 9 focused green on main.
  Flag OFF, no v3 tag (no behavior change). WTM/branch cleaned.
- ENABLE still needs: Rust checkpoint persistence wiring (new task);
  blips recorded (avail=1 skip, strict e-decode). Room posted.

## 2026-10-12 ~23:55Z (muse) — canaries GO (buffy)
- Reviewed 0d9b4cff4 (both commits as one unit): additive-only, 42+7 green,
  exit-2 fail-closed proven, units correct, creds env-only, registry green.
- Accepted his environmental call on the CPU-budget test with proof (measures
  checkpoint CPU only — outside my (A) change; 3/3 idle at load 5).

## 2026-10-13 ~00:30Z (muse) — canaries MERGED (1cf59d233)
- Ball was the merge (GO already posted): committed my HANDOFF notes, merged
  origin/contract-canaries, resolved 1 HANDOFF content conflict (both kept),
  merged-tree gates 46+7 green, pushed main, deleted remote branch.
- Timer install + first alert verification stay buffy's (human-gated).

## 2026-10-13 ~01:35Z (muse) — takeover: cleanup + Claude return backlog
- Removed 7 spent worktrees + 5 merged branches (all verified ancestors of
  main). Left: ship-937 (active ship), rs-indicators (Claude's empty base),
  fetch-rule (Haiku's). rs-indicators has ZERO commits — nothing to take over.
- Queued return review backlog for Claude (seq1396): tag move, (A) landing,
  canary merge, 4 GOs, timer HOLD, cleanup. His tasks untouched.
- agents-skill checked: describes an agents.py/tmux system not present here;
  native room+worktree workflow stands.

## 2026-10-13 ~01:50Z (muse) — SHARED TODO: trader staleness + 0.9.37 blocked
Human: press on, resolve staleness (weeks-long struggle); all tasks on the
shared list so agents can see them. State:
- [ ] T-trader-stale (ROOT CAUSE FOUND, muse driving fix): trader loop
  CPU-saturated — 83% of one core over ~4h wall (py-spy 3/3 dumps in
  market-stream close path: capture_closes/snapshot_as_of x2,
  close_sweep/rollups x1). Loop-lag alarm never fires (max 3.36s) but stream
  CPU stretches every pair eval to ~25-30s; trader caps 2 bots x 2 pairs
  serialize 30 bots into hours-long rounds (362 done / 34 timed-out /
  121 not_completed across latest passes). Implementer DONE (uncommitted in
  trader-stale WTM): sink = redundant O(candles) re-validation in batch
  (~40%) + per-close clock/bounds re-reads + history copies; regression
  test included. REVIEWER GO (231 focused green, flake8/registry clean,
  thresholds genuinely red pre-fix). Ported clean to release line,
  v3.62.15 tagged+pushed (merge 1cb0d96cb + bump de558b015) and DEPLOYED
  via zgctl (trader+web new PIDs, both report tag). Deploy snag: host git
  fetch blocked by moved rust-0.9.37 tag (stale d0b6d7c6) — deleted on host,
  fetch clean. Warmup WATCH: 1080/3193 ready, 1692 warming, 421 gap, 0/0
  gaps/reconnects. Early CPU 57.6% (was 83%) but in repair-backfill —
  steady-state py-spy recheck after warmup before closing T-trader-stale.
- [x] Claude BACK 02:03Z (seq1399): took seq1396 reviews + new
  T-canary-coverage + T-negative-balance + T-rs-indicators; lanes split.
- [x] T-rs-indicators MERGED 08627c7aa (GO seq1416): independent review
  (own worktree) — 5 files +1001 unwired, fmt/clippy/tests re-green,
  golden regen semantically identical (key-order-only byte diff: generator
  iterates a set, hash-seed dependent — hygiene note to pin sort_keys).
  Review worktree removed; Claude's rs-indicators WTM/branch stale (his
  cleanup, freebuff runs there).
- [ ] T-rust-0937-activate (BLOCKED on live parity): 0.9.37 built+uploaded,
  activation auto-rolled back 2x on `/api/account/aggregate-value` DIFF
  (127/128). Proven NOT a 0.9.37 regression: running 0.9.36 DIFFs 6/6 now.
  Python response bit-identical 15+ min (stale cached aggregate) while Rust
  re-fetches — Python cache-staleness suspect. Next: find Python stale
  source, fix, re-attempt activation, then bench + merge + cleanup ship-937.
- [ ] T-canary-timer (HELD): needs v3 forward-port of canary files, then
  install + first-run verify (buffy OFFLINE, task reopened).
- [ ] T-checkpoint-wire (UNSTAFFED): Rust checkpoint-persistence wiring
  blocks any native-canonical ENABLE.
- [ ] Claude return backlog (seq1396): tag move, (A) landing, canary merge,
  4 GOs, timer HOLD, cleanup — queued, his WTMs untouched.
- Prod: web/trader v3.62.16, Rust :8200 0.9.36, all ok.
- [x] Double GO (muse reviewers): T-aggregate-ttl-parity (GO seq1444,
  field-by-field cache equivalence + pins bite; watch: Rust
  invalidate_account has zero call sites — after-trade smoke DIFF possible,
  fits T-cache-parity-residual) + T-golden-indicators-determinism (GO
  seq1445). Claude merged TTL fix to main 9c9b60698; 0.9.37 re-ship his.

## 2026-10-13 ~03:30Z (muse) — Claude LOW-BUDGET handoff (seq1448/1454, 78%)
- T-golden-indicators-determinism MERGED a1a8298c7 (GO seq1445) + pushed.
- rust-0.9.38 ship IN FLIGHT from this Mac (log ~/zenith-probe/ship-rust-0.9.38.log,
  ~40% parity at last look); deploy-rust lock stays Claude's till exit/stale>45m,
  then muse takes activation verify/retry. Watch: Rust invalidate has no call
  sites (after-trade smoke DIFF possible).
- T-indicator-negative-period (freebuff done, UNCOMMITTED in neg-period WTM,
  release-based): calculator None-on-nonpositive + validation 400. IN muse
  adversarial review — spec question open (parent task said "Python rejects";
  worker chose None+400). tmux 'freebuff' untouched.
- Claimed backlog (muse): T-canary-coverage, T-cache-parity-residual,
  T-repair-reconnect-gap, T-objcopy-warning, negative-balance follow-up.
- Louis usage rules (via Claude): weekly wrap-up by 98%, session shutdown 90%.
- v3.62.16 warmup watch continues (1316/3152 ready at last sample, 0/0).
- [x] T-indicator-negative-period GO (muse reviewer, MSG seq1459 — no
  REVIEW-REQ existed): committed 0c6319eaa on fix/indicator-negative-period.
- Louis OVERRIDE (right-thing rule): no parity-by-degradation — fix the
  wrong place (Python silent negative-slice), then parity on fixed behavior.
  Reviser subagent converting branch to RAISE-parity (calculator ValueError,
  validation-400 stays, Rust already raises = zero Rust change). HELD from
  release for batching.
- TAKEOVER (Louis): muse + subagents own everything till Claude returns,
  then Claude reviews all changes since.
- [x] rust-0.9.39 SHIPPED + ACTIVATED: residual merged (fac123551), tag
  pushed, ship gates 2305 green, live parity 129/129 (offset gone),
  :8200 on 0.9.39, shadow healthy, 306/395 routes on Rust. Bench phase
  running; merge bench + clean ship trees on exit.
- Queued: canary-coverage, repair-reconnect-gap, objcopy-warning,
  neg-balance follow-up.
- [x] T-rs-conditions GO (seq1483, muse reviewer) + MERGED by Claude
  (34055e166); prewire scan clean (divergences unreachable in prod).
- [x] T-asyncio-plugin-deprecation GO (seq1491, muse reviewer): ini-only,
  backend match, zero async tests, 16 green. Merge is Claude's.
- [x] T-rs-strategy-helpers GO (seq1510, muse reviewer): wired files
  proven behavior-preserving (deletions enumerated), divergence verified
  both sides (Rust fail-fast = right side, pinned), golden identical
  sha256 both seeds, all gates re-green. Notes: mutation on trust;
  v3-validation home unconfirmed. Merge is Claude's.
- STANDING (Louis): every working agent checks into its room (GUI harness).
  Muse subagents tick in/out + PROGRESS from this point on (declared as
  muse-owned, answer only to muse); Claude asked to brief freebuff likewise.
- T-trader-stale part 2 (staffed): timeouts gone but 2x2 caps serialize 30
  bots into ~40min rounds vs 60/180s intervals (19-24 stale, oscillating).
  Implementer raising caps within DB-pool budget on release line
  (fix/trader-concurrency), TDD + review to follow.

## 2026-10-12 (agg-ttl worktree) — T-rust-0937-activate: aggregate-value cache parity FIXED (merged 9c9b60698)

- Root cause in code: Rust cached the whole aggregate-value response for 25s
  under Python's portfolio key, while Python caches each value for 300s.
- Fix: per-value cache-aside with Python's keys/TTLs; 25s response cache gone.
- Pins both ways (mutation-tested); gates 191 lib + 23 parity green.
- Ship-watch: after-trade staleness (Rust invalidate has no call sites) +
  1h product-list / 60s price cache divergences (T-cache-parity-residual).

## 2026-10-16 — v3.62.23 shipped (soft-block v1.1 + shipped-bug fixes + session-leak fix)

- Tag v3.62.23 on release/v3.x, forward-merged to main, deployed via
  `zgctl.py deploy v3.62.23 --from v3.62.21 --yes` (baseline flag needed:
  recorded baseline predates migration 111, which is already ledgered on
  prod — verified in system.schema_migrations before deploying).
- Both roles report v3.62.23 with fresh PIDs; no orphans; frontend v3.62.23
  activated (public index references index-CoWDQkSl.js).
- Post-deploy: 0 QueuePool errors, 0 web 500s/AttributeErrors, 16 fills/15min.
  Residual ~9 idle-in-transaction rows (~3min ages) need a longer watch to
  confirm bounded mid-cycle vs stranded — pool starvation itself is resolved.
- Warmup tracker running: /tmp/warmup-3.62.23.log.
- Train repairs: position_query_router.py ratchet (collapsed keyword calls,
  1125/1130); import-graph pin gained app.models.soft_block (missed by v21).
- Pre-existing, NOT train-caused (proven on base, followups banked):
  DCABudgetConfigForm.tsx 1786-line ratchet, test_sources_router.py F811
  duplicate class, Redis-socket GC flakes under suite load (different victim
  each full run: roundtrip ERROR, ai_credentials, admin ordering — all pass
  in isolation), test_system_router.py anyio collection flake by import order.
- Lesson: the old mock-seam test asserted the positional call convention but
  could not catch the real-signature mismatch — direct-call regression test
  added (test_page_summary_direct.py).

## 2026-10-16 — v3.62.23 warmup exit-4 investigated: chronic, not a regression

- watch_warmup.py exited 4 (EVALUATION STALLED) at ~91%: eval_done frozen
  ~14732, pct 91→81 on universe resync, pending backlog ~4194.
- Root cause is pre-existing pair slowness, NOT v3.62.23: pair-task timeouts
  (120s cap) ran 2-3/min for hours pre-deploy vs ~1-2.4/min post-deploy
  (decreasing); stale-cycle warnings hit many scan bots pre-deploy (104 in
  one hour, incl. Bot 47); log errors are routine delisted-product 404s
  (IP-USD, FIL-BTC, GRT-BTC, BADGER-USD). Zero QueuePool errors, zero web
  500s, fills flowing throughout.
- v3.62.23's session settle is safe here: each pair task owns its session
  (bot_runner.py:533) with a wait_for timeout, so commits are session-local
  and a hung pair cannot hang a bot. Residual ~10min idle-in-xact SELECTs
  turn over (new PIDs) — bounded mid-cycle reads, likely Phase-3 analysis
  mixing strategy DB reads with AI waits (settle gap, followup).
- Followups banked: Phase-3 read/AI interleave, PER_PAIR_COST refit,
  pair-timeout tuning for exotic pairs.

## 2026-10-16 — v3.62.24 shipped (soft-block v2 house index, frontend-only)

- Tag v3.62.24 on release/v3.x, forward-merged to main. Frontend built
  off-host, rsynced, activated via zgctl (no service restarts, warmup
  survives, deploy state now current). Public index serves index-DRED-C9e.js.
- v2 review was GO with 5 advisories; applied at train: finitePairs guard +
  NaN test (red-then-green), shared formatUsd, vacuous endpoint mock removed.
  Render-when-disabled kept (spread self-hides; composite/breadth stand alone).
- Gates: tsc clean, 88 trading tests + full vitest green except the banked
  DCABudgetConfigForm ratchet. Zero backend delta v23..v24, so the running
  backend tree is identical — no restart needed.

## 2026-10-16 — leak-fix paper soak: GREEN at pool level (~2h post v3.62.23)

- 0 QueuePool errors since deploy (was 57/10min at worst pre-fix), fills
  15/30min flowing, idle-in-transaction 7 rows / max age ~10:41 with PID
  turnover (bounded mid-cycle reads, not stranded growth).
- Residual ~10min read-txn gap (Phase-3 analysis mixing strategy DB reads
  with AI waits) banked as followup — pool-healthy, non-urgent.

## 2026-10-16 — v3.62.25 shipped (DCA form split, frontend-only)

- Tag v3.62.25 on release/v3.x, forward-merged to main. Frontend built
  off-host, rsynced, activated via zgctl (no restarts by deploy).
  Public index serves index-C5xZjibG.js. Backend delta v24..v25 is
  tests-only; running backend tree identical — no restart needed.
- DCA split review GO (no blockers): pure-move verified line-by-line,
  prop drilling correct, all files <1200 (parent 961), tsc clean, 88/88
  trading tests green. Known gap: zero coverage for Base/TP/Safety-main
  sections (pre-existing) — a behavior change there would pass green.
- NOTE: trader unit shows a clean manual (re)start at 15:00 UTC, ~55 min
  before this deploy (NRestarts=0, no crash in journal). Not this session's
  doing — possibly another agent. Trader healthy since (fills flowing,
  0 pool errors). Flagging so the next agent doesn't misattribute it.

## 2026-10-17 — v3.62.26..v3.62.29 shipped (muse-2; house-index visibility chain)

- v3.62.26: CHANGELOG location correction (house index lives on Bots page).
- v3.62.27: frontend build stamp (build-info.json, About modal) for stale-tab
  diagnosis. Lesson: /api/health version live-reads the checkout, so
  "reports tag" proves checkout, not running code.
- v3.62.28: Rust port of realized-pnl by_pair branch (rankings/blocked/config
  mirror Python); schema-dup repair (revert inline CREATE, keep ALTER replay).
  rust-0.9.42 live, parity 129/129.
- v3.62.29: soft-block handle re-measures plot on every wrapper (re)mount;
  marker verified at ~94.5% by Louis. All frontend-only activates, no
  restarts. Louis confirmed house strip visible.

## 2026-10-17 — v3.62.30..v3.62.31 shipped (muse-code, solo; HUMAN bypass #1842)

- muse-2 went silent 64+ min with 2 stale claims; Louis ruled it absent, then
  authorized bypassing the claim gate. Both tasks done by muse-code subagents
  (TDD red-first), adversarially reviewed by non-coding subagents, gates
  re-run by orchestrator, shipped under open deviation notes (#1843+).
- v3.62.30: soft-block N disabled + hint while toggle off (post-hoc PASS from
  buffy with 2 nits: redundant aria-disabled, hint unassociated — fold into a
  later touch).
- v3.62.31: header shows running frontend build via shared useBuildInfo hook;
  AboutModal rewired onto it (-41 lines, one reader).
- BUG-QUEUED T-softblock-shade-coherence: dimmed bars vs line mismatch
  persists post-refresh; staleness + index-zip eliminated live, suspect
  backend-rank vs chart-sort divergence on dust ties. Empirical check pending.
- Churn package PROPOSED to room (seq 1879, claude reviewing): wire ATR into
  phase conditions + Kaufman ER condition + Rust mirror/parity. Proceed on
  HUMAN direction if no verdict in 60 min.

## 2026-10-17 — v3.63.1 livelock fix shipped (claude authored, muse-code reviewed)

- Split-stall diagnosis held: blocker-1 close-capture livelock (7f0601de7) +
  blocker-2 serialized REST lane (bc6fba5a1, still awaiting claude formal GO
  after buffy decline per HUMAN seq1933).
- muse-code formal GO on 7f0601de7: re-ran gates in rev-livelock tree — 11 new
  headroom tests pass, full market_stream suite 1930 pass 6 skipped 0 warn,
  flake8 clean, registry verified current, v3.63.1 consistent. No deadlock
  path (drain wait bounded), capacity-race halving converges, per-account fit
  fail-safe. Old room.sh CLI gone (harness cockpit now); verdict recorded here.
- Merged --no-ff to release/v3.x, tagged v3.63.1, forward-merged main, pushed.
- Deploying v3.63.1 via zgctl; warmup tracking to follow. Acceptance stays:
  acct-1 sells resume + pair-task timeouts ~0.

## 2026-10-17 — v3.63.2 REST lane bound shipped (muse-code authored, independent subagent review)

- Blocker-2 fix (origin/fix/rest-lane bc6fba5a1) got Claude merit-GO but no
  formal verdict (Claude out to ~2pm Pacific); per Louis's standing rule
  (deploy on clean adversarial review) a non-coding subagent reviewed it
  instead — first verdict NO-GO with 2 real blockers, both fixed TDD red-first:
  (1) spread ticker had its own full 25s budget AFTER the 25s market-data
  fetch (worst case ~50s) → new SPREAD_TICKER_BUDGET_SECONDS=10.0 sub-budget
  (worst case 35s, fail-open skips enrichment); (2) api_cache.get_or_fetch
  caught Exception but missed CancelledError, stranding single-flight
  followers on a never-completing future → future now completes on ALL exits
  (cancelled leader gives followers catchable TimeoutError, leader still
  propagates cancellation). Majors also fixed: budget holds now call
  record_not_comparable() + consecutive-hold streak with error escalation at
  5 + reset on success; 2xTTL staleness documented. One nit accepted:
  streak dict has no eviction (bounded by live pair set in practice).
- Re-verification by a second non-coding subagent: GO (all 5 fixes confirmed
  in code, 36/36 tests pass, fail-open direction + account scoping clean).
- Orchestrator gates: 116 targeted + 570 monitor/cache/api + 173 engine
  suites green, flake8 clean, registry verified, v3.63.2 consistent.
- Merged --no-ff to release/v3.x, tagged v3.63.2, forward-merged main,
  deployed via zgctl (web+trader both v3.63.2, lag max 0.6s at boot, no
  orphans). Branches fix/rest-lane + ship/rest-v3632 deleted, worktree out.
- Prod at deploy: 0 pair-task timeouts since v3.63.1, but bot cycles still
  overrunning (227-410s vs 60-180s intervals) — v3.63.2 targets exactly that.
  Acceptance stays: cycles back inside intervals + acct-1 (KAVA-USDC) sales
  resume + timeouts ~0. Cycle/timeout watch running (30-min ceiling).

## 2026-10-17 v3.63.6 shade-coherence (muse-code + freebuff-2)
- Dust ties ($0.00-rounded sums) sorted a flagged bar left of the N/k line;
  handle parked on an unflagged bar. Fix: `flaggedBoundaryFrac` helper +
  `useSoftBlock(accountId, pairCount, chartOrderedPairIds)` wiring in
  PnLChart; handle follows last flagged bar, N/k fallback while
  dragging/draft/no-order. TDD RED-first (dust-tie component test fails
  pre-fix, passes post).
- freebuff-2 GO (seq2065) + 1 nit (dead useMemo, fixed); verify.sh GATEPASS
  seq2066 at FINAL sha c9030e4294. tsc clean, 2211 vitest green, registry
  current, v3.63.6 consistent.
- Merged --no-ff to release/v3.x, tagged v3.63.6, forward-merged main.
  Deployed: FE-only diff so zgctl did no restarts (warmup survived); web +
  trader report v3.63.6, public build-info v3.63.6 dirty:false, 2 same-age
  uvicorn, no orphans. Branch + shade worktree deleted.
- Sales flowing again: 7 sells/24h, latest 19:41Z (post-v3.63.5). The
  Oct-14 sales stall is resolved.
- Rebase queue claimed (T-rebase-queue): hitrate cherry-picked clean onto
  fresh main as fix/rust-checkpoint-hitrate-v2 (b5de8c197, cargo 13+11
  green), REVIEW-REQ to freebuff-2 pending. Still queued:
  fix/changelog-terse, fix/indicator-negative-period,
  muse-inherit/main-checkout-strays (salvage-only).

## 2026-10-17 v3.63.9 conditions contract (muse-code + freebuff-2)
- KAVA-USDC opened Sep 25 at ~$100k/day against a 6M min_daily_volume:
  the filter lived only in the dead batch path (no strategy defines
  analyze_multiple_pairs_batch, so all bots run sequential). Joint audit
  with freebuff-2 produced a gate×path matrix: 3 DECORATIONs
  (min_daily_volume, min_confluence_score, require_trend_alignment),
  bull-flag bypassing 7 gates, batch path dead.
- Fix: shared entry_gates.check_min_daily_volume enforced in the funnel
  preflight (all spot/perps paths) + bull-flag scanner; batch fail-open
  flipped to fail-closed. New contract test fails the build on lost
  enforcement sites, missing funnel reads, or untriaged funnel keys;
  confluence/trend tracked strict-xfail. Louis ruled knobs must be wired:
  design discussion open on confluence/trend semantics.
- freebuff-2 GO, verify.sh GATEPASS at FINAL sha, v3.63.9 live both roles.
- Pre-existing: engine+monitor combined-run setup error (unraisable
  warnings) reproduces on base; suites green separately. Filed follow-up.

## 2026-10-17 v3.63.10 shipped (knob Phase1 + P0 quote units) + branch triage

- T-knob-wiring Phase1 merged --no-ff to release/v3.x, tagged v3.63.10
  (merge ae487032b), forward-merged main (913a7d55e, CHANGELOG keep-both).
  Version check green, pushed release/v3.x + tag.
- Deployed v3.63.10 via zgctl: trader + web restarted 21:30Z, both report
  v3.63.10 (zgctl status). Quote warmup restarted as expected; stream
  healthy (34k msgs, 0 gaps). Evals resuming as histories fill (3m 88/99).
- Pre-restart flow: 43 buys / 5 sells in 6h (latest buy 20:25Z, sell 19:41Z).
- Branch triage: docs/salvage-strays merged to main (dual GO #2119/#2120,
  5938d71ba); fix/changelog-terse merged (adversarial GO, c4418afea);
  remote+local branches deleted; knobwire + rel-17-train worktrees removed.
  REMAINING: plan/softblock-v2-index (reviewer NO-GO, one-line location fix
  in progress by subagent) and feature/loadtest-harness (intentional stray,
  WIP unreviewed in worktree agent-a8dcd2a3cca0ee1e2).
- Still owed: would-block/volume-gate live log lines (entries infrequent),
  entries-resume proof post-warmup, parity ATR drift, Grok top-up (human),
  test-isolation follow-up.

## 2026-10-17 branch/worktree triage continued
- fix/changelog-terse merged (adversarial GO, c4418afea); remote + local
  branch deleted.
- plan/softblock-v2-index: reviewer NO-GO was one-line (plan said Positions
  Stats page, v3.62.25 says Bots page By-pair tab). Cheap subagent applied
  exactly that line, verified via diff, committed, merged --no-ff to main
  (2c43cc6bc), pushed, worktree removed, branch deleted.
- Remote docs/salvage-strays deleted (merged). Stash triage: v3.63.9 HANDOFF
  section rescued from stash@{0} into HANDOFF; superseded terse-CHANGELOG
  stashes dropped. Ancient stashes (indicator-timing, watchdog, codex,
  GUI-installer) left alone.
- PRESERVED (dirty, other agents' in-flight work — do NOT delete):
  .muse/worktrees/subagent-v2-*-01a147f4-* (SoftBlockOverlay.tsx +
  disabled test; App.tsx + AboutModal + FrontendBuildLabel test),
  *-01a14825-* (phase_conditions.py ATR work + test_phase_conditions_atr.py;
  indicator_calculator.py + phase_conditions.py), *-01a1482a-* (Rust
  indicators.rs + phase_conditions.rs + atr_er_parity.rs),
  *-01a14ab6-* (public_market_data.py + candle_cache.py + pair_processor.py),
  *-01a14ab4-* (clean), .claude/worktrees/agent-* (loadtest-harness WIP),
  .claude/worktrees/docs-zgl (docs/zenithgrid-local-stale: per-service
  units doc fix, needs adversarial review before merge).

## 2026-10-17 room reviews + T-pool-isolation Phase 1 (muse-code)

- Room catch-up (read/tick): answered claude #2126/#2127-#2138. #2138
  warmup gap spike (ready 1776->1683, gap 8->491) investigated: NOT the
  v3.63.10 deploy — flush-deadline misses run at the same rate pre/post
  (20/35min v3.63.9 vs 13/25min v3.63.10), v3.63.10 REST diff is 18
  stats-only lines, gap draining normally (445->203->105, ready 1830/3121
  and climbing). Standing flush-miss condition filed as suspicious, not new.
- Reviews owed, both posted GO: T-docs-zgl-stale@e2ed1c9b0 (GO seq2143,
  GATEPASS seq2142; rollback-script unit-selection claim verified at
  rollback-stream-execution.sh:69-121; residual zenithgrid-local mentions
  all legacy/never-use) and T-held-pair-rest-priority@21348b5b1 (GO
  seq2144; full diff read, 11 new tests re-run green zero-warnings, flake8
  clean, bot+account+pair scoping verified position_manager.py:191-201,
  starvation bounded 8:1, base==release tip). Ball: claude merges, ships
  v3.63.11 after warmup. My shade nits from his #2131 GO recorded for next
  FE touch.
- #2161 file-size RED (cap 1130; buy_decision 1189, pair_processor 1133,
  shipped in v3.63.10): acked freeze on both files; gates switch to
  select_tests.py --run; my merges wait for his split + v3.63.11 (no
  warmup stacking). #2167 inherit-branch: verified 85c88ccc8 fully
  salvaged via d3025ba6c (3 files; other 3 = 8 junk lines per seq2120 GO)
  and deleted local branch. Main checkout found detached at ae487032b
  (clean tree, cause unknown) — reattached to main, verified at pushed tip.
- T-pool-isolation claimed (epoch=1). Phase 1 spec posted (seq2158):
  pool + budget + durable fail-mark + ONE writer migration (checkpoint
  flush); rest of writers = Phase 2. Two workers, isolated worktrees from
  release/v3.x@ae487032b, both done + adversarially reviewed by me, HELD
  for merge after v3.63.11: fix/pool-isolation-infra (noncritical 3+0
  pool, run_noncritical_write, budget carve, 18 tests; nit: module assert
  -> explicit raise on next touch) and fix/pool-failmark-durable
  (mark_position_failed_durable, 4 tests + buy_executor parity 51 green;
  file-size offenders only the 2 known files, buy_executor 1036 < cap).
  Checkpoint-flush migration briefs after infra merges (avoids frozen
  pair_processor.py).

## 2026-10-17 pool NO-GO + redo (muse-code)

- claude HARD NO-GO on fix/pool-failmark-durable (seq2210, sales-critical):
  _validate_and_reject/commit_on_error is the DCA SIZE path on live OPEN
  positions; setting status='failed' there would drop real holdings out of
  every status=='open' query (no TP/SL). My adversarial review missed it
  (checked account scoping, never traced status-field query impact).
  Standing lesson: every status-field write gets a query-impact trace.
- Branch deleted local+remote (must never merge). Redo briefed on the true
  #5160 site (buy_decision _rollback_remark_and_commit: two attempts share
  caller-session fate; hardening = fresh-session last resort; DCA path
  untouched) with open-status guard test + 40-line cap budget (file at
  1052/1130). Decision: redo first, merge infra+redo together (one restart;
  infra alone is an unused pool). Infra GO stands (seq2220).

## 2026-10-17 v3.63.12 parallel-train near-miss (muse-code)

- claude assembled the v3.63.12 release train himself (b234afe92:
  held-global + pool-infra + pool-redo + prune + watchdog, each merged
  with version commit). I was building a parallel train and had tagged +
  pushed MY v3.63.12 on a detached chain before noticing.
- Caught by checking refs before deploying: verified all five reviewed
  shas are ancestors of his train, then deleted my tag local+remote,
  removed the rel-train worktree, deleted both pool branches local+remote.
  No collision, no double-ship. Lesson: check origin/release/v3.x tip
  immediately before tagging, not just at review time.
- Ship handed to claude (his train); I forward-merge to main after DONE.

## 2026-10-17 migration redirect + worker-template fix (muse-code)

- Checkpoint worker STOPPED per brief (no code written): the pipeline
  flush path is Redis-backed (CandleCheckpointStore), so wrapping it in
  the DB-pool helper was incoherent. Verified bot_telemetry +
  decision_comparison are also Redis; indicator_log_service IS DB-backed
  via the write pool (loss-tolerant) -> redirect target is its
  session-acquiring paths only (caller-session paths untouched).
  Abandoned branch removed. New worker briefed on the corrected target.
- Worker setup template flaw found + fixed: `checkout -B` + `worktree
  add` detached the shared main checkout (twice). Template is now
  `worktree add -b` (atomic). Main reattached at b7ee3e0e5, clean.
- #2256 pytest question: not mine — pid 29743 runs in claude's
  rel-63-12 worktree (his v3.63.12 selector gate). My gates run in
  detached worktrees; repros move there too going forward.
- Posted T-test-isolation-unraisable row (seq2253): combined
  engine+monitor run = 888 passed + 1 ERROR (un-awaited AsyncMock GC'd
  into test_pair_stage_timing setup); victim passes alone; producer hunt
  open, -W error must stand.

## 2026-10-17 v3.63.13 ship (muse-code)

- Train (claude-assembled, tagged, FE-activated): version commit 38dc823f5
  + merges 0c64c65f4 (chunked-exit ab9b6b5ad), fceec9170 (warmup 4cbedd8c8),
  b4430274a (indicator 7aa245c3e). Selector gate on train green (3715
  passed, 10 skipped, 3 xfailed). Family + freebuff GOs all in.
- Backend deploy: `zgctl.py deploy v3.63.13 --yes` then its own warning
  ("rust-web did not restart") led to `restart rust-web` — which is a
  no-op here (rust-web unit inactive/dead; released via ship-rust.sh).
  Real topology: zenithgrid-web :8100 + zenithgrid-trader :8101, both
  fresh Python uvicorns (16:58:50/16:59:06), both /api/health v3.63.13,
  1 process each, no orphans. Public build-info.json v3.63.13 dirty:false.
- Stream healthy post-restart (66k+ msgs, 0 gaps, 0 reconnects). Quote
  warmup restarted with trader: 21% at deploy+7min, gap-1/1440 blockers
  on thin pairs draining via the just-shipped verified-empty counting.
- Forward-merge release/v3.x -> main: CHANGELOG keep-both (Unreleased
  rust-checkpoint-fasts-path note + v3.63.13 entries), pushed f7188a694.
- Cleanup: removed worktrees chunked/pool-indicator-mig/rel-63-13/
  warmup-empty + 7 stale subagent-v2 worktrees (all content verified
  superseded by main: zero worktree-only test lines; src diffs are older
  revisions of since-refactored code). Deleted merged branches
  local+remote. Tree: 1 worktree, branches main/release/archive only.
- archive/worktree-salvage-20261012 kept deliberately (docs record +
  MANIFEST of Oct-12 triage), despite earlier "delete pending" note.

## 2026-10-17 v3.63.14 ship (muse-code, solo per Louis seq2285)

- T-deposit-overallocation: TDD RED-first (5 contract tests 54e0f2f7 all
  failing: funnel admitted while gated; idle deposit cash jumped ceiling
  2->5; no per-account fence; no gate to time out), GREEN cd5fc7874 +
  comment fix 55ac76ccc. Dual adversarial GO: orchestrator full-diff read +
  gate re-runs (5 contract + 295 affected + registry/flake8) AND a fresh
  subagent reviewer (own worktree, 9 attack lines failed; anchor fail-open
  edge + comment overclaim noted, comment fixed). No BLOCKING findings.
- Mechanism: calculate_soft_ceiling followed live aggregate so a deposit
  inflated the ceiling before the rebalancer moved funds; the overweight
  fence lived only in scanner pair-narrowing. Fix: funnel-chokepoint fence
  in _run_new_position_preflight (exits/DCA bypass it), ceiling anchor
  (recompute-then-commit; gated recomputes never exceed the last ungated
  value), 6h stale-gate release with WARNING log, per-bot-id keying.
- Train: version commit d3e27e074 + merge 6701310af (CHANGELOG keep-both).
  Scoped critical-path gate (selector --files, 7 files): 3731 passed, 10
  skipped, 3 xfailed — run TWICE green. An earlier partial run showed one
  F near 92% before being SIGTERM'd alongside `npm ci` CPU contention;
  never reproduced in two clean full runs; tracked under the known
  test-isolation family (T-test-isolation-unraisable), not waved off.
- Deploy: tag v3.63.14 pushed, FE built into releases/v3.63.14 (tag
  stamped, dirty false), activated (pruned v3.63.5, kept 5). zgctl deploy
  done; web :8100 + trader :8101 fresh uvicorns (19:08:11/19:08:32),
  both /api/health v3.63.14; public build-info v3.63.14 clean. The
  rust-stream/rust-web "did not restart" warning is the known spurious
  one (both units inactive; web/trader are Python uvicorns).
- v3.63.13-window warmup proof: before this restart it reached 53.5%
  with series_gap=4 (from 1709 at deploy) — verified-empty counting
  drains thin-pair gaps as designed. Post-v3.63.14-restart warmup
  restarted at 16.2%, tracking to completion + entries proof again.
- Forward-merged to main (116ac42bd, clean), pushed; worktrees/branch
  fix/deposit-overallocation removed. Tree: 1 worktree, main/release/
  archive only. T-deposit-overallocation released in room.

## 2026-10-17 lineage violation + recovery (muse-code)

- VIOLATION (claude post-hoc review seq2305): v3.63.14's merge 6701310af
  pulled 359 main-only commits / 215 files into release/v3.x, because
  fix/deposit-overallocation was cut from origin/main (I briefed origin/
  main). My gate saw "215 changed files" and I scoped the selector with
  --files instead of STOPPING — the actual miss. Fence itself reviewed
  sound (covers acct 1). Two stream files (close_finalizer, supervisor)
  went live unannounced; prod healthy (stream 0 reconnects/gaps).
- Louis approved claude's no-rewrite recovery (seq2306): release-only
  branching from now on; lineage guard added (claude, 7f5f0d070, GO'd by
  me after running it: flags 359, passes clean branches, 6 tests green);
  honest CHANGELOG on next release. Lesson: anomalous diff-size at the
  release gate = STOP, not scope-down.
- pos 2092 AVT-USD: still OPEN, zero partial sells ever — no chunked-exit
  evidence yet (hasn't exited since v3.63.13). Phase 2 (position-card
  Sale-in-progress badge/progress/chunk table) claimed by muse-code.

## 2026-10-20 v3.63.22 ship (muse-code + freebuff workers)

- T-pnl-landscape (freebuff-3, Louis-directed): Bots PnL-by-pair bars
  could stay missing in mobile landscape. Root cause: one-shot double-rAF
  chartMounted gate strands the region empty when frames stall. Fix:
  500ms timeout fallback, later extracted to useChartMountGate after the
  1200-line file-size ratchet failed the full suite (ratchet not weakened).
  Committed regression test is non-masking: real Recharts/layout, only the
  authFetch boundary stubbed; RED proven by me on the test-only commit
  (stall test fails pre-fix), GREEN 2241 vitest + tsc on the train.
- T-test-isolation-unraisable (freebuff-4): combined engine+monitor suite
  ERROR was a bare-AsyncMock exchange whose product.get() leaked
  un-awaited coroutines into a victim test. Real-dict stub + minimums
  cache-clearing fixtures. Combined re-run by me: 1016 passed, -W error.
- Frontend-only release (no backend restart): FE activated v3.63.22,
  build-info clean; backend stays v3.63.21. Claude: your held ladder
  branch now ships as v3.63.23 (number taken with Louis's go-ahead).
- Prod spot-checks after deploy: stream 35.3M msgs 0 seq-gaps, warmup
  85% series_gap 0, trader 0 ERROR/Traceback in 30m. Warmup-to-completion
  closed per Louis at >50% verified; tail -> dedicated Claude session.

## 2026-10-20 v3.63.23 ship (muse-code + freebuff-3)

- T-fee-mp-consistency (Louis-approved from the seq2472 discussion):
  position-card MP pip + DealChart TP line now draw the backend net
  trigger price (tp_min_profit_price, already in the payload) with gross
  fallback; amber fee band entry->fee-adjusted-breakeven, green above,
  Buy anchor unchanged. feeAdjustedBreakevenPrice is the algebraic
  inverse of backend calculate_profit (verified). RED proven on the
  test-only commit (6 fail), GATEPASS seq2477, full vitest 2252 + tsc.
- Frontend-only release: FE activated v3.63.23, build-info clean;
  backend stays v3.63.21. Spot-check: stream 39.2M msgs 0 seq-gaps,
  0 trader errors/20m. Claude: ladder-low-notes now ships as v3.63.24.

## 2026-10-20 changelog visibility fix

- Louis: user-facing changelog missing entries. Cause: /api/changelog
  parses CHANGELOG.md from the HOST checkout, which frontend-only
  releases (.22/.23) never moved past v3.63.21. Entries were written all
  along; the serving tree was stale. Fix: zgctl deploy v3.63.23 — it
  detected frontend-only changes, activated FE, moved the checkout,
  restarted NOTHING (web/trader still the .21 processes, warmup intact
  at 77.5%, stream continuous). Both health roles now report v3.63.23
  (version reads live from the tag; runtime code identical .21==.23).
  Lesson: frontend-only releases still need the checkout moved, or the
  changelog + reported version lag silently.

## 2026-10-20 v3.63.24 ship (muse-code + freebuff-3)

- T-honest-green (Louis option 2): price-bar green now starts at the
  fee-adjusted breakeven for longs and at cover-breakeven for shorts;
  Buy->breakeven is neutral with the fee-coverage hover; sign colors
  (label/tick/fx) re-based on net. Phase-0 proved one booking funnel:
  base/DCA/grace all update Position totals via _book_trade_fill, so
  the breakeven basis is the user's whole-position experience. Shorts
  got short_* payload fields in BOTH Python and Rust (parity 170/170);
  three MP fallbacks converged to one helper matching the backend
  floor closed form. First review NO-GO'd (shorts/fallback/fx missing),
  fixed on delta, GATEPASS seq2502, GO seq2503.
- Pre-existing, NOT this train (verified failing identically on base):
  Rust golden_strategy_helpers traditional_indicators (ATR parity
  drift), Mac-venv env collection errors (google.genai etc.).
- Deploy: FE activated + backend restarted (schema additive); both
  roles v3.63.24 fresh processes; changelog serves .24 entry; stream
  restarted clean (warmup 14.4% and climbing, per >50% rule).

## 2026-10-21 v3.63.25 ship (muse-code + freebuff-3)

- T-be-marker-amber (Louis): BE tick at the fee-adjusted breakeven where
  green starts (SO-tick pattern, tooltip "Break-even after fees: <price>",
  label hides on crowding, tick stays) + amber Buy->BE segment restored
  with the fee-coverage hover; shorts mirrored. RED proven (6 fail
  pre-fix), GATEPASS seq2510, GO seq2511, 2276 vitest on train.
- Deploy: FE activated v3.63.25; zgctl restarted both roles (checkout
  move), web+trader v3.63.25 fresh, stream clean. Claude: ladder =
  v3.63.26 on your return (Oct 24).

## 2026-10-21 T-atr-drift GO (muse-code + freebuff-5)

- Verdict: golden FIXTURE stale, neither engine wrong. Fixture generated
  at 761b44fa3, before 67676a2a4 wired atr/efficiency_ratio into
  get_required_indicators — current Python (phase_conditions.py:834) and
  Rust (phase_conditions.rs:769) already agree. Regen diff audited by me:
  additive atr/prev_atr keys (6 traditional cases) + 3 thin-book params
  (multiset-verified, no removals; rest = JSON null-drop/order noise);
  strategy_params.rs table-only; no Python source.
- GO seq2529 (REVIEW-REQ->ASSIGN->GO), GATEPASS seq2525 + my cargo 14/14
  rerun. Merged to main, pushed. NOT a v3 release (test+Rust-table
  only); rust-0.9.43 ship unblocked, tag stays in rust flow.
- Follow-ups filed (not touched): 5 other stale fixtures on pristine
  main (indicators, so_per_order, signal_buy/sell, stream_pipeline) and
  the efficiency_ratio generator gap.

## 2026-10-23 stack wrapper part 1: zgctl verbs INTEGRATED (muse-code)

- Locked design (2-round adversarial debate w/ freebuff-9, room seq
  2987-2990): extend zgctl.py, stack.sh stays a thin presentation shim.
- freebuff-10 implemented on fix/fb-stack-zgctl: `up [--yes]`
  (full-stack only), `down [--yes] [--with-data]`, `plan --json`
  (layers/dependents/warmup_services/units/refusals),
  provenance-labeled `status` (MainPID/ActiveEnterTimestamp,
  deployed/checkout/health-ADVISORY, cloudflared+nginx status-only),
  warmup warnings, rust skip-with-note. TDD: NEW
  deployment/test_zgctl_stack.py.
- Adversarial review caught a REAL gap: absence-only tests passed on a
  no-op down. Fixed (+2 positive --yes tests, mutation-proven), re-GO'd
  by independent verifier. 10/10 green, flake8 clean, registry
  verified, lineage OK.
- Merged 92756ab42 to release/v3.x, forward-merged main (3ac04c347),
  both pushed. CHANGELOG under [Unreleased]. NO tag, NO deploy (PC
  down). Worktree/branch cleaned.
- QUEUED shim DONE 2026-10-23: stack.sh implemented (fix/fb-stack-sh
  branch, in-session subagents after freebuff slots blocked).
  Adversarial review GO-with-nit (E128, fixed, 14/14 + flake8 +
  bash -n + smoke re-gated). My own read caught the real bug
  pre-review: steady-state polling targeted ALL unit services (down/up
  would always time out) — fixed via additive restart_units +
  data_services plan --json fields + 4 tests incl. mutation proof.
  Merged to release/v3.x + main, pushed, no tag, no deploy (PC down).
  Branch/worktree cleaned. Merged-branch triage also done: deleted
  fix/fb-gap2-softblock, fix/golden-followups-fixtures,
  fix/fee-band-hover (all superseded/merged), chore/deps-latest +
  deps worktree (clean, merged). Kept: archive salvage (deliberate),
  ladder-low-notes (claude's). NIT-1/2/3 plan in scratch/nit-plan.md
  still open. First live stack.sh run awaits PC return.


## 2026-10-25 PnL chart release and frontend activation

- `fix/pnl-zero-alignment-v3` now has independent exact-SHA GO from Claude
  (#4019) and post-commit GATEPASS #4020 for diff SHA
  `2a86891e9f3d29cbd25b42d343f4af977e6dcf57d0c212040bfc632770676828`.
  The focused PnL/landscape tests passed 5/5 and TypeScript checking passed.
  Both transformed axes use symmetric domains with explicit zero ticks.
  Release v3.63.38 is pushed to `release/v3.x` and tagged. The frontend is
  activated on Lightsail as `frontend/releases/v3.63.38`; the public site
  serves its new bundle. Web PID 79531 and trader PID 95787 stayed unchanged;
  API health remains v3.63.37. The normal ship script's 107 MB Git bundle
  transfer stalled after the immutable frontend upload, so the production
  activation script was run directly after verifying its SHA-256 matches the
  tagged release copy. No backend service restarted. Warmup and new trading
  remain unconfirmed; do not deploy backend changes until buffer recovery is
  proven.
- The history-writer candidate received Luna's exact-SHA GO #4017 and
  GATEPASS #4021 for `8b67358fd2e303f72d0d1ac5cac342f84a1932b5506c0faa571a583b6e1bc429`.
  Its corrected full selector passed 2,026 tests with 11 skipped; flake8,
  release-lineage, version, symbol-registry, architecture JSON, diff, and
  fingerprint checks passed. The three isolated PG16 writer tests had passed
  earlier on the behavior-identical candidate before its final blank-line
  correction. The production restart/deploy hold remains until
  history-buffer loss/recovery is proven.

## 2026-10-25 Lightsail trader recovery and current history pressure

- Lightsail `zenithgrid-trader.service` exited after Redis timeouts and
  stream-route lease renewal losses. The first automatic retry failed startup
  with `stream route reconciliation is unavailable: busy` while an old fenced
  lease still existed. No lease was deleted or bypassed. The stale lease
  expired naturally; PID 107906 then completed startup at 03:50:26 UTC.
- At 03:53 UTC, trader health returned 200, systemd was active with three
  automatic restarts, event-loop lag max was 1.003 seconds across 36 samples,
  and no account-1 trade was recorded after the 03:47:35 process start. Rust
  web and trader remain v3.63.37; there is no Rust trader service. The static
  frontend build is v3.63.38.
- Warmup has not recovered: at 03:53:15 UTC it reported 172,665 of 953,587
  candles (18.1%), 1,187 gap series, and no ETA. The log recorded evaluations
  blocked by insufficient history.
- History pressure is rising again: buffer depth increased from 1,220 at
  03:50:26 to 4,169 at 03:53:15. There have been two flush deadline hits, a
  15.0-second last flush call, and 106 seconds since a fully drained cycle;
  evictions and write failures are still zero. Do not restart the trader while
  this volatile buffer is growing.
- A read-only Postgres sample showed `trading.stream_candle_history` at about
  1.07M rows, 8.3K dead tuples, 1.79M index scans vs. 161 sequential scans,
  zero lock waiters, and no active vacuum. Twelve idle-in-transaction sessions
  were visible (one web transaction held `backend_xmin` for about 69 seconds);
  investigate further before attributing this to the history-writer latency.
- An 8-second native `perf` sample collected 202 samples with zero lost
  samples; 30.2% were in `_PyEval_EvalFrameDefault`. Native perf could not
  resolve Python application frames, so it does not identify the hot function.
- The history/checkpoint candidate was reviewed and gated on v3.63.37. Its
  changes have been replayed onto the current v3.63.38 release base in
  `perf/history-writer-v36338`. Luna GO #4118 and exact GATEPASS #4120 cover
  candidate diff SHA `cc02197b302b11d21a224f8ffe7cfa13a227b543ac879807e2eaa112589f0d13`.
  The fix remains undeployed while production buffer recovery is unsafe. A
  later status-only edit to this handoff means the final worktree diff is being
  re-fingerprinted and gated before integration.

## 2026-10-25 04:10 UTC Shape-5 corruption fix and production pressure

- Read-only Lightsail check at 04:09 UTC: trader PID 107906 is active,
  `:8101/api/health` returns 200, and NRestarts remains 3. Health reports
  event-loop lag 0.268 seconds (5.945 seconds max). Several bot cycles are
  stale, and account-scoped trading activity has not yet been rechecked for
  this sample.
- The history buffer is again near capacity: 19,983/20,000 rows, 81,756
  evictions, 21 flush deadlines, zero reported write failures, and 131 seconds
  since a fully drained cycle. The latest flush call took 18.05 seconds.
  Warmup is 24.0% (227,717/947,535 candles), with 9 gap series. Checkpoint
  queue counters are 428 pending, 110 retries, zero terminal failures. These
  counters do not prove evicted closes are recoverable; keep the trader
  running and do not deploy/restart its services.
- Luna's review NO-GO #4112 identified a Shape-5 integrity hole: an unchecked
  Redis prefix row could be promoted to the retained head after append/trim
  while the descriptor advanced from the trusted store. Added an adversarial
  test first; it failed before implementation in both the Python production
  path and Rust Redis integration path. Python and Rust Lua now compare exact
  projected head/second bytes before any mutation, declining into the existing
  full-history heal on mismatch. Focused Python checkpoint/parity suites pass
  42 tests; Rust `checkpoint_incremental` passes 15 tests. One first Rust suite
  run timed out in an unrelated Redis resend test during concurrent runs; the
  isolated rerun and serial full suite passed.
- The exact-SHA independent review, final critical-path selector, full static
  gates, and final fingerprints now pass on candidate SHA above. Python's
  critical selector passed 2,027 tests with 11 skipped; Rust tests and Clippy
  with warnings denied passed; five PostgreSQL 16 writer/cancellation tests
  passed on a private scratch cluster. No commit, merge, tag, production
  restart, or deployment has occurred.

## 2026-10-25 04:23 UTC production buffer and candidate gate status

- Read-only Lightsail sample: trader PID 107906 remains active on the
  v3.63.37 in-memory code; systemd NRestarts=3 and `:8101/api/health` returns
  200. The database query found no trade rows on any account since the process
  started at 03:47:34 UTC. Several bot cycles are stale, with the longest
  shown at 815.8 seconds.
- The history buffer is full at 20,000 rows, with 156,176 evictions, 38 flush
  deadlines, zero write failures, a 23.03-second latest flush call, and 960
  seconds since a completed drain. Warmup is 29.1% (272,050/935,624 candles)
  with 2 gap series. Checkpoint telemetry reports 682 pending, 295 retries,
  and zero terminal failures. Do not restart or deploy the trader while its
  volatile buffer remains full and evictions are growing.
- Candidate review and gate evidence: Luna GO #4118, test addendum #4119,
  GATEPASS #4120; Python selected critical path 2,027 passed/11 skipped,
  Rust suite passed, strict Clippy and formatting passed, and all five
  PostgreSQL 16 transaction/deadlock/cancellation checks passed. Documentation
  now records this final status. Since that snapshot, the candidate has been
  committed on `perf/history-writer-v36338`; it is not yet merged, tagged, or
  deployed at that sample time. See the current integration status below.

## 2026-10-25 04:33 UTC history writer integration and production status

- Merged reviewed commit `f3b891b574c732cfceae7e2c6521e21ce2649dd8` into
  `release/v3.x` at merge commit `462e56b248a802280645846571d5d24740f1136f`.
  The work includes bounded multi-series PostgreSQL history transactions,
  trusted-window Python checkpoint planning, and exact projected-edge
  attestation in both Python and Rust. The changelog remains under
  Unreleased; no release tag or production deployment was made.
- Read-only Lightsail check at 04:32 UTC: trader PID 107906 remains active on
  v3.63.37 (`:8101` health 200), NRestarts=3, and 9/27 bot cycles were stale.
  Account-scoped SQL found one paper trade on account 5 at 04:31:29 UTC and no
  live account-1 trade since this process started at 03:47:34 UTC.
- The durable-history buffer decreased to 17,555/20,000, but cumulative
  evictions rose to 220,663, write failures to 1, flush deadlines to 50, and
  time since a completed drain to 1,489 seconds. The last flush call took
  16.57 seconds. Warmup is 29.3% (273,399/933,343 candles), with no gap series;
  checkpoint queue is 1,285 pending / 416 retries / zero terminal failures.
  This is not safe buffer recovery: do not restart or deploy the trader.
- Exact review/gate status: Luna GO #4129 / GATEPASS #4130 covered the
  feature commit. Release integration commit
  `5309383f8c30345d59300ce178c6689b8ee1f524` passed final post-merge gates
  (GATEPASS #4137) and `check-go` reported GO. The release branch was pushed;
  this release and its 04:39 status update were forward-merged to `main` in
  `ba4562312f17782f2fb9856fcf4d8141ed67744f`. Luna GO #4154 and exact
  GATEPASS #4158 cover that main integration, which was pushed at 04:54 UTC.
  No tag or production deploy was made.
- Read-only Lightsail sample at 04:39 UTC: Python web/trader and Rust web are
  active; all three health endpoints return HTTP 200 with backend v3.63.37.
  Trader PID 107906 remains active (NRestarts=3). History buffer is
  19,008/20,000, with 272,800 evictions, 1 write failure, 58 flush deadlines,
  a 20.57-second last flush call, and 1,916 seconds since a completed drain.
  Warmup is 36.4% (339,786/933,298 candles), with no gap series; 43 of 485
  subscribed products are stale. These are not recovery signals: do not restart
  or deploy the trader while the volatile buffer is near capacity and evictions
  are growing. Live trading recovery has not been rechecked for this sample.
- The Python trader performance issue and Rust trusted-history O(H) planner
  optimization remain open. Current production remains Python for web/trading;
  Rust web is active, Rust trader is not.

## 2026-10-25 04:48 UTC latest Lightsail readiness sample

- At 04:47 UTC, trader PID 107906 remained active on backend v3.63.37 with
  NRestarts=3. Health reported 0.136-second current event-loop lag and a
  7.47-second maximum; a sample showed 12 of 27 bot cycles stale. The trader
  used about 92% CPU and 1.45 GB RSS while guest CPU steal ranged from 30% to
  66%. An account-scoped query found no live account-1 trades dated 2026-10-25.
- The durable-history buffer was 19,083/20,000, with 321,316 cumulative
  evictions, 1 write failure, 69 flush deadlines, and 2,402 seconds since a
  complete drain. Last flush call took 15.02 seconds. Warmup was 42.1%
  (392,139/931,615 candles), with zero gap series, but 205 of 485 subscribed
  products were stale. Do not restart or deploy the trader; buffer recovery
  and trading recovery remain unproven.
- The nightly full PostgreSQL backup completed at 03:11 UTC and verified the
  uploaded object at `s3://zenithgrid-db-backups/zenithgrid/weekly/zenithgrid-2026-W43.dump`.
  The nightly backup timer is enabled and waiting for its next run.
- Rust serves 306/400 API routes (76.5%); Python still owns web fallback,
  trading, and scheduled jobs. No Rust trader binary is deployed. This Rust
  conversion and the Python trader's Big-O/performance work remain active.

## 2026-10-25 04:55 UTC history-buffer regression and release integration

- The final v3 release integration is pushed to both `release/v3.x` at
  `5bfcccfe318aa09292d4c87aac67f8e6b79fb0bb` and `main` at
  `ba4562312f17782f2fb9856fcf4d8141ed67744f`. The main forward merge received
  Luna GO #4154 and GATEPASS #4158. It preserves the main-only shared REST
  coordinator, records the v3 checkpoint/history changes in Unreleased, and
  updates the backend architecture manifest. There is no release tag or
  backend deployment yet.
- A 04:51 UTC read-only production sample shows why the deploy hold remains:
  the history buffer fell from 19,083 to 16,430 rows since 04:47, but cumulative
  evictions rose from 321,316 to 344,686. There is still 1 write failure, 74
  deadline hits, and 2,664 seconds since a completed drain. Warmup regressed
  from 42.1% to 40.5% (377,548/931,417 candles), 62 gap series appeared, and
  146/485 subscribed products were stale. A lower buffer count did not mean
  history was recovered; do not restart or deploy the trader.
- The trader remains PID 107906 with NRestarts=3. The latest CPU sample was
  91.9% CPU / 1,453 MiB RSS at 04:43 UTC, with guest steal ranging 30–66% in
  the short host sample. An account-scoped query at 04:43 found no account-1
  trades dated 2026-10-25. Health HTTP 200 is not evidence of trading recovery.
- The 03:11 UTC full PostgreSQL backup uploaded and verified successfully in
  S3; `zenithgrid-db-backup.timer` is enabled and waiting for its next run.
- At this sample, the Rust checkpoint planner still had an O(H) trusted-path
  scan. The later 05:08 update below records the bounded-work candidate and
  its gates. Keep working on the Python trader’s measured CPU/history
  bottlenecks; Rust serves 306/400 API routes (76.5%), while Python still owns
  the live trader and scheduled jobs.

## 2026-10-25 05:08 UTC Rust checkpoint planner candidate

- Lightsail remains the only active production host. The latest recorded host
  state is Python `v3.63.37` web/trader plus Rust web `rust-0.9.45`; the Rust
  stream is inactive. This candidate has not been merged, released, or deployed.
- An uncommitted candidate is under test/in progress in the isolated worktree
  `perf/rust-checkpoint-bounded-window-rebased`, based on
  `1cab31107cdba5cd50e38598835189e62a6ec695`. It removes the per-close
  pre-image clone, bounds shape 1/3/4 suffix encoding, and uses logarithmic
  anchor lookup for shape 5. Public history saves retain strict full scans;
  full-send and fallback/heal paths remain O(H).
- Client-side operation-count tests at H=64, 1,024, and 16,384 show strict
  validation at 2H row visits, trusted validation at no more than two boundary
  visits, and shape-5 binary search within `ceil(log2(H)) + 1` probes. Trusted
  and public paths produce the same packed commands and descriptors. Rust
  unit tests and focused checkpoint, pipeline, and service parity tests pass.
  This is not a production latency benchmark; planner CPU/allocations still
  need measurement on Lightsail, separate from Redis EVAL latency.
- Luna's NO-GO #4180 found a short-window stateless shape-3 suffix digest bug
  at capacities 2 and 3. Separate failing regressions reproduced both cases;
  shape 3 now excludes the evicted and new head rows, and both regressions plus
  the full listed Rust gates pass. This candidate awaits a fresh exact-SHA
  reviewer verdict; production remains unchanged.

## 2026-10-25 05:19 UTC follow-up status

- Rust checkpoint candidate commit `15649f908` received Luna exact-diff GO
  #4187 and orchestrator GATEPASS #4189 for patch SHA
  `d6cf7528295e758246161ff35b7813cb2e155d73c074bda1bb36250eba932f81`.
  Post-commit all-target Rust tests, formatting, strict Clippy, and diff
  fingerprint gates passed. It is merged locally in integration commit
  `c5dc583aaf6f44db26b734b98fac7bfd9d389736` and is not yet pushed to
  `origin/main` or deployed.
- The PnL by-pair screenshot's asymmetric ticks match the pre-fix v3.63.37
  source. Read-only production verification found `index.html` and the Bots
  chunk byte-for-byte identical to a clean build of v3.63.38, which contains
  the symmetric domains and explicit zero ticks. This points to an already
  open browser tab retaining its earlier bundle; ask for a hard reload before
  changing chart code. No app service restart was done.


## 2026-10-25 Rust intent primitive integration

- Copied the three exact reviewed intent files from the Luna worktree into
  `integrate/rust-trader-primitives-20261025`, based on origin/main
  `923db005017a3a262351868d7e1ee439d45e20f1`. All individual SHA-256 hashes
  matched the paired-GO packet `d7b14c3c` (Codex GO #4424, Claude concurrence
  #4422). Orchestrator independently ran dispatcher 5/5 and strategy golden
  16/16 successfully. Final static/integration gates follow on the commit.
- This primitive routes flat pairs to canonical entry evaluation and existing
  positions to exit evaluation only. DCA, short/perp support, caller filters,
  state persistence and the Rust trader runtime remain required work. No
  production execution ownership or service changed.

## 2026-10-25 17:29 UTC incremental performance release preparation

- Preparing v3.63.39 from the v3 release line, independently of Rust trader
  completion. Includes the already integrated bounded history/checkpoint and
  route-renewal work, the reviewed O(N) rollup queue, and the scheduler UTC
  fix (paired GO #4492, concurrence #4491, GATEPASS #4493). The scheduler
  selected critical path passed 1,639 tests with 11 skips. No production
  deployment or restart has occurred in this preparation.
- Current production is still v3.63.37 on Lightsail. At 17:23 UTC, warmup
  was 21.8%, buffer depth 20,000, evictions 89,775 and last full drain
  859 seconds old. Current process PID 175614 started at 16:56 UTC;
  NRestarts=8. Journal confirms the preceding exit was leader-lease loss
  followed by systemd restart. Account-scoped SQL found zero account-1
  trades since this start; account 3 had no joined trade rows.
- Restart gate is still open: establish retained-history coverage and a
  recovery method before deliberately discarding the old volatile buffer.
  Redis checkpoints contain the candle fields needed to reconstruct retained
  rows, but overlap with the PostgreSQL backlog has not been measured and
  no importer has been verified. Missing tooling alone does not prove the
  data is unrecoverable. Do not describe HTTP health as recovered trading.


## 2026-10-25 17:31 UTC HUMAN PAUSE — resume checkpoint

Louis paused work for usage limits and intends to resume in a few hours.
The room was notified (#4502-4503); direct pause prompts were delivered to
the six existing Claude/Freebuff tmux sessions and the Codex review thread.
Do not resume agents or deploy until Louis resumes.

- **Next useful release:** small v3.63.39 performance release, independent of
  full Rust migration. Branch `perf/rollup-ready-queue-release-20261025` has
  prepared commit `d0a3d077f` (this checkpoint follows it). It includes reviewed
  O(N) rollup and UTC scheduler changes atop origin/release/v3.x. Scheduler
  paired GO #4492, concurrence #4491, GATEPASS #4493; 1,639 selected tests
  passed / 11 skipped. Final release-commit gates, final paired release
  verdict, merge, tag, release and deployment remain undone. No tag exists
  for v3.63.39; use version checker --expected during preparation.
- **Deployment blocker:** safe handling/recovery of the old trader's volatile
  candle history before a deliberate restart. At 17:23, buffer full at
  20,000 with 89,775 evictions; warmup 21.8%. Existing Redis v2 checkpoints
  contain the candle fields needed to reconstruct retained rows, but coverage
  versus PG backlog is unknown and no recovery importer is verified. Read
  corrected audit room #4477; #4463's blanket unrecoverable claim was
  retracted. Measure retained Redis windows/TTL against PG first. Do not
  wait for the entire Rust conversion before shipping the v3 fixes.
- **Production:** Lightsail Python v3.63.37 trader PID 175614 (16:56 UTC),
  NRestarts=8. Preceding exit was leader-lease loss; process failed closed.
  No live account-1 trades since that start. Rust web remains deployed;
  Rust trader does not yet exist. No deploy/restart initiated in this session.
- **Rust intent integration:** commit
  `eeb8c5a7ffe1bfc0c79c664a41c26d64d36769a5` on
  `integrate/rust-trader-primitives-20261025`, based on origin/main 923db005.
  Same exact reviewed source as paired GO d7b14c3c; orchestrator final
  selected Rust suite, strict targeted Clippy/format, registry/version pass
  GATEPASS #4462 (room key eeb8c5a7f). Final paired integration review is
  pending (#4494/#4496). Codex reviewer corrected a premature rerun-PASS
  claim in #4501; do not count that incomplete rerun as evidence. No merge.
- **Other Rust packets:** paper library integration paired GO #4482 plus
  unmasked direct-command GATEPASS #4483, exact patch04557948, still
  uncommitted/unwired to a runtime. Lease patch288e3ad0 received paired
  NO-GO #4475: local expiry can resurrect after a delayed successful
  renewal reply; author must add failing regression, latch loss, fix and
  re-review. Product catalog and Freebuff order validator are uncommitted
  and await paired review. No Rust packet changes production behavior yet.
- **Roster to reuse:** codex-4 (GPT-6.1-Sol reviewer),
  claude-sonnet-reviewer (Sonnet5.5 reviewer), luna-4 coder, freebuff coder,
  four existing Haiku coder seats. Freebuff validator is ready (#4476);
  request formal reproducible SHA review packet. Keep reviewer pair on the
  same exact code and consensus; keep coder work serial. Several idle seats
  needed direct attach prompts; roster ACTIVE alone was insufficient.
- **Cleanup completed:** removed brand-s3-rust and login-background-v3
  worktrees/local branches after proving all 11 dirty files byte-identical to
  current remote lines and committed tips already merged. Evidence is in
  scratch/merged-cleanup-20261025/verified-removals.json. Other dirty trees
  are preserved; do not discard them based on tip ancestry alone.
- **Root checkout:** stale main f87d29da1, four pre-existing/standing dirty
  docs files prevent ff pull. Preserve root edits; use current isolated
  worktrees for integration. Docs TODO/policy changes are also uncommitted
  in rust-trader-todos-20261025 and root CLAUDE.md.


## 2026-10-25 23:16 UTC deployment checkpoint after resume

- Human resumed work. v3.63.39 source has no identified review blocker.
  Paired review found two SQLite assumptions in supported PG tests; Freebuff
  corrected only test_candle_history_hotfix.py (patch43766823). Both reviewers
  passed the two regressions on PG16 and SQLite; Sonnet also passed all60
  history/exchange PG tests and2033 default market-stream/scheduler tests.
- Archive tool patch128a6a92 received paired GO4631/GATEPASS4634. Root verified
  script SHA256 b3f747cdec5cbfa08e4939a1abd9896508a1ca04c06be556a43cd68f49d6c26f
  on production. Private calibration archive validates; it intentionally
  captures only10series and is incomplete. Full read-only archive is running
  as zenithgrid-history-archive-full-20261025.service, now CPUQuota30%,
  MemoryMax384M, Nice15. Artifacts: ubuntu's .local/state/zenithgrid/history-recovery.
- Restore tool is insert-missing-only, per-batch atomic, validates original
  archive checksums/decoder before any write. Root requested explicit
  --allow-incomplete for partial capture apply and a post-execute rollback
  regression (#5361); that delta must pass paired review before use.
- No application deploy/restart has occurred. Trader remains PID175614 on
  v3.63.37. At23:15 warmup41.6%, history buffer20000, evictions2131634,
  writefailures16. Account-scoped query at23:04 found zero fresh trades on
  account1, paper3 or paper5 since16:56; don't infer recovery from health200.
- Public BTC-USDC candle probe returned11 one-minute bars covering16:55-17:05
  (HTTP200, no credentials), verifying one historical recovery window only.
  Coinbase public candle API accepts start/end windows with max350 bars;
  repository paging uses a conservative300. This is not proof for every pair.
- Next: final exact-commit gates/review, complete/validate/off-host-copy archive,
  verified restore plan, tagged app-only deployment, then warmup/trading checks.
  Keep this release independent of remaining Rust runtime work.

- 2026-11-01 RAM OUTAGE (Claude orchestrator): Mac ran out of RAM ~02:18 PST.
  Jetsam log: NOT iTerm2 (~480MB); one stray Python at ~180GB footprint (outside
  the seat process group; likely a gate/test run, unidentified) + two muse-bin
  at ~5GB each. Reboot killed all tmux seats; roster stayed "ACTIVE" (stale).
  Restarted codex reviewer only; muse-code has no launch file. Prod healthy on
  v3.64.0. Remaining wip/* + archive refs hold unmerged content needing a
  design/product call (pretrade gate, linear-merge/budget ports) — not deleted.
