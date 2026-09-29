# Production Deployment

> **Current production topology (as of 2026-09-24):** fedora.local,
> `zenith-box` distrobox (user unit `zenithgrid-local.service`). History:
> Lightsail 2026-06-13 → fedora.local 2026-07-29 → Lightsail 2026-09-23
> (fedora outage recovery) → fedora.local 2026-09-24 (cost: bots did not
> cover the $44/mo large_3_0). Lightsail `zenithgrid-large` is **stopped**
> (units disabled); clean snapshot `zenithgrid-large-fedora-failback-20260924`
> retained (~$8/mo). See [Failback to fedora.local](#failback-to-fedorallocal)
> — it now documents the completed return, kept as the repeatable runbook.

## Where production runs

| Item | Value |
|------|-------|
| Host | fedora.local, `zenith-box` distrobox (as of 2026-09-24; moved back from Lightsail for cost). Previous: Lightsail `zenithgrid-large`, us-east-1a, Ubuntu 24.04, bundle `large_3_0` (2 vCPU / 8 GB / 160 GB, $44/mo) — now **stopped**, units disabled, clean snapshot `zenithgrid-large-fedora-failback-20260924` retained. Upsize lesson from 2026-09-23 kept below: a warming trader burned the burstable burst credits to zero in ~1h and throttled at the 20% baseline (see the burst lesson in `docs/SCALABILITY_ROADMAP.md`). |
| Network | Cloudflare Tunnel (fedora `cloudflared` user unit); no inbound ports needed. Previous: static IP `98.82.198.202`, Lightsail firewall 22/80/443 |
| SSH | `ssh fedora.local` (Tailscale-backed alias). The host checkout `~/ZenithGrid` has GitHub credentials, so `git pull` works. |
| App services | One fedora **user** unit, `zenithgrid-local.service`, runs `deployment/run-zenithgrid-local.sh` inside `zenith-box`. That script starts Postgres, Valkey, a web Uvicorn (`PROCESS_ROLE=web`, `127.0.0.1:8100`), and a trader Uvicorn (`PROCESS_ROLE=trader`, `127.0.0.1:8101`, restarted in a loop so a lease conflict never interrupts web). **Distrobox orphan caveat:** a stop or restart can leave the real uvicorn running inside the box; after every restart, check `distrobox enter zenith-box -- ps aux \| grep uvicorn` and kill anything older than the restart. |
| Data services | PostgreSQL 16 in `zenith-box` (`127.0.0.1:5433`, db `zenithgrid`) + Valkey (`127.0.0.1:6379`) |
| Web frontend | nginx `:80` (`/etc/nginx/conf.d/zenithgrid.conf`, plain HTTP behind the tunnel) serves immutable releases from `/var/www/zenithgrid/current` and proxies `/api/`, `/ws`, `/static/` to `:8100`. `activate-frontend-release.sh` swaps `frontend/dist` → `frontend/releases/vX.Y.Z` and publishes to that root (passwordless sudo). |
| TLS / DNS / ingress | Cloudflare edge TLS → Tunnel CNAMEs (`de498114-1252-47af-be97-71ace4d340c3.cfargotunnel.com`, proxied) for `@`+`www` on `bigtruckincrypto.com` and `bigtruckincryptobot.com`, plus `tradebot.romerotechsolutions.com`. The `cloudflared` user unit forwards to nginx on `localhost:80`. CF API token: `~/.config/cloudflared/api-token.env` on the Mac (`CF_API_TOKEN`; 600, never committed). |
| App config | `/home/louis/ZenithGrid/backend/.env` + `.env.banmonitor` (both 600) |
| Code version | Read live from git tags on the host (`git describe`); the host checkout must resolve to the deployed tag |

`PROCESS_ROLE` defaults to `combined`. A `web` process cannot start trading
loops; a `trader` process must own the Redis `zenith:trading-leader` lease.
Never run a second trading role by bypassing that lease or changing its key —
and never run traders on two hosts at once (each host has its own Redis, so
each would acquire the lease and trade; see failback warning below).

## Lightsail warm standby

| Item | Value |
|------|-------|
| Instance | `zenithgrid-large`, us-east-1a, Ubuntu 24.04, `large_3_0` (2 vCPU / 8 GB / 160 GB, $44/mo while running). **Stopped**, units disabled. Clean idle snapshot `zenithgrid-large-fedora-failback-20260924` retained (~$8/mo). |
| Network / SSH | Static IP `98.82.198.202`, firewall 22/80/443. `ssh -i ~/.ssh/lightsail/zenithgrid-2026-09.pem ubuntu@98.82.198.202` (key 600, Mac only; the host has **no** GitHub credentials) |
| App services | Native systemd **system** units `zenithgrid-web.service` (`:8100`) + `zenithgrid-trader.service` (`:8101`); native PostgreSQL 16 (`:5432`, db `zenithgrid`, role `zenithgrid_app`) + redis-server (`:6379`). |
| Web / TLS | nginx site `zenithgrid` serves `/var/www/zenithgrid/current` and proxies `/api/`, `/ws`, `/static/` to `:8100`. Self-signed origin cert `/etc/ssl/zenithgrid/origin.crt`, Cloudflare SSL mode Full. When promoted, DNS uses CF A records → `98.82.198.202`. |
| App config | `/home/ubuntu/ZenithGrid/backend/.env` + `.env.banmonitor` (600). Carries the reduced warmup tuning below. |

Its DB copy goes stale while fedora is live. Promotion means a fresh dump and
restore (see the `switch_bigtruckincrypto_to` skill), never booting the
snapshot's old data into a live trader.

## Tagged release procedure (fedora.local, current prod)

1. Merge the release branch into `release/v3.x` (the v3 line prod runs), tag,
   forward-merge `release/v3.x` into `main`, push both plus the tag, confirm clean. Bump
   `docs/architecture/index.json` and verify with
   `python scripts/check_version_consistency.py` (exit 0).
2. On the host, update the checkout and confirm the tag:

   ```bash
   ssh fedora.local 'cd ~/ZenithGrid && git fetch --tags origin && git checkout vX.Y.Z \
     && git describe --tags --exact-match'
   ```
3. Build the frontend **off-host** from the tagged checkout (never into the
   live production `dist`), upload it, and activate it:

   ```bash
   VERSION=vX.Y.Z
   (cd frontend && npm run build -- --outDir "releases/$VERSION" --emptyOutDir)
   rsync -az --delete "frontend/releases/$VERSION/" \
     "fedora.local:ZenithGrid/frontend/releases/$VERSION/"
   ssh fedora.local "cd ~/ZenithGrid && bash deployment/activate-frontend-release.sh $VERSION"
   ```
4. Refresh `backend/venv` (`backend/venv/bin/python3 -m pip install -r
   backend/requirements.txt`, inside the box) only if dependencies changed.
5. Migrations: `pg_dump -Fc` first, stop `zenithgrid-local`, migrate against
   the database alone, then start the unit. Never migrate against running
   processes.
6. `systemctl --user restart zenithgrid-local`. This also restarts
   Postgres/Valkey, so batch releases. Then run the distrobox orphan check.
   **Once the per-service layout is adopted (see below), use
   `deployment/zgctl.py deploy vX.Y.Z --yes` instead of steps 1 and 6:** it
   checks out the tag and restarts only what changed.
7. Verify **both** role endpoints report the tag and their role
   (`curl -fsS http://127.0.0.1:8100/api/health` / `:8101` on the host), plus
   the public URL. A prior leader lease can delay the trader by ~30s; allow
   the retry loop and never delete the lease.
8. **Track warmup completion** if the deployment triggers it (cgctl prints
   "Quote warmup restarts" for route changes, or full-stack restarts). Run
   `python3 scripts/watch_warmup.py --log /tmp/warmup.log` in the background;
   it monitors stream health telemetry and exits 0 when warmup completes or
   3/4 if attention is needed (rate limits, gaps, regressions, plateaus,
   stalls). Do not declare the deploy successful until warmup exits 0 and
   trading activity resumes (fresh rows in `trading.trades`, no evaluation
   blockage spikes in trader logs).
9. Frontend rollback: `bash deployment/activate-frontend-release.sh --rollback`. Backend rollback: check out the previous tag
   and restart.

## Tagged release procedure (Lightsail, when promoted)

1. Merge the release branch into `release/v3.x` (the v3 line prod runs), tag,
   forward-merge `release/v3.x` into `main`, push both plus the tag, confirm clean. Bump the
   `version`/`updated` header in `docs/architecture/index.json` and verify with
   `python scripts/check_version_consistency.py` (exit 0).
2. Build the frontend **off-host** from the tagged checkout (never the live
   production `dist` directory) and upload the immutable artifact:

   ```bash
   VERSION=vX.Y.Z
   (cd frontend && npm run build -- --outDir "releases/$VERSION" --emptyOutDir)
   ssh -i ~/.ssh/lightsail/zenithgrid-2026-09.pem ubuntu@98.82.198.202 \
     "mkdir -p ~/ZenithGrid/frontend/releases/$VERSION"
   rsync -az --delete -e "ssh -i ~/.ssh/lightsail/zenithgrid-2026-09.pem" \
     "frontend/releases/$VERSION/" "ubuntu@98.82.198.202:~/ZenithGrid/frontend/releases/$VERSION/"
   ```
3. Ship the tagged backend tree (the host has no GitHub credentials, so plain
   `git pull` does not work — send a tarball or bundle from a checkout that
   has the tag):

   ```bash
   git archive vX.Y.Z --format=tar.gz -o /tmp/zenithgrid-vX.Y.Z.tar.gz
   scp -i ~/.ssh/lightsail/zenithgrid-2026-09.pem /tmp/zenithgrid-vX.Y.Z.tar.gz \
     ubuntu@98.82.198.202:~/
   ssh ... 'tar -xzf ~/zenithgrid-vX.Y.Z.tar.gz -C ~/ZenithGrid'
   # then make the version resolvable: fetch the tag into the host repo and
   # point HEAD at it so `git describe --tags --exact-match` prints vX.Y.Z
   ```
4. On the host: refresh the venv (`backend/venv/bin/pip install -r
   backend/requirements.txt`) only if dependencies changed.
5. For a migration: back up first (`pg_dump -Fc`), then `sudo systemctl stop
   zenithgrid-web.service zenithgrid-trader.service`, migrate, and start again.
   Never migrate against running processes.
6. Activate the frontend release and restart the backend:

   ```bash
   ssh ... 'cd ~/ZenithGrid && bash deployment/activate-frontend-release.sh vX.Y.Z && \
     sudo systemctl restart zenithgrid-web.service zenithgrid-trader.service'
   ```
7. Verify **both** role endpoints report the deployed version and expected role:

   ```bash
   curl -fsS https://bigtruckincrypto.com/api/health  # web (via nginx)
   ssh ... 'curl -fsS http://127.0.0.1:8101/api/health'  # trader (loopback only)
   ```

   `systemctl is-active` alone does not prove the trader is ready: a previous
   leader lease can briefly block startup (default TTL 30 seconds). Inspect
   logs/TTL read-only, allow the normal retry, never delete the lease.
   For stream releases, also verify fresh stream health and account-scoped bot
   telemetry after the new trader's start time; stale Redis counters are not
   proof that the new process has evaluated pairs.

## Migrations and rollback

- For a migration, back up the database and stop both units before running it.
  Start the units only after migration success.
- To roll back only the frontend, run
  `bash deployment/activate-frontend-release.sh --rollback` on the host.
- To roll back backend code, ship the previous tagged tree using the same
  procedure above.
- Fresh installs need the named schemas before the app boots: `auth`,
  `trading`, `reporting`, `social`, `content`, `system` (the app's
  `create_all` creates tables, not schemas).

## Backups

Production DB backups (nightly fulls + WAL differentials to S3) are documented
in [docs/DB_BACKUPS.md](DB_BACKUPS.md). The timer, script, and bucket already
exist — re-run that page's host setup if prod ever moves again.

## Stream warmup tuning (do not "restore defaults")

Stream REST spending is host-aware via `STREAM_REST_PROFILE`
(`backend/app/config.py`, default `"conservative"`). The profile decides how
the shared public-REST budget is *allocated*; the Coinbase throttle guard is
identical on both profiles (0.2s physical pacer + 60s cooldown with 0.8x
backoff on real 429s in `backend/app/coinbase_api/public_market_data.py`,
surfaced as `rate_limit_events` in the budget snapshot).

| Profile | Hosts | History repair while warming | Repair batch / concurrency |
|---|---|---|---|
| `conservative` (default) | Lightsail (burstable) | 1 req/min trickle, one current-candle request reserved per physical product | 8 / 2 |
| `standard` | fedora.local, EC2 | spare capacity above a 12 req/min canonical reserve goes to warming histories; releases back to canonical as the due set drains | 32 / 8 |

Live-gap repair (12 req/min) and restart recovery always outrank background
warming on both profiles, so the boost only spends capacity nothing urgent
needs. Expected cold-start warmup: ~6–12h on `conservative`, ~20–30 min on
`standard` at the fedora recipe below.

fedora.local / EC2 recipe (fast warmup, still Coinbase-safe):

```bash
STREAM_REST_PROFILE=standard
# Leave the existing STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=360 in place
# (6/s configured; the 5/s physical pacer + 429 backoff stay the real ceiling).
STREAM_REPAIR_INTERVAL_SECONDS=5                # default 60; shards/workers stay at defaults 12/8
```

Lightsail recipe (do not raise without checking `BurstCapacityTime`
headroom first — full-rate warmup burns the burstable burst bank in ~1h,
throttles the box, and starves the event loop into keepalive-ping reconnect
storms that reset warmup windows):

```bash
STREAM_REST_PROFILE=conservative  # or unset; this is the default
STREAM_CONNECTION_SHARDS=6
STREAM_EVALUATION_WORKERS=4
STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=120
STREAM_REPAIR_INTERVAL_SECONDS=60
```

Watch during warmup: per-bot `coverage_pct` and `warming` counts in
`zenith:market-stream:bot-telemetry:*`, the `repair` owner limit in the
budget snapshot (should read ~200+ on `standard`, 1 on `conservative`), and
`Public API rate-limited (429)` log lines — a 429 means Coinbase, not the
profile, is now the meter, which is the intended ceiling.

## Operational commands

fedora.local (current):

- Logs (web + trader + DB): `journalctl --user -u zenithgrid-local -f`
- Leader lease (read-only): `distrobox enter zenith-box -- valkey-cli get zenith:trading-leader`

Lightsail (standby, when promoted):

- Web logs: `sudo journalctl -u zenithgrid-web.service -f`
- Trader logs: `sudo journalctl -u zenithgrid-trader.service -f`
- Leader lease (read-only): `redis-cli -h 127.0.0.1 get zenith:trading-leader`
- Stream health: `redis-cli -h 127.0.0.1 get zenith:market-stream:health`
- Watchdog startup grace: `deployment/zenithgrid-watchdog.sh` (see script
  header for the exact grace semantics before wiring any timer).

## Failback to fedora.local

**Completed 2026-09-24.** fedora.local is production again, and Lightsail is
the stopped warm standby. The steps below record how that return was done.
Run them in reverse (fedora → Lightsail) to promote the standby, preferably
through the `switch_bigtruckincrypto_to` skill.

> **Split-brain warning:** each host has its own Redis, so the trading-leader
> lease does NOT protect across hosts. **Stop the Lightsail trader (and web)
> before starting anything on fedora, and stop fedora's manager before
> starting anything on Lightsail.** Two live traders will both trade.

Delta to translate between the hosts:

| Setting | Lightsail (standby) | fedora.local (current) |
|---------|--------------------|----------------------|
| `DATABASE_URL` host/port | `127.0.0.1:5432` | `127.0.0.1:5433` (zenith-box port; role password is per-host, keep each host's `.env` matched to its own role) |
| `.env.banmonitor` | Identical file, works on both | Untouched original in place |
| Services | System units `zenithgrid-web` / `zenithgrid-trader` | User unit `zenithgrid-local.service` manager (owns Postgres, Valkey, web, trader), enabled and active |
| Cache | redis-server :6379 | Valkey :6379 (same protocol/port) |
| nginx/TLS | :443 origin cert, CF Full | plain :80 behind Cloudflare Tunnel |
| DNS | CF A records → `98.82.198.202` (proxied) | CF CNAMEs → `de498114-1252-47af-be97-71ace4d340c3.cfargotunnel.com` (proxied) for `@`+`www` on both domains |

Failback steps (as run 2026-09-24):

1. On the source: stop web+trader, then `pg_dump -Fc` the `zenithgrid` DB
   and push it to `s3://zenithgrid-db-backups/zenithgrid/failback/` — never
   relay bulk dumps through the operator laptop. (`chmod 600` on any local
   copy; never print secrets or keys.)
2. Snapshot discipline: snapshot only AFTER trading stops, with app units
   disabled, so a restored snapshot can never boot into a live trader.
3. On the target: wake the box, start its Postgres, pull + restore the dump,
   verify row counts (open positions, bots) against pre-stop counts, confirm
   `.env` is still the untouched original.
4. Enable + start the target stack; verify **both** health endpoints report
   the intended version and roles.
5. Flip the four Cloudflare DNS records to the target ingress above.
6. Confirm public traffic serves from the target, then disable the source
   units so a restored snapshot cannot come back trading.

## Per-service units and targeted restarts (`zgctl`)

Stage A of docs/MODULAR_SERVICES.md. Instead of one combined unit, fedora can
run four user units, grouped by `zenithgrid.target`:

| Unit | Runs | Stop behavior |
|---|---|---|
| `zenithgrid-postgres.service` | `deployment/fedora/run-postgres.sh` (clears an orphaned postmaster first) | `pg_ctl stop -m fast` |
| `zenithgrid-redis.service` | `deployment/fedora/run-valkey.sh` | `valkey-cli shutdown save`, then KILL if needed |
| `zenithgrid-web.service` | `deployment/fedora/run-web.sh` (`PROCESS_ROLE=web`, :8100) | TERM and wait up to 20 s (`stop-uvicorn.sh`), then KILL |
| `zenithgrid-trader.service` | `deployment/fedora/run-trader.sh` (`PROCESS_ROLE=trader`, :8101) | TERM and wait up to 60 s, then KILL; `Restart=always` after 10 s (lease conflicts) |

Web and trader are `PartOf` Postgres and Valkey, and all four are `PartOf`
`zenithgrid.target`: restarting a data service restarts its dependents, and
`systemctl --user restart zenithgrid.target` is an ordered full restart. Every
unit `Conflicts=zenithgrid-local.service`, so the two layouts never run together.

`deployment/zgctl.py` reads the service graph in `deployment/services.toml`:

- `zgctl.py graph [--dot]` shows the services and dependencies (and which one
  holds quote warmup: the trader, until the stream cutover).
- `zgctl.py plan FROM TO` or `zgctl.py paths FILE...` prints the minimal restart
  set: router-only changes restart only web, frontend-only changes restart
  nothing, other backend changes restart web and trader. Unknown paths restart
  web and trader and are listed, so a missing rule is never silent. Router
  packages are web-only because nothing else imports them
  (`test_only_app_assembly_imports_router_packages`).
- `zgctl.py deploy vX.Y.Z --yes` (on fedora, from `~/ZenithGrid`): checks the
  frontend build is uploaded, checks out the tag, installs Python requirements
  if backend/requirements.txt changed, activates the frontend, restarts the
  plan's services in dependency order with readiness gates and the orphan check,
  then verifies both roles report the tag. Without `--yes` it is a dry run. It
  refuses releases with migrations (follow step 5 by hand).
- `zgctl.py restart SERVICE... --yes`, `zgctl.py status`.

Restart discipline (Louis, 2026-09-29): restart only the services the
release actually requires — the plan's minimal set, in dependency order.
A trader restart wipes its in-memory candle history and restarts the
day-long quote warmup, so the trader restarts only for trader code
changes (or dependency order), plus recovery when trading is confirmed
stuck. Never restart around the problem to "see if it helps".
- `zgctl.py adopt --yes` switches from `zenithgrid-local.service` to the
  per-service units (one full restart); `zgctl.py adopt --rollback --yes`
  switches back.

`/api/health` versions stay truthful without restarting untouched services:
the plan only skips a service when none of the files it owns changed, so its
running code is identical to the new tag's.
