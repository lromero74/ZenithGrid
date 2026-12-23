# Git, branches and versions

## Always sync before you edit

Why this is non-negotiable here:

- **Multiple agents push to this repo.** Claude, Codex, and the prod host all
  commit and tag. A checkout that looked current an hour ago can be several
  releases behind. (Real example: a local `main` sat at `v2.167.1` while
  `origin/main` and production were at `v2.167.8` — seven releases of
  soft-ceiling/rebalancer fixes missing.)
- **Editing a stale tree silently re-introduces already-fixed bugs** and produces
  diffs that conflict with work another agent already shipped.
- **When diagnosing production behavior, match versions first.** Compare your local
  `git describe --tags` against the deployed tag on fedora.local
  (`ssh fedora.local "cd ~/ZenithGrid && git describe --tags"`). Confirm the active host in
  `docs/DEPLOYMENT.md` before reasoning about code paths.

If `git pull --ff-only` is rejected (diverged history), **stop and reconcile**
before touching code. Do not force anything.

## Release Lines: v5 (current) and v3 (retired)

v5.0.0 shipped 2026-12-14 and v5.0.1 is live (2026-12-15). `main` is the only
active line: the v5 app (Python web/trader and the frontend) and the Rust
strangler both live there. The Rust migration plan is
`docs/RUST_MIGRATION_PLAN.md`.

| Line | Branch | Tags | Status |
|---|---|---|---|
| **v5** (Python web/trader + frontend, Rust backend alongside during the strangler migration) | `main` | `v5.0.0`+ | **What prod runs today** (v5.0.1 live). All new work lands here |
| **v3** (Python backend) | `release/v3.x` | up to `v3.70.22` | Retired line. The branch is kept until it is retired; tag `v3.70.22` is the rollback checkout |

The tag `v3.54.1` is the frozen snapshot of the Python backend at the fork point (the former `archive/python-backend-v3.54.1` branch pointed at the same commit and was removed 2026-10-17 as redundant).

**Rules:**

- **Prod deploys a tag, never a branch tip.** Every prod release is a `v5.*` tag cut on `main`, deployed on the host with `python3 deployment/zgctl.py deploy vX.Y.Z --yes` (see docs/DEPLOYMENT.md). Verify the checkout with `git describe --tags --exact-match`.
- **All work** (fixes, features, security, Rust, parity) branches from `main` and merges back into `main` with `--no-ff`. No new work goes into `release/v3.x`, and `main` is never merged into it.
- **Rollback** is a checkout of tag `v3.70.22` on the host plus `zgctl.py restart web trader --yes`. Never `zgctl deploy v3.70.22`: it would activate the v3 frontend and revert the UI.
- **Lineage guard (kept branch):** if `release/v3.x` is ever touched before it is retired, run `python3 scripts/check_release_lineage.py <branch>` first; it must print `lineage OK` (it fails if the branch carries main-only commits).
- **Rust strangler releases** on `main` are tagged **`rust-X.Y.Z`** (they rank below `v5.*` in `git tag --sort=-version:refname`) and shipped with `deployment/rust/ship-rust.sh`. **Never create any `v4.*` tag**: v5 superseded the v4 line, and prod reads the highest fetched tag as "latest", so a stray v4 tag would confuse version reporting.
- **Dual implementation:** once a route, job, or engine path exists in both backends, every behavior change lands in both, with a parity test. A path only Python owns changes on `main` like everything else.
- **Bugs found while porting are fixed in BOTH backends, never mirrored.** When the parity suite exposes a v3-era bug (a 500, a wrong value), fix it test-first on `main`, then make Rust match the fixed behavior. Parity is with *correct* behavior, not with defects. (Louis, 2026-09-25; examples: v3.54.7 aware datetimes, v3.54.8 negative offsets.)
- **Version numbers:** `v5.x` keeps the minor-rolls-at-99 policy within 5.x. If 5.x ever reaches 5.99, continue with patch releases or ask Louis.

## Git & Branch Workflow

```bash
# Feature development
git checkout -b fix/my-fix main      # all current work (v5 + Rust) — see Release Lines
git checkout -b feature/my-feature main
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
(`v5.99.x` → `v6.0.0`). Patch increments are unaffected. Major bumps therefore no
longer imply a breaking change on this project — they're just the odometer rolling.

**Repo hygiene**: Keep tidy — local AND remote. Delete merged branches. Don't leave loose files in the tree or commit `.bak`/`.fixed` copies (git history is the backup). Every branch lives in its own git worktree (`git worktree add`), never just a branch in a shared checkout, and starts with a git-ignored, never-committed `PURPOSE.md` at its root (see the PURPOSE.md-first rule in `docs/AGENT_ROLES.md`). Never rebase, checkout, or clean another owner's worktree.

**Worktree rebase state (2026-12-01, after merges #38–#42):** every named worktree branch is behind the open-source merges (docs-only, nothing broken). The `opencode` watchdog-hardening worktree is dirty — owner-only. `cycle-refuse-unsupported` is clean; its owner rebases onto `origin/main` and should expect a `CHANGELOG.md` Unreleased conflict (keep both entries). `release-v3-integration-20261030` is a stale Oct-30 v3-line branch — delete if done, never rebase onto `main`. The nine `/tmp/claude-501/*` trees belong to another agent — leave them. `.claude/worktrees/rust-stateful-product-monitor-freebuff-20261025/` is a stale directory with no registered worktree — owner to confirm and remove. Script locations:
- `scripts/` (root, **tracked**) — permanent, shared tooling worth committing.
- `backend/scripts/` (**gitignored**) — throwaway/local backend helpers; drop & forget.
- `scratch/` (root, **gitignored**) — any other throwaway scripts/experiments. See `scratch/README.md`.

These ignored dirs ignore their contents wholesale, so put throwaway scripts there instead of growing `.gitignore` per file.

## Further git rules

- Branches: `feature/…`, `fix/…`; commits on a tag read `vX.Y.Z: concise summary`. Patch = fixes and code
  quality, minor = new features/endpoints/UI, major = breaking change or the minor would pass 99 (then
  the major rolls and the minor resets to 0). v5 prod tags are always three-part `vMAJOR.MINOR.PATCH`
  cut on `main`; Rust strangler releases on `main` are tagged `rust-X.Y.Z`; never create any `v4.*`
  tag (v5 superseded the v4 line).
- Chain destructive git steps with `&&`, guard empty variables, never pop a stash you did not create, and
  only delete absolute paths you have just looked at (the working directory resets between shell calls).
- In an agent worktree, symlink the real `backend/venv` by absolute path for gates and NEVER `git add -A`
  (the symlink would be committed and a merge can destroy the real venv).

## Worktree rebase state (2026-12-01, after merges #38–#42)

Every named worktree branch is behind the open-source merges (docs-only, so nothing is broken). Never rebase, checkout, or clean another owner's worktree — report status and let the owner do it:
- `opencode` watchdog-hardening worktree: dirty + behind — owner-only, do not touch.
- `.claude/worktrees/cycle-refuse-unsupported`: clean; owner runs `git rebase origin/main`. Expect a `CHANGELOG.md` Unreleased conflict (both sides append bullets) — keep both entries.
- `.claude/worktrees/release-v3-integration-20261030`: stale Oct-30 v3-line branch — delete if done, never rebase onto `main` (wrong line).
- `/tmp/claude-501/*` (9 trees, other agent's): leave entirely; the 6 detached SHAs are already contained in `main`.
- `.claude/worktrees/rust-stateful-product-monitor-freebuff-20261025/`: stale directory, no registered worktree — owner to confirm and remove.
