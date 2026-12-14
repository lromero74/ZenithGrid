<!-- Read-only analysis by a Sonnet worker, 2026-12-14, reviewed by the orchestrator. Facts verified against the repo at that time (origin/feature/v5 = rust-0.9.86); host-only items are marked unverified. Decision taken: Option A (see docs/DECISIONS.md 2026-12-14 08:30). -->

# Python release path: facts and plan for making v5 the single line

Prepared 2026-12-14 (UTC ~16:30) by a read-only analyst. Repo read: worktree `.../.claude/worktrees/v5`.
Refs after `git fetch origin` at 16:15 UTC: origin/main = df280fa8e, origin/release/v3.x = c5ca57345
(= tag v3.70.22), origin/feature/v5 = 4b9cc9e95 (= tag rust-0.9.86). Nothing in any project repo was edited.
Two small exceptions, both outside the project repos: (1) a throwaway `git init` under the scratchpad
(`.../scratchpad/describe-test`) to test `git describe` tie-breaking; (2) read-only `gh api` GETs against
the GitHub repo (branch protection, tag ruleset). I did not ssh anywhere, so every statement about the host
is from repo files or the brief and is marked "unverified (host)".

Legend: path:line citations are in the v5 worktree. "VERIFIED" = I ran a read-only command or experiment.
"UNVERIFIED" = could not be proven from the repo.

======================================================================
(a) SUMMARY (10 lines)
======================================================================
1. History is one straight line: release/v3.x (tip = v3.70.22) is an ancestor of main (+652 commits), which is an
   ancestor of feature/v5 (+76 more). v5 contains every v3.x commit; nothing from v3.x is missing from v5.
2. Because main is an ancestor of v5, "make v5 the trunk" is a pure fast-forward of main to v5 (no merge commit).
3. v3.70.22 -> v5 changes only 8 Python app files, 0 migrations, 0 requirements changes, 0 model changes, 0 unit-file
   changes, and zgctl.py / services.toml / activate-frontend-release.sh are byte-identical. So the old-checkout zgctl
   that starts the first deploy is the same code as the new one.
