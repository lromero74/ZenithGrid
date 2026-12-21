# ZenithGrid Work Queue — canonical, as of Dec 20, 2026 (v5.0.22 release cut)

**This file is the canonical queue.** It lives in the repo so any agent
with only GitHub access can pick the work up cold (the disaster-recovery
requirement: a fresh host + GitHub access alone must suffice to
continue). Any local working copies (including the build VM's old
deploy-workspace queue) defer to this file. Design of record for the
trade-hold build: `trade-hold/` in this directory (committee
DECISIONS.md, decisions 1–34, FINAL — note it is a different document
from the older architectural log at `docs/DECISIONS.md`).

Standing gates at every step: fetch first; feature branches only,
never main; ponytail (smallest complete change); TDD with failing
tests first (trade-hold decision 17: non-masking tests, no live
external calls in tests); zero failures AND zero warnings on the
final SHA (`python3 scripts/select_tests.py --run`); Python/Rust
parity for anything both stacks serve; no real trading ever.

**Continuity contract (standing rule, Dec 19, 2026): `docs/HANDOFF.md`
is updated on EVERY push.** Whoever pushes work to this repo updates
HANDOFF.md in the same PR (or a same-batch docs PR). A push without a
HANDOFF update leaves the next agent a stale map, and the next agent
may have nothing but this repo to start from. For the same reason,
everything in HANDOFF.md and this queue is written **self-contained
for a reader with only GitHub access**: no load-bearing references to
any local workspace, scratch directory, or staged artifact. Where
in-flight work touches something that exists only on one machine,
that thing is disposable, and the from-repo path (tag + repo tooling
+ repo runbook) is stated instead.


