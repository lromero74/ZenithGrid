# Releasing and deploying

## Release Process (Ship It)

Use `/shipit` or follow the equivalent steps below for the full process. No separate merge or deployment confirmation is required for work within the user's requested scope unless the user explicitly asks to hold the release. Key ordering:

1. Lint + review diffs, then `python3 scripts/select_tests.py --run` (critical-path tests for the change)
2. **Documentation BEFORE tag** — all of these must be in the same commit as the version bump:
   - Run `architecture-sync` agent to update `docs/architecture/backend.json` and `frontend.json`
   - Update `README.md` if user-facing features or setup steps changed
   - Update `CHANGELOG.md` (user-facing plain language, Keep a Changelog format)
   - Update `docs/architecture/index.json` version field
3. Commit with all code + all documentation updates together
4. Merge to `main` (--no-ff) for v5 releases (see Release Lines). (The release-lineage guard, `python3 scripts/check_release_lineage.py <branch>`, applies only if `release/v3.x` is ever touched before it is retired.)
5. **Tag BEFORE deploy** — version is read live from git tags. Tag the `main` merge commit itself (the exact commit approved for shipment); verify with `git log --oneline --decorate -1 vX.Y.Z` before pushing. Shipped tags are immutable — a misplaced tag stays, the process is fixed going forward.
6. Push `main` and the tag
7. Deploy to **fedora.local** (production since 2026-11-21) using [`docs/DEPLOYMENT.md`](../DEPLOYMENT.md):
   - Use `ssh fedora.local`; deploy the exact tag (`git fetch --tags origin && git checkout vX.Y.Z`; `git describe --tags --exact-match` must match) with `python3 deployment/zgctl.py deploy vX.Y.Z --yes`, or the manual tagged procedure in DEPLOYMENT.md.
   - Build frontend releases off-host and activate the immutable versioned artifact with `deployment/activate-frontend-release.sh`. Never build into the live `dist` target.
   - Restart only the affected units. A branding/web-only change should not restart the Python trader; for changes that require a trader restart, start warmup tracking immediately and do not call the deploy successful before warmup completes or reaches its steady plateau.
   - For database migrations, back up first, stop all app writers, migrate with PostgreSQL alone, then restore services. Never migrate against a running process.
   - Follow the [host-switch checklist](../PRODUCTION_HOST_SWITCH.md) for any promotion/failback. Do not deploy during package upgrade activity or with pending systemd jobs. Never run traders on two hosts. The Lightsail deploy scripts are DORMANT (see Service Management).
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

## Deploy success and warmup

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

## Evidence-driven audit-fix authority

When the `evidence-driven-audit-fix` skill is running and an issue is resolved
(failing test first, minimal root-cause fix, critical-path tests green with zero
failures AND zero warnings, `git diff` self-checked), it may commit, tag, and
deploy without asking — this satisfies the git safety default for that flow.
Releases still go through this file's own protocol (dev branches, CHANGELOG,
both health endpoints). Outside the skill, leave work uncommitted for review.
