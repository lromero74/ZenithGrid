# Production, services and restarts

## Service Management

**Production (fedora.local, since 2026-11-21):** follow [docs/DEPLOYMENT.md](../DEPLOYMENT.md). Python web/trader and Rust web (`zenithgrid-rs`, the highest deployed `rust-*` tag) run as user units under `zenithgrid.target` inside the `zenith-box` Distrobox; nginx and cloudflared run on the host. Lightsail was deleted on 2026-11-21 (cost). The `bot.sh` commands below are for local development/legacy setups, not the production deploy.

```bash
./bot.sh restart --dev --back-end     # Backend only (Python changes)
./bot.sh restart --dev --front-end    # Frontend only (Vite config/deps)
./bot.sh restart --dev --both         # Both services
./bot.sh restart --prod               # Rebuild frontend + restart all
./bot.sh restart --prod --force       # Switch modes (dev ↔ prod)
./bot.sh build                        # Rebuild frontend only (no restart)
./bot.sh status                       # Check mode and service health
./bot.sh stop                         # Stop all services (for migrations)
```

**Key rules:**
- Backend changes always need a restart (`--back-end`)
- Frontend changes in dev mode do NOT need a restart (Vite HMR handles it)
- Switching modes requires `--force`
- For a local/legacy production-mode setup, `./bot.sh restart --prod` must not be combined with `--back-end`. Do not use it to deploy production.
- **Fedora production frontend changes:** build off-host into `frontend/releases/vX.Y.Z/`, upload it, and activate with `bash deployment/activate-frontend-release.sh vX.Y.Z`. That swaps the `frontend/dist` symlink and publishes to `/var/www/zenithgrid/current`, which Fedora's nginx serves (passwordless sudo). No restart is needed. Never build into the live `dist` target.
- **Never restart unnecessarily** — it disrupts the running trading bot
- **Do NOT restart before `/shipit`** — `/shipit` always restarts as its final deploy step. Restarting mid-session to test changes and then running `/shipit` causes a double restart for no benefit.
- **Production runs on fedora.local (since 2026-11-21; Lightsail was deleted that day for cost).** Per-service user units under `zenithgrid.target` inside `zenith-box`: `zenithgrid-postgres` (PostgreSQL 16 `:5433`), `zenithgrid-redis` (Valkey `:6379`), `zenithgrid-web` (Python web `:8100`), `zenithgrid-trader` (Python trader `:8101`); nginx `:80` on the host proxies `/api` to Python with ledger-verified routes mapped to Rust `:8200` (`rust-routes.conf`) and a Python fallback; `cloudflared` is the Tunnel (no inbound ports). Rust web (`zenithgrid-rs`, rust-0.9.52) runs again (activated 2026-11-22 after a 130/130 live parity check; it was disabled at the move); check `systemctl --user`. The Rust shadow stream (`zenithgrid-stream-rs`) is running (enabled and active); `deployment/rust/activate-rust-release.sh` enables and starts it on every Rust activation, so a Rust ship starts it. It uses its own `zenith:market-stream-rs:candle` namespace, never trades, and never writes Python's keys. Use `ssh fedora.local` (Tailscale-backed). `ssh zenithgrid-prod` / `REDACTED-IP` no longer exist. Never run traders on two hosts.
- **Fedora per-service layout (v3.57.0+):** the four user units above, grouped by `zenithgrid.target`, replace `zenithgrid-local`. Deploy with `python3 deployment/zgctl.py deploy vX.Y.Z [--yes]` (restarts only changed services, gates readiness, kills orphans), or the manual tagged-checkout procedure in docs/DEPLOYMENT.md. See docs/DEPLOYMENT.md and docs/MODULAR_SERVICES.md.
- **Deploy Fedora production releases** from a tagged checkout (`~/ZenithGrid`, `git describe --tags --exact-match` must equal the tag), with the frontend built off-host and activated via `deployment/activate-frontend-release.sh`. Restart only the affected units and verify Python/Rust health and the active route map. Use `deployment/rust/ship-rust.sh` for the Rust web unit. Do not deploy during package-upgrade activity.
- **Lightsail tooling is DORMANT since 2026-11-21 (deleted for cost):** `deployment/ship-lightsail.sh`, `deployment/rust/ship-rust-lightsail.sh`, `deployment/lightsail/`, `nginx-zenithgrid-lightsail.conf` and related scripts are kept only for a possible future Lightsail return; do not run them against any current host.
- **Large files relay through S3, never the operator laptop** (the Mac is on a cell tether): host to S3 to host.
- **Split-process cutover/rollback:** `rollback-stream-execution.sh` and `enable-stream-paper-canary.sh` currently target Fedora user units and target the Fedora production host. They fail closed on ambiguous unit combinations. Never hand-edit Valkey to compensate.
- **Stream-execution rollback:** this is the Fedora (production) user-unit procedure. Run `deployment/rollback-stream-execution.sh --yes` on the prod host (it fails closed on Mac — no prod `.env`, no systemd units — and refuses unless the checkout is clean). It selects the active trading unit (see above), stops trading before exact-route handback, refuses a live leader/route lease/entry attempt, atomically disables stream flags, and restarts only after durable ownership is REST-safe. Any failed post-start verification stops trading again. Never substitute manual Valkey deletion or hand-edit the trading-leader key. NOTE: untracked clutter in `~/ZenithGrid` currently trips the cleanliness gate — clear it (without deleting anything needed) before relying on these scripts.
- **Paper stream canary activation:** only after the Phase 3 checker passes, run `deployment/enable-stream-paper-canary.sh --route ACCOUNT:BOT:CATEGORY_USER --resource-budget-reviewed --yes` from a clean tagged checkout. The command validates the exact paper account, filtered route count, flat position state, and acceptance evidence before stopping the selected topology. It then verifies exact durable ownership and leases before restoring traffic. Early preflight failures leave configuration untouched; any failure after activation configuration is written, including failed start or post-start verification, invokes the global REST handback. Never enable a real-account route with this paper-only command.
- **Production Watchdogs & Runtime Guards (in `deployment/`, symlinked in `~/bin/` on Fedora):**
  - `deployment/zenithgrid-watchdog.sh` (`zenithgrid-watchdog.service` / `.timer`): Checks HTTP health on `:8100` (`web`) and `:8101` (`trader`), restarts failed roles while honoring startup grace and leader lease expiry.
  - `deployment/zenithgrid-container-guard.sh` (`zenithgrid-container-guard.service` / `.timer`): Guard against podman/crun runtime desyncs (such as after SELinux policy updates). Tests container enterability via `podman exec zenith-box /bin/true`; recycles the shared container only if enterability is broken, rate-limited to 3 recycles per hour.
  - `deployment/zenith-trader-watchdog.py` (`zenith-trader-watchdog.service` / `.timer`): Event-loop lag and stale bot-cycle watchdog. Safely restarts the trader only after consecutive bad checks, zero pending orders, a cooldown period, and under a strict daily restart cap. Logs detailed telemetry to `~/zenith-watchdog/watchdog.log`.

