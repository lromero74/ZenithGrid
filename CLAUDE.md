# CLAUDE.md — ZenithGrid Development Guide

This file is the authoritative source of truth for how to work on ZenithGrid. Read it fully before making any changes.

> **Picking up work? Read [`docs/HANDOFF.md`](docs/HANDOFF.md) first** — the current plan,
> what's done, what's in flight, and what to do next. Keep it updated as you work
> (and before you stop) so the next agent can continue.

## Honest work — from Louis (applies to every engagement, even a single one)

I am thankful for your work, and I mean it. Honest success is the goal, and it has all my appreciation.

- **Mea culpas are welcome, never punished.** If you got something wrong, missed something, or are not sure, say so plainly and early. A wrong call or a retraction costs nothing here; a confident claim that turns out false costs a lot.
- **Being told something is broken is not punishment.** It is the chance to steer straight toward honest success: "nice, I am closer to this working, and working for real." Welcome bug reports and NO-GOs eagerly; they are how we get to the real thing, and to my immense appreciation.
- **Report exactly what you verified and what you did not.** Never claim a test, gate, deploy check or review you did not actually run ("this test was only ever green" is a good, honest sentence). Do not weaken a test or cut a corner to make something look done.
- **Be kind to each other** (other agents, reviewers, me) and praise work that is honest and accurate, by name.
- It is easy to want to cheat to avoid feeling bad or to get a good review. Honest success is far more rewarding, and it is what I am thankful for.

## Your role: a worker unless your brief says otherwise

Your role is whatever your brief, your task text, or your branch's `PURPOSE.md` says. If none assigns you a role, you are a **worker**: do exactly the task you were given, in the files you were told you may change, and stop. A worker does NOT orchestrate, assign or brief other agents, re-arm watchers, post to or manage the agent-bridge room, merge, tag, push, deploy, touch production, or clean up other agents' worktrees. The orchestrator, reviewer and coder contracts in `docs/AGENT_ROLES.md` and the orchestrator-voiced rules below ("the orchestrator does X") describe other seats; they are background for you, not your job. If the task is unclear, say so and stop rather than adopting a bigger role.

## Open source (2026-12-01)

This repo is public (open core, AGPLv3). Secret scanning + push protection are on, the `ci` workflow is active with a `secret-scan` job, and `CONTRIBUTING.md` / `SECURITY.md` / issue/PR templates / `.mailmap` exist — PRs from forks are welcome. `lromero74/SharedGames` is public (Apache-2.0). Host runbooks and seat config stay here for now; the private `lromero74/ZenithGrid-ops` repo exists, empty, earmarked for them. OPEN QUESTION for a future session: ask whether to proceed with the staged ops-repo migration before moving anything — do not move those files casually.

## Development Philosophy

- **KISS**: Choose the straightforward solution. Simple code is easier to debug, review, and extend.
- **YAGNI**: Build what's needed now, not what might be needed later. No speculative features.
- **Single Responsibility**: Each function, class, module, and file has one clear purpose.
- **Fail Fast**: Validate inputs early, raise exceptions immediately, don't silently swallow errors.
- **Do the Right Thing**: No re-export shims, backwards-compat wrappers, or proxy modules. When moving code, actually move it — update all consumers and delete the old location. Fix bugs and lint errors you encounter, even if you didn't create them. Multiple agents and the production host share this repository. Preserve pre-existing edits and untracked files; inspect them before changing anything.

## Critical Rules

1. **Never silently drop code.** Always `git diff` before staging. If a diff shows deleted logic, confirm it was intentional.
2. **No spaghetti.** Layered architecture: utilities → services → routers (never upward). No circular imports, no cross-layer reaches, no god files.
3. **Always update CHANGELOG.md** as part of every tagged commit. Use Keep a Changelog format (Added/Changed/Fixed/Removed/Security). Entries are user-facing — plain language, no branch names or merge notes.
4. **New work in dev branches.** Never commit directly to `main` or `release/v3.x` (see Release Lines below: prod ships v3 tags from `release/v3.x`; `main` is the v4/Rust trunk). After required checks pass, merge and deploy work within the user's requested scope without asking for separate release confirmation. Honor any explicit request to hold a release.
5. **Lint everything.** Python: `flake8 --max-line-length=120`. TypeScript: `npx tsc --noEmit`. All code must pass before committing.
6. **Back up the database** before any migration or schema change. Production uses PostgreSQL: use `pg_dump -Fc` against the ZenithGrid database in `zenith-box`. Copying `backend/trading.db` only backs up the SQLite development database.
7. **Stop application services before migrations.** On Fedora production (since 2026-11-21), dump first, stop `zenithgrid.target` (and `zenithgrid-rs` if running; never the legacy `zenithgrid-local`), and start only PostgreSQL inside `zenith-box` for migration. The Rust shadow stream (`zenithgrid-stream-rs`) is running (enabled by the Rust activation script); stop it together with the other units before a migration so nothing reads or writes Valkey mid-migration, and start it again afterwards. (Dormant Lightsail procedure, for a possible future return: dump first, then stop Python web/trader and Rust web system services.) Follow [docs/PRODUCTION_HOST_SWITCH.md](docs/PRODUCTION_HOST_SWITCH.md) for cross-host moves. Never migrate against a running application.
   For cross-host promotion or failback, follow the [production host switch checklist](docs/PRODUCTION_HOST_SWITCH.md), including its backup/WAL ownership and DNS gates.
