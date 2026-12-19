# Update hold — decisions of record

Decided Dec 19, 2026 by committee (three members + adversarial round,
full agreement) under Louis's delegation: "whatever makes sense,
whatever would be industry standard. Whatever is best for our clients."

## 1. Exposure verdict (verified from code at origin/main + GitHub API)

How a running install learns an update exists:

- **Web app (server / git installs).** `GET /api/` returns `version`,
  `latest_version`, `update_available` (Rust `backend-rs` in
  production; Python mirror `backend/app/routers/system_router.py`).
  `latest_version` is the newest local `vX.Y.Z` tag in the install's
  own clone — **no network call and no GitHub Releases consultation in
  the version path**. Tags arrive via `git fetch --tags`, triggered by
  the changelog rebuild, by zgctl deploys, or by `update.py`.
  `update_available` additionally requires HEAD to be an ancestor of
  the newest tag and a non-empty `backend/` + `backend-rs/` diff in
  the range (the diff check fails OPEN on git errors). The frontend
  surfaces it in the header version label, a notification toast, and
  the About modal ("Update available! Run `python3 update.py`…").
  The changelog endpoint computes its own `latest_tag` the same way.
  Applying = checking out the newer tag (`update.py` refuses `git
  pull` on tagged checkouts; `zgctl deploy <tag>` or a manual checkout
  does it). Tags must exist on origin for the project's own zgctl
  deploys, so withholding tags is not available as the sole mechanism.
- **Desktop installer.** `installer/engine.py` `check_for_update()`
  reads `https://api.github.com/repos/lromero74/ZenithGrid/releases`
  unauthenticated, filters only on the `installer-v*` tag pattern, and
  (before this change) did NOT exclude prereleases. Any error returns
  "no update".

Published state of v5.0.20 (GitHub API, Dec 19, 2026): annotated tag
`v5.0.20` on origin (→ commit `4112cc1f3`), lightweight tag
`rust-0.9.92` on the same commit, and NO GitHub Release object for
v5.0.20 or installer-v5.0.20. The only Release object in the repo is
installer-v5.0.18.

**Verdict:** desktop installer users are NOT exposed to v5.0.20
(newest offered: installer-v5.0.18). Server/self-hosted git installs
ARE EXPOSED NOW: any clone that fetches tags — which the app itself
does when the changelog rebuilds — surfaces "update available:
v5.0.20" (the v5.0.19→v5.0.20 range touches backend + backend-rs, so
the diff gate passes) and the operator can apply it by tag checkout,
including the parity-failed Rust half.