**Release v5.0.22 / rust-0.9.94 (cut Dec 20, 2026)** closes the
v5.0.21 rollout in one supervised train: PR #139
(DetachedInstanceError snapshot-cache fix), PR #141 (bot-deletion
ledger guard), PR #142 (the Phase 0 stack — migration 120 + Rust
latest-capture semantics — superseding PRs #92/#132, both now
closed; the item-1 Rust SUM blocker below is RESOLVED by it),
PR #143 (Rust portfolio price labeling + fallback pricing, the
rust-0.9.93 activation-smoke failure), and migration 122
(PR #138) all ship together via the manual migration sequence in
item 1, followed by rust-0.9.94 activation and bench. Full
record: the dated v5.0.22 section at the top of
`docs/HANDOFF.md`.

## 1. Trade-hold build train (Phases 0–7) — the main line

Design: `trade-hold/FINAL-SYNTHESIS.md` + `FINAL-SYNTHESIS-ADDENDUM.md`
(phase list as amended; Phase 6 was struck by decision 23).

- **Phase 1 (waterfall fixes F1–F7, Python): MERGED** as PR #91
  (merge `0d84fd7a9`, CI green). NOT deployed — see the train rule
  below.
- **Phase 0 (append-only balance vintages, migration 120): PR #92,
  OPEN, unmerged BY DESIGN.** Its CI is red only because the test
  selector exits 2 on UNCOVERED migration files before running any
  test — structural for migration PRs, explained on the PR.
  *Why held:* zgctl refuses any release whose diff contains a
  migration file. Migration releases deploy only via the supervised
  manual sequence (pg_dump → stop web+trader → host checkout of the
  tag → `update.py --migrate-only --no-backup` → verify schema →
  frontend activate → Rust activate → `zgctl restart web trader
  --yes` → verify → seed `~/.zenithgrid/zgctl-deploy.json`). Never
  run plain `update.py --yes` on production (it git-pulls main);
  the migrate-only form, with PostgreSQL alone running and every
  writer stopped, after a verified backup, is the only sanctioned
  path. Never merge #92 casually and never improvise the sequence
  unsupervised.
  *Second hold on Phase 0 (added Dec 19, 2026, records audit):*
  migration 120 makes multiple same-day balance captures normal
  (append-only vintages, one `snapshot_date` per day). Python reads
  a day's balance as the LATEST capture (max `id` per account/day);
  the Rust reports/system routes still SUM every vintage for the
  day, which double-counts as soon as a second capture exists and
  would distort balances, goal history, and annualized returns.
  The Rust SUM → latest-capture fix is owed by the ship chain and
  must land BEFORE migration 120 runs. Static finding (external
  review, Dec 19); no production data involved.
- **Rust parity for reports.rs is a hard predecessor**: Phase 1's
  Python coverage semantics must be ported to the Rust route before
  the train ships (the Dec 19 code-quality review's top finding —
  the live Rust-served expenses route still runs the pre-F1–F7
  math). **The port has landed** in the F1–F7 parity PR (branch
  `fix/reports-rs-f1f7-parity`): `backend-rs/src/routes/reports.rs`
  now mirrors the Python waterfall (negative values flow through,
  gated-not-blocked cascade, one status vocabulary across the zero
  balance boundary, F4 run-rate income and average-balance return),
  and `parity/route_ledger.json` was regenerated in the same change.
  What remains is the ship chain in item 2 (merge, new rust tag,
  gate-4 full parity rerun, Python deploy, Rust activation, bench).
- **The Python train is frozen as one train.** Any Python deploy
  restarts web+trader onto current main, which contains Phase 1's
  math (needs Phase 0's migration + the Rust parity above) and
  PR #94's Python half. So no Python deploy of any kind until the
  Phase 0 sequence runs. Frontend-only activations are unaffected.
- Later phases sequence after the train ships: Phase 2 (trade holds
  core, decisions 1–11), Phase 3 (locale calendars, decisions
  13/13b), Phase 4 (decision 12-R + learning + settlement/allocation,
  decisions 32–33), Phase 5 (coverage-loss witness layer, decisions
  15/25/26), Phase 7 (decision-18 completions: realized-gains
  ledger, trend verdict, scheduled-withdrawal netting).

## 2. rust-0.9.92 — gate 4 run COMPLETED, activation refused; do NOT activate these binaries

**Dec 20, 2026 update:** the successor train is cut — **v5.0.21 /
rust-0.9.93** from main `f40ec47c4` (PRs #107, #119, #122, #124,
#127, #130, #133 merged; route ledger current at 417 routes).
Gate 4 runs on the new release SHA; on green, the train deploys
(Python via zgctl, then rust-0.9.93 activation) and this item
closes with the 0.9.93 bench. rust-0.9.92 stays refused
permanently — it is superseded, not repaired.

PR #94 merged (merge `731a898b8`); release v5.0.20 (commit
`4112cc1f3`); **frontend v5.0.20 is LIVE** (local build, restart-free
activation, verified via /build-info.json). The Rust release
**rust-0.9.92 is tagged on the release commit and built, but NOT
activated** — and it must stay that way: the binaries embody the
pre-F1–F7 reports math (below). A staged file set exists on the
build VM; it is **disposable** — the tag is the artifact of record.

*Gate 4 outcome (run completed Dec 19):* ship-rust gate 4 requires
the FULL parity suite green on the release SHA — fail-closed, no
exceptions. Route (a), a full-mode CI dispatch, is blocked by a
known xdist defect in `parity/test_admin.py`; affected-mode runs do
not satisfy the gate. Route (b) — serial run, non-root test user,
PG16 parity cluster, `cd parity && ../backend/venv/bin/python3 -m
pytest -q` — **completed: 4 failed, 3164 passed in 42:06.**
Classification:

- `parity/test_reports.py::test_list_expenses` — REAL,
  deterministic. `backend-rs/src/routes/reports.rs` still uses the
  pre-F1–F7 coverage waterfall (zero-clamps `income_after_tax` /
  `shortfall` / `income_earmarked`) where Python (Phase 1, PR #91)
  now flows negative values through. No Rust release from this line
  passes gate 4 until the port lands.
- `parity/test_ledger.py` (2 tests) — REAL, small: committed
  `parity/route_ledger.json` is stale by one route,
  `GET /api/system/maintenance-window` (PR #94 added it without
  regenerating the ledger; 416 generated vs 415 committed). The
  route is Python-only (`rust: false`); no Rust routing or
  nginx-map impact. Fix: `pytest parity --write-ledger`, commit.
- `parity/test_cycle_intents.py::test_rust_bin_rebuilds_on_source_change`
  — ENVIRONMENTAL: `os.utime` PermissionError when the checkout is
  owned by a different uid than the test user. Run parity from a
  checkout owned by the test user.

The `pair`-fixture error that masked the first route-(b) attempt is
also diagnosed and closed: the fixture chain dies in the `database`
fixture when the parity Postgres cluster cannot start; observed
cause was a full `/tmp` (512M tmpfs) — `pg_ctl` FATAL "could not
write lock file /tmp/.s.PGSQL.55432.lock: No space left on device",
the space held by a leftover apt state directory from an
interrupted system `apt-get update`. Freeing `/tmp` made
`parity/test_untradable_positions.py` pass 4/4. Never a code
regression.

*Second blocker (independent of gate 4):*
`deployment/rust/activate-rust-release.sh` refuses unless the Rust
`/api/health` version equals the Python web version. Python web
reports v5.0.19; the rust-0.9.92 binary reports v5.0.20. The Python
side of v5.0.20 must deploy first (the normal zgctl step for the
tag) before any activation of a v5.0.20-line Rust binary.

*Unblock order:*
1. ~~Port the F1–F7 coverage semantics to
   `backend-rs/src/routes/reports.rs` (mirror
   `backend/app/services/expense_service.py` as merged in PR #91;
   parity scenarios are the spec) AND regenerate
   `parity/route_ledger.json` — in one change. **Status (Dec 19,
   2026, records audit): this port is PR #107, OPEN and in flight
   under the ship chain.** Two more ship-chain Rust items block
   gate 4 / the train and are tracked with it: (a) the
   migration-120 SUM → latest-capture fix (item 1 — must land
   before migration 120 runs); (b) the PR #101 Rust mirrors —
   `partial`/`errors` markers in `backend-rs/src/routes/accounts.rs`
   and the `budget_data_available` bot-stats fields — whose absence
   surfaced as 9 parity failures on PR #107's CI run (pre-existing
   drift from PR #101, not caused by #107). **Update (Dec 19,
   ship chain): the (b) mirrors are now FIXED in
   `backend-rs/src/routes/bots.rs` / `accounts.rs` (branch
   `fix/wave1-rust-parity-mirrors`); the two affected parity files
   (`parity/test_bots_detail.py`, `parity/test_exchange_reads.py`)
   are fully green locally (259 passed).** (c) the Rust mirror of
   step 1c's soft-ceiling disabled-path `int(... or 1)` coercion
   (`backend-rs/src/engine/signal/soft_ceiling.rs`) — main's
   `golden_signal_buy` failed on it after PR #128 regenerated the
   fixture from the new Python; FIXED by PR #130 (ship chain),
   proven pre-existing on pristine main first. **Update (Dec 19, ship chain): PR #122 (the (b) mirrors) has MERGED; the F1–F7 port itself is this PR (#107), landing with this merge.**

2. Cut the NEXT rust tag from the fixed main (never activate the
   0.9.92 binaries) and rebuild via `deployment/rust/ship-rust.sh`
   gates 1–3, 5–6.
3. Re-run gate 4 route (b) on that SHA from a test-user-owned
   checkout with a free `/tmp`; require 0 failures.
4. Deploy Python v5.0.20 (zgctl) if not already live, then upload +
   activate the new Rust release with
   `deployment/rust/activate-rust-release.sh`, verify live (both
   /api/health roles, /build-info.json, untradable-positions route
   returning `kind`), and run the bench step (item 5).

Until a fixed Rust release activates, PR #94's badge fix is **not
visible live**: the untradable-positions route is Rust-served, and
the frontend defaults a missing `kind` to `"dead"` (today's
behavior). No `fedora-deploy` commit status exists for v5.0.20 (no
zgctl deploy ran — same as v5.0.19).

## 3. PR #90 — $0-pricing fallback (decision 29): MERGED, deploy rides the train

Fully gated, CI green, **MERGED Dec 19, 2026** (head was
`8ce3c73b1`; corrected by the Dec 19 records audit — this item
previously said OPEN). Holdings missing from
the Coinbase bulk price list get an exchange-feed fallback price,
labeled wherever shown. *Why held:* its Python half cannot deploy
without pulling the frozen Python train (item 1), and the frontend
label is meaningless without the backend `price_source`. Ships with
the train; afterwards, live-verify read-only on the Paper Trading
account (id 3) Portfolio page: bulk-missing holdings show real prices
labeled "via exchange feed" and the total no longer undercounts
(~$100–300 on Dec 18 evidence).

**Update (Dec 20, 2026 — pacing parity gap found and fixed):** a
committee check exercised both stacks' fallback paths with fake
transports. Python's bounds hold under concurrency (single-flight
cache + paced pool: max 4 in flight, 200ms emission interval, 60s
global 429 cooldown). The Rust port (PR #143) replicated the
caches but NOT the pacing: no concurrency bound, no in-flight
dedup, no 429 cooldown, so concurrent portfolio views could
multiply ticker calls when catalog coverage degrades. Fixed on
branch `fix/rust-public-price-pacing` (process-global price gate
under `public_mid_price`: single-flight, max 4 in flight, 200ms
pacing, 60s fail-fast 429 cooldown; fake-transport tests only).
That branch is based on origin/main `6ec7432fd` and is **not in
the v5.0.22 cut** — the coordinator decides whether the train
re-cuts to include it.

**Update (Dec 20, 2026 — cancellation defect in the price gate
found and fixed):** an external review of PR #144 as merged
(`4fc94c739`) found that the gate's in-flight entry was removed
only by its creator after its own await settled: a creator
cancelled mid-fetch stranded the entry and the fetch's semaphore
permit forever (four abandoned lookups stalled all other prices),
and a follower-completed result, errors included, was served from
the map past the price cache's TTL. Fixed on branch
`fix/price-gate-cancellation` (creator holds the entry through a
Drop guard; entry removed on settle or drop; three cancellation
regression scenarios red-first, fake transports only). The parent
has decided the release re-cuts from main on resume, so the fix
enters the cut automatically; see the top HANDOFF section.

## 4. PR #81 — dependency hygiene: gate unrun

OPEN (head `35276eb07`): 17 requirements pinned freeze-diff-proven,
`.github/dependabot.yml`, report-only audit jobs. The gate has never
had a clean run — the shared build box never went idle long enough.
Merge ONLY on a real solo green `select_tests.py --run` summary in a
fresh worktree at that head; verify the remote branch is deleted
after merging. Standing practice for dependabot PRs: merge when CI
is green, verify branch deletion.

## 5. Bench records (rust-0.9.91 DONE; next release's bench owed)

Warmup reached **100.0% of candles (700,845/700,845)** on its own as
the Dec 19 Coinbase maintenance window ended (~10:35 PST); the
`complete` flag is still false (1 gap series; the series set
re-based). The trader was never restarted to get there. Latest
stream-health read (Dec 19, around the item 2 parity work): 1787/1806
series ready, gap 0 — warmup is progressing on its own.

- **rust-0.9.91 bench: DONE.** `docs/rust_perf/rust-0.9.91.json`
  recorded (135 routes, measured on the prod host while rust-0.9.91
  was the live release) and `docs/RUST_PERF.md` regenerated.
- **rust-0.9.92 bench: still owed, post-activation.** No bench
  exists for 0.9.92 and none can: the bench measures the live
  release, and 0.9.92 will never go live (item 2). The bench owed is
  for the NEXT rust release — run `bench_routes.py` on the host
  right after its activation, then commit
  `docs/rust_perf/<tag>.json` + regenerated `docs/RUST_PERF.md` on a
  bench branch (the PR #70 pattern).

## 6. Code-quality review - fix order APPROVED; waves 1-2 executing

Findings: **39 findings (4 critical, 9 high, 15 medium, 11 low)**
in `code-quality-review-2026-12-19/` (FINDINGS.md + three member
memos). Louis approved the proposed 7-step fix order on Dec 19,
2026 (blanket go). No deploys in either wave.

- **Step 1 (Rust F1-F7 re-port):** owned by the ship chain - see
  item 2.
- **Steps 2-5: DONE (wave 1)** - PR #100 (frontend cross-account
  guards, FE H1-H3), PR #101 (fail-open reporting surfaces,
  Python H3/H4 + FE M4), PR #102 (goal/coverage account scoping,
  Python H1/H2 + bulk-delete scoping), PR #103 (fail-closed buy
  path, Python C2/C1).
