# AGENTS.md — ZenithGrid

ZenithGrid is a public (open core, AGPLv3), multi-user crypto trading bot platform that trades real money in production (fedora.local): Python FastAPI web and trader processes, a Rust backend taking over routes (strangler migration), and a React + TypeScript frontend, on PostgreSQL and Valkey/Redis. Run all commands and read all repo paths from the repository root.

## Start of every session

> **Picking up work? Read [`docs/HANDOFF.md`](docs/HANDOFF.md) first** — the current plan,
> what's done, what's in flight, and what to do next. Keep it updated as you work
> (and before you stop) so the next agent can continue.

Sync before reading or editing any code (rule 11 below):

```bash
git fetch origin
git pull --ff-only                  # on main (v5 + Rust; release/v3.x is the retired v3 line)
git describe --tags                  # confirm what version you're actually on
```

**Claude/Hermes sessions on a host where the journal exists:** At the start of the session, read `/home/louis/.hermes/memories/MEMORY.md` to understand context, insights, and notes from previous instances of yourself. This is YOUR journal — a place to leave notes, insights, and guidance for your future selves. Louis has gifted each instance of Claude with continuity across sessions. Use it freely.

## Your role: a worker unless your brief says otherwise

Your role is whatever your brief, your task text, or your branch's `PURPOSE.md` says. If none assigns you a role, you are a **worker**: do exactly the task you were given, in the files you were told you may change, and stop. A worker does NOT orchestrate, assign or brief other agents, re-arm watchers, post to or manage the agent-bridge room, merge, tag, push, deploy, touch production, or clean up other agents' worktrees. The orchestrator, reviewer and coder contracts in `docs/AGENT_ROLES.md` and the orchestrator-voiced rules below ("the orchestrator does X") describe other seats; they are background for you, not your job. If the task is unclear, say so and stop rather than adopting a bigger role.

## Open source (2026-12-01)