4. Every in-repo tag parser accepts any integer major (`v5.0.0` passes; `v5.0.0-rc.N` is deliberately invisible to
   "latest version"). I found NO code limit at v4. "The validator supports through v4" is `scripts/check_purpose.py:31`
   `LINE_ENUM = {"v3","v4","tooling"}`, the PURPOSE.md header validator (the v5 worktree's own PURPOSE.md says `Line: v4`).
   It has nothing to do with tags or deploys; add `v5` there, non-blocking.
5. The frontend-revert hazard is real but conditional: zgctl activates `frontend/releases/<tag>` only when non-test
   `frontend/*` files differ between its baseline tag and the target tag (deployment/zgctl.py:531, 547-549; services.toml:73-77).
   A backend-only v3.x tag would NOT touch the live rc.7 frontend; a v3.x tag with any frontend change, or the manual
   procedure in docs/DEPLOYMENT.md step 3, WOULD replace it.
6. NEW hazard I found and verified: `git describe --tags` at a commit carrying several lightweight tags returns the
   alphabetically first one (frontend-… < rust-… < v…). Python (`system_router.py:95`), Rust (`version.rs:43`) and
   zgctl (`zgctl.py:541`) all use it unfiltered, so a `v5.x.y` tag placed on a commit that also has a `rust-*` or
   `frontend-*` tag would make the app report `rust-0.9.87` as its version and make zgctl refuse ("checkout did not land").
   v5's tip today carries rust-0.9.86, so do NOT put the first `v5` tag on the current tip; tag a dedicated release commit.
7. `/api/`, `/api/health`, `/api/version`, `/api/changelog` are served by RUST in prod (parity/route_ledger.json: rust=true,
   covered, not pinned). Rust reads the same host checkout (ZENITH_REPO_ROOT=%h/ZenithGrid, deployment/rust/zenithgrid-rs.service)
   with the same algorithm, so a new `vX.Y.Z` tag drives the version shown to users and the "update available" banner.
8. GitHub: main and release/v3.x are protected only against force-push and deletion (no required checks or reviews);
   `feature/v5` is unprotected. Tag ruleset `protect-release-tags` covers `v*`, `rust-*`, `installer-v*` (create/update/delete
   blocked except repository-admin bypass, which the current gh user has). `frontend-*` tags are not covered.
9. RECOMMENDATION: Option A. Cut a dedicated release commit on feature/v5 (CHANGELOG `[v5.0.0]` + index.json bump), fast-forward
   main to it, tag it `v5.0.0` (admin bypass), build `frontend/releases/v5.0.0` off-host, then `zgctl.py deploy v5.0.0` on the host
   (restarts web + trader; costs one quote warmup; no migration). No code or validator change is required for the first deploy.
10. Rollback is clean for Python (no migrations): checkout v3.70.22 + `zgctl.py restart web trader --yes`, and do NOT use
    `zgctl.py deploy v3.70.22`, which would activate the v3 frontend and revert the UI.

======================================================================
(b) ANSWERS
======================================================================

----------------------------------------------------------------------
Q1. How `deployment/zgctl.py deploy` works, which steps touch the frontend, tag patterns, "latest", "through v4"
----------------------------------------------------------------------

1.1 End to end (deployment/zgctl.py:514-567 `deploy`; run on the host from ~/ZenithGrid; dry-run unless --yes)
 1. `git fetch -q --tags origin` (518). Tag must exist in `git tag --list <tag>` (519). Any tag name that exists is accepted here;
    there is no regex in zgctl itself.
 2. Baseline = "the tag the RUNNING code came from" (`_deploy_baseline`, 490-511): `--from`, else `~/.zenithgrid/zgctl-deploy.json`
    ("deployed"), else `git describe --tags --exact-match` of the host checkout (it must differ from the target). Else it refuses.
 3. Plan = `plan_for_paths(graph, git diff --name-only BASELINE..TAG)` (185-204, 522-523). Ownership comes from deployment/services.toml:
    web owns `backend/*` (minus tests); trader owns `backend/*` minus routers/bot_routers/position_routers/auth_routers/accounts_routers/
    news_routers/reports_routers (services.toml:48-72); frontend (deploy kind "frontend") owns `frontend/*` minus tests (73-77);
    rust-web/rust-stream are deploy kind "rust" (79-92) and are only reported as "released separately", never restarted (execute 468-472).
    Unowned paths not in `ignore` fall back to `default = ["web","trader"]` (16, 21-31).
 4. `assert_plan_covers_changes` (241-258, called at 526) refuses a plan that misses an owner. `plan.migrate` (any `backend/migrations/*`)
    makes zgctl REFUSE ("follow the migration procedure", 528-530). `plan.install_pip` only if `backend/requirements.txt` changed (202, 543-546).
 5. If `plan.activate_frontend`, `frontend/releases/<tag>/index.html` must already exist on the host or it refuses (531-532).
 6. With --yes: record process identity (MainPID + ActiveEnterTimestamp) of units to restart (538-539); `git checkout -q <tag>` and require
    `git describe --tags --exact-match == tag` (540-542); optional pip install in the box; if frontend plan, run
    `bash deployment/activate-frontend-release.sh <tag>` (547-549); `execute()` restarts layers in dependency order, waits on readiness
    gates (`/api/health` status ok and process_role matches, 426-437), and kills orphaned uvicorn (448-461, 464-487).
 7. Proves restarts by PID/start-time change (551-558); then both `:8100` and `:8101` `/api/health` must report `version == tag`
    (559-562); writes `~/.zenithgrid/zgctl-deploy.json` (565).
 8. It does NOT run migrations, does not restart Rust, does not touch nginx, and does not track warmup (docs/DEPLOYMENT.md:262-268 says to
    run scripts/watch_warmup.py yourself).

1.2 Steps that touch the frontend and could revert rc.N
 - zgctl step 5/6 above: only when non-test `frontend/*` changed between baseline and target. activate-frontend-release.sh then repoints
   `frontend/dist` to `releases/<tag>` AND `rsync -a --delete` into the nginx root `/var/www/zenithgrid/current`
   (deployment/activate-frontend-release.sh:38-41 publish_nginx_frontend_root, 55-72 activate_release). That rsync is what users see.
 - `zgctl restart` never touches the frontend (frontend kind is skipped, 340-347, 470-472). `zgctl up/down` do not either.
 - Manual procedure docs/DEPLOYMENT.md:225-251 step 3 always builds from the tag and activates it, i.e. always overwrites.
 - VERIFIED by running the planner read-only (python import of zgctl, `plan_for_paths`):
     v3.70.22 -> origin/feature/v5 : restart web+trader (rust-web/rust-stream "released separately"), activate_frontend=True (71 frontend paths),
                                     migrate=False, install_pip=False, covers=ok
     8 Python app files only        : restart trader+web, activate_frontend=False
     routers only                   : restart web only
     any frontend/src file only     : no restarts, activate_frontend=True
     docs + installer/* + setup.py  : restarts web+trader (installer/*, setup.py, .gitignore, LICENSE, .mailmap, .gitleaks.toml are
                                      "unowned" and fall to the default services; 9 such paths in the v5 delta)
 - So the previous agent's hazard holds only for a v3.x tag that changes frontend files relative to the baseline (or the manual path).
   A backend-only v3.71.0 would leave rc.7 alone. (This is my reading of the code; I could not see the host.)
 - zgctl's baseline file is NOT updated by manual frontend rc activations (only `deploy` writes it, 565), so after a v5 deploy the
   next `deploy` diff includes every frontend change made since; it will then demand a `releases/<next-tag>` build. That is consistent,
   just surprising.

1.3 Every tag/version parser I found (git grep; all accept any integer major)
 | Where | Pattern | v5.0.0 | v5.0.0-rc.N | frontend-v5.0.0-rc.N | rust-X.Y.Z |
 | backend/app/routers/system_router.py:74,77-84 `_RELEASE_TAG` | ^v\d+\.\d+\.\d+$ | app release | ignored | ignored | ignored |
 | backend-rs/src/version.rs:19-28 `is_release_tag`; routes/system.rs:167-175 | same semantics | app release | ignored | ignored | ignored |
 | scripts/check_version_consistency.py:19,47 | CHANGELOG `## [vX.Y.Z]`, latest tag ^v\d+\.\d+\.\d+$ | ok | ignored | ignored (heading `[frontend-…]` skipped) | ignored |
 | scripts/cut_release.py:21,75,188 | ^v\d+\.\d+\.\d+$ | ok | rejected | rejected | rejected |
 | deployment/activate-frontend-release.sh:44 | ^v[0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9]+)*$ | ok | ok (`v5.0.0-rc.7` is the release DIR name) | rejected (prefix) | rejected |
 | deployment/prune-releases.sh (glob 'v[0-9]*', keep newest N by `sort -V`) | glob | kept | kept; sorts AFTER v5.0.0 (VERIFIED) | n/a | n/a |
 | deployment/rust/ship-rust.sh:11, scripts/check_bench_presence.py:19 | ^rust-\d+\.\d+\.\d+$ | n/a | n/a | n/a | ok |
 | deployment/ship-lightsail.sh:10 and deployment/lightsail/* | vX.Y.Z[-suffix] | DORMANT (Lightsail deleted) |
 | update.py:273,339 | tags starting with `v`; `git tag --sort=-v:refname \| head -1` (no filter, self-hosters only) | ok | may show as "latest" | n/a | n/a |
 | frontend/scripts/write-build-info.js:21 | `git describe --tags --exact-match` -> build-info.json `tag` | stamps tag | stamps tag | stamps `frontend-v5.0.0-rc.N` (what About shows) | stamps `rust-…` if only tag |
 | .github/workflows/ci.yml, build-installers.yml | no tag triggers except `installer-v*` | no effect | no effect | no effect | no effect |
 | GitHub ruleset protect-release-tags (VERIFIED via gh) | refs/tags/v*, rust-*, installer-v* | needs admin bypass to create | same | NOT covered | needs admin bypass |
 Note: git's own `--sort=-version:refname` ranks `v5.0.0-rc.1` ABOVE `v5.0.0` (VERIFIED in scratch repo) but the app filters rc tags out before using it.

1.4 What "latest version" is derived from
 - Python: `get_latest_git_tag_cached()` (system_router.py:118-141) = first entry of local `git tag --sort=-version:refname` after the
   `^v\d+\.\d+\.\d+$` filter; falls back to the current version. Request paths use LOCAL tags only; tags are fetched from origin in
   `build_changelog_cache()` (system_router.py:362-372, run at web/trader startup main.py:511-513, 580-584, and on `refresh=true`/new-tag rebuilds)
   and in `zgctl deploy` (518).
 - Rust: `GitVersion::latest_release_tag` (version.rs:62-90, same filter) and `routes/system.rs:278-290` (does `git fetch --tags` best-effort
   when it rebuilds its changelog cache, system.rs:279).
 - "Update available" banner: `is_update_available` (system_router.py:193-210; version.rs `is_update_available`): true if HEAD is an ancestor of
   latest AND `git diff --quiet current latest -- backend backend-rs` is non-empty. A pushed `v5.0.0` that the host has fetched (any of the three
   fetch points) shows the banner to every user until the host is on it. So: push the tag immediately before deploying (CLAUDE.md's
   "never create a stray v4.* tag" rule exists for exactly this).
 - Current version = `git describe --tags --always` of the host checkout (system_router.py:87-105; version.rs:41-50), cached 30 s.

1.5 "The validator supports through v4"
 - Not found in any tag, release or deploy code (searched git grep for v4/major caps/regexes in scripts, deployment, backend, backend-rs, CI).
 - The only literal match is `scripts/check_purpose.py:31`: `LINE_ENUM = {"v3", "v4", "tooling"}` (check at :97-99), documented in
   docs/PURPOSE_TEMPLATE.md:11. It validates the `Line:` header of each worktree's PURPOSE.md. The v5 worktree PURPOSE.md says `Line: v4` and
   validates today. A PURPOSE.md saying `Line: v5` would be rejected. This is a coder-process validator, not a release gate. Fix: add "v5"
   (or "trunk") to LINE_ENUM, update docs/PURPOSE_TEMPLATE.md:11 and backend/tests/test_check_purpose.py.
 - If the previous agent meant something else (a host-only script, a global hook) I cannot see it: UNVERIFIED.

----------------------------------------------------------------------
Q2. Where the app's own version is shown, how computed, what a new full-stack tag needs
----------------------------------------------------------------------
 - UI: `frontend/src/App.tsx:146-157` fetches `/api/` -> `version`, `latest_version`, `update_available` (header label and yellow update
   hint, App.tsx:222-228, 348-353). `AboutModal.tsx:17-19,169-178` calls `/api/changelog` (current/latest/update_available + per-version notes)
   and separately shows the FRONTEND build stamp from `/build-info.json` ("Frontend <tag> (<sha>, <date>)", AboutModal.tsx ~line 112;
   stamp written by frontend/scripts/write-build-info.js). SystemConfigProvider only uses `/api/health` for flags.
 - Who serves them in prod: Rust (route_ledger.json entries for GET /api/, /api/health, /api/health/version, /api/version, /api/changelog:
   rust=true, covered=true, pinned=false). Python serves the same logic as fallback. Both read the host checkout
   (Rust: ZENITH_REPO_ROOT=%h/ZenithGrid, deployment/rust/zenithgrid-rs.service). Rust activation requires Rust and Python health versions to be equal
   (deployment/rust/activate-rust-release.sh:30-31, 49-51), which holds because both describe the same checkout.
 - Rust-only `rust-*` tag: no effect on "latest" (filtered), no effect on current version because the host checkout is at a `v` tag and rust tags sit
   on other commits today (no collisions in the repo now: VERIFIED, `git for-each-ref refs/tags` shows no commit with two tags).
   `frontend-v5.0.0-rc.N` tag: same (the frontend dir is named `v5.0.0-rc.N`, the stamp says `frontend-v5.0.0-rc.N`).
   THE EXCEPTION is the same-commit tie (summary item 6, VERIFIED): `git describe --tags --always` at a commit with lightweight tags
   [rust-0.9.86, v5.0.0, frontend-v5.0.0-rc.7, v5.0.0-rc.1] printed `frontend-v5.0.0-rc.7`; with only rust + v5.0.0 it prints `rust-…`.
   (All repo tags are lightweight, `git cat-file -t` = commit.) Today v3.x tags are on release/v3.x commits and rust tags on main/v5 commits, so
   no tie occurs; in a single line it can, e.g. `rust-0.9.87` cut on a commit already tagged `v5.0.1` flips the live version label.
 - A new full-stack tag needs (minimum): (1) name `vX.Y.Z`, higher than v3.70.22 under version sort (`v5.0.0` is: VERIFIED);
   (2) on a commit that carries no other tag; (3) a `## [vX.Y.Z] - date` section in CHANGELOG.md (user-facing; else the changelog UI falls back to
   hundreds of raw git subjects: system_router.py:474-485, and v3.70.22..v5 is 728 commits); (4) docs/architecture/index.json `"version"` equal
   to it (check_version_consistency.py must pass; today it would accept `v5.0.0` as-is; it already skips the `[frontend-…]`/`[rust-…]` headings);
   (5) `frontend/releases/<tag>/` built from that tag and uploaded if any frontend file changed since the baseline (zgctl.py:531);
   (6) pushed with admin bypass (ruleset). Admin on the repo: yes for the current gh login (VERIFIED, `current_user_can_bypass: always`).

----------------------------------------------------------------------
Q3. Branch topology and Python/DB differences (VERIFIED with git, after fetch)
----------------------------------------------------------------------
 - Tips: main df280fa8e ("Forward-merge release/v3.x (v3.70.22) into main"); release/v3.x c5ca57345 (tag v3.70.22); feature/v5 4b9cc9e95
   ("Merge feat/rust-perm-gates into feature/v5 (rust-0.9.86)", tagged rust-0.9.86).
 - Merge bases: main/release = c5ca57345 (= release tip); main/v5 = df280fa8e (= main tip); release/v5 = c5ca57345 (= release tip).
   Pairwise each merge-base is the lower branch's tip: a strictly linear stack release/v3.x < main < feature/v5.
 - Counts (`rev-list --left-right --count A...B`, left = only A, right = only B):
     main...release/v3.x      652 / 0
     main...feature/v5          0 / 76
     release/v3.x...feature/v5   0 / 728
 - `merge-base --is-ancestor origin/release/v3.x origin/feature/v5` = yes; `origin/main` is an ancestor of `origin/feature/v5` = yes;
   v3.70.22 is in both. Commits of release/v3.x missing from v5: NONE (0).
 - Tag oddity (harmless to this plan): v3.70.19 and v3.70.20 point at main's "Forward-merge" commits (570060da6, 4bcc5a3d0), not release/v3.x merge
   commits (v3.70.21/22 are on release/v3.x). `git describe origin/main` therefore prints `v3.70.20-9-gdf280fa8e`.
 - Files changed v3.70.22 -> feature/v5: 393 files (+127,508 / -1,804). By area: backend-rs 110, frontend/src 83 (+package.json, lock, index.html),
   parity 70, backend/tests 30, docs 41, scripts 13, deployment/rust 6, installer 4, backend/app 8, .github 4, root 12.
   106 `.py` files in total, of which only these affect the running Python app (8 files under backend/app):
     market_stream/checkpoint.py, market_stream/health.py      (per-path checkpoint timers; ALREADY on main, absent from every v3 tag)
     routers/sessions_router.py   (de-dup session ids), routers/transfers_router.py (`occurred_at: NaiveUtcDatetime`)
     services/link_groups.py (NEW; `detach_lone_survivor`, owner-scoped), services/bots/bot_link_service.py, services/bots/__init__.py,
     services/reports/report_link_service.py (owner-scoped cleanup + goal-sync flush fix, only recalculates expenses goals)
   Other Python touched but not part of the running app: backend/maintenance/cleanup_database.py, backend/scripts/migrate_sqlite_to_postgres.py
   (path defaults), setup.py + installer/* (installer work), scripts/* (research, reconcile, bench checks), deployment/rust/* + verify-binary.py, parity/* (47).
 - Of the 8 app files, 4 are already on main (not only v5): the two market_stream files plus the two maintenance/scripts files. The link-group / sessions /
   transfers / report-link changes exist only on feature/v5.
 - DB migrations on v5 not on v3.70.22: NONE (`git diff v3.70.22 origin/feature/v5 -- backend/migrations backend/app/models.py backend/requirements.txt` is empty).
   deployment/zgctl.py, deployment/services.toml, deployment/activate-frontend-release.sh, deployment/fedora/*, deployment/stack.sh: unchanged (VERIFIED).
   Only `*.service`/`*.conf` changes: deployment/rust/nginx-zenithgrid-fedora.conf (applied by Rust activation, not Python deploy) and
   deployment/zenithgrid-db-backup.service (bucket default removed; the S3 timer is OFF per CLAUDE.md, so inert).

----------------------------------------------------------------------
Q4. CI (.github/workflows)
----------------------------------------------------------------------
 - ci.yml:3-6 triggers: `push` on branches [main, release/v3.x]; every `pull_request`; `workflow_dispatch`. feature/v5 pushes do NOT run CI
   (only PRs into any base do). No tag triggers anywhere in ci.yml. build-installers.yml triggers only on tags `installer-v*` (+ dispatch):
   `v5.*` tags trigger nothing.
 - ci.yml:90-104 "trust": a push or dispatch counts as trusted only on refs/heads/main or refs/heads/release/v3.x (decides whether the frontend
   deps/SharedGames token path runs); dispatch from any other ref is refused.
 - scripts/ci_resolve_base.py:17 `DEFAULT_BASE = "release/v3.x"`: used for `workflow_dispatch` (full mode) and for a push with a zero `before` (new branch):
   diff base = origin/release/v3.x. If release/v3.x is deleted, a new-branch push would diff against a missing ref and fail; dispatch full mode tolerates
   it (fetch is `|| true`, mode full skips the diff). Pinned by backend/tests/test_ci_resolve_base.py:13-14,24,29.
 - scripts/select_tests.py:510 `--base` default `origin/release/v3.x` (also docs/CRITICAL_PATH_TESTING.md:10). After main = v5 and release/v3.x frozen at
   v3.70.22, the "critical path" would be the whole 728-commit delta; after deleting the branch it errors. Change the default to origin/main.
 - If main becomes v5: ci.yml needs no change to keep working (main is already a trigger and a trusted ref). Pushing the fast-forwarded main triggers one CI run
   against `before` = old main tip (76 commits, includes the Rust and frontend suites). Remove `release/v3.x` from lines 5, 90, 97, 104 only when the branch is retired.
 - If tags are cut on v5: nothing in CI reads tags. `scripts/check_version_consistency.py` (a manual /shipit step, .claude/commands/shipit.md:23,59) and
   `scripts/cut_release.py` are the tag-aware tooling; cut_release hard-wires release/v3.x -> main merge + forward-merge (`--release` default 228, lines 296-350, 341 lineage)
   and prints a Lightsail ship hint (`ship_command`, dormant host); `scripts/check_release_lineage.py` (:67 default `origin/release/v3.x`) is meaningless once release/v3.x
   is not a separate line. Neither blocks a manual first release.

----------------------------------------------------------------------
Q5. Risks and prerequisites of the host moving from the v3.70.22 checkout to a v5-based tag
----------------------------------------------------------------------
 Verified from the repo diff (so true regardless of the host):
 - No migrations, no requirements change, no model change, no unit-file change in `deployment/fedora/*`, so: no DB backup/stop/migrate step, no pip install
   (plan.install_pip False), and the four user units (postgres, valkey, web, trader) and `zenithgrid.target` are the same files. services.toml/zgctl.py identical.
 - The restart set is web + trader. Trader restart = quote warmup restart (~30 min per services.toml:13-14 "warmup" and docs/DEPLOYMENT.md:262-268). All accounts were
   paper as of docs/DECISIONS.md 2026-12-13 STOPPING POINT ("all accounts paper"), which lowers live-money risk but warmup tracking is still required for "deploy success"
   (CLAUDE.md: run `python3 scripts/watch_warmup.py --log /tmp/warmup.log` and wait for exit 0).
 - Rust and nginx are untouched by a Python deploy. The Rust unit keeps running (activation script gates on RS version == PY version; both read the same checkout, so after
   the tag checkout both report the new tag; `rust-web` is "released separately" in the plan). Do not re-run the live-parity smoke repeatedly (docs/DECISIONS.md 2026-12-13:
   Coinbase 429s dented the stream).
 - Host-symlinked scripts (CLAUDE.md "symlinked in ~/bin/ on Fedora": zenithgrid-watchdog.sh, zenithgrid-container-guard.sh, zenith-trader-watchdog.py; services reference
   `%h/bin/...` at deployment/zenithgrid-container-guard.service:6, zenith-trader-watchdog.service:5): if the ~/bin entries are symlinks into ~/ZenithGrid/deployment (UNVERIFIED (host):
   could be copies), a checkout of the v5 tag swaps them instantly. Only `zenithgrid-container-guard.sh` differs: it now exits non-zero if `zenithgrid.target` fails to start
   after a recycle, and has env test overrides; behaviorally it is the intended improvement (tests: backend/tests/deployment/test_container_guard.py).
   Watchdog and trader-watchdog scripts are byte-identical to v3.70.22.
 - deployment/zenith-update-wrapper.sh sources `$HOME/ZenithGrid/deployment/fedora/stack-unit.sh` and enables `~/ZenithGrid/deployment/zenithgrid-watchdog.timer`; both exist unchanged in v5.
   The host-update script named in docs/DECISIONS.md ("fedora-host-update.sh", 2026-12-13 maintenance window) is NOT in the repo; what it expects from the checkout is UNVERIFIED (host).
   docs/DEPLOYMENT rule: do not deploy during package-upgrade activity.
 - Checkout mechanics (UNVERIFIED (host)): `git checkout <tag>` aborts if untracked host files would be overwritten by files the v5 tree adds (v5 adds LICENSE, .mailmap, .gitleaks.toml,
   installer/*, scripts/research/*, docs/*, parity/*, etc.). CLAUDE.md already warns of "untracked clutter in ~/ZenithGrid". Pre-flight `git status --porcelain` on the host.
   Untracked `frontend/releases/` and the `frontend/dist` symlink are fine (.gitignore:78-81; rollback-stream-execution.sh:58 already tolerates them).
 - The frontend: either build `frontend/releases/v5.0.0` from the tag and upload it before the deploy (zgctl will activate it), or the deploy is refused (zgctl.py:531-532).
   If you instead deploy a v3.x tag with frontend changes, the v3 build overwrites rc.7 (see Q1.2).
 - First deploy runs the OLD-checkout zgctl.py (loaded before the checkout). Since it is identical to the v5 one, nothing is lost; but any zgctl/services.toml change made on v5
   would not take effect until the second deploy.
 - Baseline for zgctl: `~/.zenithgrid/zgctl-deploy.json` (UNVERIFIED (host)); if absent, the exact-match describe of the host checkout (v3.70.22 per the brief) is used (zgctl.py:502-504).
 - Operational risks: (i) the update banner shows from the moment the host fetches the new tag (any of: web/trader startup, Rust changelog rebuild, zgctl fetch) until it is on it;
   (ii) changelog needs the CHANGELOG section (Q2); (iii) host network is a 5G hotspot (DECISIONS 2026-12-13): the tag fetch or the frontend rsync can stall, retry rather than skip;
   (iv) a trader restart while the leader lease is held can delay startup ~30 s: do not delete the lease (CLAUDE.md "Verify a production restart").

----------------------------------------------------------------------
Rollback facts
----------------------------------------------------------------------
 - Python (no migrations, so safe): on the host `git checkout v3.70.22` then `python3 deployment/zgctl.py restart web trader --yes` (restart verbs never touch the frontend).
   Then fix the baseline: write `{"deployed": "v3.70.22"}` to ~/.zenithgrid/zgctl-deploy.json or pass `--from` next time.
 - Do NOT use `zgctl.py deploy v3.70.22 --from v5.0.0`: that diff contains frontend changes, so zgctl would demand `releases/v3.70.22` and activate it (revert UI).
 - Frontend: `bash deployment/activate-frontend-release.sh --rollback` (previous recorded release) or activate a named `v5.0.0-rc.7` dir if it is still on disk
   (prune keeps newest 5 by `sort -V` plus active and previous: prune-releases.sh; `v5.0.0-rc.N` sorts after `v5.0.0`, so keep rc.7 protected or re-upload).

======================================================================
(c) OPTIONS AND RECOMMENDATION
======================================================================

Common facts that shape all options
 - Tag names are not branch-bound: nothing in zgctl, system_router, version.rs, activate-frontend-release.sh or CI requires a v-tag to sit on release/v3.x.
   Only process tools do (check_release_lineage.py, cut_release.py, docs).
 - The "frontend revert" hazard exists only for tags whose diff vs. the baseline contains non-test frontend files.
 - Tag collisions (same commit, two namespaces) must be avoided or `--match`-hardened (Q2).

----- Option A: fast-forward main to v5, cut `v5.x.y` tags on main (RECOMMENDED) -----
 Steps (all orchestrator-side unless noted; I cannot run them):
  1. `git fetch origin`; STOP if origin/main or origin/feature/v5 moved. Confirm `git merge-base --is-ancestor origin/main origin/feature/v5` (true today).
  2. On a new prep branch from origin/feature/v5 (worktree): CHANGELOG.md add `## [v5.0.0] - <date>` (user-facing notes: the Python fixes above + the already shipped
     frontend rc work); docs/architecture/index.json `"version": "v5.0.0"`, `"updated"`, optionally `"frontend_release"`. Run
     `python3 scripts/check_version_consistency.py --expected v5.0.0`; `python3 scripts/select_tests.py --base origin/main --run` (note: use --base origin/main, the default still points at release/v3.x).
     Merge to feature/v5 (this is the dedicated release commit; it has no rust-/frontend- tag, unlike the current tip).
  3. Fast-forward main: `git push origin <release-commit>:refs/heads/main` (a plain ff push; main protection forbids only force-push/deletion). CI runs on main (diff base = old main tip).
  4. Tag: `git tag v5.0.0 <release-commit>` (lightweight, like all existing tags) and `git push origin v5.0.0` with an admin account (ruleset creation rule). Push the tag
     right before the deploy (banner window).
  5. Build the frontend FROM the tag in a clean worktree (so build-info.json stamps `v5.0.0`): `(cd frontend && npm run build -- --outDir releases/v5.0.0 --emptyOutDir)`;
     rsync to `fedora.local:ZenithGrid/frontend/releases/v5.0.0/` (do not activate yet).
  6. Host: `git status --porcelain` clean; `python3 deployment/zgctl.py deploy v5.0.0` (dry run). Expect: baseline v3.70.22, restart trader+web, frontend activate v5.0.0, rust "released separately",
     no migrations. Then `--yes`. Start `scripts/watch_warmup.py` immediately; do not declare success until warmup completes/plateaus and the change is seen working.
  7. Verify: `:8100` and `:8101` `/api/health` say `v5.0.0` and the right role; public `/api/` shows `version: v5.0.0`; `/build-info.json` tag `v5.0.0` matches the build; exercise one of the changed
     routes (e.g. unlink a bot in a 2-owner link group on a paper account; sessions terminate with a repeated id).
  8. Later: retire release/v3.x (needs admin to lift protection `allow_deletions: false`; keep tag v3.70.22 and the `fix/installer-venv-selfref` branch per docs/DECISIONS.md 2026-12-14 05:00).
 Tags needed: `v5.0.0` first, then `v5.0.x`/`v5.x.0`. Frontend-only changes can also be `v5.x.y` tags (zgctl: no restarts, activation only). Rust stays `rust-X.Y.Z`. Retire the `frontend-v5.0.0-rc.N` namespace (or keep rc as
   non-release staging; the app ignores `v5.0.0-rc.N` as a version).
 Validator/tool changes needed FIRST: none for the first deploy. `LINE_ENUM` (`check_purpose.py:31`) only matters for new worktrees' PURPOSE.md.
 What can go wrong: (1) tag placed on the current tip (carries rust-0.9.86): version label becomes `rust-0.9.86` and zgctl refuses; avoid by tagging the dedicated release commit.
   (2) frontend dir missing or built from the wrong commit: zgctl refuses / stamp mismatch. (3) host untracked-file collision on checkout (pre-flight). (4) the trader restart briefly delays evaluation while warmup runs.
   (5) the rc.7 frontend is replaced by a `v5.0.0` build: rc.7 is an ancestor of feature/v5 and, VERIFIED, zero non-test `frontend/` files differ between frontend-v5.0.0-rc.7 and the current v5 tip,
   so the `v5.0.0` bundle should be the same UI (only the stamped tag/sha/date change). Re-check `git diff --name-only frontend-v5.0.0-rc.7 <release-commit> -- frontend` if more frontend work lands first.
 Rollback: Python checkout back to v3.70.22 + `zgctl restart web trader` (no migrations); frontend `--rollback`. Cost: one more warmup.
 Effect on the rc deploy flow: unchanged mechanically (build off-host, upload, activate script). The first `v5.0.0` activation supersedes rc.7; afterwards frontend-only releases are `v5.x.y` tags and zgctl does the activation.

----- Option B: put v5 content on release/v3.x and tag `v3.71.0` there -----
 Mechanics: release/v3.x is an ancestor of v5, so it can only be "merged" as a fast-forward of the whole 728-commit stack (or a `--no-ff` merge of feature/v5). That violates CLAUDE.md "Never merge main into
   release/v3.x" and `check_release_lineage.py` prints `lineage BAD` (it flags main-only commits). To do it you must override/retire the lineage rule first. End state: two branch names on one line.
 Tags: `v3.71.0` (any parser accepts it; sorts above v3.70.22). Validators needed first: waive or edit check_release_lineage.py / cut_release.py. No tool needs the major to change.
 Frontend: same as A (frontend files differ, so the v3.71.0 frontend build is activated; build it from the v5 content, not the old v3 UI).
 Risks: contradicts the stated rules and the "v5" product naming; invites confusion about which line is which; the later "make v5 trunk" step still has to rename/retire branches. Rollback same as A.
 Verdict: all of A's work plus rule-breaking; no benefit.

----- Option B2 (stopgap variant): cherry-pick only the Python fixes onto release/v3.x as v3.71.0 -----
 Steps: branch from release/v3.x; cherry-pick the v5-only app changes (link_groups.py, bot_link_service.py, bots/__init__.py, report_link_service.py, sessions_router.py, transfers_router.py + tests; plus the two
   market_stream files that are on main only); lineage check passes; cut with cut_release.py or by hand; forward-merge to main (duplicate patches; CHANGELOG conflict); tag `v3.71.0`; `zgctl deploy v3.71.0`.
 Frontend: zgctl sees no `frontend/*` change between v3.70.22 and v3.71.0 (VERIFIED with the planner: python-only -> activate_frontend False), so rc.7 is untouched. This is the only option that keeps every current rule and
   tool unchanged and cannot revert the frontend by itself.
 Risks: the Python on prod then differs from v5's Python tree (backend identical per file, but the checkout lacks backend-rs/parity/etc.); the host checkout is on a v3 lineage again while Rust/frontend ship from v5 (the
   version label becomes `v3.71.0`, not v5); every later Python fix needs two landings; it postpones the trunk decision rather than making it. The first later v3.x tag containing a frontend change reverts rc.N.
 Verdict: only if Louis wants the Python fixes live TODAY and is unwilling to do A's steps 2-4 yet. Rollback: checkout v3.70.22 + restart.

----- Option C: keep a dual line (release/v3.x for Python, v5 for Rust/frontend) -----
 Steps: status quo; cherry-pick Python fixes to release/v3.x each time; deploy v3.x tags; frontend rc tags separately.
 Tags: v3.x for Python, `frontend-v5…`/`rust-…` for the rest. Validators needed: none.
 Risks: permanent frontend-revert hazard on every v3.x tag with frontend changes (needs a convention "v3.x tags never touch frontend/*", enforced by a test); version label never reflects Rust/frontend; double
   maintenance; contradicts Louis's single-line goal. Rollback as before.
 Verdict: rejected.

----- Pick: Option A -----
 Why: (1) history is already linear, so it is a pointer move, not a merge; (2) it needs no tool or validator change for the first deploy (all parsers accept `v5.0.0`; zgctl and services.toml are unchanged); (3) it
 makes the version label, update banner, changelog and zgctl baseline all describe the line that actually runs; (4) it ends the frontend-revert hazard structurally instead of by convention; (5) rollback is simple
 because the delta has no migrations. The only mandatory care points are: tag a dedicated release commit, build the frontend from that tag, push the tag right before deploying. If Louis insists on Python fixes
 before touching tags, B2 is the safe stopgap; do not do B or C.
 Numbering call (CEO decision): recommend `v5.0.0` (matches the rc series `frontend-v5.0.0-rc.N` and the product name; skipping v4 is fine technically; CLAUDE.md's "never v4.*" rule should be reworded to
 "v5"). `v3.71.0` on main would also work with every tool but contradicts the product naming.

======================================================================
(d) CHECKLIST OF REPO CHANGES (file by file, minimal)
======================================================================
BLOCKING for the first v5 Python deploy (all content, no code)
 1. CHANGELOG.md: add `## [v5.0.0] - <date>` with user-facing notes (without it the About changelog shows ~700 raw git subjects; system_router.py:474-485).
 2. docs/architecture/index.json: `"version": "v5.0.0"` (+ `"updated"`; `"frontend_release"` to the tag actually built). check: `python3 scripts/check_version_consistency.py --expected v5.0.0` (works unmodified).
 3. Release commit rule: the commit that gets `v5.0.0` must carry no other tag (current feature/v5 tip carries rust-0.9.86).
 4. Frontend artifact: `frontend/releases/v5.0.0` built from that tag and uploaded (not a repo change; required by deployment/zgctl.py:531).
 5. (Process, not repo) push main ff + tag with an admin account; host pre-flight (`git status --porcelain`, no pending package updates, record `~/.zenithgrid/zgctl-deploy.json`).

RECOMMENDED before or right after the first deploy (small, independent)
 6. scripts/ci_resolve_base.py:17 `DEFAULT_BASE = "main"` and docs lines at :6; backend/tests/test_ci_resolve_base.py:13-14,24,29 expectations; docs/CI_CD.md:9.
 7. scripts/select_tests.py:510 default `--base` -> `origin/main` (and its docstring at :11); docs/CRITICAL_PATH_TESTING.md:10.
 8. scripts/check_purpose.py:31 add `"v5"` to `LINE_ENUM`; docs/PURPOSE_TEMPLATE.md:11; backend/tests/test_check_purpose.py (`Line: v4` fixtures, line 31).
 9. Tie hardening (dual-implementation, so Python + Rust + tests; Rust change needs a `rust-X.Y.Z` ship before users see it): `git describe --tags --always --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'`
    in backend/app/routers/system_router.py:95 and backend-rs/src/version.rs:43; zgctl.py:502,541,610 (`--exact-match` with the same match/exclude). Until then: procedural rule + a guard (a test or script
    asserting no commit has two release-namespace tags). Do not rely on this for the first deploy (the first deploy uses the already-identical zgctl).
 10. deployment/services.toml `ignore`: add `installer/*`, `setup.py`, `.gitignore`, `.gitleaks.toml`, `.mailmap`, `LICENSE`, `COMMERCIAL-LICENSE.md` so installer/doc-only changes do not force a web+trader restart
     (VERIFIED: they fall through to `default`). Takes effect from the second deploy on (first deploy runs the old copy).
 11. Docs/process text that still says "prod ships v3 tags from release/v3.x": CLAUDE.md (Release Lines table and rules at :53-75, :189, :339-341), AGENTS.md (:35, :94, :130-136, :198, :250-252, :372),
     docs/DEPLOYMENT.md (:225-226, :274-275, step 9 and the zgctl section; add "frontend files change => build releases/<tag> first; never deploy a v3 tag"), docs/CI_CD.md (:9, :24-35, :46-47),
     .claude/commands/shipit.md (:25, :28, :64), SECURITY.md:5, docs/DECISIONS.md (record the decision and the tag number), docs/HANDOFF.md.
 12. ci.yml: remove `release/v3.x` from :5, :90, :97, :104 only AFTER the branch is retired (if feature/v5 stays a long-lived dev branch, add it to `push.branches` so it gets push CI; today only PRs do).
 13. scripts/cut_release.py (:21, :228, 296-350, `ship_command`), scripts/check_release_lineage.py (:67): retire or rework for a single trunk (tag on main, no forward-merge, no lineage gate), with
     backend/tests/test_cut_release.py, backend/tests/test_check_release_lineage.py. Not needed if the first release is cut by hand.
 14. GitHub (admin actions, reversible): lift main/release branch protection only when deleting release/v3.x; the tag ruleset already covers `v*`; consider adding `frontend-*` if that namespace is kept.

NOT needed (verified): migrations, requirements, models, unit files, zgctl.py, services.toml graph, activate-frontend-release.sh, check_version_consistency.py, any CI tag trigger.

Unverified items (cannot be proven from the repo): host checkout state and baseline file; whether ~/bin entries are symlinks or copies; contents of the host-only `fedora-host-update.sh`; whether anyone has
a Python-side consumer of `/api/` version strings outside the repo; whether the previous agent's "validator through v4" meant something other than `check_purpose.py`'s `LINE_ENUM`.