- **Step 6 (backend-owned aggregates, FE M1/M2/M3): DONE**
  (wave 2): Dashboard profit/win rate read the existing
  `/positions/completed/stats` SQL aggregate; the speculative
  bucket endpoint returns `realized_pnl_usd` (SQL sum over the
  account's snapshot-flagged closed positions); pnl-timeseries
  gained `range_key` + a `range_stats` block (range totals,
  by_pair, most_profitable_bot). Capped client sums deleted.
  **Follow-up for the Rust-owning stream:** production serves
  pnl-timeseries from Rust, which does not emit `range_stats`
  yet; PnLChart falls back to its client computation (now in
  `PnLChart.stats.ts`) until the Rust port lands — port
  `range_stats` there and the fallback can go. **Update (Dec 19,
  ship chain): the Rust port has LANDED in the ship chain's
  range-stats PR (`backend-rs/src/routes/positions.rs` mirrors
  `pnl_service.build_range_stats` / `empty_range_stats` /
  `pnl_range_cutoff` over the summary rows, all three response
  shapes); the five `test_pnl_timeseries` parity cases that were
  red on every in-flight ship-chain branch go green with it. The
  PnLChart client fallback can go in a follow-up once the ported
  binary is live.**
- **Step 7 hygiene: IN FLIGHT** (wave 2), small PRs in findings
  order: R-6 catalog guard **DONE** (generator
  `scripts/gen_bot_strategy_data.py` + freshness test, the PR #93
  news pattern; regeneration fixed real drift: the three
  thin-book exit parameters were missing from
  `bot_strategy_data.json`); FE L4 dead code **DONE** (dead
  blacklist-liquidation hook module, coinIdMap.ts, two dead
  helpers in advancedConditionHelpers.ts); Python M1
  (indicator_based.py half) **DONE** (bidirectional budget total
  now arrives as `bot_total_budget`, resolved from the Bot row via
  `Bot.get_reserved_balance`; the config `budget_percentage` copy
  and its 10.0 default are gone, and an aggregate with no resolved
  budget fails closed — note the branch is currently reachable
  only in tests: no production caller passes the `aggregate_*_value`
  kwargs it keys on, so live bidirectional sizing still uses the
  balance fallback; wiring the aggregate through is a
  trading-behavior decision for the owners, not a quality fix);
  FE M5 + FE L2 (DCA multiplier dedup +
  calculateDCABudget zero guard); Python M3 (un-mask
  reports-router tests) **DONE** (one envelope test kept; the
  second masked test deleted; real-number coverage tests added —
  wave 1 had already added the real balance-scoping class);
  Python M2 (indicator failure fail-fast) **DONE** (a calculation
  exception marks the timeframe's indicators invalid and the sell
  path skips the cycle; no more fabricated neutral values; force
  sells exempt) — **with a follow-up fix IN FLIGHT (Dec 19, 2026,
  records audit):** external review found the skip also bypasses
  the price-based protective exits inside `should_sell()` (fixed
  and trailing stops need only price + position fields), so a
  persistent indicator fault can leave a crossed stop unhonored.
  The fix evaluates the price-based stops even when a timeframe's
  indicators are invalid, while indicator-driven exits still skip
  the cycle; it is building as its own PR (no PR opened yet as of
  this audit) and merges to main under the full gates, riding the
  ship train. No deploy yet;
  Python L1 (MT5 stale-equity marker) **DONE** (the float contract
  stays, but failures log at ERROR and the new equity_staleness()
  accessor exposes {is_stale, last_fresh_at, age_seconds});
  FE M5 + FE L2 (DCA dedup + zero-budget null) **DONE** (one
  multiplier implementation; unknown-type case aligned to the
  backend authority; auto-calc no longer writes fabricated sizes
  into zero-budget configs);
  FE M6 (read-only expense row dedup) **DONE** (one
  ExpenseRowDisplay for both paths; read-only rows regain the
  Blocked branch and monthly-contribution line);
  FE M7 + M8 **DONE** (pctOfMax zero-ceiling guards in the
  rebalancer display; ≥40px tap targets + aria-labels on the
  Reports mobile actions, PropGuard refresh, USDebtCard history);
  FE L1 **DONE** (plain 2dp USD display routed through formatUsd
  across 10 files; compact-axis, sub-cent-tier, 0-decimal-target,
  and sign-prefix sites deliberately kept and documented on the
  PR); Python L2
  (news_sources.py split) **DONE** (per-family modules
  news_categories / news_sources / video_sources, data identical,
  file-size exemption retired, generated catalog header-only
  diff). **Wave 2's findings are now all merged or explicitly
  deferred above.**
- **M2 follow-up (protective-exit regression) DONE in Python:**
  the M2 skip also blocked the price-based protective exits inside
  `should_sell` (pattern TSL, percentage trailing/fixed stops), so
  a persistent indicator fault disabled stop-losses indefinitely.
  `_resolve_sell_decision` now runs the strategy's protective-only
  evaluation (`IndicatorBasedStrategy.should_sell_protective`:
  speculative max-hold, pattern exit, percentage exit) on
  invalid-indicator cycles and honors a breached stop;
  indicator-driven exits stay skipped and force sells stay exempt.
  **Rust divergence (ship-chain owns):**
  `backend-rs/src/engine/signal/sell_decision.rs` has no
  `indicators_valid` guard at all — Rust still evaluates fully on a
  faulted cycle; port the guard and the protective-only evaluation
  together for parity. **Resolved (Dec 19, ship chain):** the port
  landed as PR #126 (merged); `golden_signal_sell` is green on
  main. The divergence was first surfaced by PR #119's CI
  (2026-12-19): the Python M2 change (PR #111) emits
  `{timeframe}_indicators_valid` markers the Rust mirror did not
  emit, failing the Rust golden tests on any PR whose selector
  set runs the Rust leg (PR #119 was the first — it touches the
  generated news_static.rs); PR #119's own diff is news-data
  only and its backend selector set passed in full (4,516
  tests). With the port merged, PR #119 is unblocked.
- **Deferred, deliberately:** Python M1's second site
  (`services/rebalance/rebalancer_gates.py`) - the rebalance
  package is owned by the deal-exchange build (item 12), whose
  resolver design supersedes that re-derivation. Python M4 (729
  over-length functions) and the Python L2 test-file splits -
  split as files are next touched, per the memo's own direction.
  Frontend L3 file-size pressure (Settings.tsx, DealChart.tsx,
  ArticleReaderContext.tsx) - queued in docs/TECH_DEBT.md. Rust
  R-7/R-9-R-12 - belong to Rust-owning streams; wave 2 does not
  touch the Rust tree.
- **Still owed:** wave 1 merged on targeted-local + CI green; the
  full local backend and frontend suites are owed as a
  belt-and-braces run on current main when the shared build box
  is idle (it has not been idle yet).

## 7. Security / DR consensus items 5–12

From `security-and-dr/MASTER-PLAN.md` (batch 1 items 1–4 are done:
header parity/CSP dedupe, installer SHA256SUMS, dependabot + audits
via PR #81, .env backup prune). Remaining, in consensus order:
(5) ENVIRONMENT=production, paper-test first; (6) refresh-token
reuse detection, both stacks; (7) API key-scope re-probe sweep;
(8) PropGuard extension; (9) auth/admin audit events; (10) WebSocket
auth via Sec-WebSocket-Protocol, both stacks; (11) httpOnly cookie
migration (after 6); (12) opportunistic items. DR plan:
`security-and-dr/RECOVERY-PLAN.md` (phases 1 done; 2 = fedora-build
CI, 3 = setup.py recovery mode, 4 = drills D-1 → D-3 → D-2 → D-4).
Do NOT re-flag: Coinbase API key scope (closed by the maintainer
Dec 17), DR key placement on host + backup drive (intentional
redundancy), S3 off-site backups (on hold, item 11).

## 8. Desktop build pipeline — designed, not yet commissioned

Every tagged web release should get matching desktop builds
(Windows/macOS/Linux) at the same cadence. Options investigation is
complete: `desktop-build-options/` (Windows leg = the production
host's already-running Windows VirtualBox VM, provisioned once;
macOS leg = the maintainer's Mac, the only parallel-compile leg;
Linux leg = the build VM; dual-tag + local publisher design). Not
yet built. Blockers: the Windows VM provisioning session is a
keyboard item (item 9) — toolchain install, Defender exclusion,
control channel, build-ready snapshot — and the CPU-cap decision
for building on the shared production host is the maintainer's
call. The publisher uploads release assets through the GitHub REST
API (`uploads.github.com`); any credential with Contents read/write
on this repo works. (On the current build VM the API is reached
through a vault-surrogate helper that still needs
`uploads.github.com` added to its allowed hosts — a local-tooling
detail, not a design dependency.) The installer workflow's own
publish fix is already merged (PR #88).

## 9. Keyboard items — maintainer at a keyboard, raised when stopped

- One-time interactive GPG key publish to seed `gpg-key/` on the DR
  drive, with an end-to-end bundle decrypt/restore test in the same
  sitting (unblocks the DR secrets chain; see RECOVERY-PLAN.md).
- D-4 solo recovery runbook walkthrough.
- Review the rendered arm-toggle states (trade-hold decision 25
  verification step).
- Windows VM provisioning session (item 8).

## 10. Pinned review — decision 31 (after the trade-hold build ships)

The 24h transfer-sync cadence stays for v1. Once the build ships,
review the audit log's `occurred_at` vs `detected_at` pairs for the
real detection-lag distribution and revisit the cadence on that
evidence.

## 11. Longer horizon

- **PostgreSQL 16 → 18**: deliberate, separately gated project in
  2027 (16 is supported to Nov 9, 2028); bootstrap stays pinned to
  16 until then.
- **S3 off-site backups: ON HOLD** (maintainer, cost). Do not
  re-propose as urgent.

## 12. Deal-exchange rebalancing — design FINAL; build COMPLETE (steps 0, 1a–1f and 2 all merged: PRs #104, #123, #125, #128, #129, #131, #134, #135, #136, and step 1f in this PR); flag still OFF, nothing deployed

Commissioned by Louis Dec 19, 2026 (voice call): replace
percent-first bot-group rebalancing with a deal-slot exchange
(borrowed slots, derived effective %, config read-only, sizing
untouched). Committee design is COMPLETE and adversarially reviewed:
`deal-exchange-rebalancing/SYNTHESIS.md` in this directory (member
memos + consumer trace + adversarial round alongside it). **Louis
ruled on all five open questions Dec 19, 2026 — the rulings of
record are in `deal-exchange-rebalancing/DECISIONS.md`.** The
design is FINAL — all five rulings complete, no revisit flags
open — with two rulings against the committee's recommendations
(Q4: demand assumed at cap-reach, no evidence gate; Q3: forced
compliance reset instead of audit-and-preserve, settled in final
form Dec 19: equal shares for Louis's own bots, individual control
preserved going forward, and any percentage change follows the
planes-in-flight principle — open deals are planes in flight, new
deals go by the new hard numbers). **Build status (corrected
Dec 19, 2026, records audit — this item previously said no build
was commissioned):** Louis gave the build his blanket go on
Dec 19, 2026 ("you have my go on everything"). **Step 0 — stopping
the adaptive pass's writes into `Bot.budget_percentage` (the
config-mutation defect the archaeology proved) — is MERGED as
PR #104.** Steps 1–2 (the deal-slot exchange itself, then the Q3
force-compliance mechanics) are building under a coordinator;
step 1a (migration 121 ledger + models + pure exchange engine +
the single derivation, flag off, nothing wired) MERGED as
PR #123. **Step 1b (the exchange pass on the existing group
tick — give-backs then borrows, fail-closed eligibility,
cycle-key idempotency, mutual exclusion with the adaptive pass)
MERGED as PR #125. **Step 1c (the effective-max counting
resolver at every cap site + the overweight-gate remedy at both
gate sites, sizing untouched per traps T1/T2) MERGED as
PR #128** — see
the top HANDOFF.md entry for its site-by-site record, gate
evidence, and four coordinator-confirmed readings; no group is
flagged on yet and no
deploy yet — the build rides a later release train. Two
external-review (GPT) findings against steps 1b/1c are fixed in
this PR — ledger IntegrityError conflation and rounding/replay
source in the pass; the zero counting max and the resolver's
fail-closed reversal in counting — see the top HANDOFF.md entry.
Step 1d (Rust mirror of the derivation + the rebalancer GET
exchange fields in both stacks + the dual-stack ledger GET
endpoint) MERGED as PR #131 — see its HANDOFF entry, including
the route-ledger regeneration caveat for the ship chain.
Step 1e (slot-first tick UI + group audit panel, frontend
only) MERGED as PR #134. Step 2 (the Q3 force-compliance
mechanism — reset-to-target per bot, dry-run by default,
account-scoped, built and tested only, never run against
production) MERGED as PR #136. Step 1f (the flag toggle: the
rebalancer PUT now accepts deal_exchange_enabled with
absent = unchanged semantics, and the panel's mode strip is a
real switch) is in this PR and completes the build. What
remains is outside the build: the release train that carries
it (including the step-1d route-ledger regeneration), and
two owner-directed acts — flagging a first group on, and
running the step-2 force-compliance tool against a real
account. The Q3
equal-share reset of Louis's own bots was attempted as a
standalone action and STOPPED with no writes: the live adaptive
pass would have overwritten any set value within minutes, and
Louis directed the equal set to land as part of the build once
step 0 stopped the writes (his Paper Trading group was left as is
until then; its configured targets were already the equal share —
the inequality lived entirely in the engine-rewritten
`budget_percentage`).

