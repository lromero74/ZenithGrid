# Committee Round 2 — Member 1: Build/CI Lens

**Design + diagnosis only. No code changes, no pushes, no workflow runs were made.**

Louis's requirement: ZenithGrid builds must never depend on Lapis's Muse cloud VM.
GitHub Actions does what it can do for free; the app host builds the rest itself.
Acceptance test: a brand-new bare Linux host whose only assets are a fresh clone of
the repo from GitHub plus Louis answering setup prompts must be able to bootstrap
its toolchain and build everything ZenithGrid needs to run.

## Standing rules for any future coding from this design

- Ponytail skills at full level: ponytail as the default mode, ponytail-review over
  the diff before any merge, ponytail-audit / ponytail-debt / ponytail-gain where
  they apply. (Louis re-confirmed ponytail explicitly on Dec 17, 2026.)
- TDD gates: failing test first, zero failures and zero warnings on the final SHA.
- Feature branches only; never work directly on main.
- Fetch/pull before coding, before committing, and before merging.
- Standing deploy gates from the repo's own docs still bind (zgctl deploys tags,
  migration releases take the manual sequence, a fedora-deploy failure is reported,
  never retried blindly).

---

## 1. Diagnosis: why run 49831949279 failed with zero jobs

### Evidence (all read-only, gathered Dec 17, 2026)

- The branch's only run (id `49831949279`, push event, head `b7a2ba3c`) has
  `created_at` == `run_started_at` == `updated_at` = `2026-12-16T15:23:19Z` — it
  completed as **failure in the same second it was created**.
- The jobs API for the run returns `total_count: 0`. The commit's GitHub Actions
  check suite is `completed / failure` with **0 check runs**. No job ever existed —
  not even the `guard` job, which runs on `ubuntu-latest` and needs no self-hosted
  runner.
- The workflow file as committed parses cleanly as YAML (verified locally with
  PyYAML): no tabs, no non-ASCII, jobs `guard / rust / frontend / status` all
  present. The workflow is registered with GitHub as active (workflow id
  456699624), so GitHub could read it.
- This run is the only Actions run for that SHA. `ci.yml` correctly did not trigger
  (its push trigger is `main`/`release/v3.x` only).
- Sibling workflows on GitHub-hosted runners ran fine in the same period
  (build-installers proof runs, Dec 16–17), ruling out account/billing-level
  Actions outages.

### Ruled out

- **Self-hosted runner never online.** True as a fact (see below) but it cannot
  produce this signature: the `guard` job would have run on `ubuntu-latest`, and
  the `rust`/`frontend` jobs would have sat queued with the run stuck
  `in_progress`, not failed instantly with zero jobs created.
- **YAML syntax error.** The file parses.
- **Job-level failure.** There were no jobs.
- **Trigger mismatch alone.** The push was to `feature/fedora-build-ci`, which
  matches neither `branches: [main]` nor the tag filters — but a simple
  non-match creates *no run at all*. A run was created and failed, which means
  GitHub processed the workflow file and rejected it before trigger/job
  scheduling.

### Most likely cause: a workflow-validation (startup) failure

Prime suspect, in the `rust` job:

```yaml
jobs:
  rust:
    env:
      PARITY_PG_DIR: ${{ runner.temp }}/zenith-parity-pg
```

The `runner` context is **not available in job-level `env:`**. GitHub's
context-availability rules allow `github, needs, strategy, matrix, secrets,
inputs, vars` in `jobs.<job_id>.env`; `runner` is only legal inside steps
(`steps.env`, `steps.run`, etc.). An unavailable-context reference invalidates
the *entire workflow* before any job is created — which matches the observed
signature exactly: instant failure, zero jobs, failure recorded against the push
even though the branch filter would not have matched. It also explains why the
branch's own contract tests missed it: they assert on the workflow file's text
(grep-style), and never run GitHub's validator.

Fix (when the branch is revived): set `PARITY_PG_DIR` inside the parity step
itself (step-level `env:` may use `runner.temp`), or export it from an early
step via `$GITHUB_ENV`.

### The second, independent blocker

