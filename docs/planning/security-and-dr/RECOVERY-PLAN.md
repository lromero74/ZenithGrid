# ZenithGrid Self-Build & Disaster Recovery — Master Plan

Committee round 2 synthesis, Dec 17, 2026. Sources:
- Member 1, build/CI lens (dr-member1-build-ci.md)
- Member 2, setup/recovery lens (dr-member2-setup-recovery.md)
- Louis's directives and corrections, Dec 17, 2026 (voice)

## The requirement (Louis)
Builds and recovery must never depend on Lapis's Muse cloud VM or any single
machine. Acceptance test: a bare Linux host whose only assets are a fresh clone
from GitHub and Louis answering setup prompts must bootstrap its toolchain,
build everything buildable on Linux, take the production secrets by prompt,
restore the database from backup, and bring ZenithGrid back up. Secrets are
never in the clone; the setup script asks for them. Keys live on the host AND
on the backup drive by design (either one alone is sufficient; see G-1 note).

## Diagnosis: why fedora-build-ci stalled
Run 49831949279 failed in the same second it was created, zero jobs, zero check
runs — a GitHub workflow-validation startup failure, not a runner problem.
Prime suspect: `PARITY_PG_DIR: ${{ runner.temp }}` in the rust job's top-level
`env:` — the `runner` context is unavailable in job-level env, which invalidates
the whole workflow before any job exists. Confirmation path before rewriting:
the run page's startup annotation (needs repo admin UI) or actionlint, or a
scratch dispatch with the line moved into the step env. Second blocker: the
`fedora-zg-build` runner was never provisioned ("definition only" per the
branch README), and the ephemeral JIT-token design has nothing to mint tokens.
Disposition of the branch itself: 36+ commits behind main — treat it as a
design reference and RE-CREATE it fresh on current main; do not merge it.

## Build inventory (who builds what)
- Frontend (Node/vite): GitHub-hosted, free, today. Node currently UNPINNED —
  add frontend/.nvmrc (branch pins 22.22.3).
- Python backend + parity tests: GitHub-hosted via ci.yml today.
- Installers (Nuitka, Windows/macOS): GitHub-hosted permanently. A bare Linux
  host cannot build them; within Louis's rule (GitHub does what it can free).
- Rust backend-rs (musl zigbuild): THE host-must-build item. ship-rust.sh runs
  on the Mac or the Muse VM today and fedora has no cargo — precisely the
  dependency this plan eliminates.