**Bootstrap constraint (accepted by the whole committee):** field
installs run OLD check code that reads local tags. No origin-side
change can retroactively hold v5.0.20 for them short of deleting the
tag — out of scope (the tag is the ship chain's artifact of record)
and useless against already-fetched tags. The honest scope of any
hold on v5.0.20 is forward protection + communication + a fast
superseding release.

## 2. Options considered

1. Draft GitHub Release until cleared — does not reach the web-app
   check at all (it never reads Releases).
2. Prerelease flag — same blind spot for the web app; the installer
   ignored the flag (now fixed as hygiene).
3. Stable-channel pointer file the check reads instead of latest-tag —
   the npm dist-tag / Chrome channel / Debian suite pattern: separate
   "exists" from "promoted".
4. Hold flag in release metadata — no metadata surface the web-app
   check reads; equivalent to (1)/(2) in reach.
5. Process rule: never push a tag until off-host gates pass — the
   only lever that works today, but discipline, not mechanism, and it
   conflicts with the deploy flow's need for tags before production
   verification.

## 3. Decision — the hybrid, in order of authority

1. **Process rule (operative immediately).** No `v*` / `installer-v*`
   / `rust-*` tag is pushed to origin until all off-host gates pass
   (parity suite, critical-path tests, both halves built). Installer
   Releases are staged by PRE-CREATING a draft Release before the
   `installer-v*` tag push (the build workflow then uploads into the
   draft instead of publishing) and published only after clearance.
   Prerelease is NEVER used as a hold for a known-bad build. Single
   explicit tag pushes only (never `git push --tags`).
2. **Installer fix.** `check_for_update()` excludes prerelease and
   draft releases, in both its normal and `dev` branches.
3. **Stable-channel pointer (the built mechanism).**
   `deployment/release-channel.json` on `main` only:
   `{"app": "v5.0.19", "installer": "installer-v5.0.18",
   "updated_at": "2026-12-19"}`.
   - Both backends: the changelog-rebuild fetch gains the explicit
     refspec `+refs/heads/main:refs/remotes/origin/main`; the channel
     is read via `git show origin/main:deployment/release-channel.json`
     inside the existing 30s-TTL latest-tag computation (no new lock
     domain, no per-request network). Three states: absent (git-level
     failure, nothing verified earlier — see the read-failure policy
     below) → legacy newest-tag behavior; ok → cap; broken (read
     succeeded, content invalid) → offer nothing, latest reported =
     current, warning logged. **The cap is exact: ONLY the pointer's
     named tag may be offered, and only when the install has fetched
     it; otherwise nothing is offered.** (An earlier draft used
     greatest-local-tag-at-or-below; an external review showed that
     rule implicitly promotes every version the pointer skips over —
     when v5.0.21 is promoted past HELD v5.0.20, an install holding
     the v5.0.20 tag but not yet v5.0.21 would be offered the held
     release. Exact match has no such gap.) The cap is applied inside
     the latest-tag function AND in the changelog cache's `latest_tag`,
     in both backends, so root and changelog always agree. The
     changelog version LIST still shows all tags — a held version's
     notes stay visible; only the offer is capped.
   - **Read-failure policy (decided with the exact-match fix):** the
     "absent → legacy" fallback applies only before an install has
     ever verified the channel. Once a process has read a valid (ok)
     or invalid (broken) pointer, a later git-level failure RETAINS
     that last verified state (in-process, both backends) instead of
     reverting to legacy newest-tag behavior, which could surface a
     held release. Before first sight there is no verified promotion
     to retain, and a never-seen install is indistinguishable from a
     pre-channel install — legacy behavior there is the documented
     residual risk, the same bootstrap constraint as §1. Persisting
     the last promotion to disk was considered and rejected: a new
     state surface with its own failure modes, to cover a case
     (permanent ref loss in a long-lived process) that a restart
     already resets to the pre-channel rule. The installer is exempt
     by construction: its checks are one-shot and stateless, and its
     dangerous case is independently closed — held installer builds
     are staged as drafts (decision 1), which the unauthenticated
     release list never returns, and prerelease/draft entries are
     filtered even when listed.
   - Installer: fetches the same file via the GitHub contents API with
     its existing injectable opener and caps offers at the pointer's
     installer version in both branches; pointer fetch/parse failure →
     prerelease-filtered legacy behavior (never raises — the
     installer's existing contract).
   - zgctl: reads the pointer via `git show origin/main:…` after its
     `deploy()` fetch; the stale guard becomes asymmetric — refuse
     only tag < stable, warn-and-allow tag > stable (deploying an
     unpromoted candidate for verification is the intended flow),
     silent on equality; unreadable pointer → legacy newest-tag guard.
   - Who lifts a hold, and how: promotion is ONE reviewed commit on
     `main` advancing the pointer (and `updated_at`). No tag moves, no
     release is re-cut. Installs pick it up on their next changelog
     rebuild fetch.
4. **Hold applied to v5.0.20.** The pointer lands with app = v5.0.19 /
   installer = installer-v5.0.18 — v5.0.20 is simply never promoted.
   Honest scope: this is forward protection. Today's field installs on
   pre-pointer code still see v5.0.20 via tags; nothing in scope can
   change that, and no document or message from this project should
   claim otherwise.

## 4. Interim mitigation (applied Dec 19, 2026)

A prerelease GitHub Release object on the v5.0.20 tag (id 489493880),
titled as a DO NOT INSTALL / held notice: it states that the frontend
shipped but rust-0.9.92 failed the parity gate and must not be
activated, that stable remains v5.0.19, with rollback guidance for
anyone who already deployed, and a note that the in-app check reads
tags and may still name v5.0.20. Communication-grade only — no
automated surface reads it. **Follow-up owed: delete or retitle this
Release object when v5.0.20 is promoted or superseded**, or the notice
will linger on a shipped version (tracked in the queue).

## 5. Build record

- Python: `backend/app/routers/system_router.py` —
  `read_release_channel()` (with the in-process sticky state,
  `_channel_sticky`) + `effective_latest_tag()` (exact-match cap over
  a patched channel read), wired into `get_latest_git_tag_cached()`
  and both `latest_tag` sites in `build_changelog_cache()`; fetch
  gains the explicit main refspec. Tests: `TestReleaseChannel` in
  `backend/tests/routers/test_system_router.py` (16 tests, red-first,
  including the held-version-skip regression and the two
  retain-on-read-failure tests).
- Installer: `installer/engine.py` — prerelease/draft exclusion +
  `_channel_installer_tag()` exact-match cap; tests in
  `backend/tests/test_installer_engine.py` (including the
  pointer-skips-held-release regression).
- Pointer: `deployment/release-channel.json` (app v5.0.19, installer
  installer-v5.0.18).
- Rust mirror: **NOT built in PR #114 — owed (queue item 14).**
  Correction recorded Dec 19, 2026, after an external-review
  verification pass against origin/main `efdc063c1`: this entry
  previously described the mirror as built; it is not. There is no
  channel code anywhere in `backend-rs` — `latest_release_tag()`
  (`backend-rs/src/version.rs`) is still the uncapped newest-tag
  computation, and both changelog `latest_tag` sites in
  `backend-rs/src/routes/system.rs` still take the newest tag
  directly. `GET /api/` and `GET /api/changelog` are `rust: true`
  in `parity/route_ledger.json`, so the production-served update
  surfaces do not enforce the hold until the mirror lands; it is
  a prerequisite for calling the mechanism complete. The mirror
  must implement exactly the Python semantics: the channel read
  (`git show origin/main:deployment/release-channel.json`) inside
  `latest_release_tag()`'s existing cache lock (no second lock
  domain), the same three-state classification (absent / broken /
  ok), the EXACT-match cap (only the pointer's named tag may be
  offered, and only when the install has fetched it — never a
  greatest-at-or-below fallback), the §3 read-failure policy
  (in-process retention of the last verified state after a first
  ok/broken read), the changelog fetch's explicit main refspec,
  and the cap applied at both changelog `latest_tag` sites so
  root and changelog agree. Unit tests must mirror the Python
  `TestReleaseChannel` case table, including the
  held-version-skip regression and both retain-on-read-failure
  tests. Gates: the ship chain's standing Rust process (cargo
  test + full parity suite on the release SHA).
- zgctl: `deployment/zgctl.py` — `channel_stable_tag()` +
  asymmetric guard; tests in `deployment/test_zgctl_stale_guard.py`.
  (No fallback gap there to fix: the guard compares the requested tag
  directly against the channel version — below refused, equal
  allowed, above warned — and never derives an offer from other
  tags.)
- No production deploy: the mechanism rides the next routine release
  train. Promotion of THAT release is what closes the v5.0.20 window
  fleet-wide.