Even with validation fixed, the `rust`/`frontend` jobs would queue forever:
**the `fedora-zg-build` runner has never been provisioned.** The branch's own
`deployment/ci-runner/README.md` says so ("Deliberately not done… Until then
nothing here is deployed or activated — it is definition only"). Worse, the
ephemeral design has an unbuilt dependency: `run-ephemeral.sh` requires a
per-job JIT registration token (`JIT_TOKEN`) supplied from outside, and nothing
in the branch mints those tokens. Minting JIT tokens needs a repo-admin
credential or a GitHub App — an automation gap and a security decision, not a
script detail. Any revival plan must answer "who mints the token" or drop the
ephemeral requirement (see §4).

### Evidence that would settle the diagnosis

1. The startup-failure annotation on the run's page in the Actions UI (GitHub
   shows "Invalid workflow file … Unrecognized named-value: 'runner'"-style
   messages there). The REST API does not expose it: the jobs and check-runs
   endpoints are empty, and `GET /actions/runs/49831949279/logs` returns
   `403 Must have admin rights to Repository` on an unauthenticated/public read.
   Louis (or any admin-token holder) opening the run page settles it in one look.
2. Running `actionlint` against the committed file — it checks expression
   context availability and flags exactly this class of error.
3. Minimal repro: `workflow_dispatch` a scratch copy of the workflow with only
   the `PARITY_PG_DIR` line moved into the parity step's `env:` and confirm jobs
   are created (they will then queue on the missing runner — which itself
   confirms both blockers, in order).

---

## 2. Build inventory: what must be built, and who can build it

| Build | What it actually needs | GitHub-hosted (free) | Bare host must build? |
|---|---|---|---|
| Frontend (`frontend/`, vite) | Node + `npm ci`; pure JS, no native toolchain | Yes — ci.yml already runs `npm ci` on ubuntu; a build step is trivial there | Capable easily (Node tarball bootstrap), but not required — GitHub-hosted is the natural home |
| Python backend | No compilation. Python 3.12 venv + `backend/requirements.txt` | Yes (setup-python in ci.yml today) | Only in the sense the *runtime* setup installs it (Member 2's lane); no build artifact |
| Parity/test environment | PostgreSQL binaries (`initdb`/`postgres` for the throwaway cluster; the suite never touches a real DB), `redis-server`, venv above. Rust pg tests read `ZENITH_PG_BIN` | Yes — ci.yml apt-installs redis and uses the image's PostgreSQL today | Yes, as part of host gates: `postgresql-server` + `redis` packages (the branch's runner box already specifies exactly this) |
| **Rust backend-rs** | cargo + musl target + zig + cargo-zigbuild; gates: fmt, clippy `-D warnings`, cargo test, full parity, zero-build-warnings; `ZENITH_RELEASE` baked in; staged layout = 2 binaries + unit files + generated `rust-routes.conf` | Technically yes (public repo, zigbuild works on ubuntu) — but see reasoning | **Yes — this is the host-build item.** Today `deployment/rust/ship-rust.sh` runs on Louis's Mac or Lapis's VM ("run on the Mac" is in its header), rsyncs to fedora, activates over SSH, and benchmarks *on the prod host*. fedora has no cargo. The bare-host test fails today on exactly this item |
| Windows/macOS/Linux installers (Nuitka) | `build-installers.yml` matrix: windows-2022, macos-latest, ubuntu-latest; proven end-to-end Dec 17 (five proof runs) | Yes — and *only* there: a bare Linux host cannot produce Windows/macOS installers | No — explicitly out of the bare-host scope. Louis's rule ("Actions does what it can do for free") covers this; the recovery test is about *running* ZenithGrid, not shipping desktop installers |
| Release staging extras | `parity/route_ledger.json` → `rust-routes.conf` via `deployment/rust/nginx_rust_map.py`; unit files, activate/prune scripts | Plain file copies + one python3 invocation; no toolchain | Trivially yes, anywhere |

**Reasoning notes**

- The Rust build is the only artifact whose *current* pipeline depends on a
  machine that is neither GitHub nor the app host (Mac / Muse VM). That is the
  dependency Louis's directive eliminates. GitHub-hosted *could* build it, but
  the release process around it (staging layout, on-host benchmark against the
  route ledger, zgctl activation) is host-shaped, and the disaster-recovery
  scenario — fedora dead, basement box, GitHub reachable — requires the host to
  build it unaided. Host capability is therefore a requirement, not a preference;
  GitHub-hosted may remain a convenience path.
- Version pins are currently scattered or missing on main: **no
  `rust-toolchain.toml` and no `frontend/.nvmrc` exist on main** (the branch adds
  both: Rust channel `1.100.1`, Node `22.22.3`). Node in particular is unpinned
  today (`frontend/package.json` has no `engines`), so frontend builds are not
  reproducible across machines until a pin lands. Python is pinned by convention
  (3.12, in ci.yml and build-installers.yml). Zig `0.17.1` and cargo-zigbuild
  `0.25.0` are pinned in the branch's workflow + `config.sh`.

---

## 3. Host toolchain bootstrap design

