# Desktop Build Options — Member 2: The Mac Leg + The Local Release Pipeline

**Scope:** investigation/design only. Nothing was changed, installed, or built.
**Question:** (1) run ZenithGrid's macOS desktop build fast on Louis's own Mac;
(2) design the local pipeline that ships Windows/macOS/Linux desktop builds
with **every** tagged web release (Louis's directive, Dec 19, 2026 — desktop
cadence matches web cadence; no paid GitHub runners; build locally, publish
with the existing GitHub API credential).

**Sources read:** `.github/workflows/build-installers.yml` (canonical clone),
`deployment/build-binary.sh`, `deployment/build-installer-binary.sh`,
`deployment/README-binary-build.md`, the local deploy runbook, DR
committee member-1 memo (build/CI lens), the build VM's GitHub API
helper, and the Dec 18 manual publish scripts/logs (local working
papers). Live checks: paired
-device list (Dec 19 ~00:15 PST) and this VM's toolchain/disk state.

---

## 0. Signing / notarization: explicit verdict

**The current GitHub builds do NO code signing and NO notarization, on any
OS.** Evidence, three ways:

- The workflow contains no `codesign`, `notarytool`, certificate-import, or
  secrets step anywhere in the build or release jobs.
- The release job says so in its own comment: *"The installers are unsigned;
  publish checksums so a download can be verified against the release before
  anyone bypasses Gatekeeper / SmartScreen on its word,"* and the release
  notes read *"Unsigned builds — verify your download against SHA256SUMS,
  then see README for Gatekeeper/SmartScreen bypass steps."*
- `deployment/README-binary-build.md` lists "code signing / notarization"
  under **"Explicitly not done yet."**

**Therefore local unsigned builds are exact parity with today's releases,
not a regression.** Signing/notarization (paid Apple Developer account,
cert management) is a separate future project and is out of scope here.

---

## 1. What the macOS CI leg actually does (and its local equivalent)

The workflow's macOS leg is not Mac-specific magic; every step has a direct
local equivalent, and the two build scripts were **originally written for the
Mac** ("Local macOS only for now" is in both script headers — CI generalized
them, not the other way around).

| CI step (macos-latest) | Local Mac equivalent |
|---|---|
| Checkout, full history | Dedicated build checkout at the release tag (see §2) |
| Setup Python 3.12 | Homebrew `python3.12` on PATH (already the Mac's norm — the binary-build README records 3.12 via Homebrew "worked cleanly") |
| Setup Node 20 | Node per repo pin — see the drift note in §4 |
| Bake `installer/_version.py` from tag name | Same one-line write, done by the leg script |
| Resolve python3.12 binary | `command -v python3.12` — the scripts already do exactly this |
| `deployment/build-installer-binary.sh` | Run as-is (Nuitka onefile, stdlib-only, compiles in seconds-to-minutes) |
| `deployment/build-binary.sh` | Run as-is (Nuitka standalone, the big one — see speed below) |
| Package: `zenithgrid-installer-macos-arm64`, `zenithgrid-app-macos-arm64.zip` | Same names: `uname -m` on Apple Silicon gives `arm64`, matching the CI artifact names byte-for-byte |
| Completeness asserts (both files exist, app zip ≥ 50 MB) | Keep verbatim — they caught a real partial set on Dec 17 |

The scripts are self-verifying (compile → launch → real HTTP checks: health
endpoint + SPA content for the app binary, wizard page for the installer),
and they refuse to verify against a process they didn't start (port-8100
guard). A local leg inherits all of that for free.

**Why the Mac leg is fast** (structural, not hopeful):

- macOS is the **only leg that compiles in parallel**. `build-binary.sh`
  forces `--jobs=1 --low-memory` on Windows and Linux because parallel C
  compilation OOM-killed runners on both; the Darwin arm passes neither
  flag ("macOS compiles fine in parallel, so leave it alone"). The 3–4 hour
  Actions wall-clock is the serialized Windows/Linux legs plus queue time —
  the macOS leg was never the long pole.
- Apple Silicon gives the parallel compile many real cores; CI's
  `macos-latest` is the same architecture, so nothing about the artifact
  changes (arm64 in, arm64 out).
- The build venv (`deployment/.nuitka-build-venv`) and pip wheel caches
  persist between runs on a real machine; CI runners start cold every time.
- No runner queue, no image provisioning.

