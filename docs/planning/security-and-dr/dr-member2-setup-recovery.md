# Committee Round 2 — Member 2: Setup & Recovery (Fresh-Host Disaster Recovery)

Design only, Dec 17, 2026. Independent lens; no changes made anywhere.
Evidence: repo `canonical clone` (`backend/app/config.py`,
`backend/.env.example`, `setup.py`, `docs/DB_BACKUPS.md`,
`docs/PRODUCTION_HOST_SWITCH.md`), production `.env` KEY NAMES AND LENGTHS ONLY
via fedora SSH, and the host DR backup tree at
`/mnt/storage/host-backups/fedora-hades-canyon/` (incl. its README rebuild
runbook). No secret values were read or printed.

**Standing rule for all future coding under this program (Louis, Dec 15–17,
2026):** Ponytail skills at full level with a ponytail-review pass before
merge; TDD gates — zero failures and zero warnings on the final SHA; feature
branches only, never work on main; fetch/pull before coding, committing, and
merging; branch hygiene (delete merged branches in the same batch).

---

## 1. Secrets / Config Inventory

Production today reads ONE main file, `~/ZenithGrid/backend/.env` (fedora),
plus two side files: `backend/.env.banmonitor` (ban-monitor process) and
`~/.config/cloudflared/tunnel.env` (the tunnel token). Everything below is
classified for a fresh-host setup script:

- **(a) PROMPT** — only Louis can supply it; the clone cannot know it.
- **(b) GENERATE** — setup creates it; consequences for backup restore noted.
- **(c) DEFAULT/DERIVE** — setup writes a known value; no prompt.

### 1a. The restore-critical trio (read this first)

