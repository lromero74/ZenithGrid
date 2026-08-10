# PRP: Executable Binary Distribution & Centralized Licensing

**Status:** In progress — see "Implementation Status" below for what's actually built vs. still planned.
**Date:** 2026-07-01 (drafted), updated 2026-07-02
**Feature:** Packaging ZenithGrid into a single compiled, protected executable binary and restricting execution via a centralized cryptographic licensing verification system.

---

## Implementation Status (2026-07-02)

This PRP was drafted before any implementation. Two slices have been built
since; both corrected assumptions the original draft made. Read this section
before the rest of the document — several details below (marked ⚠️) are now
known to be wrong or superseded.

### Slice 1 — shipped as v3.21.0
Proved the backend + embedded frontend compile into a single working Nuitka
binary, with no licensing yet (matches this PRP's own Rollback Plan: binary
compilation is purely additive). Delivered:
- `backend/app/utils/resource_paths.py` — frozen-aware path resolution,
  replacing 9 duplicated `Path(__file__)...` call sites.
- `deployment/build-binary.sh` — compiles + self-verifies (actually launches
  the binary and checks real SPA content, not just process-alive).
- `deployment/README-binary-build.md` — build findings.

**Corrections to Section 3 below**, found empirically, not by reading docs:
- ⚠️ **`sys.frozen` is not set by Nuitka.** The code sample in Section 3
  checks `hasattr(sys, "frozen")` — this is a PyInstaller convention and does
  not fire under Nuitka (confirmed on Nuitka 4.1.3). The correct check is
  `"__compiled__" in globals()`, which Nuitka injects into every module it
  compiles (not just `__main__`) — confirmed this propagates correctly into
  imported modules too, not just the entry script.
- ⚠️ **There are two different "frozen" directories, not one.** The original
  sample assumes `os.path.dirname(sys.executable)` is where bundled assets
  live. In practice: `__compiled__.containing_dir` is the *stable* directory
  containing the original binary file (same every launch — correct for
  persistent caches), but `Path(sys.executable).parent` is a *fresh temp
  extraction directory* created per-launch and gone on exit — and that's
  where `--include-data-dir`/`--include-data-file` bundled assets (like the
  embedded frontend) actually land. Conflating the two was a real bug caught
  during Slice 1: the compiled binary silently fell back to a dev-mode JSON
  response instead of serving the SPA, while `/api/health` still reported
  healthy — only caught because the build script's verification step checks
  actual SPA *content*, not just HTTP status.
- Confirmed empirically (not assumed): the full heavy dependency set
  (pandas, numpy, web3, eth_account, coinbase-advanced-py,
  anthropic/google-generativeai/openai SDKs, SQLAlchemy, asyncpg,
  aiosqlite, redis) compiles cleanly under Nuitka + Python 3.12 with just
  `--enable-plugin=numpy`. No dependency needed special-casing beyond that.
- Python 3.14 (this repo's ambient version) was NOT used for the build —
  Nuitka's 3.14 support is unverified. Python 3.12 was used instead
  (confirmed working) via a dedicated `deployment/.nuitka-build-venv/`,
  kept separate from the app's normal `backend/venv/` runtime environment.

### Slice 2 — shipped as v3.22.0
Makes the compiled binary actually installable end-to-end on a fresh
machine: Redis, database bootstrap, `.env` secrets, and an admin user. See
**"Design Decision: Reuse the Existing Installer"** below — this slice did
*not* build new Redis-bundling or setup-wizard infrastructure; it adapted
the installer that already exists (`setup.py --gui` /
`installer/web_server.py`) to work against a compiled binary instead of a
source checkout. Delivered:
- `backend/app/services/admin_bootstrap.py` — single shared admin-user
  creation, replacing setup.py's SQLite-only raw-SQL implementation (which
  silently created users in the wrong database on Postgres installs).
- `zenithgrid --init-db` / `zenithgrid --create-admin` one-shot CLI modes
  on the app binary — reuses the real `init_db()`/`admin_bootstrap`
  functions instead of setup.py's separate venv-subprocess duplicates.
- `installer/web_server.py` binary-mode detection and API-level routing
  (`/api/configure`, `/api/admin`, `/api/install-services`, `/api/finish`).
- `deployment/build-installer-binary.sh` — compiles the installer into its
  own binary (`zenithgrid-installer`).