## Design 1 — host bootstrap (deployment/bootstrap-host.sh, new)
One idempotent script: dnf system packages (git, python3, postgresql-server,
redis, distrobox/podman); rustup driven by a new rust-toolchain.toml (pin
1.100.1, matching production); Node from the official pinned tarball,
SHA-verified, user-level; ziglang==0.17.1 via pip; cargo install --locked
cargo-zigbuild 0.25.0; explicit Python 3.12; final fail-loud version-
verification pass. Pins live in their native files only, never mirrored
(fixes the branch's config.sh/workflow duplication).

## Design 2 — fedora-build.yml revived, simplified
ci.yml and build-installers.yml unchanged. The revived workflow: fix the env
bug, add the two pin files, and for v1 use a PERSISTENT runner inside the
branch's isolated zg-runner distrobox (that isolation design was sound) —
drop ephemeral/JIT until someone actually needs it (ponytail). Triggers: tag
pushes and manual dispatch only, never PRs. It STAGES artifacts only; zgctl
activation and the fedora-deploy status signal stay separate. "Staged" must
never be read as "deployed." Restoring ephemeral/JIT later requires Louis's
explicit security call on token minting.

## Design 3 — setup.py recovery mode (Member 2)
Production reads backend/.env (49 keys) + .env.banmonitor +
~/.config/cloudflared/tunnel.env. Classification:
- RESTORE-CRITICAL: ENCRYPTION_KEY (Fernet) must be PROMPTED in restore mode.
  A restored DB under a new Fernet key leaves every stored exchange credential
  and TOTP secret undecryptable. Setup must refuse to generate-over a restored
  DB without an explicit "fresh start" choice. JWT_SECRET_KEY: always safe to
  generate (invalidates sessions only). DB password: generate fresh even in
  restore mode (pg_dump carries no role passwords; prod already per-host).
- PROMPT: Coinbase CDP key pair; Cloudflare API token/account (written to both
  .env files); the TUNNEL TOKEN (lives outside backend/.env — easy and fatal
  to forget); AWS/SES; AI keys (all skippable).
- GENERATE: JWT secret, DB password, legacy SECRET_KEY (no live code usage).
- DEFAULT/DERIVE: DATABASE_URL (port 5433), FRONTEND_URL/CORS_ORIGINS from the
  canonical domain (setup.py's localhost defaults are wrong for recovery),
  ENVIRONMENT=production (absent in prod today — do not bake the B-4 weakness
  back in), production STREAM_* profile (.env.example ships shadow-only values;
  a restore from it would boot but not trade).

Recovery sequence (10 steps, from Member 2): trader-disabled safety posture →
OS/packages → secrets bundle decryption → clone at the newest release TAG →
recreate zenith-box distrobox (fast path: podman import of the DR box export) →
setup recovery-mode prompts → DB restore (host-DR artifact is plain SQL:
`zstd -dc | psql`; Mac-pull artifacts are -Fd and need pg_restore — setup must
sniff the format) → migration-ledger check (139 files vs
system.schema_migrations) → service units installed FROM THE REPO, not the DR
backup (setup.py currently writes dev-style system units, not fedora's
distrobox user units — fix in the recovery-mode work) → tunnel LAST
(remotely-managed token tunnel: DNS/ingress carry over in Cloudflare; Louis
only adds a new connector) → verify health/login/counts, then Louis arms the
trader as a separate deliberate step.

## Gaps (severity after Louis's correction)
- G-1 REFRAMED (Louis, Dec 17): key placement is intentional redundancy — keys
  on host AND backup drive; /mnt/storage is a physically separate drive (sdb1)
  from the root disk (sda3). Single-drive loss is fully covered by design. The
  residual is whole-machine/whole-location loss only.
- G-2 HIGH: the only off-host DB copy is the Mac laptop pull; its restore has
  never been tested and whether it carries the secrets/Fernet key is
  undocumented. Document it; test it (drill D-2).
- G-3 HIGH: setup.py has no recovery mode (no backup handling, no Fernet
  import, no tunnel step, wrong unit topology). Design 3 closes this.
- G-5 HIGH: no end-to-end recovery drill has ever been run. Drills below.
- G-4 MEDIUM: docs claim `pg_dump -Fc`; neither live artifact uses that format.
  Doc fix rides the recovery-mode PR.

## Acceptance drills
- D-1 QUARTERLY: isolated restore from last night's .sql.zst on the current
  host (throwaway distrobox, web role only, NO Coinbase keys, original Fernet
  key from the bundle — simultaneously proving the bundle decrypts), timed,
  with row-count verification.
- D-2 ANNUAL: restore from the Mac-pull chain (the true worst-case path).
- D-3 RELEASE GATE: bare-clone setup dry run gates any recovery-mode change.

## Implementation phases (Lapis, ponytail full, TDD, gated PRs, this chat)
1. Pin files (rust-toolchain.toml, frontend/.nvmrc) + bootstrap-host.sh with
   version-verification tests. Prove on fedora: bootstrap a toolchain in a
   scratch distrobox and build backend-rs with it (ship-rust parity gates).
2. fedora-build.yml re-created fresh on main (env fix, persistent zg-runner),
   one green tag-triggered run staging artifacts on fedora.
3. setup.py recovery mode (prompts per the classification, format-sniffing
   restore, repo unit templates, tunnel step, ENVIRONMENT=production).
4. Drill D-1 executed and timed; runbook written from what the drill teaches.
Each phase is its own PR set riding normal gates; nothing here deploys to
production trading on its own — zgctl remains the deploy path.

## Adversarial review (Dec 17, 2026)

Red-team pass over this plan and both member reports. Claims were verified
against the repo at current main, the branch's actual workflow file, GitHub's
published context-availability table, and the live host (read-only, key names
only). Louis-settled facts (key redundancy by design, S3 on hold for cost,
Coinbase key scope closed) were not re-opened.

### 1. Zero-jobs diagnosis — CONFIRMED, with one gate
GitHub's official context-availability table lists `jobs.<job_id>.env` as
allowing github, needs, strategy, matrix, vars, secrets, inputs — `runner`
is NOT available there; it is available only at step level. The branch file
has exactly one violation: line 54, `PARITY_PG_DIR: ${{ runner.temp }}/...`
in the rust job's top-level `env:`. Every other `${{ }}` in the file is
legal where it sits (step-level `env.STAGE_TAG` uses are fine). The
signature (same-second failure, zero jobs, zero check runs, not even the
ubuntu-latest guard job) matches a whole-workflow validation rejection and
rules out the unprovisioned runner as the cause of THIS failure. Verdict:
Member 1's prime suspect is right. Amendment: Phase 2 is gated on one
empirical confirmation that needs nobody's keyboard — run `actionlint`
against the committed file (it flags exactly this class). If actionlint
names a different line, the fix list changes before any rewrite. (The
run-page annotation would settle it in one look but needs repo-admin UI —
KEYBOARD, fastest path only, NOT blocking.)

### 2. Trigger set — the plan misstates it; REJECTED as written
Both this plan ("tag pushes and manual dispatch only") and Member 1 §4
understate the branch workflow's triggers: the file also fires on **push to
main** (`branches: [main]`). That is not a hole — main is protected and
merges are Louis's — but the revival must decide it deliberately, not
inherit it silently: either keep main-push builds (continuous proof that
main builds on the host) or cut to tags+dispatch. State the choice in the
PR. Also noted: the branch's ci-runner README describes the runner as built
"for untrusted CI workloads (PR diffs)" while the workflow structurally
refuses PRs — the README framing is stale and must be corrected in the
revival, because a future reader trusting the README could "fix" the
workflow to match it and open the host to PR code.

### 3. Persistent runner — accepted for v1, three amendments forced
(a) **Distrobox is not the isolation boundary.** Distrobox shares the
host user's HOME and network by default; what actually protects prod is
the separate `zg-runner` user (locked, no sudo, own HOME) plus ordinary
Unix permissions. All docs must say so; never cite the box as the boundary.
(b) **Ephemeral's wipe was doing real work.** `run-ephemeral.sh` wiped the
workdir before/after every job; a persistent runner keeps cargo/pip/npm
caches across jobs, so one poisoned dependency cache persists into the
next build. With triggers limited to trusted refs the risk is bounded but
real. Amendment: v1 keeps per-job workdir checkout cleaning AND adds a
post-job cache-hygiene step (fresh CARGO_HOME per run is the cheap
version) or explicitly documents the accepted risk in the workflow header.
(c) **Runner staleness is now an operational duty.** GitHub deprecates old
self-hosted runner versions and eventually refuses them; a persistent
runner that sits idle between tags can be dead when needed. Amendment:
the revival adds a lightweight liveness/version check (the host watchdog
family or a scheduled dispatch smoke run) so rot is discovered before a
release depends on it. JIT/ephemeral remains deferred; restoring it needs
Louis's token-minting decision (KEYBOARD, deferred, not blocking v1).

### 4. Bootstrap design — sound shape, four amendments
(a) The final verification pass asserts tool versions but NOT the
PostgreSQL major. Prod is PG 16.16 and the dump header proves it; a future
Fedora's `postgresql-server` may be PG 17+. Amendment: assert
`initdb --version` major == 16 and fail loud otherwise.
(b) "Idempotent" is overstated for `cargo install --locked cargo-zigbuild`:
re-running recompiles/reinstalls (slow, and fails if the network is gone).
Amendment: the script checks for an existing correct-version binary first
and skips the install — that is what makes the idempotency claim true.
(c) The `ziglang==0.17.1` pip pin is inherited from the branch unverified.
Amendment: Phase 1 verifies the pin exists on PyPI before the script is
written around it; if it does not, the pin file records the real version.
(d) **Scope correction to Louis's acceptance test:** the bootstrap is
dnf-only, i.e. Fedora-family. "A bare Linux host" in the requirement
should read "a bare Fedora-family host" (the DR runbook already assumes
Fedora); other distros are best-effort translation, out of scope. This
narrows the promise to what the design actually delivers.
Node tarball SHA verification and the single-source pin discipline
(rust-toolchain.toml 1.100.1 and frontend/.nvmrc 22.22.3 confirmed present
on the branch, absent on main) stand as designed.

### 5. Secrets classification — holds, three corrections
(a) **JWT rotation is not quite "sessions only."** Verified in
`backend/app/auth_routers/helpers.py`: `jwt_secret_key` also signs the
30-day device-trust tokens and the 5-minute MFA challenge tokens (and
internal speculative-calibration tokens). Rotating still costs nothing
that matters in a disaster — everyone re-logs-in and re-trusts devices
once — so the GENERATE-always classification stands; the plan's wording
is amended so a future reader is not surprised by the device-trust reset.
(b) **SECRET_KEY: Member 2 understated the case.** `backend/app/config.py`
defines NO `secret_key` setting at all, and nothing in backend/ or
setup.py reads a SECRET_KEY env var (the only hits are JWT_SECRET_KEY and
an unrelated TOTP request field). Generating a random value "for parity
with prod's file shape" is carrying a dead key. Amendment: recovery mode
does NOT write SECRET_KEY. The code at the checked-out tag is the arbiter
of what the file needs.
(c) **Fernet blast radius is bigger than stated — classification
unchanged.** Verified: `backend/app/encryption.py` (MultiFernet) backs
exchange credentials and TOTP secrets AND per-user AI-provider
credentials (`services/ai_credential_service.py`, `routers/ai_credentials_router.py`),
and the Rust stack reads the same ENCRYPTION_KEY (backend-rs ai.rs/mfa.rs).
A wrong/missing key fails LAZILY — web boots, password login works, and
decryption only explodes at TOTP verification, credential use, or AI-key
use. Amendments: (i) recovery step 10's verification becomes a HARD gate —
one stored credential decrypt + Louis's TOTP login must pass before the
trader-arming step is even offered; (ii) recovery mode writes the ORIGINAL
key alone (MultiFernet rotation support exists, but inventing a rotation
mid-disaster is exactly the cleverness ponytail forbids).

### 6. Recovery sequence — ordering mostly right, one real hole
**The watchdog problem (missed by both members).** The live host runs
`zenithgrid-stack-watchdog` and `zenith-trader-watchdog` services plus
container-guard timers whose entire job is restarting ZenithGrid units,
and `zenithgrid.target.wants/` symlinks postgres, redis, web AND trader
together. A recovery that installs the full unit family enabled gets its
"trader disabled" posture fought by its own watchdogs and collapsed by
the target's Wants on first start. Amendment (forced): recovery mode
installs web/data units first with trader and stream-rs NOT linked into
target.wants, and leaves all watchdog/guard timers disabled; arming the
trader is one explicit step that links the units, enables the timers,
sets STREAM_EXECUTION_ENABLED=true (via the existing
deployment/enable-stream-execution.sh path, not a hand edit), and restarts.
Tunnel-last is correct as ordered, with one addition: install cloudflared
disabled and start it explicitly at that step — an enabled linger unit
would connect at first login, before local health is proven. (Verified:
prod tunnel is remotely-managed token mode; DNS/ingress genuinely carry
over, and reusing the saved token IS adding the connector — no dashboard
step is strictly required.)

### 7. Format-sniffing restore — right instinct, two specifics
(a) Verified on the live artifact: the host-DR dump is plain SQL from
pg_dump 16.16 and contains `ALTER SCHEMA ... OWNER TO zenithgrid_app`
statements. With `ON_ERROR_STOP=1`, restore ABORTS if role
`zenithgrid_app` does not already exist. Amendment: setup creates the
role (with the freshly generated password) BEFORE restore, explicitly —
Member 2's step 6 implies it via DB ownership; make it a named sub-step.
(b) Sniff on content, not filename: zstd magic bytes, then the
`-- Dumped from database version` header for the plain-SQL family, and
the directory-format layout (toc.dat) for the Mac-pull family; anything
else is a hard stop, never a guess. The migration-ledger check is
verified real: 139 files in backend/migrations/ and the ledger is
`system.schema_migrations` (backend/migrations/db_utils.py). "Newest
release tag" must reuse PR #79's numeric newest-v-tag logic and ignore
rust-* tags for the app checkout.

### 8. Drills — D-1 as designed would NOT fully prove recovery
(a) **D-1's "network-isolated distrobox" claim is false by default:**
distrobox shares the host network namespace, so a drill web instance
pointed carelessly (or by a default) can reach prod Postgres :5433 and
prod Valkey :6379. Amendment: D-1 pins EVERY endpoint to scratch ports,
carries no tunnel token, and includes a negative test — from inside the
drill box, connecting to prod DB/Valkey must fail or the drill is invalid.
(b) Even a perfect D-1 leaves untested: bare-metal toolchain bootstrap
(D-3's job), tunnel reconnection on new hardware, the Mac-pull chain
(D-2's job), restore timing on basement hardware (D-1 times the restore
on fedora, a much faster machine — the number is a floor, not a promise),
and Louis-alone execution. Amendment: add D-4, a Louis-alone walkthrough
of the finished runbook on drill infrastructure (KEYBOARD — schedule when
Louis is stopped; it gates declaring recovery "proven," not the code
phases). Drill cadence and the fail-is-a-HIGH-finding rule stand.

### Rejected outright
- The "tags + dispatch only" trigger description (factually wrong; §2).
- Distrobox-as-isolation language anywhere in runner or drill docs (§3a, §8a).
- Generating a SECRET_KEY in recovery mode (§5b).
- Any resurrection of G-1 as CRITICAL (Louis's correction stands; the
  residual whole-machine risk is accepted and S3 stays on hold for cost).

### Consensus execution list (agreed, in order, amendments included)
1. **Phase 1 — pins + bootstrap.** Land rust-toolchain.toml (1.100.1) and
   frontend/.nvmrc (22.22.3) on main; write deployment/bootstrap-host.sh
   with: PG-major==16 assertion, skip-if-correct cargo-zigbuild install,
   PyPI-verified ziglang pin, fail-loud version pass. Prove on fedora in a
   scratch distrobox with a full backend-rs gated build. Fedora-family is
   the supported target; say so in the script header.
2. **Phase 2 — fedora-build.yml revival (gated on actionlint).** Run
   actionlint on the branch file first; then re-create the workflow fresh
   on current main with the env fix, a PERSISTENT zg-runner (user-level
   isolation described honestly), per-run CARGO_HOME or documented cache
   risk, a runner liveness/version check, the trigger set stated and
   chosen deliberately (recommendation: keep main-push, it is the
   continuous host-build proof), and the ci-runner README corrected.
   One green tag-triggered run staging artifacts; staged ≠ deployed.
3. **Phase 3 — setup.py recovery mode.** Prompt/generate/derive per §5 as
   amended (no SECRET_KEY; original Fernet key alone in restore mode;
   ENVIRONMENT=production; prod STREAM_* profile as template); role
   creation before restore; content-based format sniffing with hard stop;
   migration-ledger check reusing db_utils; unit installation that leaves
   trader/stream-rs unlinked and watchdog/guard timers disabled; tunnel
   installed disabled, started last; hard decrypt+TOTP verification gate
   before arming is offered; arming via enable-stream-execution.sh.
   DB_BACKUPS.md format claims fixed in the same PR (G-4).
4. **Phase 4 — drills and runbook.** D-1 as amended (scratch ports,
   negative connectivity test, no tunnel token, timed), then D-3
   bare-clone dry run as the release gate for Phase 3 changes, D-2 Mac-pull
   restore within the year, D-4 Louis-alone walkthrough scheduled when he
   is stopped (KEYBOARD). Runbook written from drill evidence, including
   the honest timing floor.
Nothing in this list touches production trading, deploys a release, or
spends money. zgctl remains the only deploy path.