| Item | Prod evidence | Class | Backup-restore interaction |
|---|---|---|---|
| `ENCRYPTION_KEY` (Fernet, len 43) | `.env` | **(a) PROMPT in restore mode / (b) GENERATE in fresh mode** | **The single most important key in the system.** Per-account exchange credentials and TOTP secrets in the DB are Fernet-encrypted under this key. A restored backup + a NEW key = every stored credential is undecryptable garbage: bots cannot trade, TOTP login breaks. Setup in restore mode MUST prompt for the ORIGINAL key (Louis retrieves it from the DR secrets bundle or his password manager) and must REFUSE to proceed with a generated key until Louis explicitly chooses "fresh start, I will re-enter all exchange keys and re-enroll TOTP." In fresh mode, generate and instruct Louis to record it in his password manager immediately — it is a production secret from that second on. |
| `JWT_SECRET_KEY` (len 43) | `.env` | (b) GENERATE always | New key simply invalidates all existing sessions — harmless in a disaster (everyone logs in again). Never prompt; never reuse the repo default (config.py already hard-rejects the default when `ENVIRONMENT=production`). |
| DB password (inside `DATABASE_URL`, len 94 total) | `.env` | (b) GENERATE in restore mode too | Counter-intuitive but correct: the SQL dump does NOT contain the app role's password (roles' passwords are not in a per-database pg_dump). Setup generates a fresh password, creates role `zenithgrid_app` with it on the new Postgres, and writes the matching `DATABASE_URL`. No need to recover the old one. (The old host's rule "per-host password, never copy" in DEPLOYMENT.md already encodes this.) |

### 1b. Prompt — external tokens only Louis can supply

| Key | Prod evidence | Notes for setup |
|---|---|---|
| `COINBASE_CDP_KEY_NAME` (95) + `COINBASE_CDP_PRIVATE_KEY` (198, EC PEM) | `.env`; legacy `COINBASE_API_KEY`/`COINBASE_API_SECRET` are EMPTY in prod | The live trading credential. In restore mode these are technically redundant (per-account keys live encrypted in the DB) but prompt anyway: if the Fernet key was lost, these plus per-account re-entry are the recovery path. Accept paste or path to the CDP JSON/.pem file (setup.py already has this prompt pattern). |
| `CF_API_TOKEN` (53) + `CF_ACCOUNT_ID` (32) | `.env` AND `.env.banmonitor` (duplicated) | Needed by ban-monitor / Cloudflare operations. One prompt, written to both files. |
| Cloudflare tunnel token (`TUNNEL_TOKEN`) | `~/.config/cloudflared/tunnel.env`, mode via EnvironmentFile | NOT in backend/.env — easy to forget, fatal to forget: without it the new host never connects to the tunnel and the site stays dark. Prompt: "paste the tunnel token from the Cloudflare dashboard (Zero Trust → Tunnels) or the saved tunnel.env." See §2 step 8 for the new-connector flow. |
| `AWS_ACCESS_KEY_ID` (20) + `AWS_SECRET_ACCESS_KEY` (40) + `SES_SENDER_EMAIL` | `.env` | SES sending + branding S3. Optional-at-first-boot: app runs without them (email/branding degrade). Prompt, allow "skip, add later." A separate `~/.config/zenithgrid-backup/aws-creds` exists for the RETIRED S3 backup path — do NOT prompt for it; that path stays retired. |
| `ANTHROPIC_API_KEY` (108), `GEMINI_API_KEY` (39), `GROK_API_KEY` (84) | `.env` | AI features (coin categorization, news AI). All optional at first boot. Config also supports `GROQ_API_KEY`, `OPENAI_API_KEY`, `MUSE_API_KEY` — absent from prod .env today; do not prompt. |
| `GIPHY_API_KEY` (32) | `.env` | Chat GIFs. Optional, skip-able. |
| Admin account (email + password) | DB `auth` schema (restored) or bootstrap | Restore mode: accounts come back WITH the backup; Louis logs in with his existing password + TOTP (TOTP works only if the original Fernet key was supplied — see 1a). Setup must check "does an admin exist in the restored DB?" and only run the admin bootstrap (setup.py already delegates to `app.services.admin_bootstrap.create_admin_user`) when none exists or Louis asks for a password reset path. |

### 1c. Generate — setup creates, no prompt

| Key | Notes |
|---|---|
| `JWT_SECRET_KEY` | `secrets.token_urlsafe(32)`+; setup.py already does this and preserves an existing one on rerun. |
| `SECRET_KEY` (len 35 in prod) | Present in prod .env; NO non-JWT usage found in `backend/app` — treat as legacy. Generate a random value to keep parity with prod's file shape; flag for later removal review. |
| Postgres role password | See DB password row in 1a. |
| Valkey/Redis password | Prod runs Valkey on loopback inside the distrobox with no password in .env. Keep the same posture on a private host; do not invent one (would diverge from unit/config expectations). |

### 1d. Default / derive — write known values, never prompt

| Key(s) | Value source |
|---|---|
| `DATABASE_URL` | Derived: `postgresql+asyncpg://zenithgrid_app:<generated>@127.0.0.1:5433/zenithgrid` (prod port is **5433**, not 5432 — DB_BACKUPS.md). |
| `ENVIRONMENT` | **`production`** — ABSENT from prod .env today, so prod currently runs with config default "development" and the production-only validators (default-JWT rejection, wildcard-CORS rejection) are inert (Lens B finding B-4). A fresh setup must write `production`; this also arms the JWT-default hard-fail as a tripwire. |
| `FRONTEND_URL`, `CORS_ORIGINS` | Derived from the canonical domain `https://www.bigtruckincrypto.com` (prod CORS list, len 170, contains the five hostnames). Never localhost values in a production restore — setup.py's generated defaults ARE localhost, which is correct for dev installs and wrong here; the recovery mode must override. |
| `STREAM_*` block (~14 keys) | Copy the PRODUCTION values, not .env.example's: prod has `STREAM_EXECUTION_ENABLED` and `STREAM_MARKET_DATA_ENABLED` on (len-4 values), example ships them `false` (shadow-only). A restore that used the example would come up dark — running but not trading — and look "successful." Setup's recovery mode should embed the prod profile as its template and diff-warn on any deviation. `.env.banmonitor` carries its own overlapping STREAM_* set + `BAN_SOURCE`; setup must write both files from one prompt set. |
| Trading params (`INITIAL_BTC_PERCENTAGE` etc.) | Defaults in .env.example match config defaults; real per-bot values live in the DB and return with the restore. Write defaults. |
| `ZENITH_BRANDING_S3_BUCKET/PREFIX/REGION`, `SES_*` shape | Derive bucket/prefix from prod naming once Louis supplies AWS keys; region `us-east-1`. |

---

## 2. Recovery Sequence — bare basement box to running ZenithGrid

Assumes: some x86-64 PC, fresh Linux (Fedora preferred — the DR runbook and
unit files assume it; Ubuntu works with more manual translation), network,
Louis's GitHub access, and access to a backup artifact (see §3 for WHICH
artifact — this is the plan's weakest link today).

0. **Safety posture first.** The restored DB contains bots configured to
   trade real money. The stack must come up with the trader DISABLED
   (units present but not enabled; `STREAM_EXECUTION_ENABLED=false` for the
   first boot) and only be armed by an explicit Louis action after
   verification. A backup restored carelessly must never boot into a live
   trader — the host-switch checklist already enforces this invariant for
   snapshots; recovery inherits it.
1. **OS + packages.** Per the DR README's own list: podman, distrobox,
   tailscale, cloudflared, gpg, zstd, rsync, git, plus PostgreSQL 16 client
   tools. (The DR backup even carries `inventory/rpm-list.gz`.)
2. **Secrets before everything** (DR README step 2, endorsed): decrypt the
   GPG secrets bundle if available — it is the ONLY source of the original
   `ENCRYPTION_KEY` besides Louis's own records. If the bundle is
   unavailable, setup proceeds in "fresh keys" mode with the §1a warnings.
3. **Clone the repo** from GitHub (public repo — no token needed to clone).
   Check out the newest release TAG, not main: production runs tags.
4. **Recreate the runtime.** Two supported shapes exist today; recovery
   should use the one production uses: the `zenith-box` distrobox with
   Postgres 16 (port 5433) + Valkey inside it. Fast path if the DR backup
   is at hand: `podman import` the exported `zenith-box` image tar from
   `distroboxes/` and `distrobox create` from it — this restores the exact
   runtime, toolchain included. Slow path: build the box from the repo's
   deployment definitions. Setup must prefer the fast path when the tar
   exists and verify PG version = 16 either way (the dump header says
   16.16; restoring into a different major version is an unforced error).
5. **Run setup (recovery mode).** Prompts per §1: restore-vs-fresh fork,
   original Fernet key (restore), Coinbase CDP, Cloudflare token pair,
   tunnel token, optional AI/SES/Giphy keys (skip-able), admin check.
   Writes `backend/.env` (mode 600), `backend/.env.banmonitor`,
   `~/.config/cloudflared/tunnel.env` (mode 600), sets
   `ENVIRONMENT=production`, execution OFF for first boot.
6. **Create DB + restore.** Create empty `zenithgrid` DB owned by
   `zenithgrid_app`; restore the plain-SQL dump:
   `zstd -dc zenithgrid.sql.zst | psql -v ON_ERROR_STOP=1` (verified format:
   plain pg_dump SQL from PG 16.16, NOT custom format — `pg_restore` will
   not read it; DB_BACKUPS.md's "`pg_dump -Fc`" rule describes the Mac-pull
   artifacts, a different artifact family — setup must sniff the header and
   pick the tool, because Louis will grab whichever file he can find).
   Then verify the migration ledger: `system.schema_migrations` in the
   restored DB vs the 139 files in `backend/migrations/` at the checked-out
   tag — if the backup is older than the tag, run the migration path
   (`update.py --migrate-only`, services stopped) before first start.
7. **Install service units — from the REPO, not the DR backup.** The DR
   backup's `systemd-user/` copies are a forensic reference and a fallback,
   but the repo is the source of truth Louis can reach from any host, and
   its units cannot silently rot against a dead host's local edits. Known
   gap: setup.py's `create_systemd_service` writes SYSTEM units for the
   dev/binary topology, NOT fedora's user units under `zenithgrid.target`
   inside the distrobox — recovery mode needs the fedora unit set
   templated into the repo (member 1's build work and this should meet:
   one `deployment/fedora/` unit family, installed by setup). Enable
   web first, trader LAST and only on Louis's explicit go.
8. **Cloudflare tunnel on the new host.** Prod uses a REMOTELY-MANAGED
   (token) tunnel: `cloudflared tunnel run --token` from
   `~/.config/cloudflared/tunnel.env`. What carries over: the tunnel
   itself, its DNS CNAMEs (both trading domains' @+www already point at
   the tunnel), and all ingress config — those live in Cloudflare, not on
   the host. What Louis must do: in the Cloudflare dashboard, add a NEW
   connector for the existing tunnel (which displays the token) OR reuse
   the saved token from the secrets bundle; the old host's connector shows
   as disconnected and can be removed. No DNS changes are needed at all —
   this is the payoff of the tunnel architecture: the domain follows the
   tunnel, not the machine. Start cloudflared LAST, after both health
   endpoints answer locally (DR README step 6 agrees).
9. **Build/activate code.** Frontend build + Rust activation per the
   release process (member 1 owns build self-sufficiency). If the DR
   backup is available, its `files/zenithgrid/repo-backups/` and prior
   release artifacts can shortcut this; from GitHub alone, the tag's
   build path must work — that is member 1's acceptance problem.
10. **First verification (before arming the trader):** both
    `/api/health` endpoints report the intended version and web/trader
    roles; Louis logs in with his restored credentials + TOTP; row counts
    (open positions, bots) match the backup's manifest expectations;
    warmup starts and progresses. THEN Louis arms trading
    (`STREAM_EXECUTION_ENABLED=true`, restart trader) as a separate,
    deliberate step.

---

## 3. Gaps — what breaks Louis's scenario today

Severity is rated against the stated scenario: **fedora destroyed, Louis
broke, one basement PC, GitHub access, little else.**

| # | Gap | Severity |
|---|---|---|
| G-1 | **Backups live on the same host they protect.** `/mnt/storage` is a drive IN fedora. The host-DR tree (DB dumps, box exports, units, secrets bundle) dies with the host or the house. The GPG private key that decrypts the secrets bundle ships ON THE SAME DRIVE (`gpg-key/` per the DR README) — the README itself notes a separate USB copy is "safer," status unknown. If the drive is gone, the Fernet key, tunnel token, and .env are gone with it. | **CRITICAL** |
| G-2 | **The only verified off-host DB copy is on Louis's Mac** — the laptop pull (`~/bin/pull-backups.sh`, launchd 6h, `~/.localbackups/zenithgrid/`, 7 daily + 4 weekly, per DB_BACKUPS.md). In the scenario Louis still has the Mac, so this may save him — but (a) it is a *laptop*: theft, failure, or it being elsewhere breaks the chain; (b) whether the pull includes the .env / secrets bundle / tunnel token is NOT documented — a DB without the Fernet key restores a system whose stored credentials are dead (see §1a); (c) nobody has verified a restore FROM the Mac-pull artifacts (they are `-Fd` directory format, different tooling from the .sql.zst). | **HIGH** |
| G-3 | **setup.py is a dev-install wizard, not a recovery tool.** It is genuinely good (4,888 lines; prompts for DB backend/password, Coinbase CDP, AI keys; generates JWT + Fernet keys; creates the admin) but: no restore mode, no backup handling, no Fernet-key import path (it preserves an existing key on rerun but never asks for one), localhost CORS/FRONTEND_URL defaults, SQLite default backend, system-unit topology instead of fedora's distrobox user units, no cloudflared/tunnel step at all, and it would happily generate a fresh Fernet key over a restored DB without warning. Every one of those is fixable in a `--recover` mode; none exists today. | **HIGH** |
| G-4 | **Two backup artifact families, two restore tools, one confused doc trail.** Host-DR: plain SQL `.sql.zst` → `zstd -dc \| psql`. Mac pull: `pg_dump -Fd` directory → `pg_restore`. DB_BACKUPS.md states dumps/restores "use `pg_dump -Fc`" — a third format that matches NEITHER current artifact. In a disaster, Louis (or an agent) will reach for the documented tool and fail. The docs also still carry long Lightsail-era sections; DEPLOYMENT.md's backup row is current but the file's bulk is archaeology. | **MEDIUM** |
| G-5 | **No recovery drill has ever been run.** The DR README rebuild order is written but untested end-to-end; the host-switch checklist was executed for planned moves (Sep/Nov 2026) with the OLD HOST ALIVE to verify counts against — the disaster case (source gone, counts from the backup alone) has never been rehearsed. Untested backups are a hypothesis, and this plan's §4 exists because of this gap. | **HIGH** |
| G-6 | **Prod runs `ENVIRONMENT=development`** (key absent from .env). Beyond the inert validators (Lens B B-4), a recovery that copies prod's file shape inherits the weakness. Trivial to fix in setup (§1d); listed here because recovery is where it gets baked in again. | **MEDIUM** |
| G-7 | **STREAM_\* production profile exists only in the live .env files.** .env.example ships the safe/shadow profile. If .env is lost but the DB survives, the trading posture (execution on, canary routes, shard counts) must be reconstructed from memory. The prod profile should be a named template in the repo (values, not secrets). | **MEDIUM** |
| G-8 | **Secrets sprawl cuts both ways.** 8+ `.env.bak*` files beside the live .env (Lens B B-5) are a hygiene problem on the live host — but in the DR backup they are also accidental redundancy. Pruning (master plan Tier 1 #11) must be coordinated so the DR secrets bundle remains the ONE deliberate off-.env copy, not deleted as part of the cleanup. | **LOW** |
| G-9 | **Tailscale re-authentication is a manual, account-bound step** (DR README step 3: state file is same-host only). In the scenario it only affects Louis's admin access, not the public site (tunnel covers that) — but if Louis's recovery workflow assumes Tailscale SSH from his Mac, he needs his Tailscale login + MFA working while broke and stressed. Document a non-Tailscale fallback (console/local login) in the runbook. | **LOW** |

**The one-sentence version:** the backups are real, recent, and verified to
exist — but they sit on the doomed host, the only off-host copy is a laptop
pull whose restore has never been tested and whose secrets coverage is
undocumented, and the setup script Louis would run has no idea backups
exist.

---

## 4. Acceptance Test — the recovery drill

**Principle:** recovery is proven by restoring, not by inspecting backups.
Run the drill on the CURRENT host (it has spare capacity and the DR tree)
so the disaster version is a rehearsed procedure, not a first attempt.

### Drill D-1: Restore-from-last-night (quarterly, and after any backup-chain change)
1. Create a throwaway distrobox `zenith-drill` on fedora with its own
   Postgres 16 on a scratch port; it must be network-isolated from the
   production Valkey/trader (no shared Redis, execution OFF — the drill
   must be incapable of trading: use a scratch .env with
   `STREAM_EXECUTION_ENABLED=false` and NO Coinbase keys at all).
2. Copy last night's `zenithgrid.sql.zst` from the DR tree; restore with
   `zstd -dc | psql`; time it (852 MB compressed — the timing number is a
   deliverable: Louis deserves to know if recovery is 20 minutes or
   4 hours).
3. Run the migration-ledger check (§2 step 6) against the newest tag.
4. Boot the WEB role only against the drill DB (scratch port), with the
   ORIGINAL Fernet key taken from the secrets bundle — this simultaneously
   tests the bundle's decryptability, which is otherwise unverified until
   the disaster.
5. Verify: login page loads; Louis's admin login + TOTP succeed; bot list
   and open-position counts match the numbers recorded in that night's
   backup log; a stored exchange credential decrypts (a read-only balance
   call from the drill instance, or at minimum a successful local decrypt
   of one credential row — no orders, ever).
6. Tear the drill box down. Record: restore duration, artifact used, every
   manual step that was not in the runbook (each one is a doc bug to fix).

### Drill D-2: Mac-pull restore (once, then annually)
Same as D-1 but restoring from the Mac's `~/.localbackups/zenithgrid/`
`-Fd` artifact via `pg_restore`, proving the off-host chain end-to-end —
including physically getting the artifact from the Mac to the drill host.
This is the only drill that tests gap G-2.

### Drill D-3: Bare-clone setup dry run (once per release cycle, cheap)
On a scratch box/VM: clone the repo at the current tag, run setup's
recovery mode against a COPY of a backup, and confirm it reaches the
login page with zero undocumented steps. This is the acceptance test for
the G-3 fix itself — if a human has to improvise, the setup script is
not done.

### Cadence & ownership
- D-1 quarterly (calendar reminder; ~1 hour, mostly unattended restore time).
- D-2 annually, and whenever the Mac-pull script changes.
- D-3 as the release gate for any setup/recovery-mode change.
- A drill that fails is a HIGH finding in the security committee's list
  until fixed — same standing as a failed backup, because it is one.

---

## Appendix — evidence index
- Prod .env key names/lengths: fedora `~/ZenithGrid/backend/.env` (49 keys),
  `.env.banmonitor` (11 keys), via awk name/length extraction only.
- Fernet/JWT behavior: `backend/app/config.py` (encryption_key, JWT
  production validator), `setup.py` generate_env_file (generates both,
  preserves on rerun, never prompts for import).
- Backup chains: `docs/DB_BACKUPS.md` (Mac pull live; S3 retired
  2026-11-28), host timers `db-backup.timer` / `host-dr-backup.timer`,
  DR tree + README at `/mnt/storage/host-backups/fedora-hades-canyon/`
  (zenithgrid.sql.zst = plain SQL dump, PG 16.16, verified by header read).
- Tunnel: `~/.config/systemd/user/cloudflared.service` —
  `cloudflared tunnel --no-autoupdate run --token ${TUNNEL_TOKEN}`,
  EnvironmentFile `~/.config/cloudflared/tunnel.env` (remotely-managed).
- Host-switch invariants: `docs/PRODUCTION_HOST_SWITCH.md` (never two
  traders; snapshot only with app disabled; PG 16 @ 127.0.0.1:5433,
  role `zenithgrid_app`, per-host password).

---

## Louis's correction to G-1 (Dec 17, 2026, voice) — design intent, read before citing G-1
The key placement is INTENTIONAL redundancy, designed with the CLI agent: keys live
on the host AND on the backup drive. /mnt/storage is a physically separate drive
(sdb1, 13T) from the root disk (sda3). Lose the root disk/host OS → the backup drive
carries everything, keys included. Lose the backup drive → the host still runs and
mints a new backup drive. G-1 as written overstates the flaw: it holds only for a
whole-machine/whole-location loss (fire, theft of the box), which is the smaller
residual risk, partially mitigated by the Mac-pull copy (G-2). Synthesis must use
this framing, not the CRITICAL label.