**Q6 dust-precision ruling (Dec 20, 2026, external-review case,
decided and implemented BEFORE any group is enabled):** the
ledger's NUMERIC(12,6) storage rounded non-terminating slices
(1/3 → 0.333333), which denied a zero-slot loan B's dust should
have funded exactly and broke conservation on stored replay
(3.999999 ≠ 4). The committee ruled for exact rational
persistence — DECISIONS.md Q6: migration 122 adds *_frac columns
(canonical str(Fraction)); the single writer stores exact +
rounded-display copies from the same Fraction; both stacks derive
from the exact columns (Rust: checked i128 rational arithmetic,
fail-soft to nulls); pre-122 rows fall back to their stored
Numeric values, and the backfill is value-preserving, so no
recorded history changes. GPT's exact A/B/C scenario is a
regression test at pass, DB, Rust-unit, and parity levels. Still
owed, named in Q6 and NOT discharged by it: the SYNTHESIS §4
dust write-down on config edit is implemented nowhere — it
remains owed before or alongside any group enablement review.

**Bot-delete guard (Dec 20, 2026, external-review follow-up):**
deleting a bot the ledger references (borrower or lender, reversed
loans included) no longer runs side effects into a late FK failure:
both stacks check for exchange history before any cancellation or
release and return a clean 409. Before this fix the Python delete
cancelled the bot's resting orders first (Rust ran its reservation
release first) and only then did the RESTRICT FK reject the delete.
Fixed in this PR (unit + parity tests, both stacks); rides the next
train; the production ledger is empty, so no live exposure.