**Goal:** one idempotent script in the repo takes a bare Fedora-family host from
`git clone` to "can run every gate and build in §2" with no other machine
involved. This is a *build* bootstrap only: it installs no production secrets
and needs none (runtime setup + secret prompts are Member 2's design; the two
must stay separate scripts so a build machine never has to hold prod secrets).

**Proposed shape:** `deployment/bootstrap-host.sh` (bash, `set -euo pipefail`,
mirroring the style of `deployment/ci-runner/create-runner-box.sh`), run as the
normal user; `sudo` used only for `dnf install`. Everything user-level lives
under `$HOME` so the script also works inside the isolated runner box.

What it installs, and from which single source of truth:

| Tool | Pin source (one place only) | Install method |
|---|---|---|
| git, rsync, python3 + pip, postgresql-server, redis | Fedora packages (unpinned; distro-provided) | `dnf install` (sudo, once) |
| Python 3.12 for the backend venv | `PYTHON_VERSION=3.12` in the pins (matches ci.yml) | `python3.12` package if the distro's default python has moved past 3.12; the script must check `python3 --version` and install 3.12 explicitly rather than assume |
| Rust toolchain (channel, musl target, clippy, rustfmt) | **`rust-toolchain.toml`** (branch already authors it: channel `1.100.1`) | rustup (user-level); the toolchain file makes `cargo` self-select the pin in the repo — nothing else to mirror |
| Node | **`frontend/.nvmrc`** (branch adds it: `22.22.3`) | Official Node tarball of the pinned version, SHA-256 verified, unpacked under `~/.local` — no sudo, no third-party repo, works on any Fedora vintage |
| zig | `ZIGLANG_VERSION=0.17.1` (branch's `config.sh` pattern) | `pip install --user ziglang==$ZIGLANG_VERSION` (same method the branch's workflow uses) |
| cargo-zigbuild | `CARGO_ZIGBUILD_VERSION=0.25.0` | `cargo install --locked --version $CARGO_ZIGBUILD_VERSION cargo-zigbuild` (after rustup, so ordering matters; slow first run — acceptable, it is one-time) |
| distrobox + podman | Fedora packages | Already the prod host's runtime substrate; needed so the isolated runner box (§4) can be created on the new host too |

**Design rules**

- **Pins are read, never copied.** The branch duplicated zig/cargo-zigbuild pins
  between `config.sh` and the workflow YAML with a "bump both sides together"
  comment — that is drift waiting to happen. The bootstrap and any workflow
  should consume `rust-toolchain.toml` and `frontend/.nvmrc` directly (both
  `setup-node`/`rust-toolchain` actions and the shell scripts can), leaving a
  small `deployment/toolchain-pins.env` only for the two versions that have no
  native pin file (ziglang, cargo-zigbuild).
- **Verify at the end, fail loud.** The script finishes by printing
  `rustc/cargo/node/npm/python3/zig/initdb` versions and asserting each matches
  its pin, then running the cheapest real gate (`cargo fmt --check` inside
  `backend-rs`, `initdb --version`). Bootstrap that cannot prove itself has not
  bootstrapped.
- **Idempotent and re-runnable** (the `create-runner-box.sh` precedent: existing
  pieces are reused, missing pieces installed).
- **Reuse, don't duplicate.** The branch's `deployment/ci-runner/config.sh`
  already centralizes runner-side pins and deps (`RUNNER_DEPS="python3
  python3-pip git rsync postgresql-server"`); the host bootstrap should share
  that deps list/pins file rather than grow a second copy. `ship-rust.sh`'s gate
  sequence (fmt → clippy → test → parity → zigbuild → warnings gate → stage) is
  the build contract; the bootstrap only makes it *runnable* on the host — the
  gates themselves do not change.

---

## 4. End-state CI/CD shape (smallest that passes the bare-host test)

Keep what works, fix what never ran, add nothing else:

1. **`ci.yml` — unchanged.** GitHub-hosted: PRs, main/release pushes, secret
   scan, test selection. This is the PR gate; it never touches the host.
2. **`build-installers.yml` — unchanged.** GitHub-hosted matrix on
   `installer-v*` tags + dispatch. Only place installers can be built.