Honest limit: nobody has timed the full app-binary compile on Louis's Mac
(the scripts were proven there in the v3.21–3.22 era, before the dependency
set grew to its current ~5,000-file size). Expect tens of minutes, not
hours — but the first pipeline run must be timed and the real number
recorded, not assumed.

---

## 2. The Mac leg plan

### What the Mac already has (no work needed)

- **The scripts' native home.** Both build scripts were authored and proven
  on macOS; the Darwin code paths (Homebrew redis bootstrap, parallel
  clang, launchd service generation) are the original paths, not ports.
- **Xcode Command Line Tools / clang** — required by the builds, and
  certainly present: the Mac already compiles (cargo lives there and the
  ship-rust builds run there, per the RUNBOOK).
- **Cargo/rustup** — irrelevant to the desktop leg (the desktop binaries are
  Nuitka-compiled Python; no Rust is built), but it proves the machine is a
  working build host.
- **Python 3.12 via Homebrew** — recorded as the working setup in the
  binary-build README.
- **Redis via Homebrew** — the app-binary verify step needs a throwaway
  redis on :6379; the script installs it via brew if missing and starts
  one itself.

### Gaps to close (small, all one-time)

1. **A dedicated build checkout.** Builds must never run in Louis's dev
   checkout (it can be dirty, on any branch, mid-work). Give the leg its
   own clone (e.g. `~/ZenithGrid-builds/zenithgrid`) used only by the leg
   script: fetch tags, checkout the exact `installer-v<version>` tag,
   build, done. This follows the house clone-hygiene rule (one canonical
   clone per purpose, no building in a working tree someone edits).
2. **Node at the repo pin.** The repo now pins Node **22.22.3**
   (`frontend/.nvmrc`, landed with the recovery work), but the workflow
   still installs Node **20** — the two have already drifted. The Mac leg
   should consume `.nvmrc` (nvm or a versioned tarball under `~/.local`),
   and the workflow should be corrected to the same pin when next touched,
   so "same build" stays true across local and CI.
3. **A quiet-machine precondition.** `build-binary.sh` **refuses to verify
   if anything already answers on port 8100** — and Louis's Mac is his dev
   machine, where a dev backend (launchd `com.zenithgrid.backend`) may be
   running. The leg script must check first: if :8100 is occupied, exit
   cleanly with a "retry later" marker instead of failing the build (the
   compile itself is unaffected; only the self-verify is blocked). Same
   for :6379: if Louis's dev redis is already bound there, the script's
   throwaway redis start fails silently and verification runs against the
   dev redis — harmless for a health check, but the leg log should note
   which redis it verified against.
4. **Disk housekeeping.** Each build leaves a ~5,000-file dist tree plus a
   ~180 MB app zip. Keep the last few build dirs, prune the rest (the
   rust-release staging already has a prune-to-5 precedent).
5. **Nuitka is unpinned** (`pip install nuitka -q` takes latest) — true in
   CI today too, so local is parity; flagging it because a Nuitka major
   bump landing mid-release-cycle would change all legs at once. A pin in
   the build venv bootstrap is a cheap future fix for both paths.

### Triggering without Louis babysitting it

Two trigger paths, in priority order:

- **Primary: a launchd agent on the Mac.** A small poller
  (`~/Library/LaunchAgents`, runs as Louis, every ~15 min and at login):
  query the GitHub API for `installer-v*` tags (public repo — unauthenticated
  reads suffice at this poll rate; the Mac needs **no GitHub credential**
  for the leg, and must not hold the publish credential), compare against
  the leg's built-marker file, and for each unbuilt tag run the leg script.
  This design deliberately does **not** depend on Muse's cloud being up —
  the same principle the DR committee set for builds generally (Dec 17).
  If the Mac is asleep, launchd runs the job at next wake: the build is
  *late*, never *lost*.
- **Secondary: orchestrator poke.** When Lapis cuts a release and the Mac
  shows online in the paired-device list, it can invoke the same leg
  script immediately via the device channel instead of waiting for the
  next poll tick. Same script, same markers — the poke only changes
  latency, never behavior.

### Artifact collection

