# CI / CD

## What runs where

- **CI (GitHub Actions, `.github/workflows/ci.yml`)**: on every push and pull
  request. Python 3.12 (matches the local `backend/venv`), installs
  `backend/requirements.txt`, then runs `scripts/select_tests.py --base
  origin/<target> --run`, where target is the PR base; on push it is the previous
  tip (`github.event.before`), or `main` for a new branch. It then runs flake8 (max line length 120) on the changed Python files.
  Full-history checkout (`fetch-depth: 0`). No secrets, no deploy step.
  Triggers are limited to pushes to `main` and `release/v3.x`, pull requests, and manual dispatch, to keep Actions minutes within the private-repo free allowance. Agent feature branches are gated locally by `select_tests` and room reviews, and get CI when a PR exists.
  Timeout 60 minutes. Only superseded PR runs are cancelled; push runs are never
  cancelled, and each push run has its own concurrency group, so a pending push run
  is never replaced either. Every pushed range gets tested. Frontend deps are installed with
  `npm ci` because the selector runs vitest.
- **Deploy (not in CI)**: production is fedora.local (since 2026-11-21; the
  Lightsail host was deleted)
  (see `docs/DEPLOYMENT.md`). CI never deploys. Deploys are run by hand by the
  orchestrator.

## How a release is cut today

1. Prep branch: CHANGELOG entry and version bump.
2. `--no-ff` merge into `main`, then tag `vX.Y.Z` on the merge commit. (The
   release-lineage check, `scripts/check_release_lineage.py`, applies only if
   `release/v3.x` is ever touched before it is retired.)
3. Push `main` and the tag.
4. Ship to fedora.local with `python3 deployment/zgctl.py deploy vX.Y.Z --yes` (or the tagged procedure in `docs/DEPLOYMENT.md`; `ship-lightsail.sh` is DORMANT since 2026-11-21), then check health and warmup.
5. Remove the branch and worktree.

The merge, tag and push steps are the mechanical part. Work on automating them is in progress
(`scripts/cut_release.py`, T-cd-cut-release), and it will refuse to run
without a room GATEPASS for the exact sha.

## What is not yet verified

- The workflow has been validated as YAML and by a clean-HOME rewrite test; the first green run is the real proof. It has not run on GitHub
  Actions, because Actions cannot be run locally.
- The first real run is the proof. Check its result before relying on it.

## SharedGames dependency (public since 2026-12-01)

`frontend/package.json` depends on `lromero74/SharedGames`, public since
2026-12-01 (Apache-2.0) — plain `npm ci` works for everyone, no token needed.
CI installs frontend dependencies only when a diff touches `frontend/` and only on
trusted runs: a push to main or release/v3.x, or a manual dispatch on main or
release/v3.x. A dispatch from any other ref is refused up front. Pull requests
never get the token: a PR that touches `frontend/` gets a warning, and its frontend suites
are skipped by design (they run on the push after merge). On trusted runs CI still
rewrites the `git+ssh://` and `ssh://` URLs for that repo to HTTPS using the repo secret
`SHAREDGAMES_TOKEN` (masked in logs) as a fallback; the token is a fine-grained PAT with
read-only Contents access. If the secret is missing for a frontend or dispatch run, CI fails with a clear
message naming it; it never skips frontend tests silently.

Base resolution lives in `scripts/ci_resolve_base.py` and is unit-tested for
pull_request, push with a before sha, push of a new branch, and workflow_dispatch.