3. **`fedora-build.yml` — revived, fixed, and simplified:**
   - Fix the startup-validation bug (§1): `PARITY_PG_DIR` moves into the parity
     step's `env:`.
   - Land its prerequisites on main in the same PR: `rust-toolchain.toml`,
     `frontend/.nvmrc` (both already authored on the branch).
   - **Drop the ephemeral/JIT requirement for v1.** A persistent self-hosted
     runner in the branch's isolated box (dedicated `zg-runner` user, own
     distrobox, isolated HOME, no prod checkout or credentials visible — the
     isolation design in `deployment/ci-runner/` is good and should be kept
     as-is) registered once with the label `fedora-zg-build`. Ephemeral
     per-job registration returns only when something exists to mint JIT
     tokens (GitHub App or an admin-token supervisor Louis explicitly
     approves). Ponytail: the persistent runner inside the same isolation
     boundary is the smallest thing that works; ephemeral is a hardening
     upgrade, not a prerequisite.
   - Trigger discipline stays the branch's, and it is the security core:
     **tag pushes (`v*`, `rust-*`) and `workflow_dispatch` only — never
     `pull_request`** — plus the existing guard job. On a public repo, a
     self-hosted runner that ever ran PR diffs would be a host-compromise
     vector; this workflow must structurally be unable to.
   - The branch is 36+ commits behind main and also touches
     `scripts/test_paths.toml` and adds contract tests; revive it by
     re-creating the change fresh on current main (cherry-pick will not be
     clean or sufficient), re-running the deployment contract tests it adds.
4. **What the host build produces:** staged artifacts only — the workflow's
   existing contract ("staged, never run": no systemctl, no zgctl, no
   activation, enforced by its contract tests) is correct and stays. The
   `fedora-build` commit status it posts ("staged, ready for manual release")
   means exactly that and nothing more.
5. **Deploy stays a separate, human-invoked step.** Activation remains
   zgctl per `docs/DEPLOYMENT.md` (tags only, migration releases take the
   manual sequence), and the **fedora-deploy status signal remains the only
   proof of a deploy** — `fedora-build` success must never be read as
   "deployed". Build-staged and deployed are different facts with different
   signals; merging them would recreate exactly the ambiguity the status
   signal exists to remove. (Note: per project history the fedora-deploy
   signal has been absent on recent tags and its v2 branch is unmerged; this
   design assumes neither — it only insists the two signals stay distinct.)
6. **The bare-host acceptance test, end to end:** fresh Fedora install →
   `git clone` → `deployment/bootstrap-host.sh` (toolchain proven) → Member 2's
   runtime setup (secrets by prompt, DB restore) → dispatch `fedora-build` on
   a tag (or run the same gate sequence via `ship-rust.sh`-equivalent local
   scripts if the runner box isn't set up yet) → zgctl deploy of the staged
   tag → fedora-deploy status proves it. Every step uses only the repo,
   GitHub, and the host itself.

Deliberately *not* in this design: auto-deploy on tag push (staging-only is a
feature — the host that builds is the host that runs prod), a second CI system,
containerized builds on GitHub-hosted runners for Rust (possible, but it does
nothing for the recovery scenario), and any dependency on Lapis's VM at any
point in the chain.

---

## 5. Open questions / risks

1. **Diagnosis confirmation.** §1's cause is an inference from a very
   distinctive signature, not a read of GitHub's annotation. Confirm via the
   run page (Louis, one look), actionlint, or the scratch-dispatch repro
   before rewriting the workflow — if the annotation names a different line,
   the fix list changes.
2. **Who mints JIT tokens** (if ephemeral registration is ever restored): a
   repo-admin credential living on or near the prod host is a real security
   tradeoff. Needs Louis's explicit call; the persistent-runner v1 defers it.
3. **Self-hosted runner on a public repo.** Containment rests on (a) trigger
   discipline — no `pull_request` trigger, ever, (b) the isolated box (no prod
   paths/creds, unprivileged user), and (c) Louis's account security, since a
   dispatch from his account is host code execution by design. All three must
   survive every future edit to the workflow; the branch's contract tests are
   the enforcement mechanism and must be kept green.
4. **Distro drift on a future bare host.** A newer Fedora may default to
   Python 3.13+; the bootstrap must install 3.12 explicitly (§3). Same class
   of risk for `postgresql-server` major versions vs. the parity suite's
   expectations — the version the suite was verified against should be pinned
   in the bootstrap doc once known.
5. **`cargo install` bootstrap cost.** Building cargo-zigbuild from source on
   a cold basement box takes real time and a working toolchain; the
   alternative (prebuilt release binary + checksum) is faster but adds a
   supply-chain decision. The branch chose `--locked` source install; this
   design keeps that, flagged as a conscious tradeoff.
6. **Branch staleness.** `feature/fedora-build-ci` is 36+ commits behind main
   and predates the v5.0.15–v5.0.16 releases and PRs #78/#79. Treat it as a
   design reference, not a merge candidate.
7. **Node has no pin on main today** — until `.nvmrc` lands, "the frontend
   builds the same everywhere" is an assumption, not a fact.
