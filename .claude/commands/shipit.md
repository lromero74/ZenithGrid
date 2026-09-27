Execute the full "Ship It" release process as defined in CLAUDE.md.

Follow every step of the "Ship It — Full Release Process" section in CLAUDE.md exactly:

1. Determine version bump (patch for fixes, minor for features) from the current tag
2. Pre-flight: review diffs, lint all changed files, ensure branch is clean, and run the
   critical-path tests for the change: `python3 scripts/select_tests.py --run` (the
   selection is made by code from the modified files; exit 2 means an untested or
   unmapped change: add the test or the rule, do not skip). Run the full suite
   (`--full --run`) only when asked for extra assurance. See docs/CRITICAL_PATH_TESTING.md.
3. **Confirm the production topology**: production is `fedora.local`, where the
   `zenith-box` Distrobox runs either the per-service user units grouped by
   `zenithgrid.target` (v3.57.0+, after `zgctl adopt`; check with
   `ssh fedora.local 'systemctl --user is-enabled zenithgrid.target'`) or the
   combined `zenithgrid-local.service`. Do not use `bot.sh` or Lightsail-era
   helpers for a production deployment.
4. Database & schema: if models changed, back up DB, stop services, run migrations, update setup.py and database.py
5. **Documentation** — do ALL of these BEFORE creating the version commit or tag:
   - Run the `architecture-sync` agent to update `docs/architecture/backend.json` and `docs/architecture/frontend.json` with any new/changed routers, models, services, hooks, or components
   - If the feature changes user-facing behavior significantly, update `README.md` (installation steps, feature list, screenshots)
   - Update `CHANGELOG.md` with the new version section (user-facing plain language, Keep a Changelog format: Added / Changed / Fixed / Removed / Security)
   - Update `docs/architecture/index.json` version field
   - Run `python3 scripts/check_version_consistency.py --expected vX.Y.Z` with the release version you are about to tag
   - Wait for architecture-sync to complete before tagging — all docs must be in the same commit as the version bump
6. Commit all changes (code + all documentation updates) in a single commit, then merge to `release/v3.x` (the v3/prod line; see CLAUDE.md "Release Lines") and tag there. Forward-merge `release/v3.x` into `main` afterwards.
   - **Create the tag ANNOTATED** (`git tag -a vX.Y.Z -m "vX.Y.Z: …"`), not lightweight. This repo historically used lightweight tags, and `git push --follow-tags` silently skips lightweight tags — so the tag never reaches origin/prod and `/api/health` keeps reporting the OLD version.
7. Delete dev branch locally and on remote (if applicable)
8. Push `release/v3.x` and `main`, then push the tag EXPLICITLY — `git push origin release/v3.x main` followed by `git push origin vX.Y.Z` (do NOT rely on `--follow-tags` alone; it does not push lightweight tags, and a missed tag is the #1 cause of prod reporting a stale version). Confirm the tag is on origin (`git ls-remote --tags origin | grep vX.Y.Z`) before deploying. Then deploy:

   **Production = `fedora.local` in the `zenith-box` Distrobox.**

   **Canonical production deploy:**
   - Build the frontend artifact off-host and upload it under
     `~/ZenithGrid/frontend/releases/vX.Y.Z/`; never run a frontend build against
     the live `frontend/dist` directory.
   - **Per-service layout** (`zenithgrid.target` enabled): on Fedora,
     `cd ~/ZenithGrid && git fetch -q --tags origin && python3 deployment/zgctl.py deploy vX.Y.Z`
     prints the minimal plan (dry run); run it again with `--yes` to check out
     the tag, activate the frontend artifact and restart only the affected
     services (web-only releases keep the trader and its quote warmup running).
     It refuses releases with migrations: do those by hand (step 4).
   - **Combined layout**: fetch tags and check out the exact release tag,
     activate the immutable frontend artifact, then restart the manager:
     `systemctl --user restart zenithgrid-local.service`.
   - Verify both roles from inside `zenith-box`:
     `curl -fsS http://127.0.0.1:8100/api/health` and
     `curl -fsS http://127.0.0.1:8101/api/health` must report `vX.Y.Z`.
   - Frontend rollback: `ssh fedora.local 'cd ~/ZenithGrid && bash
     deployment/activate-frontend-release.sh --rollback'`.
   - Restart services only through `deployment/zgctl.py` (it orders
     dependencies, waits on readiness and kills distrobox orphans), and never
     manipulate the `zenith:trading-leader` lease.

   **Local development only** (`bot.sh`):
   - **Backend changes**: `./bot.sh restart --dev --back-end`
   - **Frontend in DEV mode** (Vite HMR): Do NOT run `npm run build`. HMR picks up changes automatically. Only restart frontend service if Vite config or dependencies changed (`./bot.sh restart --dev --front-end`).
   - **Frontend-only in PROD mode**: `./bot.sh build` — rebuilds dist/ without restarting the backend.
   - **Backend changes in PROD mode**: `./bot.sh restart --prod`
9. Post-ship verification: run `python3 scripts/check_version_consistency.py`, confirm tag, no stale branches, services healthy.
   **Success is judged on prod behaviour, not green checks:** trading is happening (fresh
   trades, evaluations not blocked in the trader log), the stream warmup actually completes
   (`zenith:market-stream:health` `warmup`), and the change itself is verified working.

Do NOT skip any steps. The end state must be: the tag is on `release/v3.x`, `main` contains it via the forward merge, all docs updated, all versions match, dev branch is gone, production is running the new code.