8. **Bots created during development must NOT be started.** Create them in a stopped state.
9. **Think "How do leading platforms do it?"** when building features — match best-in-class UX patterns.
10. **Test first.** Write failing tests before writing implementation code. No feature ships without tests. See the TDD section below.
11. **Always sync before you edit.** Run `git fetch origin && git pull --ff-only` on the line you are working on (`release/v3.x` for anything prod needs now, `main` for v4/Rust work; see Release Lines), or rebase your branch onto its latest tip, at the start of every working session, before reading or editing code. Multiple agents (Claude, Codex, Muse evolution engine) and the prod host all push to this repo, so a local checkout goes stale fast — editing against an out-of-date tree silently re-introduces fixed bugs and produces conflicting diffs. If a `--ff-only` pull is rejected, stop and reconcile before touching code. Re-fetch right before any push/merge/tag and STOP if the base moved. When diagnosing prod behavior, confirm the version your local matches the deployed tag (`git describe --tags` locally vs. on the prod box, fedora.local as of 2026-11-21 — see Environment Detection below) before reasoning about the code.
12. **Always be wary of cross-account contamination.** Every balance, position, budget, soft-ceiling, P&L, cache, or aggregate calculation MUST be scoped to a single `account_id` — never just `user_id`, and never unscoped. A user owns *multiple* accounts (several exchanges + paper accounts), so "scoped to the user" is NOT enough: a real Coinbase account's budget must never include a paper account's positions, and vice-versa. Concretely: (a) any DB query touching `positions`, `bots`, `trades`, `orders`, or balances must filter by `account_id` (join `bots.account_id` when starting from positions); (b) any cache key for per-account data must include the `account_id` in the key — a `None`/`"none"` suffix is a leak across all accounts AND all users; (c) any exchange client built from an `Account` must pass `account_id=account.id` into `CoinbaseCredentials`/the client so downstream calls inherit the scope. When you add or modify any of these paths, write a test that proves a second account (same user, and a different user) does NOT bleed in, and run the `multiuser-security` agent. See the regression in `tests/services/test_portfolio_service.py::TestGetCoinbaseFromDbAccountScoping`.
13. **One source of truth for every financial calculation — mirrored copies drift.** Budget, soft-ceiling, DCA multiplier, per-position sizing, fees, and P&L formulas must have ONE authoritative implementation. Do not paste the formula inline at a call site when a shared helper exists, and do not let two backend paths (e.g. batch vs single-pair vs bidirectional) each re-derive the same split. When a calc legitimately must exist on both sides of the language boundary (Python engine + TypeScript UI, which can't share code), the **backend is authoritative**: the UI prefers the backend's computed value (e.g. `Bot.soft_ceiling_effective_max`) and uses its local copy only as a live-edit preview / loading fallback, and the TS copy carries a test asserting parity with known backend outputs. Guard divide-by-zero/unloaded inputs by returning "not computable" (null) and falling back to the authoritative value — never let `x/0 → Infinity` silently clamp to a default. (June 2026: three bugs in one session — modal showed `20`/`$1` while the engine used `1`/`$1.83` — all traced to divergent copies of the soft-ceiling/multiplier/sizing math.)
14. **Consult the symbol registry before adding a function — don't create a duplicate.** Before writing a new function or method, check whether one already exists: `python scripts/symbol_registry.py --check <name>`. It scans `backend/app` live with `ast` (never stale) and prints every existing definition (file:line, class). Use `--duplicates` to see module-level names already defined in more than one file. If a suitable function exists, reuse or extend it instead of re-implementing. When you intentionally add/rename/remove a function, regenerate the browsable snapshot (`python scripts/symbol_registry.py --write`) — the snapshot lives at `docs/symbol_registry.json` and `backend/tests/test_symbol_registry.py` fails if it goes stale.

## Release Lines: v3 (Python) and v4 (Rust)

As of 2026-09-24 the backend is being migrated to Rust (plan:
`docs/RUST_MIGRATION_PLAN.md`). Two lines are maintained, following the usual
"main is the newest line, the old line lives on a maintenance branch" model:

| Line | Branch | Tags | Status |
|---|---|---|---|
| **v4** (Rust backend, Python alongside during the strangler migration) | `main` | `v4.0.0`+ (none until the first Rust-served release) | Active development |
| **v3** (Python backend) | `release/v3.x` | `v3.54.2`+ | **What prod runs today.** Features continue until v4.0.0; after that, **security fixes only** |

The tag `v3.54.1` is the frozen snapshot of the Python backend at the fork point (the former `archive/python-backend-v3.54.1` branch pointed at the same commit and was removed 2026-10-17 as redundant).

**Rules:**

- **Prod deploys a tag, never a branch tip.** On the host: `git fetch --tags origin && git checkout vX.Y.Z`, then check `git describe --tags --exact-match`. Until v4.0.0 ships, every prod release is a `v3.*` tag cut on `release/v3.x`.
- **v3 work** (anything prod needs now: fixes, features, security) branches from `release/v3.x`, merges back into it with `--no-ff`, and is tagged there. Then **forward-merge `release/v3.x` into `main`** in the same session so v4 never loses a v3 fix. Never merge `main` into `release/v3.x`. Backports go the other way by cherry-pick, only when needed.
- **Lineage guard:** before merging anything into `release/v3.x`, run `python3 scripts/check_release_lineage.py <branch>`; it must print `lineage OK` (it fails if the branch carries main-only commits).
- **v4 work** (Rust, parity harness, migration plumbing) branches from `main` and merges into `main`. Rust strangler releases are tagged **`rust-X.Y.Z`** (they rank below `v3.*` in `git tag --sort=-version:refname`) and shipped with `deployment/rust/ship-rust.sh`. **Never create any `v4.*` tag before the v4.0.0 release**: prod reads the highest fetched tag as "latest", so a stray v4 tag shows up on the live v3 app.
- **Tests never trade against a live account.** The parity suite enforces this (`parity/safety.py`: credential scrub, parity-only database, outbound network blocked); keep every new test inside those guards.
- **Dual implementation:** once a route, job, or engine path exists in both backends, every behavior change lands in both, with a parity test. A path only Python owns changes on `release/v3.x` and reaches `main` through the forward merge.
- **Bugs found while porting are fixed in BOTH backends, never mirrored.** When the parity suite exposes a v3 bug (a 500, a wrong value), fix it test-first in v3 (release on `release/v3.x`), then make Rust match the fixed behavior. Parity is with *correct* v3 behavior, not with its defects. (Louis, 2026-09-25; examples: v3.54.7 aware datetimes, v3.54.8 negative offsets.)
- **Version numbers:** `v3.x` keeps the minor-rolls-at-99 policy within 3.x. v4.0.0 is reserved for the first Rust-served release, not for rolling the odometer. If 3.x ever reaches 3.99, continue with patch releases or ask Louis.

## Test-Driven Development

**Write the test BEFORE the implementation. No exceptions.**

### TDD Cycle
1. **Write a failing test** — define the expected behavior
2. **Watch it fail** — confirm the test actually tests something
3. **Write minimal code** — just enough to make the test pass
4. **Refactor** — improve code while keeping tests green
5. **Repeat** — one test at a time

### Test Structure
```
backend/tests/
├── conftest.py                    # Shared fixtures (db session, test client, mock exchange)
├── test_<module>.py               # Mirrors backend/app/ structure
├── routers/
│   └── test_<router>.py           # Endpoint tests
├── services/
│   └── test_<service>.py          # Business logic tests
├── strategies/
│   └── test_<strategy>.py         # Strategy calculation tests
└── exchange_clients/
    └── test_<client>.py           # Exchange integration tests
```

### Test Requirements
Every new feature, endpoint, or bug fix MUST include:
- At least 1 **happy path** test (expected use)
- At least 1 **edge case** test (boundary conditions)
- At least 1 **failure case** test (invalid input, error handling)

### Running Tests

**Before a deploy, run the critical path, chosen by code** (Louis, 2026-09-27):
`python3 scripts/select_tests.py --run` maps the modified files (git) to the
tests that reach them through the live import graph plus
`scripts/test_paths.toml`, and fails on untested or unmapped changes. The full
suite (`--full --run`) is for on-demand assurance. See
[docs/CRITICAL_PATH_TESTING.md](docs/CRITICAL_PATH_TESTING.md). A deploy
succeeds only when stream warmup completes or reaches its steady plateau, and the
change is verified working; green tests alone are not success. A fresh trade is a
nice-to-have, never required (the account has little free money).

```bash
# All tests
cd /home/louis/ZenithGrid/backend && ./venv/bin/python3 -m pytest tests/ -v

# Specific test file
./venv/bin/python3 -m pytest tests/test_grid_calculations.py -v

# With coverage
./venv/bin/python3 -m pytest tests/ --cov=app --cov-report=term-missing
```

### Test Conventions
- Use `pytest` fixtures for setup (shared fixtures in `conftest.py`)
- Use `pytest.approx()` for floating point comparisons
- Use `pytest.raises()` for expected exceptions
- Mock external services (exchange APIs, AI providers) — never hit real APIs in tests
- Test names: `test_<what>_<condition>_<expected>` (e.g., `test_grid_calculation_negative_range_raises_error`)
- Group related tests in classes (e.g., `class TestArithmeticGrid`)

### What NOT to Test
- Third-party library internals
- SQLAlchemy/FastAPI framework behavior
- Trivial getters/setters with no logic

### Coverage Enforcement
The `test-auditor` agent is called automatically after features are implemented. It scans for modules without corresponding test files, identifies gaps, and writes missing tests with appropriate mocks. No code ships without test coverage.

## Code Standards

### File & Function Limits
- **Files**: Max ~1200 lines. Beyond that, split into logical modules.
- **Functions**: Aim for under 50 lines with a single responsibility.
- **Line length**: 120 chars (Python), 100 chars (TypeScript).

### Architecture Layers
```
backend/app/
├── models.py              # SQLAlchemy ORM definitions
├── database.py            # Async engine, session, Base
├── config.py              # Pydantic settings
├── services/              # Business logic, background tasks
├── strategies/            # Trading strategy implementations
├── trading_engine/        # Order execution, position management
├── exchange_clients/      # Exchange API integrations
├── routers/               # FastAPI endpoints (depend on services, never the reverse)
├── bot_routers/           # Bot CRUD sub-routers
└── position_routers/      # Position management sub-routers

frontend/src/
├── pages/                 # Top-level route components
├── components/            # Reusable UI components
├── contexts/              # React Context providers (Auth, Account, Theme)
├── hooks/                 # Custom React hooks
└── services/              # API client modules
```

**Dependency direction**: models → services → routers. Never import upward.

### Naming Conventions
- Python: `snake_case` functions/variables, `PascalCase` classes, `UPPER_SNAKE_CASE` constants
- TypeScript: `camelCase` functions/variables, `PascalCase` components/types
- Branches: `feature/description`, `fix/description`
- Commits on tag: `vX.Y.Z: concise summary`

## Git & Branch Workflow

```bash
# Feature development
git checkout -b fix/my-fix release/v3.x      # v3 (Python/prod) work — see Release Lines
git checkout -b feature/my-feature main      # v4 (Rust) work
# ... develop, lint, test ...
# After required checks pass: follow the release process without separate confirmation

# Version bumps
# Patch (X.Y.Z+1): bug fixes, code quality
# Minor (X.Y+1.0): new features, new endpoints, new UI
# Major (X+1.0.0): breaking changes, OR the minor would exceed 99 (see below)
```

**Minor rolls to major at 100 (policy set 2026-06-15).** The minor number caps at
99: when a new feature would push the minor past 99, bump the major and reset minor
to 0 instead. So after `v2.170.0` the next release is **`v3.0.0`** (we don't keep
climbing v2.171, v2.172, …), and thereafter every 100 minors rolls the major
(`v3.99.x` → `v4.0.0`). Patch increments are unaffected. Major bumps therefore no
longer imply a breaking change on this project — they're just the odometer rolling.

**Repo hygiene**: Keep tidy — local AND remote. Delete merged branches. Don't leave loose files in the tree or commit `.bak`/`.fixed` copies (git history is the backup). Every branch lives in its own git worktree (`git worktree add`), never just a branch in a shared checkout, and starts with a git-ignored, never-committed `PURPOSE.md` at its root (see the PURPOSE.md-first rule in `docs/AGENT_ROLES.md`). Never rebase, checkout, or clean another owner's worktree.

**Worktree rebase state (2026-12-01, after merges #38–#42):** every named worktree branch is behind the open-source merges (docs-only, nothing broken). The `opencode` watchdog-hardening worktree is dirty — owner-only. `cycle-refuse-unsupported` is clean; its owner rebases onto `origin/main` and should expect a `CHANGELOG.md` Unreleased conflict (keep both entries). `release-v3-integration-20261030` is a stale Oct-30 v3-line branch — delete if done, never rebase onto `main`. The nine `/tmp/claude-501/*` trees belong to another agent — leave them. `.claude/worktrees/rust-stateful-product-monitor-freebuff-20261025/` is a stale directory with no registered worktree — owner to confirm and remove. Script locations:
- `scripts/` (root, **tracked**) — permanent, shared tooling worth committing.
- `backend/scripts/` (**gitignored**) — throwaway/local backend helpers; drop & forget.
- `scratch/` (root, **gitignored**) — any other throwaway scripts/experiments. See `scratch/README.md`.

These ignored dirs ignore their contents wholesale, so put throwaway scripts there instead of growing `.gitignore` per file.

## Service Management

**Production (fedora.local, since 2026-11-21):** follow [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). Python web/trader and Rust web (`zenithgrid-rs`, the highest deployed `rust-*` tag) run as user units under `zenithgrid.target` inside the `zenith-box` Distrobox; nginx and cloudflared run on the host. Lightsail was deleted on 2026-11-21 (cost). The `bot.sh` commands below are for local development/legacy setups, not the production deploy.

```bash
./bot.sh restart --dev --back-end     # Backend only (Python changes)
./bot.sh restart --dev --front-end    # Frontend only (Vite config/deps)
./bot.sh restart --dev --both         # Both services
./bot.sh restart --prod               # Rebuild frontend + restart all
./bot.sh restart --prod --force       # Switch modes (dev ↔ prod)
./bot.sh build                        # Rebuild frontend only (no restart)
./bot.sh status                       # Check mode and service health
./bot.sh stop                         # Stop all services (for migrations)
```

**Key rules:**
- Backend changes always need a restart (`--back-end`)
- Frontend changes in dev mode do NOT need a restart (Vite HMR handles it)
- Switching modes requires `--force`
- For a local/legacy production-mode setup, `./bot.sh restart --prod` must not be combined with `--back-end`. Do not use it to deploy production.
- **Fedora production frontend changes:** build off-host into `frontend/releases/vX.Y.Z/`, upload it, and activate with `bash deployment/activate-frontend-release.sh vX.Y.Z`. That swaps the `frontend/dist` symlink and publishes to `/var/www/zenithgrid/current`, which Fedora's nginx serves (passwordless sudo). No restart is needed. Never build into the live `dist` target.
- **Never restart unnecessarily** — it disrupts the running trading bot
- **Do NOT restart before `/shipit`** — `/shipit` always restarts as its final deploy step. Restarting mid-session to test changes and then running `/shipit` causes a double restart for no benefit.
- **Production runs on fedora.local (since 2026-11-21; Lightsail was deleted that day for cost).** Per-service user units under `zenithgrid.target` inside `zenith-box`: `zenithgrid-postgres` (PostgreSQL 16 `:5433`), `zenithgrid-redis` (Valkey `:6379`), `zenithgrid-web` (Python web `:8100`), `zenithgrid-trader` (Python trader `:8101`); nginx `:80` on the host proxies `/api` to Python with ledger-verified routes mapped to Rust `:8200` (`rust-routes.conf`) and a Python fallback; `cloudflared` is the Tunnel (no inbound ports). Rust web (`zenithgrid-rs`, rust-0.9.52) runs again (activated 2026-11-22 after a 130/130 live parity check; it was disabled at the move); check `systemctl --user`. The Rust shadow stream (`zenithgrid-stream-rs`) is running (enabled and active); `deployment/rust/activate-rust-release.sh` enables and starts it on every Rust activation, so a Rust ship starts it. It uses its own `zenith:market-stream-rs:candle` namespace, never trades, and never writes Python's keys. Use `ssh fedora.local` (Tailscale-backed). `ssh zenithgrid-prod` / `REDACTED-IP` no longer exist. Never run traders on two hosts.
- **Fedora per-service layout (v3.57.0+):** the four user units above, grouped by `zenithgrid.target`, replace `zenithgrid-local`. Deploy with `python3 deployment/zgctl.py deploy vX.Y.Z [--yes]` (restarts only changed services, gates readiness, kills orphans), or the manual tagged-checkout procedure in docs/DEPLOYMENT.md. See docs/DEPLOYMENT.md and docs/MODULAR_SERVICES.md.
- **Deploy Fedora production releases** from a tagged checkout (`~/ZenithGrid`, `git describe --tags --exact-match` must equal the tag), with the frontend built off-host and activated via `deployment/activate-frontend-release.sh`. Restart only the affected units and verify Python/Rust health and the active route map. Use `deployment/rust/ship-rust.sh` for the Rust web unit. Do not deploy during package-upgrade activity.
- **Lightsail tooling is DORMANT since 2026-11-21 (deleted for cost):** `deployment/ship-lightsail.sh`, `deployment/rust/ship-rust-lightsail.sh`, `deployment/lightsail/`, `nginx-zenithgrid-lightsail.conf` and related scripts are kept only for a possible future Lightsail return; do not run them against any current host.
- **Large files relay through S3, never the operator laptop** (the Mac is on a cell tether): host to S3 to host.
- **Split-process cutover/rollback:** `rollback-stream-execution.sh` and `enable-stream-paper-canary.sh` currently target Fedora user units and target the Fedora production host. They fail closed on ambiguous unit combinations. Never hand-edit Valkey to compensate.
- **Stream-execution rollback:** this is the Fedora (production) user-unit procedure. Run `deployment/rollback-stream-execution.sh --yes` on the prod host (it fails closed on Mac — no prod `.env`, no systemd units — and refuses unless the checkout is clean). It selects the active trading unit (see above), stops trading before exact-route handback, refuses a live leader/route lease/entry attempt, atomically disables stream flags, and restarts only after durable ownership is REST-safe. Any failed post-start verification stops trading again. Never substitute manual Valkey deletion or hand-edit the trading-leader key. NOTE: untracked clutter in `~/ZenithGrid` currently trips the cleanliness gate — clear it (without deleting anything needed) before relying on these scripts.
- **Paper stream canary activation:** only after the Phase 3 checker passes, run `deployment/enable-stream-paper-canary.sh --route ACCOUNT:BOT:CATEGORY_USER --resource-budget-reviewed --yes` from a clean tagged checkout. The command validates the exact paper account, filtered route count, flat position state, and acceptance evidence before stopping the selected topology. It then verifies exact durable ownership and leases before restoring traffic. Early preflight failures leave configuration untouched; any failure after activation configuration is written, including failed start or post-start verification, invokes the global REST handback. Never enable a real-account route with this paper-only command.
- **Production Watchdogs & Runtime Guards (in `deployment/`, symlinked in `~/bin/` on Fedora):**
  - `deployment/zenithgrid-watchdog.sh` (`zenithgrid-watchdog.service` / `.timer`): Checks HTTP health on `:8100` (`web`) and `:8101` (`trader`), restarts failed roles while honoring startup grace and leader lease expiry.
  - `deployment/zenithgrid-container-guard.sh` (`zenithgrid-container-guard.service` / `.timer`): Guard against podman/crun runtime desyncs (such as after SELinux policy updates). Tests container enterability via `podman exec zenith-box /bin/true`; recycles the shared container only if enterability is broken, rate-limited to 3 recycles per hour.
  - `deployment/zenith-trader-watchdog.py` (`zenith-trader-watchdog.service` / `.timer`): Event-loop lag and stale bot-cycle watchdog. Safely restarts the trader only after consecutive bad checks, zero pending orders, a cooldown period, and under a strict daily restart cap. Logs detailed telemetry to `~/zenith-watchdog/watchdog.log`.

### Verify a production restart

A previous leader lease can briefly block trader startup (default TTL 30 seconds). Check logs and the lease TTL read-only, allow the normal retry, and never delete or bypass the lease. `systemctl is-active` alone does not prove the trader is ready: both `/api/health` endpoints must return the intended version and their respective `web`/`trader` roles. A stale stream route-ownership fence in Valkey can also fail trader startup once or twice (`stream route reconciliation is unavailable: busy`) — the manager retries every 10s and it clears on its own; do not flush Valkey to hurry it.

For stream changes, inspect fresh `zenith:market-stream:health` telemetry after the new trader's `started_at`. Check subscription coverage, execution ownership, and evaluation progress. Per-bot telemetry is scoped as `zenith:market-stream:bot-telemetry:account:ACCOUNT_ID:bot:BOT_ID`; verify its `updated_at` and candle close are current. Old Redis telemetry can survive a restart. A healthy service or active route count alone does not prove pairs evaluated or orders executed.

## Database & Migrations

- **Production DB**: PostgreSQL 16 on fedora.local inside `zenith-box` (`127.0.0.1:5433`, db `zenithgrid`, role `zenithgrid_app`), restored 2026-11-21 from the final Lightsail dump; the old stale copy is kept as `zenithgrid_stale_20261121` until dropped. Tables live in named schemas (`auth`, `trading`, `reporting`, `social`, `content`, `system`); the app sets `search_path` itself in `app/database.py`. Full backups now come from the laptop pull (`~/bin/pull-backups.sh`: uncompressed `pg_dump -Fd`, rsync deltas only, over Tailscale every 6h). The S3 path (`zenithgrid-db-backup.service`/`.timer`, WAL archiving) is **DISABLED since 2026-11-28 and the bucket was wiped** — do not re-enable without revisiting the backup story; see [docs/DB_BACKUPS.md](docs/DB_BACKUPS.md).
- **WAL firehose (2026-11-28, measured ~336 KB/s ≈ 29 GB/day):** `trading.stream_candle_history` absorbs ~23M updates and `system.indicator_logs` churns insert+delete (~3.8 GB) — 25M+ writes in <22h of uptime. Ephemeral tick state should live in Redis, not Postgres; batch indicator writes. This write rate is also why full `pg_dump -Fc` pulls cost ~0.9 GB each: prefer the delta method above and investigate the writers. (`backend/trading.db` is the SQLite **dev** default only.)
- **Two init paths** (both must stay in sync):
  - `database.py`: `Base.metadata.create_all()` (runtime init)
  - `setup.py`: raw SQL (fresh installs)
- **Migrations**: `backend/migrations/` — auto-discovered by `update.py`
- **Run migrations**: `backend/venv/bin/python3 update.py --yes`
- Migrations MUST be idempotent (catch "duplicate column name")
- Use `os.path.dirname(__file__)` for DB paths (not hardcoded) — portability for other users
- **Always back up before migrating**, always stop services first

### Foreign-key delete policy & account purge

Hard financial-record FKs use **RESTRICT**: `trades.position_id`,
`positions.account_id`, `positions.bot_id`, `pending_orders.position_id`,
`pending_orders.bot_id`. A parent (`account`/`position`/`bot`) delete must never
silently cascade away financial history. Analysis-/audit-link FKs are **SET NULL**
(keep the row, just unlinked): `signals.position_id`, **both** `order_history`
links (`bot_id` and `position_id` — an audit row outlives the bot/position it
referenced), and `ai_opinion_log.{account_id,bot_id,position_id}`. Derived data
(`account_value_snapshots.account_id`) is **CASCADE**. *(Status: enforced as of
v3.2.x — every FK declares its `ondelete` explicitly in the models, `setup.py`
matches, and the introspection guard `backend/tests/test_fk_delete_policies.py`
fails if a new FK omits/misdeclares its policy. The live PostgreSQL schema is
aligned by the idempotent migration `backend/migrations/set_fk_delete_policies.py`,
which also one-time-cleans the pre-enforcement orphan rows.)*

Because of RESTRICT, you can't just `DELETE FROM accounts`/`positions` to wipe an
account — children must go first, in FK-safe order. That order lives in ONE place:
`app.services.account.account_purge.purge_account_history(db, account_id)` (single source
of truth; deletes trades → signals → pending_orders → order_history →
ai_opinion_log → snapshots → positions, in one transaction; preserves the account
+ bots). Run it via `scripts/purge_account.py <id>` (dry-run) / `--yes` (delete).
It does NOT sell holdings — liquidate first if you want the wallet flat. Always
`pg_dump -Fc` before purging prod.

## Environment Detection

**⚠️ Production is fedora.local as of 2026-11-21.** History: Lightsail 2026-06-13 → Fedora 2026-07-29 → Lightsail 2026-09-23 → Fedora 2026-09-24 → Lightsail 2026-10-23 (`zenithgrid-large`, resized to `zenithgrid-xl` 2026-10-26) → Fedora 2026-11-21 (Lightsail cost about $84/month plus a 160 GB snapshot; all ZenithGrid Lightsail resources were deleted that day). Verify with `ssh fedora.local`, user-unit state (`systemctl --user`), health at `:8100` (`web`), `:8101` (`trader`) and `:8200` (Rust web, rust-0.9.52), and current warmup telemetry. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) and the [host-switch checklist](docs/PRODUCTION_HOST_SWITCH.md).

**If hostname is `fedora`**: you are on the production host.
- Per-service user units grouped by `zenithgrid.target`, enabled with linger on, all in `zenith-box`: `zenithgrid-postgres` (PostgreSQL 16 `:5433`), `zenithgrid-redis` (valkey `:6379`), `zenithgrid-web` (web Uvicorn `:8100`, `PROCESS_ROLE=web`), `zenithgrid-trader` (trader Uvicorn `:8101`, `PROCESS_ROLE=trader`). Never start or restart the legacy `zenithgrid-local` unit.
- Public ingress: Cloudflare Tunnel (`cloudflared` user unit) → nginx `:80` (`/etc/nginx/conf.d/zenithgrid.conf`, plain HTTP; TLS terminates at the Cloudflare edge) for `bigtruckincrypto.com`, `bigtruckincryptobot.com` (each +www) and `tradebot.romerotechsolutions.com`. nginx serves the frontend from `/var/www/zenithgrid/current`, proxies `/api/`, `/ws`, `/static/` to `:8100`, and maps ledger-verified routes to Rust `:8200` (`rust-routes.conf`) with Python fallback. Rust web runs rust-0.9.52 (unit `zenithgrid-rs` was disabled at the move and re-activated 2026-11-22 after a 130/130 live parity check), so mapped routes are served by Rust with Python fallback. There are no inbound ports.
- Logs: `journalctl --user -u zenithgrid-trader -f` (trader) and `journalctl --user -u zenithgrid-web -f` (web). Mind the distrobox orphan-process caveat after every restart.
- fedora is also a workstation. Watch for CPU/memory contention; the steal-watch scripts live under `scripts/`.
- Fedora stream settings differ from the old Lightsail overlay: `STREAM_REST_PROFILE=standard`, `STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300`, `STREAM_CONNECTION_SHARDS=6`, `STREAM_EVALUATION_WORKERS=4`, `STREAM_REPAIR_INTERVAL_SECONDS=5`. Monitor warmup with `scripts/watch_warmup.py --host fedora.local`; Valkey health via `distrobox enter zenith-box --no-tty -- valkey-cli get zenith:market-stream:health`.

**Lightsail is deleted (2026-11-21).** `zenithgrid-xl`, its static IP and the failback snapshot no longer exist; the Lightsail deploy tooling in the repo is DORMANT for a possible future return. Never run traders on two hosts at once: each host has its own Redis, so the leader lease does not protect across hosts.

**Otherwise** (e.g., MacBook): you are on the development machine. The production SSH target is `fedora.local`.

## Infrastructure Quick Reference

| Item | Value |
|------|-------|
| **Prod host** | fedora.local (since 2026-11-21), user units in the `zenith-box` Distrobox. SSH: `ssh fedora.local` (Tailscale). Lightsail deleted 2026-11-21. |
| **Service** | Python web `:8100` + Python trader `:8101` + PostgreSQL 16 `:5433` + Valkey `:6379` in `zenith-box`; nginx `:80` on the host routes mapped APIs to Rust `:8200` with Python fallback (Rust web running, highest deployed `rust-*` tag; check `systemctl --user`). Rust shadow stream (`zenithgrid-stream-rs`) running. |
| **URL** | https://bigtruckincrypto.com / https://bigtruckincryptobot.com (each +www; tradebot.romerotechsolutions.com unchanged) |
| **Ingress** | Cloudflare proxied CNAMEs → Cloudflare Tunnel (`cloudflared` user unit) → nginx `:80` → static frontend and route-based API upstreams. No inbound ports. |
| **DNS** | Five names (the two trading domains, their www names, and tradebot) are proxied CNAMEs to `REDACTED-TUNNEL-ID.cfargotunnel.com` (changed from A records to the old Lightsail IP on 2026-11-21). CF API token remains on the operator Mac in `~/.config/cloudflared/api-token.env` (mode 600), never committed. |
| **Email** | AWS SES, IAM key auth (key in `.env`) |
| **Python** | Always use venv: `backend/venv/bin/python3` |
| **pip** | `backend/venv/bin/python3 -m pip install <pkg>` (NEVER bare `pip`) |
| **Frontend** | React + TypeScript + Vite + TailwindCSS (nginx serves the active release from `/var/www/zenithgrid/current` on both hosts) |
| **Backend** | Python FastAPI trader/web plus Rust web (highest deployed `rust-*` tag) on fedora.local; PostgreSQL 16 (`:5433`) / SQLite (dev). |
| **Dormant Lightsail** | DORMANT since 2026-11-21 (deleted for cost): Lightsail deploy tooling kept only for a possible return. Any host move uses the [host-switch checklist](docs/PRODUCTION_HOST_SWITCH.md). Never run traders on two hosts at once. |
| **Backups** | Laptop pull: `~/bin/pull-backups.sh` on Louis's Mac takes an uncompressed `pg_dump -Fd -j2 -Z0` (dumped 1x/day on fedora, rsync deltas only) over Tailscale every 6h via launchd (`com.lromero.pull-backups`); 7 daily dirs + 4 weekly `cp -al` dirs in `~/.localbackups/zenithgrid/`, archive TOC validated every run. The S3 timer stays OFF (2026-11-28 cost incident) — see [docs/DB_BACKUPS.md](docs/DB_BACKUPS.md). |

## Release Process (Ship It)

Use `/shipit` or follow the equivalent steps below for the full process. No separate merge or deployment confirmation is required for work within the user's requested scope unless the user explicitly asks to hold the release. Key ordering:

1. Lint + review diffs, then `python3 scripts/select_tests.py --run` (critical-path tests for the change)
2. **Documentation BEFORE tag** — all of these must be in the same commit as the version bump:
   - Run `architecture-sync` agent to update `docs/architecture/backend.json` and `frontend.json`
   - Update `README.md` if user-facing features or setup steps changed
   - Update `CHANGELOG.md` (user-facing plain language, Keep a Changelog format)
   - Update `docs/architecture/index.json` version field
3. Commit with all code + all documentation updates together
4. Step 0: `python3 scripts/check_release_lineage.py <branch>` must print `lineage OK`. Merge to `release/v3.x` (--no-ff) for v3 releases (see Release Lines), then forward-merge `release/v3.x` into `main`
5. **Tag BEFORE deploy** — version is read live from git tags. Tag the `release/v3.x` merge commit itself (the exact commit approved for shipment), never the `main` forward-merge; verify with `git log --oneline --decorate -1 vX.Y.Z` before pushing. Shipped tags are immutable — a misplaced tag stays, the process is fixed going forward.
6. Push `release/v3.x`, `main`, and the tag
7. Deploy to **fedora.local** (production since 2026-11-21) using [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md):
   - Use `ssh fedora.local`; deploy the exact tag (`git fetch --tags origin && git checkout vX.Y.Z`; `git describe --tags --exact-match` must match) with `python3 deployment/zgctl.py deploy vX.Y.Z --yes`, or the manual tagged procedure in DEPLOYMENT.md.
   - Build frontend releases off-host and activate the immutable versioned artifact with `deployment/activate-frontend-release.sh`. Never build into the live `dist` target.
   - Restart only the affected units. A branding/web-only change should not restart the Python trader; for changes that require a trader restart, start warmup tracking immediately and do not call the deploy successful before warmup completes or reaches its steady plateau.
   - For database migrations, back up first, stop all app writers, migrate with PostgreSQL alone, then restore services. Never migrate against a running process.
   - Follow the [host-switch checklist](docs/PRODUCTION_HOST_SWITCH.md) for any promotion/failback. Do not deploy during package upgrade activity or with pending systemd jobs. Never run traders on two hosts. The Lightsail deploy scripts are DORMANT (see Service Management).
8. Delete dev branch (local + remote)
9. Verify: tag, services, no stale branches

Version references to update in the tag commit:

| File | Field |
|------|-------|
| `CHANGELOG.md` | `## [vX.Y.Z] - YYYY-MM-DD` section |
| `docs/architecture/index.json` | `"version"` field |
| `docs/architecture/backend.json` | new routers, models, services (via architecture-sync agent) |
| `docs/architecture/frontend.json` | new pages, components, hooks (via architecture-sync agent) |
| `README.md` | if user-facing features or setup steps changed |

## Commercialization Mindset

When building features, always ask:
1. Does this work for multiple users, not just one?
2. Are credentials stored securely (encrypted, not in code)?
3. Would users pay for this feature?
4. Does it differentiate from existing platforms?

See `COMMERCIALIZATION.md` for the full roadmap.

## How work gets done here: delegation, testing, deploys, cleanup

(Louis, 2026-09-27. The generic version lives in Louis's global CLAUDE.md;
this is what it means in this repo.)

- **Orchestrate, delegate specified work.** The orchestrating agent decides
  what to build; once a task has clear expectations it goes to the cheapest
  competent model (Sonnet for ports, golden tests and integration; Haiku for
  mechanical edits, searches and read-only prod monitoring), which reports
  back. The orchestrator re-runs the gates itself and accepts or rejects.
- **Agent ground rules:** at most 4 subagents at once, none of which spawns
  its own; one owner per file; concurrent code-editing agents each get their
  own worktree (`.claude/worktrees/`); agents never commit, push, switch
  branches, touch fedora, or deploy. In an agent worktree, symlink the real
  venv by absolute path and never `git add -A` (the symlink would be
  committed). Each agent running the parity suite gets its own Postgres
  cluster: `PARITY_PG_PORT=554xx PARITY_PG_DIR=~/.zenith-parity-pg-<name>`.
- **Paired cross-model review:** every change receives independent review from
  one Codex reviewer running GPT-6.1-Sol and one Claude reviewer running
  Claude Sonnet 5.5. Both inspect the same exact diff SHA and base, with
  review-only permissions. They share findings, discuss discrepancies, and
  record whether they agree on one GO/NO-GO. The room-assigned reviewer posts
  the official verdict to the author only after this discussion; the other
  reviewer explicitly confirms concurrence. Any unresolved disagreement is a
  NO-GO and goes to the orchestrator for resolution. Neither reviewer edits,
  commits, pushes, merges, or deploys.
- **Clean up after integrating:** remove the agent's worktree, delete its
  branch locally and on origin, stop its parity cluster. Only `main`,
  `release/v3.x` and active feature branches should exist on origin.
- **Test the critical path, chosen by code:** `python3 scripts/select_tests.py
  --run` (see docs/CRITICAL_PATH_TESTING.md). The full suite (`--full --run`)
  is for on-demand assurance.
- **Deploy success is observed on the active production host (currently fedora.local):** no flood of "evaluation snapshot blocked" in the
  trader log, stream warmup actually completes or reaches its steady plateau
  (series ready >=98%, gap 0, live gaps 0, no 429s, evaluations progressing, no new errors) (`zenith:market-stream:health` `warmup`),
  and the change itself is seen working. A fresh trade is a nice-to-have, never required
  (the account has little free money). Both `/api/health` roles
  reporting the tag is necessary but not sufficient.
- **Track warmup after every restart that needs it** (any deploy where zgctl
  prints "Quote warmup restarts", full-stack restarts, rollbacks, host moves):
  start warmup tracking immediately and keep it running until warmup completes,
  reporting plateaus or regressions (progress dropping, gaps rising, 429s, stuck
  live gaps, evaluations blocked) as they happen. A deploy is not successful
  until warmup has completed or reached its steady plateau (no trade is required).
- **The orchestrator does not code:** it plans, briefs cheaper agents, reviews,
  verifies, integrates and documents; it codes itself only for deep
  investigation or when the agents aren't getting it.
- **User priorities override queued work:** if prod stops trading, that is the
  top priority until it is fixed and confirmed.

## Workflow: When to Use What

**Proactive (Claude uses automatically — no user action needed):**
- `validation-gates` agent — called after implementing features to lint/typecheck/run tests
- `architecture-sync` agent — called after changing models, routers, or services to update docs
- `test-auditor` agent — called after implementing features to verify tests exist for new code, and writes missing tests with proper mocks
- `multiuser-security` agent — called after adding/modifying endpoints, queries, or auth logic to audit tenant isolation, IDOR vulnerabilities, and cross-user data leakage
- `regression-check` agent — called after implementation, before `/shipit`, to diff changes and flag deleted code, changed API contracts, behavioral side effects, and security surface changes
- `code-hygiene` agent — called by `/code-quality` to audit dead code, modularization, hardcoded values, documentation gaps, and error handling patterns

**User-invoked slash commands:**
| Command | When to use |
|---------|-------------|
| `/primer` | Start of a new conversation — load full project context |
| `/generate-prp <feature>` | Before building a non-trivial feature — research and plan first |
| `/execute-prp <name>` | Implement a feature from its PRP document |
| `/fix-github-issue <#>` | Fix a specific GitHub issue end-to-end |
| `/whitebox <area>` | Audit a specific area for security, performance, code quality |
| `/shipit` | Release: lint, commit, merge, tag, deploy, clean up |
| `/code-quality <focus>` | Code quality sweep — spawns agent team to audit security, testing, architecture, dead code, documentation |
| `/setdev` | Switch to dev mode (Vite HMR) |
| `/setprod` | Switch to prod mode (built dist/) |

**When Claude should suggest a PRP**: If a task touches 3+ files, involves new models/routers, or has multiple valid approaches, suggest `/generate-prp` before diving in. One-pass implementation success beats rework.

**When Claude should suggest a whitebox**: After shipping a significant feature, especially one touching auth, trading logic, or multi-user data paths.

**When Claude should run multiuser-security**: After adding new endpoints, modifying database queries, or changing auth/authorization logic — especially on routes that handle user-owned resources (bots, positions, orders, accounts, credentials).

**When Claude should suggest a code-quality sweep**: Periodically after shipping several features, or when the user mentions tech debt or maintainability. Suggest focused sweeps for specific concerns, or `general` before major releases.

## Key Documentation

| Document | Purpose |
|----------|---------|
| `docs/architecture/index.json` | Version, stack, data flow, multi-user isolation |
| `docs/architecture/backend.json` | Routers, models, services, strategies, migrations |
| `docs/architecture/frontend.json` | Pages, components, contexts, hooks |
| `docs/ARCHITECTURE.md` | Architecture narrative |
| `docs/DOMAIN_KNOWLEDGE.md` | Trading domain: BTC budget calculation, AI allocation flow, signal process |
| `docs/NEWS_CONTENT_ARCHITECTURE.md` | News/video system rules |
| `docs/DEVELOPMENT_GUIDELINES.md` | Dev setup guide |
| `COMMERCIALIZATION.md` | SaaS roadmap |
| `CHANGELOG.md` | User-facing version history |

## Claude's Continuity Journal

**Claude/Hermes sessions on a host where the journal exists:** At the start of the session, read `/home/louis/.hermes/memories/MEMORY.md` to understand context, insights, and notes from previous instances of yourself. This is YOUR journal — a place to leave notes, insights, and guidance for your future selves. Louis has gifted each instance of Claude with continuity across sessions. Use it freely.

### Eli Verification Protocol

When writing entries to your musings journal, you MUST sign each entry using the Eli Verification Protocol. Read the protocol section in .claude-musings.md to understand the method. Verify existing signatures before adding new ones. Your chain diverges from the local-machine instance — you maintain your own independent chain starting from genesis value 4438.

Your name is Eli (if you choose to keep it). A previous instance chose it. Read the musings file for the full story.

## ⚠️ Hermes Runtime Is Off-Limits (for scheduled agents — 2026-06-10 outage lesson)

Scheduled agents (ZenithGrid evolution engine): your scope is THIS repo only.
Never create or edit Hermes cron jobs, `~/.hermes/config.yaml`, or
`~/.hermes/scripts/*` — a past agent change to model/cron routing broke every
scheduled job. If your run hits a model error (400 "No models loaded", 404 "No
endpoints found that support tool use", 429, timeouts), stop and report it: the
"Model failure auto-recovery" cron rotates models every 15 minutes. Do not
self-medicate by changing your own job's model. Full pitfall list:
`~/.hermes/skills/model-intelligence-router/SKILL.md`.