The leg script ends by rsyncing the two macOS artifacts (plus a small
build-log/manifest with tag, SHA, timings, and the scripts' verify output)
to the pipeline staging point (§3) over Tailscale — the same transport the
fedora rsync wrapper already uses — and only then writes its local
built-marker. A crashed or interrupted build leaves no marker and no
partial staging: artifacts are rsynced to a per-leg temp name and renamed
into place on completion, so the publisher never sees a half-copied zip.

---

## 3. The pipeline design (all three legs)

### Trigger and versioning

Every web release commit gets **two tags on the same SHA**:

- `v5.0.19` — the web release (existing practice, zgctl deploys it).
- `installer-v5.0.19` — the desktop release tag (existing naming; the
  workflow already keys on it, and `installer/_version.py` is baked from
  it verbatim).

The version mapping is therefore trivially 1:1 and auditable:
`installer-v<version>` is always the same commit as `v<version>`. The app
binary's internal VERSION bake also resolves correctly under this scheme:
`build-binary.sh` runs `git describe --match 'v[0-9]*…' --exclude '*-*'`,
which finds the web tag on that commit and ignores the installer tag.

Pushing the `installer-v*` tag is the pipeline trigger. (While any leg is
still being proven, the tag push can stay a deliberate second step right
after the web tag — same commit, seconds later — rather than automatic.)

### Shape

```
tag installer-vX.Y.Z pushed
        │
        ├── Mac leg      (launchd poller on Louis's Mac)      → macos-arm64 artifacts
        ├── Windows leg  (fedora VirtualBox VM — Member 3's assessment) → windows-x64 artifacts
        └── Linux leg    (this VM)                            → linux-x64 artifacts
        │        (all three in parallel, each self-verifying)
        ▼
staging point: local staging dir on the build VM —
               installer-release/<tag>/dist-artifacts/   (per-leg temp names, renamed on completion)
        ▼
publisher (build VM, GitHub API credential):
  1. completeness gate — app zip present for all three OSes,
     installer present for all three, size floors as in the workflow
     (refuse partial sets, exactly as the workflow's release job does)
  2. sha256sum -- * > SHA256SUMS
  3. create release for installer-vX.Y.Z (or reuse if it exists),
     upload all 7 assets via uploads.github.com
  4. read back the release; assert exactly the expected asset set,
     names and non-trivial sizes (the Dec 18 verification pattern)
        ▼
report: release URL + per-leg timings + any leg still outstanding
```

### Why the publisher lives on this VM

- The publish credential (a GitHub API credential with Contents
  read/write on this repo, held in the build VM's credential store)
  already lives here and nowhere else. Build machines — including
  Louis's personal Mac — need **no** publish credential at all. The
  Dec 18 manual publish proved the API path end-to-end (release
  created, 7 assets uploaded and list-verified) after the workflow's
  own publish job failed; this design turns that one-off rescue into
  the standing path.
- One concrete fix the pipeline version needs: the build VM's API
  helper currently allows only `api.github.com`; asset upload needs
  `uploads.github.com` in its allowlist (the Dec 18 manual publish
  script already demonstrates the two-host pattern). Any equivalent
  REST client with a repo credential satisfies the same design.
- The publisher is idempotent: if the release already exists with the
  full asset set, it reports and does nothing (the Dec 18 script's
  reuse-if-exists behavior, kept).

### Partial completion is a state, not a failure

Legs finish at different times by design. The publisher runs its gate
whenever a leg lands; until the set is complete it publishes nothing and
the release status reads "desktop pending: \<legs outstanding\>". The
**web release is never blocked on desktop legs** — prod deploys on the
web tag as today; the desktop release follows as soon as the slowest leg
lands. If a leg is still outstanding after an agreed threshold (suggest
24h), the status escalates to Louis instead of sitting silent.

### Fallback

GitHub Actions remains available as a manual fallback for any single leg
(`workflow_dispatch` with `dry_run` to prove, or a tag re-push), during
the proving period and permanently as a break-glass path — free for this
public repo, just slow. The local pipeline is the default, not a
point of no return.

---

## 4. Gaps and risks

1. **BIGGEST RISK — the Mac is a personal machine, and it is offline
   right now.** The paired-device list at Dec 19 ~00:15 PST shows
   "Albondigas" **offline, last seen ~2 hours earlier**. Louis travels
   for work; the Mac will sometimes be asleep, off, lid-closed, or off
   -network at tag time. Mitigations are designed in (launchd poller
   catches up at next wake; per-leg markers make builds resumable and
   non-duplicating; web releases never wait), but the honest consequence
   stands: **the macOS leg's latency is bounded by the Mac's
   availability, not by build speed.** If a future release ever needs a
   hard desktop deadline, the Actions macOS leg is the fallback for that
   release. The pipeline should also surface "waiting on Mac since
   \<time\>" in its status so a dark Mac is visible, not silent.
2. **The dev-machine collision (Mac).** Covered in §2 gap 3: Louis's own
   dev backend on :8100 makes the app binary's self-verify refuse to
   run. Without the quiet-machine precondition, releases would
   intermittently "fail" for a reason that has nothing to do with the
   build. With it, they retry on the next poll tick.
3. **The Linux leg on this VM may become the long pole.** The Linux
   Nuitka compile is serialized (`--jobs=1 --low-memory`, because
   parallel compile killed a bigger GitHub runner), and this VM is small
   (4 visible CPUs, shared; ~210 GB free disk, which is fine). The leg
   will work, but it may take longer than the Mac and Windows legs.
   Measure on the first run; if it is the bottleneck, the natural fix is
   moving the Linux leg to fedora (a real host) — which interacts with
   Member 3's fedora/Windows-VM assessment and prod-host contention, so
   that decision should be made jointly, not here.
4. **Fedora contention (interface risk, Member 3's lane).** The Windows
   VM would build on the same host that runs production. A multi-hour
   Windows compile competing with the trader is a real consideration for
   that assessment; this pipeline design only requires that the Windows
   leg be schedulable/nice-able, and that its status feed the same
   staging/manifest contract as the other legs.
5. **Pin drift.** Node: workflow says 20, repo `.nvmrc` says 22.22.3.
   Nuitka: unpinned everywhere. Python 3.12: pinned by convention in
   both paths. Left as-is, "local build == CI build" degrades quietly.
   The leg scripts should read the repo pins where they exist, and the
   drift items are one-line fixes when the workflow is next touched.
6. **Unsigned-build user friction is unchanged.** Gatekeeper/SmartScreen
   bypass steps remain part of every desktop release (the release notes
   already carry them). Local builds neither worsen nor fix this; only
   the signing project does.
7. **Rate limits / API behavior.** Unauthenticated tag polling from the
   Mac is fine at a 15-minute cadence (public repo). The publish step's
   large uploads (app zips are 150–230 MB each) go through
   uploads.github.com with the surrogate credential — proven Dec 18,
   including a probe upload/delete cycle after the credential-name fix.

---

## 5. Recommendation

**Adopt the three-local-leg pipeline.** The Mac leg is the easiest win in
the whole design: the build scripts were born on macOS, the Mac already
has the toolchain, macOS is the only leg allowed to compile in parallel,
and the artifact it produces is bit-for-bit the same shape CI produces
today (same scripts, same names, same self-verify, same unsigned status).
Nothing about the Mac leg needs inventing — it needs a dedicated checkout,
a launchd poller, a quiet-machine check, and an rsync at the end.

Suggested phasing (each phase independently useful):

1. **Mac leg scripted + one timed pilot** at the next web release
   (v5.0.19 is in flight now; v5.0.20 is the realistic pilot). Record the
   real compile time; that number sets expectations for the whole
   pipeline.
2. **Linux leg on this VM**, same leg-script contract, timed likewise.
3. **Publisher automation** (completeness gate + SHA256SUMS + API publish
   + read-back verification) replacing the manual Dec 18 procedure;
   until it lands, publish manually per that precedent.
4. **Windows leg** joins when Member 3's fedora-VM assessment lands;
   until then the Windows artifacts for each release come from the
   Actions leg (tag push still triggers it — during the proving period,
   keep the workflow enabled and let the local legs race it; first
   complete set wins, publisher is idempotent).

One process note: during the proving period the `installer-v*` tag push
will trigger **both** the local legs and the existing Actions workflow.
That duplication is deliberate (it's the safety net while local legs earn
trust) and costs nothing but free runner time; once the local pipeline
has shipped several releases cleanly, disabling the workflow trigger —
keeping `workflow_dispatch` as break-glass — is a one-line follow-up for
Louis to approve.

**Biggest risk, restated:** not build speed, not tooling — the Mac's
availability. The design absorbs it (eventual, resumable, never blocking
the web release), but the macOS desktop leg will occasionally be hours
behind the web release when the Mac is dark, and the pipeline's status
reporting must make that visible rather than letting it look like a
failure.

*— Member 2, Mac leg + pipeline. Design only; no builds were run, nothing
was installed or changed.*
