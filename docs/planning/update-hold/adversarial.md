# Adversarial review of the consensus hybrid

Each component of the committee's hybrid was attacked independently.
Verdicts: SURVIVES, SURVIVES-WITH-FIX, or BREAKS. Every fix below is
part of the final decision in DECISIONS.md.

1. **Process rule / draft staging — SURVIVES-WITH-FIX.**
   `build-installers.yml` triggers on `installer-v*` tag push and runs
   `gh release create … || gh release upload … --clobber` with NO
   `--draft` flag, so a tag push publishes a Release immediately.
   FIX: pre-create the draft Release for the exact tag BEFORE pushing
   the tag; the workflow's create then fails and falls through to
   upload into the existing draft, which stays draft. Also state the
   sequencing honestly: off-host gates → tag push → verification
   deploy → promotion; the window between tag push and promotion is
   only fully closed once pointer-aware code is fleet-wide.

2. **Installer prerelease exclusion — SURVIVES.** (The draft half is
   vacuous for unauthenticated callers — drafts are invisible to that
   endpoint — but harmless.) The cap must also apply to the installer's
   `dev` branch, not only the normal comparison branch.

3. **Three-state channel fallback — SURVIVES-WITH-FIX.** Define
   precisely: state (c) "broken" = `git show
   origin/main:deployment/release-channel.json` SUCCEEDED and the bytes
   failed JSON/schema validation. ANY git-level failure (missing ref,
   path absent at ref, spawn failure, timeout) is state (a) "absent" →
   legacy newest-tag behavior. An `origin/main` ref that predates the
   file is state (a) — the UNSAFE state during a hold; tolerable only
   because the pointer file and the pointer-reading code land in the
   same promoted release. Blast radius of (c): one malformed-JSON
   merge to main freezes update offers fleet-wide until main is fixed
   (self-healing; no release needed).

4. **Clamp rule — BREAKS as originally specified.** "Pointer version
   not among local tags → fall back to local newest" can name the HELD
   version itself. FIX: effective latest = the greatest local tag ≤
   pointer; if no local tag is ≤ pointer, offer nothing (report
   latest = current). Never fall back to an uncapped local newest.

5. **`git show` in the 30s TTL path — SURVIVES-WITH-FIX.** Cost is
   noise: both stacks already spawn git subprocesses in the same TTL
   window. The read must live INSIDE the existing latest-tag
   cache/lock (no second lock domain in Rust — the `latest_cache`
   mutex is already held across the git calls). Spawn/IO failure (the
   real Windows-install risk) must classify as (a), never (c). The
   classification logic must be identical in both backends (parity
   rule).

6. **Fetch change — SURVIVES-WITH-FIX.** Verified empirically on git
   2.43 that `git fetch origin main --tags` in a detached-tag checkout
   DOES opportunistically update `refs/remotes/origin/main`, but only
   when the branch maps through the clone's configured fetch refspec
   and fast-forwards; a `--single-branch` clone may never see the
   pointer (silent state (a) forever). FIX: use the explicit refspec
   `git fetch origin +refs/heads/main:refs/remotes/origin/main --tags`
   (options may precede the repository argument).

7. **zgctl — BREAKS as specified.** (i) zgctl runs against the host
   checkout detached at the OLD tag, so reading the pointer from the
   working tree reads the old tag's tree (file absent → permanent
   legacy fallback). FIX: zgctl reads via `git show origin/main:…`
   AFTER its existing fetch in `deploy()` (zgctl already fetches with
   the full default refspec, so `origin/main` is fresh on the host).
   (ii) Internal contradiction: the existing guard refuses ANY tag ≠
   "newest"; substituting the pointer as "newest" would REFUSE
   deploying an unpromoted newer tag — the opposite of the intended
   flow (production must deploy a candidate BEFORE it is promoted).
   FIX: asymmetric guard — refuse only tag < pointer (stale),
   warn-and-allow tag > pointer, silent on equality. Checked-and-clear:
   pointer-only commits under `deployment/*` correctly produce no
   restarts in `plan_for_paths`.

8. **The v5.0.20 "hold" — BREAKS as a fleet-hold claim.** No shipped
   code reads the pointer, so landing it does not hold v5.0.20 for the
   current fleet; it is forward protection for future holds. At
   promotion of a pointer-aware release, installs jump straight to
   that release and v5.0.20 becomes moot. The interim prerelease
   Release object on the v5.0.20 tag SURVIVES-WITH-FIX as a
   communication measure (no in-repo surface worsens: no
   release-event workflows exist; `build-installers.yml` fires only on
   `installer-v*` pushes/dispatch; GitHub serving source archives and
   watcher notifications is marginal since the public tag already
   exposes the source). FIX: the promotion checklist must DELETE or
   RETITLE that Release object once v5.0.20 is promoted or superseded,
   or a "do not install" notice will linger on a shipped version.

9. **Frontend-only pointer tag (the historical v3.62.2 case) —
   SURVIVES.** `is_update_available` in both stacks additionally
   requires a non-empty backend diff, so capping latest at a
   frontend-only tag still suppresses the banner, and for installs
   several versions behind the diff correctly spans the intermediate
   backend changes. Caveats (pre-existing, not pointer-caused): the
   changelog's own `latest_tag` must be capped in
   `build_changelog_cache` too, or root and changelog disagree (the
   design caps it there); and the describe-distance fail-open
   (`vX.Y.Z-N-gsha` current → git diff errors → diff treated as
   non-empty) already exists.

## Second round — external review of the built implementation

An external read-only review of the first build found a real defect
in item 4's fix as implemented; verdicts and dispositions:

10. **Cap fallback gap — BREAKS (as built), FIXED.** The implemented
    cap was "greatest local tag ≤ pointer". Scenario: v5.0.21
    supersedes HELD v5.0.20 and the pointer advances to v5.0.21; an
    install that has fetched the v5.0.20 tag but not yet v5.0.21 is
    offered v5.0.20 — the held release — because the rule treats
    everything below the pointer as approved. One existing unit test
    explicitly expected that outcome; per non-masking discipline the
    test was part of the defect, and its expectation was corrected
    with the behavior. FIX (all three surfaces): the cap is EXACT —
    only the pointer's named tag may be offered, and only when
    present locally (web backends) or present as a published release
    (installer); otherwise nothing is offered. Regression tests on
    each surface: pointer promotes v5.0.21 / installer-v1.3.0 over a
    held v5.0.20 / installer-v1.2.0 that is present locally → no
    offer. zgctl was checked and cleared: its guard compares the
    requested tag directly to the channel version and never derives
    an offer from other tags, so it has no equivalent gap.

11. **Read-failure fallback policy — DECIDED.** The reviewer asked
    whether a previously channel-aware install should retain its last
    verified promotion when a later pointer read fails at the git
    level, instead of falling back to legacy newest-tag behavior
    (which can surface a held release). Decision: YES for the web
    backends — the last verified state (ok or broken) is retained
    in-process after first sight; the legacy fallback remains only
    for installs that have never verified the channel (no verified
    promotion exists to retain, and they are indistinguishable from
    pre-channel installs). Disk persistence of the last promotion was
    rejected (new state surface; a restart already resets to the
    pre-channel rule). The installer is exempt by construction
    (one-shot stateless checks; held installer builds are drafts and
    never listed). Recorded in DECISIONS.md §3. Tests: read-failure
    after an ok read retains the promotion, and after a broken read
    retains broken, in both backends.