### Verify a production restart

A previous leader lease can briefly block trader startup (default TTL 30 seconds). Check logs and the lease TTL read-only, allow the normal retry, and never delete or bypass the lease. `systemctl is-active` alone does not prove the trader is ready: both `/api/health` endpoints must return the intended version and their respective `web`/`trader` roles. A stale stream route-ownership fence in Valkey can also fail trader startup once or twice (`stream route reconciliation is unavailable: busy`) — the manager retries every 10s and it clears on its own; do not flush Valkey to hurry it.

For stream changes, inspect fresh `zenith:market-stream:health` telemetry after the new trader's `started_at`. Check subscription coverage, execution ownership, and evaluation progress. Per-bot telemetry is scoped as `zenith:market-stream:bot-telemetry:account:ACCOUNT_ID:bot:BOT_ID`; verify its `updated_at` and candle close are current. Old Redis telemetry can survive a restart. A healthy service or active route count alone does not prove pairs evaluated or orders executed.

## Environment Detection

**⚠️ Production is fedora.local as of 2026-11-21.** History: Lightsail 2026-06-13 → Fedora 2026-07-29 → Lightsail 2026-09-23 → Fedora 2026-09-24 → Lightsail 2026-10-23 (`zenithgrid-large`, resized to `zenithgrid-xl` 2026-10-26) → Fedora 2026-11-21 (Lightsail cost about $84/month plus a 160 GB snapshot; all ZenithGrid Lightsail resources were deleted that day). Verify with `ssh fedora.local`, user-unit state (`systemctl --user`), health at `:8100` (`web`), `:8101` (`trader`) and `:8200` (Rust web, rust-0.9.52), and current warmup telemetry. See [docs/DEPLOYMENT.md](../DEPLOYMENT.md) and the [host-switch checklist](../PRODUCTION_HOST_SWITCH.md).