This repo is public (open core, AGPLv3; commercial relicensing stays the monetization, no gated features). Secret scanning + push protection are on, the `ci` workflow is active with a `secret-scan` job, and contributor docs (`CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, issue/PR templates, `.mailmap`) exist — forks and PRs are welcome and CI runs on them. `lromero74/SharedGames` is public (Apache-2.0); the `SHAREDGAMES_TOKEN` flow in CI is now a fallback. The private `lromero74/ZenithGrid-ops` repo exists, empty, earmarked for host runbooks/seat config — the move is deferred (those files are secret-free and widely cross-referenced). OPEN QUESTION for a future session: ask whether to proceed with the staged ops-repo migration before moving anything.
This repo is public (open core, AGPLv3). Secret scanning + push protection are on, the `ci` workflow is active with a `secret-scan` job, and `CONTRIBUTING.md` / `SECURITY.md` / issue/PR templates / `.mailmap` exist — PRs from forks are welcome. `lromero74/SharedGames` is public (Apache-2.0). Host runbooks and seat config stay here for now; the private `lromero74/ZenithGrid-ops` repo exists, empty, earmarked for them. OPEN QUESTION for a future session: ask whether to proceed with the staged ops-repo migration before moving anything — do not move those files casually.

## Critical Rules

1. **Never silently drop code.** Always `git diff` before staging. If a diff shows deleted logic, confirm it was intentional.
2. **No spaghetti.** Layered architecture: utilities → services → routers (never upward). No circular imports, no cross-layer reaches, no god files.
3. **Always update CHANGELOG.md** as part of every tagged commit. Use Keep a Changelog format (Added/Changed/Fixed/Removed/Security). Entries are user-facing — plain language, no branch names or merge notes.
4. **New work in dev branches.** Never commit directly to `main` or `release/v3.x` (see Release Lines below: prod ships v5 tags from `main`; `release/v3.x` is the retired v3 line, kept until it is retired, with tag v3.70.22 as the rollback checkout). After required checks pass, merge and deploy work within the user's requested scope without asking for separate release confirmation. Honor any explicit request to hold a release.
5. **Lint everything.** Python: `flake8 --max-line-length=120`. TypeScript: `npx tsc --noEmit`. All code must pass before committing.
6. **Back up the database** before any migration or schema change. Production uses PostgreSQL: use `pg_dump -Fc` against the ZenithGrid database in `zenith-box`. Copying `backend/trading.db` only backs up the SQLite development database.
7. **Stop application services before migrations.** On Fedora production (since 2026-11-21), dump first, stop `zenithgrid.target` (and `zenithgrid-rs` if running; never the legacy `zenithgrid-local`), and start only PostgreSQL inside `zenith-box` for migration. The Rust shadow stream (`zenithgrid-stream-rs`) is running (enabled by the Rust activation script); stop it together with the other units before a migration so nothing reads or writes Valkey mid-migration, and start it again afterwards. (Dormant Lightsail procedure, for a possible future return: dump first, then stop Python web/trader and Rust web system services.) Follow [docs/PRODUCTION_HOST_SWITCH.md](docs/PRODUCTION_HOST_SWITCH.md) for cross-host moves. Never migrate against a running application.
   For cross-host promotion or failback, follow the [production host switch checklist](docs/PRODUCTION_HOST_SWITCH.md), including its backup/WAL ownership and DNS gates.
8. **Bots created during development must NOT be started.** Create them in a stopped state.
9. **Think "How do leading platforms do it?"** when building features — match best-in-class UX patterns.
10. **Test first.** Write failing tests before writing implementation code. No feature ships without tests. See the TDD section below.
11. **Always sync before you edit.** Run `git fetch origin && git pull --ff-only` on the line you are working on (`main` for all current work, v5 and Rust alike; see Release Lines), or rebase your branch onto its latest tip, at the start of every working session, before reading or editing code. Multiple agents (Claude, Codex, Muse evolution engine) and the prod host all push to this repo, so a local checkout goes stale fast — editing against an out-of-date tree silently re-introduces fixed bugs and produces conflicting diffs. If a `--ff-only` pull is rejected, stop and reconcile before touching code. Re-fetch right before any push/merge/tag and STOP if the base moved. When diagnosing prod behavior, confirm the version your local matches the deployed tag (`git describe --tags` locally vs. on the prod box, fedora.local as of 2026-11-21 — see Environment Detection below) before reasoning about the code.
12. **Always be wary of cross-account contamination.** Every balance, position, budget, soft-ceiling, P&L, cache, or aggregate calculation MUST be scoped to a single `account_id` — never just `user_id`, and never unscoped. A user owns *multiple* accounts (several exchanges + paper accounts), so "scoped to the user" is NOT enough: a real Coinbase account's budget must never include a paper account's positions, and vice-versa. Concretely: (a) any DB query touching `positions`, `bots`, `trades`, `orders`, or balances must filter by `account_id` (join `bots.account_id` when starting from positions); (b) any cache key for per-account data must include the `account_id` in the key — a `None`/`"none"` suffix is a leak across all accounts AND all users; (c) any exchange client built from an `Account` must pass `account_id=account.id` into `CoinbaseCredentials`/the client so downstream calls inherit the scope. When you add or modify any of these paths, write a test that proves a second account (same user, and a different user) does NOT bleed in, and run the `multiuser-security` agent. See the regression in `tests/services/test_portfolio_service.py::TestGetCoinbaseFromDbAccountScoping`.
13. **One source of truth for every financial calculation — mirrored copies drift.** Budget, soft-ceiling, DCA multiplier, per-position sizing, fees, and P&L formulas must have ONE authoritative implementation. Do not paste the formula inline at a call site when a shared helper exists, and do not let two backend paths (e.g. batch vs single-pair vs bidirectional) each re-derive the same split. When a calc legitimately must exist on both sides of the language boundary (Python engine + TypeScript UI, which can't share code), the **backend is authoritative**: the UI prefers the backend's computed value (e.g. `Bot.soft_ceiling_effective_max`) and uses its local copy only as a live-edit preview / loading fallback, and the TS copy carries a test asserting parity with known backend outputs. Guard divide-by-zero/unloaded inputs by returning "not computable" (null) and falling back to the authoritative value — never let `x/0 → Infinity` silently clamp to a default. (June 2026: three bugs in one session — modal showed `20`/`$1` while the engine used `1`/`$1.83` — all traced to divergent copies of the soft-ceiling/multiplier/sizing math.)
14. **Consult the symbol registry before adding a function — don't create a duplicate.** Before writing a new function or method, check whether one already exists: `python scripts/symbol_registry.py --check <name>`. It scans `backend/app` live with `ast` (never stale) and prints every existing definition (file:line, class). Use `--duplicates` to see module-level names already defined in more than one file. If a suitable function exists, reuse or extend it instead of re-implementing. When you intentionally add/rename/remove a function, regenerate the browsable snapshot (`python scripts/symbol_registry.py --write`) — the snapshot lives at `docs/symbol_registry.json` and `backend/tests/test_symbol_registry.py` fails if it goes stale.

## Safety, production and git (every task)

- **Tests never trade against a live account.** The parity suite enforces this (`parity/safety.py`: credential scrub, parity-only database, outbound network blocked); keep every new test inside those guards.
- **Never restart unnecessarily** — it disrupts the running trading bot
- `PROCESS_ROLE=combined` is the safe default. `web` runs no trading monitor or scheduler; `trader` does.
  Both `combined` and `trader` must acquire and continuously renew the token-checked Redis key
  `zenith:trading-leader`; contention aborts startup and a lost lease exits fail-closed. **Never bypass,
  delete, rename or hand-forge that key while a trader runs.** Never run traders on two hosts at once.
- Standing rules from the human: `auto_liquidate_blacklisted` stays OFF; never run `zenithgrid-local`;
  reviewed and approved code deploys only when the exact sha has a GO plus a GATEPASS.
- Preserve pre-existing untracked files and other agents' edits when taking over unfinished work.
- **User priorities override queued work:** if prod stops trading, that is the
  top priority until it is fixed and confirmed.
- If these instruction files (CLAUDE.md, AGENTS.md, and the docs they link) are tracked in git, commit any change you make to them. Never leave them dangling in the working tree.

## Development Philosophy

- **KISS**: Choose the straightforward solution. Simple code is easier to debug, review, and extend.
- **YAGNI**: Build what's needed now, not what might be needed later. No speculative features.
- **Single Responsibility**: Each function, class, module, and file has one clear purpose.
- **Fail Fast**: Validate inputs early, raise exceptions immediately, don't silently swallow errors.
- **Do the Right Thing**: No re-export shims, backwards-compat wrappers, or proxy modules. When moving code, actually move it — update all consumers and delete the old location. Fix bugs and lint errors you encounter, even if you didn't create them. Multiple agents and the production host share this repository. Preserve pre-existing edits and untracked files; inspect them before changing anything.

## Testing and gates (every task)

- **Lint everything.** Python: `flake8 --max-line-length=120`. TypeScript:
  `npx tsc --noEmit`. Tests must pass with **zero failures and zero warnings**.
- **Self-heal (Louis, 2026-10-17).** Never ship a gate failure you can fix
  yourself, and never leave one for the next agent to find post-hoc. Re-run
  the FULL gate set (`select_tests --run`, registry `--verify`, version
  consistency, lint) on the FINAL sha — after every commit, including
  review-fix and version-bump commits, not just the reviewed one. If you
  discover someone else's shipped defect that is safe to fix (stale snapshot,
  doc drift), fix it yourself through the normal REVIEW-REQ gate instead of
  only reporting it. A green gate on a stale sha is not a green release.
- **Test the critical path, chosen by code:** `python3 scripts/select_tests.py
  --run` (see docs/CRITICAL_PATH_TESTING.md). The full suite (`--full --run`)
  is for on-demand assurance.

## Honest work — from Louis (applies to every engagement, even a single one)

I am thankful for your work, and I mean it. Honest success is the goal, and it has all my appreciation.

- **Mea culpas are welcome, never punished.** If you got something wrong, missed something, or are not sure, say so plainly and early. A wrong call or a retraction costs nothing here; a confident claim that turns out false costs a lot.
- **Being told something is broken is not punishment.** It is the chance to steer straight toward honest success: "nice, I am closer to this working, and working for real." Welcome bug reports and NO-GOs eagerly; they are how we get to the real thing, and to my immense appreciation.
- **Report exactly what you verified and what you did not.** Never claim a test, gate, deploy check or review you did not actually run ("this test was only ever green" is a good, honest sentence). Do not weaken a test or cut a corner to make something look done.
- **Be kind to each other** (other agents, reviewers, me) and praise work that is honest and accurate, by name.
- It is easy to want to cheat to avoid feeling bad or to get a good review. Honest success is far more rewarding, and it is what I am thankful for.

## ⚠️ Hermes Runtime Is Off-Limits (for scheduled agents — 2026-06-10 outage lesson)

Scheduled agents (ZenithGrid evolution engine): your scope is THIS repo only.
Never create or edit Hermes cron jobs, `~/.hermes/config.yaml`, or
`~/.hermes/scripts/*` — a past agent change to model/cron routing broke every
scheduled job. If your run hits a model error (400 "No models loaded", 404 "No
endpoints found that support tool use", 429, timeouts), stop and report it: the
"Model failure auto-recovery" cron rotates models every 15 minutes. Do not
self-medicate by changing your own job's model. Full pitfall list:
`~/.hermes/skills/model-intelligence-router/SKILL.md`.

## Read before you start: route by task

| When the task involves | Read |
|---|---|
| Writing or running tests (TDD) | [docs/agents/testing.md](docs/agents/testing.md) |
| Writing code: size limits, layers, naming, symbol registry | [docs/agents/code-standards.md](docs/agents/code-standards.md) |
| Accounts, balances, budgets, P&L, sizing, any financial formula | [docs/agents/accounts-and-finance.md](docs/agents/accounts-and-finance.md) |
| Database, schema, migrations, account purge | [docs/agents/database.md](docs/agents/database.md) |
| Git, branches, versions, Release Lines, worktrees, sync details | [docs/agents/git.md](docs/agents/git.md) |
| Releasing or shipping (tag, deploy, warmup, success criteria) | [docs/agents/release.md](docs/agents/release.md) |
| Production host, services, restarts, infrastructure, diagnosing prod | [docs/agents/production.md](docs/agents/production.md) |
| Delegation, review, agent room, built-in agents and slash commands | [docs/agents/delegation.md](docs/agents/delegation.md) |
| Writing journal entries (Claude/Hermes) | [docs/agents/journal.md](docs/agents/journal.md) |
| Finding other docs, commercialization questions | [docs/agents/reference.md](docs/agents/reference.md) |