## 13. Update hold (release promotion) — mechanism BUILT (Python/installer/zgctl + Rust mirror, item 14), rides the next train

Design + decision of record: `update-hold/DECISIONS.md` in this
directory (committee + adversarial round, Dec 19, 2026). Problem: a
tagged-but-uncleared release (live case v5.0.20, whose Rust half
failed its parity gate) is surfaced as "update available" to every
self-hosted install, because the update check reads the newest tag.
Decision: a stable-channel pointer, `deployment/release-channel.json`
on main, naming the newest PROMOTED release; the Python backend,
the installer, and zgctl cap their offers at it (asymmetric zgctl
guard: deploying an unpromoted candidate for verification stays
allowed); the Rust mirror landed as PR #124 (item 14).
The pointer currently promotes app **v5.0.19** / installer
**installer-v5.0.18** — v5.0.20 is not promoted. Built Dec 19, 2026;
**no production deploy** — it rides the next routine release train,
and promotion of that train is what closes the v5.0.20 window
fleet-wide (field installs on pre-pointer code still see v5.0.20 via
tags; that is not fixable from origin and must not be claimed
otherwise). Standing process rule from the same decision: no tag is
pushed until off-host gates pass, and installer Releases are staged
as pre-created drafts. **Follow-up owed at v5.0.20's promotion or
supersession: delete or retitle the interim prerelease Release
object on the v5.0.20 tag (id 489493880, a DO NOT INSTALL notice), so
the notice does not linger on a shipped version.** Promotion itself
is one reviewed commit advancing the pointer file.