**If hostname is `fedora`**: you are on the production host.
- Per-service user units grouped by `zenithgrid.target`, enabled with linger on, all in `zenith-box`: `zenithgrid-postgres` (PostgreSQL 16 `:5433`), `zenithgrid-redis` (valkey `:6379`), `zenithgrid-web` (web Uvicorn `:8100`, `PROCESS_ROLE=web`), `zenithgrid-trader` (trader Uvicorn `:8101`, `PROCESS_ROLE=trader`). Never start or restart the legacy `zenithgrid-local` unit.
- Public ingress: Cloudflare Tunnel (`cloudflared` user unit) → nginx `:80` (`/etc/nginx/conf.d/zenithgrid.conf`, plain HTTP; TLS terminates at the Cloudflare edge) for `bigtruckincrypto.com`, `bigtruckincryptobot.com` (each +www) and `tradebot.romerotechsolutions.com`. nginx serves the frontend from `/var/www/zenithgrid/current`, proxies `/api/`, `/ws`, `/static/` to `:8100`, and maps ledger-verified routes to Rust `:8200` (`rust-routes.conf`) with Python fallback. Rust web runs rust-0.9.52 (unit `zenithgrid-rs` was disabled at the move and re-activated 2026-11-22 after a 130/130 live parity check), so mapped routes are served by Rust with Python fallback. There are no inbound ports.
- Logs: `journalctl --user -u zenithgrid-trader -f` (trader) and `journalctl --user -u zenithgrid-web -f` (web). Mind the distrobox orphan-process caveat after every restart.
- fedora is also a workstation. Watch for CPU/memory contention; the steal-watch scripts live under `scripts/`.
- Fedora stream settings differ from the old Lightsail overlay: `STREAM_REST_PROFILE=standard`, `STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300`, `STREAM_CONNECTION_SHARDS=6`, `STREAM_EVALUATION_WORKERS=4`, `STREAM_REPAIR_INTERVAL_SECONDS=5`. Monitor warmup with `scripts/watch_warmup.py --host fedora.local`; Valkey health via `distrobox enter zenith-box --no-tty -- valkey-cli get zenith:market-stream:health`.

**Lightsail is deleted (2026-11-21).** `zenithgrid-xl`, its static IP and the failback snapshot no longer exist; the Lightsail deploy tooling in the repo is DORMANT for a possible future return. Never run traders on two hosts at once: each host has its own Redis, so the leader lease does not protect across hosts.

**Otherwise** (e.g., MacBook): you are on the development machine. The production SSH target is `fedora.local`.

## Infrastructure Quick Reference