- Verified with a genuine fresh-environment end-to-end run (empty
  directory, no `.env`/`trading.db`, driven via the installer's own API):
  installer → Redis check → `.env` + DB schema (73 tables) → admin user
  created → app binary starts → login with the installer-created
  credentials succeeds.
- ⚠️ **`zenithgrid` switched from `--onefile` to `--standalone`** (a
  directory, not a single file) after discovering `--onefile` silently
  drops extra CLI args for this app's specific dependency graph, breaking
  `--init-db`/`--create-admin` outright while normal serving looked fine.
  See `deployment/README-binary-build.md` for the full story — this wasn't
  reproducible in any smaller isolated test, only in the real ~5000-file
  compile, so the exact mechanism is unconfirmed. `zenithgrid-installer`
  (stdlib-only) is unaffected and stays `--onefile`.
- **Browser wizard UI gap — closed in v3.22.1**: `installer/index.html` now
  reads the `binary_mode` flag `/api/check` already returned and skips the
  Python/npm/pip/frontend-build steps entirely in that mode (Welcome and
  Dependencies auto-advance since only Homebrew+Redis matter). Verified
  with an actual browser driving the full wizard end to end — not just API
  calls — against a genuinely fresh distribution: Database → Settings →
  Admin → Done, then confirmed the DB and admin user it created on disk.
- **Startup-service installation gap — closed in v3.22.2**:
  `setup.create_launchd_plist_binary()`/`install_launchd_services_binary()`
  (macOS) and `create_systemd_service_binary()`/
  `install_systemd_services_binary()` (Linux) generate a service that
  points directly at the `zenithgrid` executable — no venv/uvicorn/npm
  references, since one process serves both API and embedded frontend in
  binary mode. `/api/install-services` now installs+loads the LaunchAgent
  automatically on macOS (matches the git-clone path, since per-user
  LaunchAgents don't need `sudo`); on Linux it creates the unit file and
  gives exact manual install commands, also matching the git-clone path's
  existing "don't auto-run `sudo`" behavior. See
  `deployment/README-binary-build.md`.

### Slice 3 — hardware fingerprinting only, shipped as v3.24.0
First piece of Phase 2 (see below): `backend/app/licensing.py`'s
`get_hardware_fingerprint()` — a stable, cross-platform per-machine
identifier (macOS: `system_profiler`'s Hardware UUID; Linux:
`/etc/machine-id` falling back to `/sys/class/dmi/id/product_uuid`;
Windows: `wmic csproduct get uuid`). Raises `HardwareFingerprintError`
rather than returning an empty value on failure — fail fast, since a
license bound to an empty fingerprint would silently accept any machine.
Exposed as `zenithgrid --fingerprint` (prints and exits), mirroring the
existing `--init-db`/`--create-admin` one-shot CLI modes. Verified for
real against the dev machine (not just mocked): returns a real, stable
UUID.

**Deliberately not built in this slice** (needs the license server first,
Phase 3, which doesn't exist): signature verification, the license
validator, the 7-day offline grace period, the background polling loop,
and the safety-shutdown-on-revocation trigger — all of Phase 2 items 2-3
below remain design only. `--fingerprint` right now is a standalone
diagnostic a user could read off and send in support/activation requests
manually; it isn't wired into any enforcement yet.

### Slice 4 — license activation core (Phase 3 first slice), code-complete but not yet deployed
Both sides of a real activate/verify flow, hybrid billing model (Stripe
subscriptions + manually-issued keys), one device per license. Crypto:
ES256 (ECDSA P-256) — zero new dependencies on either side (RTS already
had `jsonwebtoken`, ZenithGrid already had `python-jose[cryptography]` for
its own app JWTs). Cross-language interop verified directly: a token
signed by Node's `jsonwebtoken` was decoded and signature-verified by
`python-jose` with a real generated test keypair, including confirming a
tampered token is correctly rejected.

**RTS side** (`romero-tech-solutions` repo — code written, reviewed, and
source-lint tested; **migrations not yet run, nothing deployed**, because
RTS's production stack runs in a distrobox container on `fedora.local`,
which wasn't reachable from the network this work was done on):
- `backend/migrations/20260703_zenithgrid_licensing.sql` — `zenithgrid_licenses`
  + `zenithgrid_license_activations` tables. A partial unique index
  (`WHERE deactivated_at IS NULL`) enforces one-device-per-license at the
  DB level, not just in application code.
- `backend/migrations/20260703_zenithgrid_licensing_permissions.js` — seeds
  `manage.zenithgrid_licenses.enable`, granted to admin + executive.
- `backend/routes/zenithgridLicensing.js` — public `/activate` and
  `/heartbeat`, modeled directly on the existing `routes/agents.js`
  `/trial/heartbeat` pattern (structured `code` fields on every error:
  `LICENSE_NOT_FOUND`, `LICENSE_EXPIRED`, `LICENSE_REVOKED`,
  `LICENSE_SUSPENDED`, `FINGERPRINT_MISMATCH`, `NOT_ACTIVATED`,
  `MISSING_FIELDS`). Deactivating a previous device and activating the new
  one happens inside `transaction()` to satisfy the partial unique index
  atomically. Mounted at `/api/public/zenithgrid`.
- `backend/routes/admin/zenithgridLicenses.js` — list/issue-manual/
  revoke-or-suspend, gated by `requirePermission('manage.zenithgrid_licenses.enable')`.
  Mounted at `/api/admin/zenithgrid-licenses`. Issues manual keys only
  (`ZG-XXXX-XXXX-XXXX-XXXX` format) — Stripe-sourced licenses are created
  by webhook sync, a later slice.
- No admin frontend page yet — deliberately deferred until the Stripe path
  exists too, so it can reflect both source types at once.
- Source-lint tests (`zenithgridLicensing.test.js`,
  `admin/zenithgridLicenses.test.js`) matching this repo's established
  regex-over-source-text convention (see `securityActions.test.js`) — pins
  the structured error codes, the transaction-based activation swap, and
  the permission gate. Full RTS suite (191 tests) passes with these added.

**ZenithGrid side** (this repo — shipped):
- `backend/app/licensing.py` gained `activate_license()`,
  `verify_license_locally()`, `_post_to_rts()`, `_verify_token()`, and
  typed errors (`LicenseActivationError`, `LicenseNotActivatedError`,
  `LicenseInvalidError`). The activated token is cached at
  `backend/license_cache.json` (gitignored, host-local — mirrors `.env`,
  no DB migration needed for something inherently tied to one machine).
  `activate_license()` verifies the returned token's signature *before*
  persisting it — defense in depth against a compromised or misconfigured
  server response.
- `ZENITHGRID_LICENSE_PUBLIC_KEY` is a **placeholder constant** in
  `licensing.py` — mirrors the `DEFAULT_JWT_SECRET` hardcoded-module-
  constant pattern in `app/config.py`. It must be replaced with RTS's real
  generated public key before this can work against production; until
  then every real activation attempt will fail token verification (safe
  failure mode, not silent acceptance).
- New CLI mode `zenithgrid --activate-license=<key>`, mirroring
  `--fingerprint`/`--create-admin`'s pattern.
- **Real bug found and fixed during manual verification**: calling
  `--activate-license` against a domain that resolved but didn't answer
  with valid JSON (expected right now, since the real endpoint isn't
  deployed) crashed with an unhandled `JSONDecodeError` instead of a clean
  error — `httpx`'s `HTTPError` doesn't cover a non-JSON response body.
  Fixed with a dedicated `try`/`except ValueError` around
  `response.json()`; a regression test (`test_raises_activation_error_on_non_json_response`)
  pins it. This was caught by actually running the CLI against a real
  network call, not by mocks alone.

**Explicitly deferred**: Stripe subscription checkout + webhook sync
(RTS's current Stripe webhook handler only handles one-time
`payment_intent.*` events, not recurring `customer.subscription.*` —
that's new work, not an extra `case`), the ZenithGrid-side background
enforcement loop (periodic re-verify, 7-day offline grace period, safety
shutdown of trading loops — needs research into how `prop_guard_router`/
PropGuard's existing safety-shutdown mechanism works, to hook into it
correctly), the RTS admin frontend page, rate limiting on the public
endpoints (should mirror whatever `agents.js`'s public endpoints use once
this becomes real internet-facing enforcement).

### Not yet started
The license validator's remaining pieces (Phase 2 items 2-3: background
polling loop, 7-day offline grace period, safety shutdown), Stripe
billing integration, the RTS admin frontend page, cross-platform CI
matrix (Windows/Linux untested — Nuitka requires compiling natively on
each target OS), code signing/notarization, the system tray helper,
SaaS↔local data migration, OS-native credential storage, automated binary
updates, telemetry.

---

## Design Decision: Reuse the Existing Installer (added in Slice 2)

The original draft below doesn't address how a fresh machine gets from
"downloaded the binary" to "app is running with a database, Redis, and an
admin account" — Section 9 (Database Portability) and Section 6 (Deployment
Scenarios) gesture at "configured automatically on first run" without
specifying how.

**Finding:** ZenithGrid already has a full GUI installer
(`setup.py --gui`, served by `installer/web_server.py`) used for git-clone
installs today. It already does everything Section 9/6 imply is needed:
Homebrew/Redis install+start (`setup.py`'s `ensure_redis_available()`),
database choice (SQLite/Postgres), schema init + seeding, `.env` secret
generation (`JWT_SECRET_KEY`/`ENCRYPTION_KEY` via `secrets.token_urlsafe`/
`os.urandom`), admin user creation, and launchd/systemd service
installation. It's also stdlib-only and independently Nuitka-compilable.

**Decision:** Slice 2 compiles this installer into its own small binary
(`zenithgrid-installer`, distributed alongside `zenithgrid`) and adapts its
existing wizard to detect "binary mode" (skip the now-irrelevant pip/npm
install steps; route database-init and admin-creation through new CLI modes
on the `zenithgrid` binary itself — `zenithgrid --init-db` /
`zenithgrid --create-admin` — instead of shelling out to a venv Python that
won't exist in a binary distribution).

**Why not bundle a Redis binary instead?** A literal reading of "distribute
a fully working binary" might suggest vendoring `redis-server` alongside the
app. Rejected for now: the existing installer already solves "get Redis
running" via the OS package manager (`brew install redis` on macOS,
already implemented and working), which is simpler, keeps Redis
independently updatable/patchable by the OS, and avoids the licensing/
portability questions of vendoring a third-party server binary. Revisit if
distributing to environments without Homebrew (e.g. a bare Windows install)
becomes a requirement — that's explicitly out of scope for Slice 2 (macOS
only, matching Slice 1).

## Product Scope Decision: Single-User, No Social/Multiplayer Features (2026-07-03, implemented v3.23.0)

The binary distribution is explicitly **single-user** — one person running
their own local trading bot. This is a different product from the standard
multi-user SaaS/self-hosted deployment (testbot/Lightsail), which has
account sharing, friends, chat, and multiplayer games as real features for
that multi-tenant use case. The binary is **not** meant to let a user stand
up their own multi-user service — it's meant to let one person trade.

**Mechanism: a runtime config flag, not a build-time exclusion.** A single
`settings.single_user_mode` boolean (`app/config.py`), false by default.
`app/main.py` declares `MULTI_USER_ONLY_ROUTERS` — a manifest of
`(router, name)` pairs — and `register_multi_user_only_routers(app,
single_user_mode)` skips mounting every router in it when the flag is
true, instead of scattering `if not settings.single_user_mode:` checks
across the file. Excluded: `account_sharing_router`, `friends_router` (+
its `search_router`), `game_history_router`, `tournament_router`,
`sessions_router`, `chat_router`. A snapshot test
(`test_main_single_user_mode.py::test_module_level_include_router_calls_match_snapshot`)
pins every *other* module-level `app.include_router()` call in `main.py` —
adding a new router (multi-user-only or not) fails this test until it's
consciously categorized, which is what makes this "automatic for a build
script" instead of a manual checklist that silently drifts.

**The installer sets the flag, not the user.** `installer/web_server.py`'s
`/api/configure` adds `single_user_mode: True` to the config passed to
`setup.generate_env_file()` whenever it detects a binary distribution
(`_zenithgrid_binary_path() is not None`) — no manual tagging step at
package time, no separate binary-mode build. The standard multi-user
deployment (git-clone install, testbot/Lightsail) never sets it, so
`SINGLE_USER_MODE=false` there by default.

**Frontend**: `/api/health` now also returns `single_user_mode` (already a
public, unauthenticated endpoint returning deployment facts like
`process_role`). A new `SystemConfigContext`/`SystemConfigProvider`
(mirroring the existing `BrandContext` pattern — fetch once on mount,
default to the safe value until loaded) exposes `singleUserMode` via
`useSystemConfig()`. `App.tsx` conditionally renders the Games/Chat/Social
nav links and their `<Route>` entries based on it — game/chat/friends
frontend code itself (`pages/games/`, `pages/Chat.tsx`, `pages/Social.tsx`)
was **not** deleted or excluded from the build, only made unreachable via
nav + routing, since the corresponding backend routers already 404 in
single-user mode and a build-time frontend split wasn't judged worth the
complexity for this slice.

---

## Context & Goal

### The Problem
Currently, ZenithGrid is run by pulling the source code from a repository. If we want to sell ZenithGrid to self-hosted users (e.g., under a commercial license as described in `COMMERCIALIZATION.md`), distributing the raw Python (`.py`) and TypeScript (`.ts`/`.tsx`) files exposes all intellectual property (IP), including trading algorithms, database structures, and strategy formulas. It also makes it trivial for users to run the software on unlimited machines or share it without paying.

### Goal / Definition of Done
1. **Compilation Pipeline:** Produce a single standalone executable binary (`zenithgrid` for Linux/macOS, `zenithgrid.exe` for Windows) that does not reveal Python or TypeScript source code.
2. **Embedded Frontend:** The React/TypeScript frontend is minified/bundled and embedded directly within the Python binary, served transparently by FastAPI at runtime.
3. **Cryptographic Node-Locked Licensing:** The executable requires a signed cryptographic license key to run. The binary verifies the signature locally using an embedded public key and checks the license status online with a centralized server.
4. **Node-Locking:** Lock the license to a specific machine configuration using a hardware fingerprint (CPU hash + primary MAC address + motherboard UUID) to prevent sharing one key across multiple servers.
5. **Graceful Fail-Stop:** If the license is invalid, expired, or deactivated, the binary stops the trading loops (safely pausing bots) and redirects the UI to a block screen.

---

## Key Design Decisions

### 1. Code Protection: Nuitka vs. PyInstaller
- **Nuitka (Selected):** Translates Python code into C++ source code and compiles it into a native machine code binary using a compiler (GCC/Clang/MSVC). Extremely difficult to reverse engineer.
- **PyInstaller:** Simply packages the Python interpreter and source files (compiled to `.pyc` bytecode) into a zip archive. Decompilers (like `uncompyle6` or `pycdc`) can extract the original source code in seconds.
- **Decision:** Use Nuitka with `--standalone`, `--onefile`, `--strip`, and `--lto=yes` flags for maximum optimization and IP protection.
  - ⚠️ Slice 1 used `--onefile` + `--enable-plugin=numpy` only (no `--standalone`/`--strip`/`--lto` yet) — those flags are untested; add and verify individually before assuming they work with this dependency set.

### 2. Licensing Cryptography: Asymmetric Key Signing
To prevent users from writing a simple mock local license server or bypassing validation:
- **Private Key (Server):** Stored securely on our licensing server. Signs a license token (a JWT or custom JSON payload containing `license_id`, `plan`, `expires_at`, `hardware_fingerprint`).
- **Public Key (Client):** Embedded directly as a hardcoded string in the compiled Python binary (`backend/app/licensing.py`). The client uses this public key to verify that the license token has not been tampered with.
- **Offline Grace Period:** The binary will run offline using local cryptographic validation for up to 7 days if it cannot reach the licensing server, preventing network blips from halting trading.

*(Not started — Phase 2/3 below.)*

### 3. Static Asset Resolution in Binary

⚠️ **This code sample is wrong — see "Implementation Status" above.**
`sys.frozen` is not set by Nuitka, and `os.path.dirname(sys.executable)`
points at a temp extraction dir, not necessarily where you'd expect. The
actual working implementation is `backend/app/utils/resource_paths.py`
(shipped in Slice 1) — see that file for the real logic, including the
containing_dir-vs-extraction_dir distinction. Original (incorrect) sample
kept below for historical reference only:

```python
import os
import sys

def get_frontend_dist_path() -> str:
    # If running inside a compiled Nuitka binary
    if hasattr(sys, "frozen") or "nuitka" in sys.modules:
        # Nuitka extracts resources or serves them relative to the executable path
        base_dir = os.path.dirname(sys.executable)
        return os.path.join(base_dir, "frontend/dist")
    # Development mode
    return os.path.abspath("../frontend/dist")
```

### 4. Cross-Platform Compilation Strategy (Windows, macOS, Linux)
Nuitka compiles Python to native C++ and calls the host OS's compiler (MSVC on Windows, Clang on macOS, GCC on Linux). This means cross-compiling (e.g. building a Windows binary from Linux) is not supported natively.
- **CI/CD Build Matrix (GitHub Actions):** To compile binaries for all three platforms, we will use a GitHub Actions workflow with a runner matrix (`ubuntu-latest`, `windows-latest`, `macos-latest`).
- **macOS Notarization & Code Signing:** Distributing macOS executables requires signing them with an Apple Developer ID certificate and notarizing them with Apple's notary service. Without this, macOS Gatekeeper will block the user from launching the bot.
- **Windows Signing:** Windows binaries should be signed with an Authenticode certificate to avoid Windows SmartScreen warnings on startup.

*(Not started — no `.github/workflows/` exists in this repo yet. Slices 1-2 are macOS-only, built locally.)*

### 5. OS-Specific Licensing/Fingerprinting & Dependencies
Some libraries or system APIs behave differently across systems:
- **Hardware Fingerprint:** The hardware fingerprint generation in `backend/app/licensing.py` must support:
  - **Linux:** Retrieve machine ID from `/etc/machine-id` or motherboard UUID from `/sys/class/dmi/id/product_uuid`.
  - **macOS:** Retrieve hardware UUID using `system_profiler SPHardwareDataType`.
  - **Windows:** Retrieve motherboard UUID via WMI `wmic csproduct get uuid`.
- **System Services (Optional):** If users want to run ZenithGrid as a daemon:
  - **Linux:** Systemd unit configurations.
  - **macOS:** Launchd `.plist` service configurations.
  - **Windows:** Windows Service wrappers (e.g. `winsw` or Python `win32service`).

*(Not started.)*

### 6. Deployment Scenarios: Local vs. VPS/Cloud Environments
The application must run reliably in two distinct execution environments:
- **Local Desktop Installs:**
  - **Network & Access:** Bounds to `127.0.0.1` by default. Accessible only to the local machine.
  - **Connectivity Resilience:** Local machines frequently sleep, hibernate, or lose Wi-Fi. The licensing layer must rely on local cryptographic signature checks with a 7-day grace period, ensuring that active bots do not halt trading loops during transient connection drops or computer sleep.
- **VPS/Cloud Server Installs:**
  - **Network & Access:** Bound to `0.0.0.0` or reverse-proxied (e.g., via Nginx, Traefik) to allow remote access over HTTPS.
  - **Fingerprint Stability:** Cloud VMs (AWS, DigitalOcean, Hetzner) are virtualized. VM migration to new hypervisors or VM resizing can change MAC addresses or virtual CPU signatures, potentially invalidating the hardware fingerprint.
  - **Stabilization Guard:** On Linux/VPS, we will prioritize immutable UUIDs (`/sys/class/dmi/id/product_uuid`) rather than network MAC addresses, and combine it with a persisted installation-specific UUID stored in the database. This ensures reboots, resizing, or host migrations do not trigger false license locks.

### 7. UI Integration & Environment-Based Action Links
To commercialize the project, the ZenithGrid login page and main header context menu will display context-aware action links depending on where the app is running:
- **Case A: Deployed on SaaS Host (`bigtruckincrypto.com`)**
  - **Intent:** Public prospects visiting the site should be directed to purchase a self-hosted instance.
  - **UI Changes:** 
    * *Login Page:* Add a prominent button/link: **"Buy & Run Locally"** or **"Get ZenithGrid Standalone"**.
    * *App Header:* Render a link: **"Buy Personal License"**.
  - **Link Destination:** Romero Tech Solutions Store page (`https://romerotechsolutions.com/store/zenithgrid`)- **Case B: Running on Self-Hosted Copies (Local PC / VPS)**
  - **Intent:** Self-hosted clients who already own the software should be directed to manage their subscription.
  - **UI Changes:**
    * *Login Page:* Do not show the buy link; instead show a minimal info line for license status.
    * *App Header:* Show a link: **"Manage Subscription"** or **"Upgrade/Downgrade/Cancel Subscription"**.
  - **Link Destination:** Romero Tech Solutions Customer Portal login (`https://romerotechsolutions.com/clogin`).
- **Case C: Uptime Warning & VPS Recommendation (Local Desktop Environments)**
  - **Intent:** Educate clients running standalone binaries on personal machines (laptops/desktops) that continuous uptime is essential and suggest migrating to a VPS.
  - **UI Changes:**
    * If the system detects it is running on a personal desktop OS (Windows/macOS or `localhost`/`127.0.0.1` binding) and not a dedicated server, render a warning banner at the top of the main Dashboard.
    * **Wording:**
      > ⚠️ **Running on a Personal Computer?**
      > ZenithGrid must run continuously (24/7) to ensure consistent trading results. If your laptop/desktop goes to sleep, closes, or loses internet connection, active bots **cannot execute safety orders, adjust grid levels, or manage open positions**, which may lead to significant trading losses.
      > **Recommended Solution:** Deploy ZenithGrid to a Virtual Private Server (VPS) for guaranteed uptime and execution safety. [Read the VPS Setup Guide].

**Implementation Strategy:**
To avoid fragile client-side domain matching, this behavior will be controlled by backend configuration:
1. `backend/app/config.py` will expose `is_public_saas: bool` and `licensing_store_url: str` env configurations.
2. The UI will retrieve these settings via a public `/api/config` GET endpoint during startup.
3. The React components (login page and layout header) will dynamically show the corresponding button styles and destinations based on these flags.
4. The frontend will inspect `window.location.hostname` and browser/OS information to dynamically determine whether to render the Local Desktop Uptime warning.

*(Not started.)*

### 8. Bidirectional Secure Data Migration (SaaS ↔ Local/VPS)
To allow seamless transitions between our hosted SaaS and a client's local/VPS instance, the application must support a secure import/export utility. This utility must handle sensitive API keys safely and strictly prevent "split-brain" execution (running the same trading loops in two environments simultaneously).

#### A. Split-Brain Prevention Protocol
*   **The Risk:** If a user migrates their active bots to a VPS but the SaaS copy keeps running, both instances will attempt to place orders, manage positions, and handle grids on the same exchange account. This results in double-trading and severe capital risk.
*   **Safety Lock Rules:**
    1. **User-Scoped Deactivation on Export:** When an export payload is generated, the exporting server automatically sets all active bots belonging to the exporting user's `account_id`s to a `paused` state and records a migration lock (`migration_lock = true` on the user's record). This lock is strictly scoped to the individual user and has zero impact on other tenants or system-wide operations.
    2. **Default Inactive Status on Import:** When the migration file is imported into the new target instance, all bots, schedules, and goals must default to a `paused` or `disabled` state. The user must manually review and click "Activate" on the new instance to confirm execution.
    3. **Lock Overwrites:** When importing back to the SaaS, the import endpoint will overwrite the state for that specific user and reset their migration lock, but keep the local copy locked to ensure only one environment is active for that user.

#### B. Cryptographic Security for Credentials In-Transit
*   **The Risk:** Exporting exchange API keys and secrets in plain text inside a JSON file is a major security vulnerability.
*   **Encryption Protocol:**
    1. **Export Re-encryption:** The backend decrypts the exchange keys from the database using its internal Master Key (defined in `.env`), prompts the user to input a custom **Migration Passphrase**, and encrypts the entire export payload (JSON containing positions, schedules, and credentials) using AES-256-GCM derived from the user's passphrase (via PBKDF2/scrypt).
    2. **Transit:** The user downloads the encrypted file (e.g., `zenithgrid-migration.enc`).
    3. **Import Re-encryption:** The target backend accepts the `.enc` file and the user's passphrase, decrypts the payload, validates its integrity, re-encrypts the credentials using the *target machine's* local Master Key, and writes them to the database.

#### C. Cross-Account Isolation Safeguards
*   **The Risk:** When importing data back into the SaaS server, a user must not be able to hijack database records belonging to another user.
*   **Enforcement:**
    *   The import API on the SaaS server must strictly map and sanitize all imported IDs. It will strip any uploaded `user_id` or `account_id` and replace them with the authenticated user's active session IDs (in line with the Multi-Tenancy hard rules).

*(Not started.)*

### 9. Database Portability (PostgreSQL ↔ SQLite)
The SaaS version of ZenithGrid runs on a centralized PostgreSQL cluster. However, forcing self-hosted or local desktop users to install and manage a PostgreSQL server is a significant friction point.
*   **The Strategy:** Standalone local binaries will run on **SQLite** by default (configured automatically on first run), while VPS and SaaS installs will continue to support PostgreSQL.
*   **Schema & Migration Parity:** The migration export/import engine must abstract SQL dialects (using SQLAlchemy's schema metadata). During export, all DB tables are parsed into standardized, dialect-agnostic JSON structures. During import, the target engine maps these JSON objects back into the target database (whether mapping Postgres → SQLite or SQLite → Postgres) and runs necessary schema check validations.

⚠️ The "configured automatically on first run" part of this is what Slice 2
actually implements — see "Design Decision: Reuse the Existing Installer"
above. The installer's existing SQLite/Postgres choice + `Base.metadata.create_all()`
schema init (`setup.py`'s `initialize_database()`) already does this; Slice 2
just makes it reachable from a binary distribution (`zenithgrid --init-db`
reuses `backend/app/database.py`'s `init_db()` directly instead of
setup.py's separate venv-subprocess duplicate).

### 10. OS-Native Credential Storage (Keyrings & Vaults)
On the SaaS server, exchange API keys are encrypted with an application master key defined in `.env`. In a self-hosted desktop or local VM environment, relying solely on a plain-text `.env` master key is vulnerable to local file extraction.
*   **The Strategy:** Standalone binaries will integrate with OS-native credential managers to store the Master Key or the credentials themselves securely:
    *   **macOS:** macOS Keychain Services (via the Python `keyring` library).
    *   **Windows:** Windows Credential Manager / DPAPI.
    *   **Linux:** Secret Service API (dbus-based keyrings) or a secure local environment prompt.
*   If no OS keyring is available (e.g. headless Linux VPS), the system fallback requires the user to input a startup passphrase or uses a securely locked environment file with strict `chmod 600` permissions.

*(Not started — Slice 2's `.env` generation still uses the existing plain-file approach, matching today's git-clone install behavior. Revisit once binary distribution is closer to real customers.)*

### 11. Automated Binary Updates & Update Verification
Because trading APIs and exchange integrations drift frequently, keeping standalone binaries up to date is critical.
*   **The Strategy:** Introduce a secure self-update loop:
    1. **Update Check:** Every 12 hours, the background license check retrieves the latest stable version and download URL from `api.romerotechsolutions.com`.
    2. **User Notification:** If a new update is available, a non-intrusive banner is rendered in the UI with a detailed changelog.
    3. **Verified Self-Update:** When the user clicks "Update", the binary downloads the package, verifies its SHA-256 hash against a signature signed by the Romero Tech Solutions private key (preventing man-in-the-middle binary injections), performs a self-replacement of the running executable, and restarts the backend process automatically.

*(Not started.)*

### 12. Anonymized Diagnostic Telemetry (Opt-in)
Debugging client-side crashes or connectivity issues on self-hosted machines is exceptionally difficult without access to logs.
*   **The Strategy:** Implement a lightweight, opt-in telemetry agent. If the user consents, the application will send crash logs, system exceptions, and API execution latency reports to `api.romerotechsolutions.com/api/public/telemetry`.
*   **Privacy Guard:** The client-side logging pipeline will run a regex scrubber to strip any API keys, secret tokens, trade asset amounts, specific prices, or personal account identifiers from the log payload before sending it to our servers.

*(Not started.)*

### 13. Native Desktop System Tray / Taskbar Integration
Similar to the `rts-monitoring-agent`, local desktop installations of ZenithGrid will display a native taskbar icon (System Tray on Windows, Status Menu/MenuBar on macOS, AppIndicator on Linux). This provides a user-friendly way to manage the background service without using terminal commands.
*   **The Strategy:** Package a helper script using the Python **`pystray`** and **`PIL`** (Pillow) libraries, compiled as a windowless background daemon alongside the main trading engine.
*   **Tray Menu Actions:**
    *   **Open ZenithGrid:** Launches the host's default web browser and opens the local app dashboard (`http://localhost:8100`).
    *   **Start / Stop Trading Engine:** Starts or stops the background FastAPI service.
    *   **Restart Service:** Gracefully restarts the FastAPI server process (useful for configuration updates).
    *   **Check for Updates:** Instantly queries the RTS updates API, checking for newer binary releases and triggering the update process if found.
    *   **Manage Subscription:** Opens the Romero Tech Solutions customer portal (`https://romerotechsolutions.com/clogin`) for upgrades, downgrades, or billing management.
    *   **Open Service Request / Support:** Opens a support form in the local UI (or directly launches the RTS customer helpdesk page). The local helper automatically bundles the latest anonymized telemetry/diagnostic logs and securely posts them to the RTS backend (`POST /api/public/service-requests`), automatically opening a tracked support ticket on our platform.
    *   **Uninstall ZenithGrid:** Launches a script to remove the local service, configurations, database, and binaries from the system cleanly.
    *   **Exit:** Quits the taskbar helper and safely pauses the background trading bot.

*(Not started.)*

---

## Implementation Blueprint

### Phase 1: Dynamic Frontend Asset Serving — ✅ DONE (Slice 1, v3.21.0)
Actual implementation: `backend/app/utils/resource_paths.py`, not the code
sample in Section 3 above (which was wrong — see "Implementation Status").

### Phase 1.5: Installable Binary — ✅ DONE (Slice 2, v3.22.0 – v3.22.2)
Not in the original blueprint — added because Phase 1 alone produces a
binary that can't actually be installed by anyone (no Redis, no DB, no
`.env`, no startup service). See "Design Decision: Reuse the Existing
Installer" above. Fully closed as of v3.22.2 — the whole install path
(Redis, DB bootstrap, `.env` secrets, admin account, browser wizard UI,
and startup-service installation) works end to end for a compiled binary
distribution.

### Phase 2: Hardware Fingerprinting & Licensing Client — MOSTLY DONE (Slice 3 v3.24.0, Slice 4 pending version)
`backend/app/licensing.py`:
1. **Hardware Fingerprint Generator** — ✅ DONE. `get_hardware_fingerprint()`, exposed as `zenithgrid --fingerprint`. See "Implementation Status" above.
2. **License Validator** — ✅ DONE (Slice 4): `activate_license()` / `verify_license_locally()`, ES256 signature verification via `python-jose`, `--activate-license=<key>` CLI mode. Requires the real `ZENITHGRID_LICENSE_PUBLIC_KEY` to be generated and swapped in for the placeholder before it works against production — see "Implementation Status" above.
3. **Background Validation Loop** — NOT STARTED. Periodic re-verify, 7-day offline grace period, safety-shutdown-on-revocation trigger for the trading loops. Needs research into `prop_guard_router`/PropGuard's existing safety-shutdown mechanism before implementation, so this doesn't invent a second kill-switch.

### Phase 3: Centralized License Verification (Integrated into Romero Tech Solutions) — FIRST SLICE DONE, NOT YET DEPLOYED (Slice 4)
Integrated into the existing `romero-tech-solutions` (RTS) portal (Node.js/Express + PostgreSQL) rather than a separate licensing server, as originally planned. See "Implementation Status" above for what's actually built — the design below is superseded in a few ways worth calling out:
- **Schema is simpler than originally sketched**: two tables
  (`zenithgrid_licenses`, `zenithgrid_license_activations`), not a
  generalized `rts.software_products` catalog — YAGNI, there's only one
  product today. `zenithgrid_licenses.source` (`'stripe'` | `'manual'`)
  captures the hybrid billing model instead.
- **Endpoints match what was built**: `POST /api/public/zenithgrid/activate`
  and `POST /api/public/zenithgrid/heartbeat` (not `/verify` — heartbeat
  doubles as re-verification, refreshing the short-lived token on every
  check-in), `GET`/`POST`/`PATCH /api/admin/zenithgrid-licenses`.
- **Admin frontend page** (`AdminViewRouter.tsx`-mounted) is still
  correct direction but deliberately deferred until the Stripe-driven
  path exists too.

### Phase 4: Cross-Platform Build Automation & CI/CD Pipeline — NOT STARTED
1. Create `deployment/build-binary.sh` (shell script for Linux/macOS) and `deployment/build-binary.ps1` (PowerShell script for Windows).
   - ⚠️ `deployment/build-binary.sh` already exists (Slice 1) but is macOS-only, local, no CI.
2. Configure **GitHub Actions Workflow** (`.github/workflows/build-dist.yml`):
   - Triggers on new git tags (e.g., `vX.Y.Z`).
   - Runs three concurrent jobs on a matrix: `ubuntu-latest`, `windows-latest`, `macos-latest`.
   - Setup Node.js & Python dependencies on each runner.
   - Build frontend assets (`npm run build`).
   - Run Nuitka compilation:
     - **Windows:** Compile with `--onefile --standalone --windows-dependency-walker` (using MSVC).
     - **macOS:** Compile and sign with codesign certificates.
     - **Linux:** Compile with static linking/stripping for maximum portability.
   - Upload compilation outputs to a draft GitHub Release.

---

## Files Created / Modified

### ZenithGrid Repository (`zenith-grid`)
- `docs/PRPs/executable-licensing.md` (New) — This specification.
- `backend/app/licensing.py` (New) — Client-side license verification & node-locking logic.
- `backend/app/main.py` (Modify) — Call license verification on startup, handle static asset routing redirect for licensing screens.
- `backend/tests/test_licensing.py` (New) — Tests for license verification, hardware fingerprint consistency, and signature checking.
- `deployment/build-binary.sh` (New) — Compilation orchestration script.

*(Above still applies to Phase 2/3, not yet built. What Slices 1-2 actually
touched: `backend/app/utils/resource_paths.py`, `deployment/build-binary.sh`,
`deployment/README-binary-build.md`, `backend/app/services/admin_bootstrap.py`,
CLI modes on `backend/app/main.py`, `installer/web_server.py` binary-mode
detection, `deployment/build-installer-binary.sh` — see CHANGELOG.md for the
authoritative list per version.)*

### Romero Tech Solutions Repository (`romero-tech-solutions`)
- `backend/migrations/NNN_software_licensing.sql` (New) — SQL migration for product, license, and activation tables.
- `backend/routes/public/licenses.js` (New) — Public license activation and verification API.
- `backend/routes/admin/licenses.js` (New) — Gated admin operations for managing client licenses.
- `backend/routes/admin.js` (Modify) — Mount `/licenses` route under `manage.licenses.enable` permission.
- `src/components/admin/AdminLicenses.tsx` (New) — Admin management UI.
- `src/components/admin/shared/AdminViewRouter.tsx` (Modify) — Add "Software Licenses" view component link.

*(Not started — no changes made to romero-tech-solutions yet.)*

---

## Commercial Licensing Strategy & Terms

To align with retail and institutional trading standards, we recommend a subscription-based on-premises licensing model rather than a one-time buyout. This matches leading competitors (like HaasOnline and 3Commas) while ensuring recurring revenue to support ongoing strategy maintenance and API integration updates.

### 1. Recommended Tiers & Pricing

| Tier | Price (Monthly / Annual) | Active Bots | Max Deals (Positions) | Node Locks (Machines) | Target Customer |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Base (Hobbyist)** | **$29/mo** / **$240/yr** | 3 | 10 | 1 | Retail beginner |
| **Pro (Trader)** | **$79/mo** / **$690/yr** | 10 | 50 | 2 | Professional individual |
| **Enterprise / Institutional** | **$299/mo** / **$2,490/yr** | Unlimited | Unlimited | 5 (Air-gapped optional) | Proprietary trading firms |

*Annual prepayments offer a ~25% discount, securing longer-term commitments.*

### 2. Key Competitive Advantages to Message
*   **Flat-Rate Subscriptions:** Unlike some copy-trading bots, ZenithGrid does not charge a percentage of trading volume or profit splits.
*   **Privacy-First:** Users keep their API keys encrypted on their own local machine or VPS, whereas SaaS platforms (like 3Commas) store keys in their cloud databases.
*   **High-Resiliency Execution:** Local compiled execution avoids the network latencies and cloud downtime of shared SaaS servers.

### 3. Licensing Policy & Rules
*   **Node Transfers:** Users can release and re-bind their node lock to a new machine fingerprint up to once every 30 days via the Romero Tech Solutions dashboard. This accommodates system migrations, cloud VPS rebuilds, or hardware upgrades.
*   **Billing Actions (Upgrade / Downgrade / Cancel):**
    *   *Upgrades:* Mid-cycle upgrades are applied immediately. Feature and bot limits are bumped instantly, and Stripe calculates the prorated difference for the remainder of the billing period, invoicing the customer immediately.
    *   *Downgrades:* To minimize billing confusion, plan downgrades take effect at the end of the current billing cycle. The customer keeps their current (higher) limits and features active until the next invoice date, when the lower pricing and lower limits are applied.
    *   *Cancellations:* Cancellations are scheduled for the end of the period (`cancel_at_period_end = true`). The license remains active until the end of the paid cycle, at which point it is deactivated.
*   **Fail-Safe Grace Period:** If the license server goes offline or the host has network failure, the client has a 7-day local cryptographic grace period before trading is halted, preventing costly server-side downtime from stopping active positions.
*   **Customer Security Responsibility & Exclusions of Liability:** 
    The End User License Agreement (EULA) will explicitly define the boundaries of Romero Tech Solutions' liability:
    *   **User Security Responsibility:** The user is solely responsible for configuring, maintaining, and securing their local hardware or cloud VPS environment. This includes securing their own HTTP/HTTPS access (e.g. configuring SSL/TLS certificates via Let's Encrypt and setting up a secure reverse proxy like Nginx or Caddy), keeping their operating systems fully up to date, running active antivirus/malware software, configuring host firewalls (limiting port 8100/80 access to trusted/local IPs), securing SSH access, updating system packages, and protecting physical and database-level security of secrets.
    *   **Defensible Liability Exclusions:** Romero Tech Solutions (RTS) is not liable, and explicitly disclaims all responsibility, for:
        1. **Trading & Capital Losses:** Any financial losses arising from bot execution, strategy logic decisions, trade execution latencies, order routing errors, or incorrect user configurations.
        2. **Credential Theft & Security Breaches:** Any unauthorized access to the user's host machine, configuration files, or database, leading to the compromise of exchange API credentials due to weak network security or local system exploits.
        3. **Infrastructure Failures:** Interruptions in trading loops caused by personal computer sleep states, power failures, local internet outages, VPS provider downtime, or exchange rate-limiting blocks.
        4. **API Drift & Exchange Disruption:** Unexpected errors, bot halts, or order failures caused by changes in exchange API specifications (e.g., Coinbase Advanced Trade API changes) or temporary exchange outages.

---

## Validation Gates
```bash
# 1. Verify frontend builds cleanly
cd frontend && npm run build

# 2. Test license verification logic locally (not implemented yet)
cd backend && pytest tests/test_licensing.py

# 3. Compile the standalone binary
bash deployment/build-binary.sh

# 4. Verify binary execution without python installed in clean environment
./deployment/dist-binary/zenithgrid --help
```

---

## Commercialization Check
- [x] **Protects Intellectual Property:** Core DCA sizing, soft-ceiling calculations, and signal logic are fully compiled into machine code.
- [ ] **Enforces Subscriptions:** Not started — no license server yet.
- [ ] **Zero-Trust Client:** Not started — no licensing enforcement yet, binary currently runs unrestricted.

---

## Rollback Plan
Since this feature is purely additive (a new build target and licensing layer), the existing development setup (`uvicorn` backend + `Vite` dev server) and Fedora production deployment procedure ([`docs/DEPLOYMENT.md`](../DEPLOYMENT.md)) are unaffected. If licensing or binary compilation is disabled via configuration, the application runs in self-hosted open source mode.

---

## Open Questions
1. **Should we support air-gapped operations?** (Some institutional users trade in network-isolated environments and may require perpetual offline licenses signed by us).
2. **Which hardware metrics are most stable across cloud providers (AWS, GCP, DigitalOcean)?** Virtualized systems sometimes regenerate MAC addresses or CPU IDs on reboot; we must ensure node-locking is stable.
3. **(Added Slice 2) When distributing to non-Homebrew environments** (bare Windows, minimal Linux without a package manager), how does Redis get installed? The current installer-reuse approach depends on `brew install redis` on macOS. Needs its own answer before Windows/Linux binary distribution.

---

## Quality Score
**8/10** (as originally scored; unchanged — the corrections found during implementation were about *how* to build this, not whether the overall approach is sound).