(This item was added by PR #114 and dropped by PR #117's docs
commit; restored, with the "both backends" wording corrected, by
the Dec 19, 2026 verification PR.)

## 14. Update hold — Rust mirror of the stable-channel cap (DONE, PR #124)

PR #114 landed the channel cap in the Python backend, the
installer, and zgctl only. The Rust mirror was built to the
`update-hold/DECISIONS.md` §3/§5 spec (exact-match cap inside
`latest_release_tag()`'s cache lock, three-state channel read
with the §3 read-failure retention rule, the changelog fetch's
explicit main refspec, the cap applied at both changelog
`latest_tag` sites, unit tests mirroring the Python
`TestReleaseChannel` case table) and merged as PR #124
(Dec 20, 2026). It ships live with the v5.0.21 / rust-0.9.93
train; until that train deploys, the production-served update
surfaces (`GET /api/`, `GET /api/changelog`, both `rust: true`)
still run the uncapped rust-0.9.91 code.

## Closed (so nobody re-opens them)

- **Trader DetachedInstanceError on the rebalancer-group cache:
  FIXED** (Dec 20, 2026). `rebalancer_gates` cached live ORM rows;
  once the per-cycle session closed, the resolver's `group.enabled`
  read (outside its try, before the exchange-flag check) crashed
  every cycle for flag-off groups too. The cache now stores immutable
  scalar snapshots (`BotRebalancerGroupSnapshot`); the adaptive pass
  stamps the live row from its own session. Regression: cross-session
  cache reads, flag off and on. **Merged as PR #139 (`1357f44f9`),
  CI green. Deploy as v5.0.22 HELD until rust-0.9.93 activates — the
  activate script's version-equality check would fail against a
  Python v5.0.22 and strand the in-flight rollout. Ship it right
  after the activation lands.**
- **News-catalog generator: DONE** (PR #93, merged). The lost
  `/tmp/gen_news_static.py` was recreated as
  `scripts/gen_news_static.py`, proven byte-identical against the
  committed Rust catalog, and a freshness test now fails the gate
  if the Python catalog and the Rust static catalog drift.
- **Maintenance-window vs delisted differentiation: DONE** in
  PR #94 (activation pending is item 2, not a design gap).
- **Trade-hold design: FINAL** (decisions 1–34, Dec 19). Do not
  re-litigate settled decisions; amendments go in
  `trade-hold/DECISIONS.md` as new numbered decisions.
