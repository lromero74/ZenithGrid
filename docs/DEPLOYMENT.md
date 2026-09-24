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
| SSH | `ssh -i ~/.ssh/lightsail/zenithgrid-2026-09.pem ubuntu@98.82.198.202` (key is 600, Mac only — the host holds **no** GitHub credentials) |
| App services | Native systemd **system** units: `zenithgrid-web.service` (web, `127.0.0.1:8100`) + `zenithgrid-trader.service` (trader, `127.0.0.1:8101`). No distrobox, no user units — the fedora orphan-on-stop problem does not apply. |
| Data services | Native PostgreSQL 16 (`127.0.0.1:5432`, db `zenithgrid`, role `zenithgrid_app`) + redis-server (`127.0.0.1:6379`) |
| Web frontend | nginx site `zenithgrid` serves immutable releases from `/var/www/zenithgrid/current`; `/api/`, `/ws`, `/static/` proxy to :8100 |
| TLS | Self-signed origin cert `/etc/ssl/zenithgrid/origin.crt` (SAN covers all hostnames); Cloudflare SSL mode = Full |
| DNS / ingress | Cloudflare **A records** (proxied) for `bigtruckincrypto.com`, `www.bigtruckincrypto.com`, `bigtruckincryptobot.com`, `www.bigtruckincryptobot.com` → `98.82.198.202`. CF API token lives in `~/.config/cloudflared/api-token.env` on the Mac (`CF_API_TOKEN`; 600 perms, never committed). |
| App config | `/home/ubuntu/ZenithGrid/backend/.env` + `.env.banmonitor` (both 600; `.env.banmonitor` exists because the units declare it as a required `EnvironmentFile`) |
| Code version | Read live from git tags on the host (`git describe`); the host checkout must resolve to the deployed tag |

`PROCESS_ROLE` defaults to `combined`. A `web` process cannot start trading
loops; a `trader` process must own the Redis `zenith:trading-leader` lease.
Never run a second trading role by bypassing that lease or changing its key —
and never run traders on two hosts at once (each host has its own Redis, so
each would acquire the lease and trade; see failback warning below).

## Tagged release procedure

1. Merge the release branch into `main`, tag, push, confirm clean. Bump the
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

Lightsail's `backend/.env` carried intentionally reduced warmup concurrency
(fedora's does not — its `.env` is the untouched July original):
`STREAM_CONNECTION_SHARDS=6`, `STREAM_EVALUATION_WORKERS=4`,
`STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=120` (code defaults are 12/8/360).
Full-rate warmup burns the burstable burst bank in ~1h, throttles the box, and
starves the event loop into keepalive-ping reconnect storms that reset
warmup windows. Throttled-but-stable warms monotonically in ~6–12h; do not
raise these without checking `BurstCapacityTime` headroom first.

## Operational commands

- Web logs: `sudo journalctl -u zenithgrid-web.service -f`
- Trader logs: `sudo journalctl -u zenithgrid-trader.service -f`
- Leader lease (read-only): `redis-cli -h 127.0.0.1 get zenith:trading-leader`
- Stream health: `redis-cli -h 127.0.0.1 get zenith:market-stream:health`
- Watchdog startup grace: `deployment/zenithgrid-watchdog.sh` (see script
  header for the exact grace semantics before wiring any timer).

## Failback to fedora.local

Fedora's ZenithGrid stack is retired but preserved as a warm spare: all zenith
systemd units (`zenithgrid-local`, `zenithgrid-web`, `zenithgrid-trader`,
`zenithgrid-postgres`, `zenithgrid-redis`, watchdog) are disabled/masked, the
`zenith-box` container is stopped, and the originals are untouched —
`~/ZenithGrid/backend/.env` + `.env.banmonitor` (600) and a full
`pg_dump -Fc` at `~/zenithgrid-prod.dump` (2026-09-22). Fedora's `cloudflared`
connector is still active, so the tunnel hostname below stays live.

> **Split-brain warning:** each host has its own Redis, so the trading-leader
> lease does NOT protect across hosts. **Stop the Lightsail trader (and web)
> before starting anything on fedora, and stop fedora's manager before
> starting anything on Lightsail.** Two live traders will both trade.

Delta to translate between the hosts:

| Setting | Lightsail (current) | fedora.local (spare) |
|---------|--------------------|----------------------|
| `DATABASE_URL` host/port | `127.0.0.1:5432` | `127.0.0.1:5433` (zenith-box port; role password is per-host, keep each host's `.env` matched to its own role) |
| `.env.banmonitor` | Identical file, works on both | Untouched original in place |
| Services | System units `zenithgrid-web` / `zenithgrid-trader` | User unit `zenithgrid-local.service` manager (owns Postgres, Valkey, web, trader) — currently **disabled** |
| Cache | redis-server :6379 | Valkey :6379 (same protocol/port) |
| nginx/TLS | :443 origin cert, CF Full | plain :80 behind Cloudflare Tunnel |
| DNS | CF A records → `98.82.198.202` (proxied) | CF CNAMEs → `de498114-1252-47af-be97-71ace4d340c3.cfargotunnel.com` (proxied) for `@`+`www` on both domains |

Failback steps (reverse of the 2026-09-23 recovery):

1. On Lightsail: `sudo systemctl stop zenithgrid-trader.service
   zenithgrid-web.service`, then `pg_dump -Fc` the `zenithgrid` DB and relay
   it to fedora (Mac as relay; `chmod 600`; never print secrets).
2. On fedora: wake the box (`distrobox enter zenith-box -- true`), start its
   Postgres, restore the dump, confirm `.env` is still the untouched original.
3. `systemctl --user enable --now zenithgrid-local.service`; verify **both**
   health endpoints report the intended version and roles.
4. Flip the four Cloudflare DNS records back to the tunnel CNAMEs above.
5. Confirm public traffic serves from fedora, then disable the Lightsail units
   so they cannot come back on reboot.
