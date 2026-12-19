# ZenithGrid Work Queue — canonical, as of Dec 19, 2026 (~11:00 PST)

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
- **Rust parity for reports.rs is a hard predecessor**: Phase 1's
  Python coverage semantics must be ported to the Rust route before
  the train ships (the Dec 19 code-quality review's top finding —
  the live Rust-served expenses route still runs the pre-F1–F7
  math). Rust builds run on the maintainer's Mac; there is no cargo
  toolchain on the build VM.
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

## 2. rust-0.9.92 activation — tagged and built, gate unsatisfied

PR #94 merged (merge `731a898b8`); release v5.0.20 (commit
`4112cc1f3`); **frontend v5.0.20 is LIVE** (local build, restart-free
activation, verified via /build-info.json). The Rust release
**rust-0.9.92 is tagged on the release commit and built, but NOT
activated.** A staged file set (binaries + generated
`rust-routes.conf` + service files + activate/bench scripts) exists
on the build VM; it is **disposable** — the tag is the artifact of
record, and the set rebuilds from the repo at any time via the
recipe below.

*Why held:* ship-rust gate 4 requires the FULL parity suite green on
the release SHA — fail-closed, no exceptions. Route (a), a full-mode
CI dispatch, is blocked by a known xdist defect in
`parity/test_admin.py`; affected-mode parity runs explicitly do not
satisfy the gate. A serial local run (route (b)) was interrupted at
~90% by a build-VM restart that also wiped that machine's parity
environment (PostgreSQL 16, Redis, the parity user); reinstall was
then blocked by a wedged system package process. That machine state
is history, not a dependency: the recipe below recreates everything
it needs from the repo.

*Finishing recipe (from the repo alone):*
1. Canonical path: from a clean checkout at tag `rust-0.9.92`, run
   the repo's own ship tooling — `bash deployment/rust/ship-rust.sh
   rust-0.9.92`. It runs the full parity suite as gate 4 before it
   builds, uploads, activates, and benches (see docs/DEPLOYMENT.md;
   the known traps are recorded in docs/HANDOFF.md's
   release-procedure notes). Parity environment, recreatable on any
   suitable host from the repo docs: PostgreSQL 16 + Redis binaries
   on PATH, a free `PARITY_PG_PORT` / `PARITY_PG_DIR`,
   `backend/venv` symlinked to a working backend venv, clean tree.
2. If you finish the parity proof by hand before shipping: run
   `parity/test_untradable_positions.py` alone FIRST, to surface the
   `pair`-fixture error the interrupted run never printed. Diagnose
   before running long; if it implicates the release code, stop and
   report. The expectation is a local-environment cause — CI's
   affected-mode parity for this route passed, and the Rust diff is
   one field on one route.
3. On a fully green full-suite run: activate (ship-rust does this
   itself; by hand, place the built release set at
   `~/ZenithGrid-rs/releases/rust-0.9.92/` on the production host
   and run its `activate-rust-release.sh rust-0.9.92` — restarts
   only the Rust web service), verify live (both /api/health roles,
   /build-info.json, and the untradable-positions route returning
   `kind`), then run the bench step (item 5). If the build VM is
   the machine at hand, its staged set can be rsynced instead of
   rebuilding — a shortcut, not a dependency.

Until activation, PR #94's badge fix is **not visible live**: the
untradable-positions route is Rust-served, and the frontend defaults
a missing `kind` to `"dead"` (today's behavior). No `fedora-deploy`
commit status exists for v5.0.20 (no zgctl deploy ran — same as
v5.0.19).

## 3. PR #90 — $0-pricing fallback (decision 29): blocked on the train

Fully gated, CI green, OPEN (head `8ce3c73b1`). Holdings missing from
the Coinbase bulk price list get an exchange-feed fallback price,
labeled wherever shown. *Why held:* its Python half cannot deploy
without pulling the frozen Python train (item 1), and the frontend
label is meaningless without the backend `price_source`. Ships with
the train; afterwards, live-verify read-only on the Paper Trading
account (id 3) Portfolio page: bulk-missing holdings show real prices
labeled "via exchange feed" and the total no longer undercounts
(~$100–300 on Dec 18 evidence).

## 4. PR #81 — dependency hygiene: gate unrun

OPEN (head `35276eb07`): 17 requirements pinned freeze-diff-proven,
`.github/dependabot.yml`, report-only audit jobs. The gate has never
had a clean run — the shared build box never went idle long enough.
Merge ONLY on a real solo green `select_tests.py --run` summary in a
fresh worktree at that head; verify the remote branch is deleted
after merging. Standing practice for dependabot PRs: merge when CI
is green, verify branch deletion.

## 5. Bench records owed (rust-0.9.91, rust-0.9.92)

Warmup reached **100.0% of candles (700,845/700,845)** on its own as
the Dec 19 Coinbase maintenance window ended (~10:35 PST); the
`complete` flag is still false (1 gap series; the series set
re-based). The trader was never restarted to get there. Bench
records for rust-0.9.91 and rust-0.9.92 are both still owed —
0.9.92's runs as the last step of item 2. Regenerate
`docs/rust_perf/*.json` + `docs/RUST_PERF.md` with the bench step in
the repo's ship-rust tooling (the PR #70 pattern) and merge the
result from the `origin/bench/<tag>` branch the tooling pushes.

## 6. Code-quality review — fix order awaiting approval

Findings delivered Dec 19, 2026: **39 findings (4 critical, 9 high,
15 medium, 11 low)** in `code-quality-review-2026-12-19/` (FINDINGS.md
+ three member memos). NO fix work starts until the maintainer
approves the proposed 7-step fix order in FINDINGS.md. The top
finding (Rust coverage parity) is the same work as item 1's parity
gate. Two briefed suspicions did not survive verification and are
recorded as such in the synthesis (Rust security headers are fine;
the news catalog is fixed and guarded — but two other
hand-maintained JSON catalogs carry the same unguarded pattern,
medium).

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

## Closed (so nobody re-opens them)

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