| Item | Value |
|------|-------|
| **Prod host** | fedora.local (since 2026-11-21), user units in the `zenith-box` Distrobox. SSH: `ssh fedora.local` (Tailscale). Lightsail deleted 2026-11-21. |
| **Service** | Python web `:8100` + Python trader `:8101` + PostgreSQL 16 `:5433` + Valkey `:6379` in `zenith-box`; nginx `:80` on the host routes mapped APIs to Rust `:8200` with Python fallback (Rust web running, highest deployed `rust-*` tag; check `systemctl --user`). Rust shadow stream (`zenithgrid-stream-rs`) running. |
| **URL** | https://bigtruckincrypto.com / https://bigtruckincryptobot.com (each +www; tradebot.romerotechsolutions.com unchanged) |
| **Ingress** | Cloudflare proxied CNAMEs → Cloudflare Tunnel (`cloudflared` user unit) → nginx `:80` → static frontend and route-based API upstreams. No inbound ports. |
| **DNS** | Five names (the two trading domains, their www names, and tradebot) are proxied CNAMEs to `REDACTED-TUNNEL-ID.cfargotunnel.com` (changed from A records to the old Lightsail IP on 2026-11-21). CF API token remains on the operator Mac in `~/.config/cloudflared/api-token.env` (mode 600), never committed. |
| **Email** | AWS SES, IAM key auth (key in `.env`) |
| **Python** | Always use venv: `backend/venv/bin/python3` |
| **pip** | `backend/venv/bin/python3 -m pip install <pkg>` (NEVER bare `pip`) |
| **Frontend** | React + TypeScript + Vite + TailwindCSS (nginx serves the active release from `/var/www/zenithgrid/current` on both hosts) |
| **Backend** | Python FastAPI trader/web plus Rust web (highest deployed `rust-*` tag) on fedora.local; PostgreSQL 16 (`:5433`) / SQLite (dev). |
| **Dormant Lightsail** | DORMANT since 2026-11-21 (deleted for cost): Lightsail deploy tooling kept only for a possible return. Any host move uses the [host-switch checklist](../PRODUCTION_HOST_SWITCH.md). Never run traders on two hosts at once. |
| **Backups** | Laptop pull: `~/bin/pull-backups.sh` on Louis's Mac takes an uncompressed `pg_dump -Fd -j2 -Z0` (dumped 1x/day on fedora, rsync deltas only) over Tailscale every 6h via launchd (`com.lromero.pull-backups`); 7 daily dirs + 4 weekly `cp -al` dirs in `~/.localbackups/zenithgrid/`, archive TOC validated every run. The S3 timer stays OFF (2026-11-28 cost incident) — see [docs/DB_BACKUPS.md](../DB_BACKUPS.md). |

## Process roles, leader lease and restarts

- A previous lease can block trader startup for up to the 30 s TTL, and a stale stream route-ownership fence
  can fail startup once or twice (`stream route reconciliation is unavailable: busy`); the manager retries
  every 10 s. Never flush Valkey/Redis to hurry it and never hand-edit it.
- `systemctl is-active` is not readiness. Both `/api/health` endpoints must report the intended version and
  their `web` / `trader` role. For stream changes inspect `zenith:market-stream:health` telemetry newer than
  the restarted trader's `started_at` (coverage, execution ownership, evaluation progress, per-bot
  telemetry `zenith:market-stream:bot-telemetry:account:ACCOUNT_ID:bot:BOT_ID`).
- Restart a trader only when the change needs it and the trader is healthy after warmup; a branding or
  web-only change must not restart it. Never restart mid-warmup for convenience.
- `rollback-stream-execution.sh` and `enable-stream-paper-canary.sh` target Fedora user units; they are for a
  production-host use only (fedora.local) and must not be run against the DORMANT Lightsail host.

## Environment note

- **Production is fedora.local** (since 2026-11-21; Lightsail was deleted that day for cost, and its tooling is DORMANT). Per-service user units under `zenithgrid.target` inside the `zenith-box` Distrobox: Python web (`:8100`), Python trader (`:8101`), PostgreSQL 16 (`:5433`), Valkey (`:6379`); nginx and cloudflared run on the host, and nginx routes mapped APIs to Rust web (`:8200`) with Python fallback. Connect with `ssh fedora.local` (Tailscale). Follow [docs/DEPLOYMENT.md](../DEPLOYMENT.md) and the [host-switch checklist](../PRODUCTION_HOST_SWITCH.md). The current Rust version is the highest deployed `rust-*` tag. History (dated, not current): Lightsail 2026-06-13 → fedora.local 2026-07-29 → Lightsail 2026-09-23 → fedora.local 2026-09-24 → Lightsail 2026-10-23 → fedora.local 2026-11-21.
- **Per-service layout (v3.57.0+, after `deployment/zgctl.py adopt --yes`):**
  `zenithgrid-postgres`, `zenithgrid-redis`, `zenithgrid-web` and
  `zenithgrid-trader` user units grouped by `zenithgrid.target` replace
  `zenithgrid-local` (check: `systemctl --user is-enabled zenithgrid.target`).
  Then deploy with `python3 deployment/zgctl.py deploy vX.Y.Z [--yes]` on the
  host instead of the restart below: it restarts only what the release changed
  (`deployment/services.toml`), gates readiness and kills orphans. Rollback to
  the combined unit: `zgctl.py adopt --rollback --yes`. See docs/DEPLOYMENT.md.
- **Fedora failback deploy:** on the host, `cd ~/ZenithGrid && git fetch
  --tags origin && git checkout vX.Y.Z` (a v5 tag from `main`; the host has
  GitHub credentials), then verify `git describe --tags --exact-match`. Build
  the frontend off-host into `frontend/releases/vX.Y.Z/`, rsync it to the
  host, and activate with `bash deployment/activate-frontend-release.sh
  vX.Y.Z` (symlink swap + nginx root publish; rollback with `--rollback`).
  Then `python3 deployment/zgctl.py deploy vX.Y.Z --yes` (see above), or
  `systemctl --user restart zenithgrid.target` for a full restart, which also
  restarts Postgres/valkey (batch releases). **After every restart,
  check for distrobox orphans**
  (`distrobox enter zenith-box -- ps aux | grep uvicorn`) and kill any
  process that predates the restart. Never build into the live `dist` target.
  Rollback: check out tag `v3.70.22` and restart with `zgctl.py restart web trader --yes`;
  never `zgctl deploy v3.70.22` (it would activate the v3 frontend and revert the UI).
- **Lightsail is DORMANT (deleted 2026-11-21); fedora.local is the only production host.**
  Its tooling is kept only for a possible return. Any host move uses the
  [host-switch checklist](../PRODUCTION_HOST_SWITCH.md). Its native units and origin TLS details are in
  [docs/DEPLOYMENT.md](../DEPLOYMENT.md).
- `PROCESS_ROLE` defaults to `combined`. A `web` process cannot start trading
  loops; a `trader`/`combined` process must own the Redis
  `zenith:trading-leader` lease. Never run a second trading role by bypassing
  that lease or changing its key, and never run traders on two hosts at once:
-  each host has its own Redis, so the lease does not protect across hosts.
  Never run traders on two hosts (fedora.local is the only production host; Lightsail is DORMANT).
- Otherwise you are on a dev machine: push to git, then deploy the tagged
  release to fedora.local using the off-host artifact procedure.

## Deployment verification

- Use [docs/DEPLOYMENT.md](../DEPLOYMENT.md) for per-host topology and the [production host switch checklist](../PRODUCTION_HOST_SWITCH.md) for every move in either direction (including snapshots, S3/WAL ownership, DNS, and safe-state). `bot.sh` production-mode commands are local/legacy helpers, not the production release procedure.
- Verify **both** `:8100/api/health` (`web`) and `:8101/api/health` (`trader`) report the intended version. Unit `active` status alone is insufficient.
- A previous leader lease may briefly block trader startup (default TTL 30 seconds); inspect logs/TTL and allow normal retry. Never delete or bypass the lease.
- For streaming fixes, require fresh health and account-scoped bot telemetry newer than the restarted trader. Check candle-close recency and evaluated-pair progress, not just active routes. Redis can retain old telemetry across restarts.
