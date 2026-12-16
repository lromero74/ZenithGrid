# Production Deployment

For either host direction, use the [canonical production host switch
checklist](PRODUCTION_HOST_SWITCH.md) as the end-to-end sequence. This file
records host topology and deployment-specific details.

> **Current production (2026-11-21): fedora.local.** Production moved back from
> Lightsail to fedora.local on 2026-11-21 for cost (the `zenithgrid-xl` instance
> was about $84/month plus a 160 GB snapshot). All ZenithGrid Lightsail resources
> were deleted that day (instance, static IP `zenithgrid-ip`, snapshot
> `zenithgrid-large-fedora-failback-20260924`); `ssh zenithgrid-prod` and
> `REDACTED-IP` no longer exist. Everything below that mentions Lightsail as
> "current production" is **history** (kept for chronology and as dormant
> runbook text for a possible future Lightsail return); the Lightsail deploy
> tooling in the repo (`deployment/ship-lightsail.sh`,
> `deployment/rust/ship-rust-lightsail.sh`, `deployment/lightsail/`,
> `nginx-zenithgrid-lightsail.conf`) is **DORMANT**. See
> [Current host state](#current-host-state-fedoralocal-since-2026-11-21) and
> [HANDOFF.md](HANDOFF.md) "Production move 2026-11-21".

> **Historical production state (2026-10-24 10:19:41 UTC).** Lightsail was active
> production; Fedora app, database, Redis, and backup units remain stopped for
> failback. The app-only shipper deployed exact tag `v3.63.31` (release
> `a186e4289`); Rust web remains `rust-0.9.44` and Rust stream is paused. The
> shipper's 60-second health gate expired during cold trader restoration, which
> completed at 10:08:11; the script did not roll back. By 10:09, manual health
> checks to `:8100`, `:8101`, and `:8200` returned HTTP 200 and `v3.63.31`.
> At 10:19:41 trader health was HTTP 200, but PID 190207 used 88.6% CPU after
> 15m01s (17.8% RAM). Event-loop health had 552 samples, max lag 7.415s, and
> `sustained=false`. Seven bots had completed one post-deploy cycle each:
> 59/61/54/40 were 460–506s old (59 stale), and 50/67/16 were 7–120s old.
> None of 59/61/54/40 has repeated a cycle. Account-scoped checks found no
> trades since 10:04:57 for accounts 1/3/9/11. Warmup advanced to 19.1%
> (749/3,098 ready), 20 gaps, 88 evaluations at 10:19, but remains incomplete;
> the monitor is live, with 0 REST 429s/live gaps and 1 blocked evaluation/min.
> The 10:16 GIL-only `py-spy` sample identified Python market-stream/candle
> work, without one dominant function or a proven Rust CPU win. Continue the
> warmup watch, verify repeated cycles and fresh account-scoped fills, follow
> CPU/cycle age, and collect comparable checkpoint telemetry before making
> performance claims. Investigate history/checkpoint delays and invalid/
> delisted product 400s. The kernel reboot remains held pending stable
> recovery; use the [canonical host switch checklist](PRODUCTION_HOST_SWITCH.md)
> for any host move or failback.

> **Previous production snapshot (2026-10-24 04:35 UTC).** Lightsail was active production; Fedora's app, database, Redis, and backup units remained stopped for failback. Python web/trader and Rust web, PostgreSQL, Redis, nginx, and the secure backup timer were active; the Rust shadow stream remained paused. Production was on Python `v3.63.28` and Rust `rust-0.9.44`. The latest account-scoped trade was at 04:09:58 UTC; paper trades count when funded balances are insufficient. Warmup was 34.6%, with 1,309 series warming, zero history/live gaps, zero 429s, 4,669 completed evaluations, and zero blocked evaluations per minute; it remained incomplete and fluctuated. All three application health endpoints returned HTTP 200 at 04:35 UTC. No services were restarted. The host ran kernel `7.0.0-1012-aws` with `7.0.0-1014-aws` installed and a reboot required. Branding was not live yet: `/api/brand` returned the default configuration with no login image. The bucket was private and the configured application credentials could read `brand.json` and `images/hero.jpg`; the Lightsail instance role was a different identity and correctly received 403. Release work was preparing a Python web-only restart and native Rust web activation, followed by the required host reboot. Use the [canonical production host switch checklist](PRODUCTION_HOST_SWITCH.md) for the switch sequence.

> **Read-only host recheck (2026-10-24 05:22 UTC; room update #3166).** Lightsail remains on Python `v3.63.28` and Rust `rust-0.9.44`; the 05:17 unit check found Python web/trader and Rust web active/enabled, PostgreSQL, Redis, nginx, and the backup timer active, and the Rust shadow stream inactive/disabled; kernel `7.0.0-1012-aws`. All three health endpoints returned HTTP 200. The account-scoped trade query found one trade in the preceding hour, latest at 04:28:51 UTC; no fresh trade was found on other accounts. Nine of 30 bot cycles were stale. Trader PID 76687 averaged 95% CPU over 2.5 hours; host load was 1.09, 4.7 GiB memory was available, and disk use was 6%. Redis reported 56 ops/s and 22 clients with zero blocked/evicted clients, but 9,966 error replies and a full 128-entry slowlog whose top entries were EVAL calls around 50 ms. Logs showed repeated telemetry publish timeouts, delayed candle checkpoint delivery, blocked snapshots, and missing ONE_MINUTE history. The cause is not established. Public `/api/brand` returned default branding in the 05:17 check. No restart, deploy, or reboot was initiated. HTTP 200 does not establish active trading; hold release/reboot until trading and warmup readiness are rechecked and understood.

The approved move from Fedora to Lightsail and the 2026-10-24 upgrade/recovery timeline are recorded in the [canonical production host switch checklist](PRODUCTION_HOST_SWITCH.md). The source dump, retained snapshots, model files, password-free backup URL, and WAL configuration are also documented there and in [DB_BACKUPS.md](DB_BACKUPS.md).
Historical (to 2026-11-21): Lightsail was the production host and used a native Ubuntu deployment: systemd system
services, PostgreSQL, Redis, and nginx run directly on Lightsail. The Fedora
Distrobox topology is specific to `fedora.local` and did not carry over.
Lightsail ran native Rust web and stream services beside the Python web and
trader services. nginx routes the parity-verified Rust route map to Rust and
retains Python as fallback. Rust stream remains in shadow mode until its parity and operational gates
pass; it is temporarily paused during Python warmup because the independent
process-local REST budgets produced Coinbase 429s. Native Rust units and the Lightsail nginx route map
are installed. See the current host state above and the host switch checklist for the
remaining warmup and fresh-trading gates.

> **Historical host recheck (2026-10-24 14:50 UTC).** Public DNS resolved
> through Cloudflare to Lightsail. Fedora `zenithgrid.target` and its Python
> trader were unexpectedly active; PostgreSQL and Redis were also active.
> Lightsail trader health timed out after 20 seconds. This was corrected by
> the 15:00 UTC Fedora safe-state recorded below.

> **Historical host recheck (2026-10-24 15:01 UTC).** Lightsail remains production
> on Python `v3.63.32` / Rust `rust-0.9.45`. Python web/trader, Rust web,
> PostgreSQL, Redis, nginx, and the Lightsail backup timer are active. The
> trader PID 260230 started at 14:51:17 UTC (`NRestarts=7`), used about 91%
> CPU / 1.33 GB RSS, and returned HTTP 200. Nine bot-cycle records each had
> one completed cycle; one was stale. An account-scoped query found no trades
> in the previous hour. Logs show warmup-blocked evaluations, delayed candle
> checkpoint delivery, and a timeout. Three CPU samples showed 27–42% steal.
> The live stream had 110,184 messages with no parse failures or sequence
> gaps; one sampled product was stale. Public `/api/brand` returns
> `hero.jpg`, and its image route returns HTTP 200 `image/jpeg` (46,759 bytes).
> The deployed login still uses `opacity-20`; the reviewed candidate changes
> it to `opacity-40`. Fedora's target, Python/Rust app units, PostgreSQL,
> Redis, backup timer, and trader/stack watchdog timers are now stopped and
> disabled. Fedora PostgreSQL had been archiving to the shared S3 WAL prefix;
> it is stopped, so Lightsail is the only active database/WAL/backup writer.
> Fedora ports 5433/6379/8100/8101/8200 have no listeners. Fedora database
> files are retained but stale. No DNS, snapshot, or Lightsail service change
> was made during safe-stating.

## Current host state (fedora.local, since 2026-11-21)

| Item | Value |
|------|-------|
| Host | `fedora.local` (also the operator's workstation), SSH `ssh fedora.local` (Tailscale-backed alias; checkout `~/ZenithGrid` has GitHub credentials). Production since 2026-11-21; Lightsail was deleted that day. |
| Services | Inside the `zenith-box` Distrobox, user units under `zenithgrid.target` (enabled, linger on): `zenithgrid-postgres` (PostgreSQL 16 `:5433`), `zenithgrid-redis` (Valkey `:6379`), `zenithgrid-web` (Python web `:8100`, `PROCESS_ROLE=web`), `zenithgrid-trader` (Python trader `:8101`, `PROCESS_ROLE=trader`). |
| Rust | Rust web (`zenithgrid-rs`, `:8200`) runs rust-0.9.86 (was disabled at the move; activated 2026-11-22 via `deployment/rust/ship-rust.sh` after a 130/130 live parity check, since updated through the rust-0.9.x line); nginx maps ledger-verified routes to it, with Python fallback. Check `systemctl --user`. The Rust shadow stream (`zenithgrid-stream-rs`) is enabled and running: `deployment/rust/activate-rust-release.sh` enables and restarts it on every Rust activation. It uses its own `zenith:market-stream-rs:candle` namespace, never trades, never writes Python's keys, and uses a separate Coinbase REST budget from the same IP (shared-budget flag not set). Python remains the sole trading owner; the G1 stream cutover has not happened. |
| Ingress / DNS | `cloudflared` user unit (Cloudflare Tunnel, no inbound ports) -> host nginx `:80` (`/etc/nginx/conf.d/zenithgrid.conf`, `server_name` covers all five names). nginx serves the frontend from `/var/www/zenithgrid/current`, proxies `/api` to Python `:8100`, and maps ledger-verified routes to Rust `:8200` (`rust-routes.conf`), falling back to Python if Rust is down. The five names (`bigtruckincrypto.com`, `www.bigtruckincrypto.com`, `bigtruckincryptobot.com`, `www.bigtruckincryptobot.com`, `tradebot.romerotechsolutions.com`) are proxied Cloudflare CNAMEs to `REDACTED-TUNNEL-ID.cfargotunnel.com` (switched from A records to the old Lightsail IP on 2026-11-21 via the Cloudflare API). CF API token: `~/.config/cloudflared/api-token.env` on the Mac (`CF_API_TOKEN`; mode 600, never committed). |
| Database | PostgreSQL 16 on `127.0.0.1:5433`, db `zenithgrid`, role `zenithgrid_app` (per-host password in the host `.env`). Restored 2026-11-21 from the final Lightsail dump; all 76 tables matched row counts. The previous stale Fedora DB is kept as `zenithgrid_stale_20261121` on the same instance until dropped. |
| Backups | Live: the laptop pull (`~/bin/pull-backups.sh` on the operator Mac, launchd every 6 h) stages a `pg_dump -Fd` on fedora and rsyncs it into `~/.localbackups/zenithgrid/`. The S3 path (`zenithgrid-db-backup.timer`, WAL to S3) is RETIRED 2026-11-28 and its timer is off. See [DB_BACKUPS.md](DB_BACKUPS.md). |
| Stream settings | `STREAM_REST_PROFILE=standard`, `STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300` (the proven value), `STREAM_CONNECTION_SHARDS=6`, `STREAM_EVALUATION_WORKERS=4`, `STREAM_REPAIR_INTERVAL_SECONDS=5`. |
| App config | `/home/louis/ZenithGrid/backend/.env` + `.env.banmonitor` (both 600); Python 3.12 venv in `~/ZenithGrid/backend/venv` inside `zenith-box`. |
| Code version | Tagged checkout (v5.0.1 live since 2026-12-15; v3.64.13 at the 2026-11-21 move); frontend built off-host and activated with `deployment/activate-frontend-release.sh`. Read live from Git tags; each checkout must resolve to its deployed tag. Prod deploys a v5 tag from `main` via zgctl; `release/v3.x` is retired later and tag `v3.70.22` is kept for rollback checkout only (never `zgctl deploy v3.70.22`). |
| Monitoring | `python3 scripts/watch_warmup.py --host fedora.local`; health key via `distrobox enter zenith-box --no-tty -- valkey-cli get zenith:market-stream:health`. |
| Lightsail | Deleted 2026-11-21 (instance `zenithgrid-xl`, static IP, snapshot). Nothing remains; deploy tooling is DORMANT. (The `saltavidas` Lightsail instance in us-west-2 is another project.) |

`PROCESS_ROLE` defaults to `combined`. A `web` process cannot start trading
loops; a `trader` process must own the Redis `zenith:trading-leader` lease.
Never run a second trading role by bypassing that lease or changing its key,
and never run traders on two hosts at once (each host has its own Redis, so
each would acquire the lease and trade).

## Lightsail host state (DORMANT since 2026-11-21; deleted for cost; last recorded 2026-10-24)

Historical table: it describes the 2026-10 state (Lightsail production, Fedora stopped). It no longer matches reality.


> **Current production status (2026-10-24 16:05 UTC).** Lightsail runs Python
> `v3.63.33` and Rust web `rust-0.9.45`; Rust shadow-stream remains paused.
> The exact tag is checked out and the frontend release is active. The shipper's
> 60-second health gate expired during cold trader startup, but it did not roll
> back. Trader history restore completed after more than three minutes; manual
> checks then confirmed `:8100`, `:8101`, and `:8200` all report HTTP 200 and
> `v3.63.33`. The login background asset is present: `/api/brand` returns
> `hero.jpg`, and the app image route returns HTTP 200 `image/jpeg` (46,759
> bytes); the published JavaScript contains `opacity-40`.
>
> The apt-upgrade reboot completed at 15:58 UTC. The host now runs kernel
> `7.0.0-1014-aws`; Python web/trader, Rust web, PostgreSQL, Redis, and the
> backup timer are active. The Rust shadow-stream is inactive. A new warmup
> watch is running. At 16:05 candle coverage progress was 9.0%; 493 of 3,097
> required series were ready, with 2,125 history gaps, one completed
> evaluation, one blocked evaluation/minute, zero
> REST 429s, and zero live gaps. Five available bot-cycle records each had one
> completed cycle; no trade after deployment is verified. The Oct 24 full dump
> is verified in S3 (370,639,225 bytes, AES256); the most recent WAL segment
> was verified in S3 at 16:02:14 UTC (16 MiB, AES256).
>
> Cold trader starts took over three minutes before `:8101` bound, using
> 85–95% CPU and logging many rejected history rows plus repeated candle
> restore timeouts. Source review found sequential PostgreSQL reads per
> `(product, timeframe)`, then Redis checkpoint/history reads and startup gap
> repair before the listener binds. These are candidate contributors; no
> per-stage timing proves which dominates. Add timings and log exception
> classes, then test and batch the history reads. Also extend the shipper
> health window to accommodate measured startup. Keep watching warmup and
> account-scoped paper trades;
> deployment is not operationally complete until warmup completes and trading
> activity is verified. Fedora remains stopped/disabled and is the stale
> failback copy.

> **Earlier production verification (2026-10-24 14:14 UTC).** Production is Python
> `v3.63.32` / Rust `rust-0.9.45`. The Rust health, nginx route, and required
> private-brand-image checks passed after activating the exact reviewed tag;
> Rust MainPID is 249362 and activation began at 13:56:42Z. The local and
> public `/api/brand` responses return `images.loginBackground=hero.jpg`, and
> both public hostnames tested return HTTP 200 `image/jpeg` through the app
> proxy. S3 Block Public Access has all four controls enabled and AWS reports
> the bucket is not public. Python trader PID 227546 and its ActiveEnter time
> (12:05:38Z) are unchanged by the Rust-web-only ship. At 14:00 the trader
> used 95.0% CPU / 1.58 GB RSS; health showed 3/30 stale cycles, maximum
> recent cycle 402.97s, and event-loop lag 0.132s last / 11.016s max.
> Account-scoped paper accounts 9 and 11 had zero trades in the prior 30
> minutes; latest fills remain 09:12:43Z and 09:28:02Z. Warmup at 14:14 was
> 43.4% (1,983/2,963 series ready, 2 gaps, 436,726/1,006,028 candles),
> incomplete and non-monotonic across samples. History writing still had a
> full 20,000-row buffer, 857,094 evictions, 160 flush deadline hits, 17 write
> failures, and last completed cycle 7,557s earlier. Checkpoint telemetry
> showed 17,982 `prior_none` diversions and 4.91 GB of EVAL payload bytes.
> Five CPU samples at 13:04 showed 20–42% steal; CloudWatch CPU was near 30%
> with effectively exhausted burst capacity. This supports resource contention
> and checkpoint backlog but establishes neither as a sole cause. Fresh
> trading is unverified. No trader restart, reboot, resize, or config change
> was made.

> **Earlier read-only check (2026-10-24 12:50 UTC).** The v3.63.32 web-only
> deployment was complete; trader PID 227546 was unchanged. Warmup and the
> empty Rust `/api/brand` response are captured in the current check above.

> **Read-only check (2026-10-24 11:23 UTC).** Production remains Python
> `v3.63.31` / Rust `rust-0.9.44`; all three local API health checks returned
> 200. The trader (PID 201921) used 92.2% CPU / 1.52 GB RSS and host CPU steal
> was 57%. Trader health took 3.62s at 11:22 and 0.24s at 11:23. Account-
> scoped paper accounts 9 and 11 had no trades in the prior 30 minutes; their
> last trades were 09:12:43Z and 09:28:02Z, before the 10:35 restart. Trading
> recovery is unverified. Python branding returns `hero.jpg`, while Rust and
> public `/api/brand` return no login image because nginx routes both brand
> endpoints to Rust `rust-0.9.44`, which lacks the private-S3 reader. The Rust
> fix is under review/testing and has not been deployed. No production service
> was changed during this check.

| Item | Value |
|------|-------|
| Host | Lightsail `zenithgrid-xl`, Ubuntu 24.04, `c_xlarge_1_0` (dedicated 4 vCPU / 8 GB) is production (since the 2026-10-26 resize; was `zenithgrid-large` `large_3_0`). Python `v3.63.33` / Rust `rust-0.9.45` are live; the host now runs kernel `7.0.0-1014-aws`. PostgreSQL, Redis, nginx, secure backup timer, Python web/trader, and Rust web are active; Rust shadow stream is paused. Fedora target, app/data/Rust units, backup timer, and watchdog timers are stopped/disabled; Fedora data is stale. Static IP `REDACTED-IP`; both snapshots are retained. Snapshot storage is billed by stored data. A warming trader previously exhausted the 4 GB `medium_3_0` burst credits in about an hour; current steady-state still needs a sustained Lightsail soak. |
| Network | The five production names now resolve through proxied Cloudflare A records to Lightsail; their public HTTPS health checks returned 200. Lightsail static IP `REDACTED-IP`, firewall 22/80/443; operator alias `ssh zenithgrid-prod` resolves to Lightsail. |
| Lightsail SSH | `ssh zenithgrid-prod` (operator alias; host has no GitHub credentials, so deploy through the off-host Git-bundle shipper). |
| Fedora SSH | `ssh fedora.local` (Tailscale-backed alias; failback host checkout `~/ZenithGrid` has GitHub credentials). |
| Fedora Python services | Fedora `zenithgrid.target` and `zenithgrid-postgres`, `zenithgrid-redis`, `zenithgrid-web`, and `zenithgrid-trader` are stopped and disabled. The target was disabled to prevent its direct `Wants=` from restarting services. Ports 5433/6379/8100/8101 have no listeners. |
| Fedora Rust services | User units `zenithgrid-rs` and `zenithgrid-stream-rs` are stopped and disabled. |
| Fedora data services | PostgreSQL 16 and Valkey are stopped and disabled; files are retained but stale. Fedora `backup-fedora.timer`, `zenith-trader-watchdog.timer`, and `zenithgrid-stack-watchdog.timer` are stopped and disabled. Fedora PostgreSQL had been configured to archive into the shared S3 WAL prefix; it is inactive, leaving Lightsail as sole writer. |
| Fedora web frontend | nginx `:80` behind the Cloudflare Tunnel; source web app is stopped during the approved pause. |
| TLS / DNS / ingress | Cloudflare edge TLS → proxied A records for the five inventoried names → Lightsail nginx `:443` using the origin certificate (Cloudflare SSL mode Full). The names are `bigtruckincrypto.com`, `www.bigtruckincrypto.com`, `bigtruckincryptobot.com`, `www.bigtruckincryptobot.com`, and `tradebot.romerotechsolutions.com`. Fedora retains its Cloudflare Tunnel for failback. CF API token: `~/.config/cloudflared/api-token.env` on the Mac (`CF_API_TOKEN`; 600, never committed). |
| Fedora failback app config | `/home/louis/ZenithGrid/backend/.env` + `.env.banmonitor` (both 600) |
| Code version | Production: Python `v3.63.33`; Rust web `rust-0.9.45`. Rust shadow stream is paused. Read live from Git tags on the host; each checkout must resolve to its deployed tag. |

`PROCESS_ROLE` defaults to `combined`. A `web` process cannot start trading
loops; a `trader` process must own the Redis `zenith:trading-leader` lease.
Never run a second trading role by bypassing that lease or changing its key —
and never run traders on two hosts at once (each host has its own Redis, so
each would acquire the lease and trade; see failback warning below).

## Lightsail target (DORMANT since 2026-11-21; host deleted; historical cutover record)

| Item | Value |
|------|-------|
| Instance | `zenithgrid-xl`, us-east-1a, Ubuntu 24.04, `c_xlarge_1_0` (dedicated 4 vCPU / 8 GB) is production since the 2026-10-26 resize. Python web/trader and Rust web services are active; Rust shadow stream stays paused. Target full-backup timer is enabled after a verified manual run. Static IP `REDACTED-IP` attached (see Host row). Old `zenithgrid-large` (`large_3_0`, 2 vCPU / 8 GB / 160 GB, $44/mo while running) retained rollback-only, app units disabled, fate undecided. Retained snapshot: `zenithgrid-large-fedora-failback-20260924`; pre-app snapshot `zenithgrid-large-cutover-20261023-pre-apps` is available. Snapshot storage is $0.05/GB-month, billed on stored data. |
| Network / SSH | Static IP `REDACTED-IP`, firewall 22/80/443. Operator alias `ssh zenithgrid-prod` resolves to this IP (verified 2026-10-23); the SSH identity stays in the operator's SSH config. The host has **no** GitHub credentials. |
| App services | Native systemd **system** units `zenithgrid-web.service` (`:8100`) + `zenithgrid-trader.service` (`:8101`); native PostgreSQL 16 (`:5432`, db `zenithgrid`, role `zenithgrid_app`) + redis-server (`:6379`). |
| Rust services | Native system units `deployment/lightsail/zenithgrid-rs.service` (`:8200`, web role) and `zenithgrid-stream-rs.service` (shadow namespace, currently paused during Python warmup). Python remains the trader; Rust stream does not place orders or write Python's primary keys. |
| Web / TLS | nginx site `zenithgrid` serves `/var/www/zenithgrid/current`. The release-verified Rust route map sends mapped `/api/` requests to `:8200` with Python `:8100` as fallback; unmapped APIs, `/ws`, and `/static/` use Python. Self-signed origin cert `/etc/ssl/zenithgrid/origin.crt`, Cloudflare SSL mode Full. Current DNS uses the five proxied CF A records → `REDACTED-IP`. |
| App config / backups | App secrets: `/home/ubuntu/ZenithGrid/backend/.env` + `.env.banmonitor` (600). Full backup uses `/home/ubuntu/.config/zenithgrid-backup/backup-db.env` (password-free URL), `pgpass` (600), and the host-only `aws-creds`; WAL uses postgres-owned `/var/lib/postgresql/.aws-creds`. Target `zenithgrid_app` password is per-host and must not be copied from Fedora. |

(History) Fedora's DB copy went stale while Lightsail was live; the 2026-11-21
failback used a fresh dump and restore (see PRODUCTION_HOST_SWITCH.md), never
booting stale data into a live trader.

## Tagged release procedure (fedora.local, current production)

1. Merge the release branch into `main` (the v5 line prod runs) with `--no-ff`, tag
   `vX.Y.Z` on the merge commit, push `main` plus the tag, confirm clean. Bump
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

## Tagged release procedure (Lightsail, DORMANT since 2026-11-21)

Kept for a possible future Lightsail return; there is no Lightsail host today.

1. Merge the release branch into `release/v3.x` (the v3 line prod runs), tag,
   forward-merge `release/v3.x` into `main`, push both plus the tag, confirm clean. Bump the
   `version`/`updated` header in `docs/architecture/index.json` and verify with
   `python scripts/check_version_consistency.py` (exit 0).
2. Lightsail has no GitHub credentials and its `origin` points to its own
   checkout. Do not run `git fetch origin` there. From the clean tagged
   workstation checkout, use the canonical shipper; it builds the frontend
   off-host, transfers a Git bundle containing the exact tag, verifies and
   checks out that tag without removing untracked host files, then publishes
   the immutable frontend artifact:

   ```bash
   SSH_TARGET=zenithgrid-prod bash deployment/ship-lightsail.sh vX.Y.Z --web-only
   ```

   Select the restart scope deliberately: `--frontend-only` restarts no app
   service; `--web-only` restarts Python web only and preserves trader warmup;
   `--app-only` restarts Python web and trader without running migrations;
   `--backend` stops both application roles, runs migrations, and starts them.
   The branding release has no schema migration, so use `--web-only` to avoid
   resetting trader warmup. The shipper verifies the restarted role reports
   the requested tag. Backend health checks wait up to 420 seconds by default
   for trader startup; set `HEALTH_TIMEOUT_SECONDS` to override this bound.
   Passing health is only a startup gate: continue to monitor warmup and fresh
   account-scoped trading activity before declaring the deploy successful.
3. Ship the exact Rust tag with the Lightsail native-systemd shipper, passing
   the Python release tag expected by the host's shared version endpoint:

   ```bash
   SSH_TARGET=zenithgrid-prod bash deployment/rust/ship-rust-lightsail.sh \
     rust-X.Y.Z vX.Y.Z --require-brand-image
   ```

   This builds static Linux binaries off-host, generates the nginx Rust route
   map from the exact tag's parity ledger, verifies checksums, stages an
   immutable release in a unique directory, refuses to replace an existing
   Rust tag directory, and restarts only `zenithgrid-rs.service`. The activator
   installs that map, runs `nginx -t`, reloads nginx, and restores the prior map
   if validation or reload fails. `--require-brand-image` makes the health gate
   require the private login image for this branding release; omit it for Rust
   releases that do not change branding. It does not start the Rust shadow
   stream or restart the Python trader. Do not use
   `deployment/rust/ship-rust.sh` on Lightsail; that path activates Fedora user
   units inside Distrobox.
4. If Python dependencies changed, install them in the host venv before the
   web-only restart. This branding change adds no Python dependency or schema.
5. For a schema migration, verify a current backup, stop both systemd roles,
   migrate against the database alone, and restart only after migration
   success. Never migrate against running application processes.
6. Verify Python web `:8100`, trader `:8101`, Rust web `:8200`, and public
   ingress. A web-only deployment intentionally leaves the trader's reported
   code version unchanged until its next planned restart. For branding, confirm
   `/api/brand` contains the expected S3 configuration and the image route
   returns the expected `image/*` content type; then visually reload the
   production login page.
7. A previous leader lease can briefly delay trader startup (default TTL 30
   seconds). Inspect logs and TTL read-only, allow the normal retry, and never
   delete the lease. For stream releases, check fresh stream health and
   account-scoped bot telemetry after the trader's start time; stale Redis
   counters do not prove the new process evaluated pairs.
8. After the required Ubuntu kernel reboot, recheck enabled units and verify
   Python and Rust health, then start `scripts/watch_warmup.py` against the
   new trader process and keep it running until warmup completes. The current
   rollout intentionally batches the restart with the pending package reboot.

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
exist on Fedora (the S3 backup timer is RETIRED; backups are the laptop pull in DB_BACKUPS.md) — re-run that page's host setup if prod ever moves again.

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
# Fedora production uses STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300 (the proven value;
# earlier text said 360). The 5/s physical pacer + 429 backoff stay the real ceiling.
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
STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300
STREAM_REPAIR_INTERVAL_SECONDS=60
```

Watch during warmup: per-bot `coverage_pct` and `warming` counts in
`zenith:market-stream:bot-telemetry:*`, the `repair` owner limit in the
budget snapshot (should read ~200+ on `standard`, 1 on `conservative`), and
`Public API rate-limited (429)` log lines — a 429 means Coinbase, not the
profile, is now the meter, which is the intended ceiling.

### Native canonical candles in Rust

`ZENITH_STREAM_NATIVE_CANONICAL=true` (default off; `1`/`true` only) makes `zenith-stream` take the slow timeframes (5m/15m/1h/6h) from Coinbase's native candles instead of rolling them up from 1m, matching Coinbase's own values. It is the twin of Python's `STREAM_NATIVE_CANONICAL`; set both together. The unit file does not set it; prod flips it via the environment.

### Sharing the public REST cap with Rust

The default keeps the Python and Rust market-stream budgets process-local.
When preparing a Rust shadow run, enable the Redis coordinator in both
processes with `ZENITH_STREAM_SHARED_REST_BUDGET_ENABLED=true`. Python reads
that setting from `Settings`; `zenith-stream` reads the same environment
variable. Both processes must use the same Redis database and keep their
existing REST-cap settings aligned. The coordinator uses the smaller recently
observed cap and the longer spacing, so a config mismatch tightens the shared
gate rather than raising it. It shares rolling-window reservations, minimum
spacing, and a 60-second 429 cooldown. A Redis error blocks the coordinated
REST request. Keep the setting unset until both processes are configured;
enabling only one side cannot coordinate calls made by the other.

This budget change does not approve stream activation. Candle agreement, feed
canary, rollback drill, and cross-process verification remain separate
cutover gates in [the stream plan](STREAM_CUTOVER_PLAN.md).

## Operational commands

On Linux, `./service.sh status` checks known Python web and trader, Rust web
and stream, and nginx units in both the system and current user's systemd
managers, including known legacy combined units. An unknown nginx mode does
not imply that the backend is stopped. Unit status alone is not readiness:
verify the role-specific health endpoints and stream telemetry as described in
the tagged release procedure. On Fedora, the distrobox orphan-process check
after restarts is a separate step.

fedora.local (current production since 2026-11-21):

- Logs: `journalctl --user -u zenithgrid-web -f` and `journalctl --user -u zenithgrid-trader -f`
- Leader lease (read-only): `distrobox enter zenith-box --no-tty -- valkey-cli get zenith:trading-leader`
- Stream health: `distrobox enter zenith-box --no-tty -- valkey-cli get zenith:market-stream:health`
- Unit state: `systemctl --user status zenithgrid.target` and `systemctl --user list-units 'zenithgrid*'`
- Distrobox commands with nested quotes fail: write the script to a file and run `distrobox enter zenith-box --no-tty -- bash file`.

Lightsail (DORMANT since 2026-11-21, host deleted; kept for a possible return):

- Web logs: `sudo journalctl -u zenithgrid-web.service -f`
- Trader logs: `sudo journalctl -u zenithgrid-trader.service -f`
- Leader lease (read-only): `redis-cli -h 127.0.0.1 get zenith:trading-leader`
- Stream health: `redis-cli -h 127.0.0.1 get zenith:market-stream:health`
- Watchdog startup grace: `deployment/zenithgrid-watchdog.sh` (see script
  header for the exact grace semantics before wiring any timer).

## Failback to fedora.local

**Historical record (2026-09-24; repeated 2026-11-21).** The steps below record
the earlier return to fedora.local. Production is on fedora.local again as of
2026-11-21 (see [PRODUCTION_HOST_SWITCH.md](PRODUCTION_HOST_SWITCH.md) for the
2026-11-21 sequence and lessons); use these steps in reverse for any future
move, preferably through the `switch_bigtruckincrypto_to` skill.

> **Split-brain warning:** each host has its own Redis, so the trading-leader
> lease does NOT protect across hosts. **Stop the Lightsail trader (and web)
> before starting anything on fedora, and stop fedora's manager before
> starting anything on Lightsail.** Two live traders will both trade.

Delta to translate between the hosts:

| Setting | Lightsail (DORMANT, deleted 2026-11-21) | fedora.local (current production) |
|---------|--------------------|----------------------|
| `DATABASE_URL` host/port | `127.0.0.1:5432` | `127.0.0.1:5433` (zenith-box port; role password is per-host, keep each host's `.env` matched to its own role) |
| `.env.banmonitor` | Identical file, works on both | Untouched original in place |
| Services | System units `zenithgrid-web` / `zenithgrid-trader` | User units under `zenithgrid.target` (`zenithgrid-postgres`, `zenithgrid-redis`, `zenithgrid-web`, `zenithgrid-trader`; the 2026-09 `zenithgrid-local` manager is legacy) |
| Cache | redis-server :6379 | Valkey :6379 (same protocol/port) |
| nginx/TLS | :443 origin cert, CF Full | plain :80 behind Cloudflare Tunnel |
| DNS | CF A records → `REDACTED-IP` (proxied) | CF CNAMEs → `REDACTED-TUNNEL-ID.cfargotunnel.com` (proxied) for `@`+`www` on both domains |

Failback steps (as run 2026-09-24):

1. On the source: stop web+trader, then `pg_dump -Fc` the `zenithgrid` DB
   and move it to the operator laptop (RETIRED S3 path: `s3://REDACTED-BACKUP-BUCKET/zenithgrid/failback/` no longer exists; the bucket was wiped 2026-11-28). Use the laptop pull's `-Fd` dump (DB_BACKUPS.md) as the source of truth. (`chmod 600` on any local
   copy; never print secrets or keys.)
2. Snapshot discipline: snapshot only AFTER trading stops, with app units
   disabled, so a restored snapshot can never boot into a live trader.
3. On the target: wake the box, start its Postgres, pull + restore the dump,
   verify row counts (open positions, bots) against pre-stop counts, confirm
   `.env` is still the untouched original.
4. Enable + start the target stack; verify **both** health endpoints report
   the intended version and roles.
5. Flip the four `@`/`www` Cloudflare records on the two trading domains and
   the `tradebot.romerotechsolutions.com` alias to the target ingress. Confirm
   the operator's approved scope before changing that fifth alias.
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


### Candle-history recovery before the v3.63.39 trader restart

Follow the [host-switch checklist](PRODUCTION_HOST_SWITCH.md) for any host move;
this release stayed on Lightsail (historical; production is fedora.local since 2026-11-21). Keep financial database backups/WAL healthy.
Archive retained Redis histories read-only with the reviewed reconciliation tool
into a private directory, validate checksums offline and copy the archive
off-host. A bounded/partial archive does not prove the volatile queue is covered.
The restore tool must validate first and insert missing market candles only
under the full exchange/product/timeframe/start key, never replace existing rows.
Stop the trading writer before the planned restore/restart; keep Rust stream
paused and never bypass leases. Record old/new process identities and any
remaining checkpoint/history counts, then start warmup tracking immediately.
Verify repair of uncovered tails and fresh account-scoped progress after boot.
Do not call an archive, healthy endpoint or source GO production recovery.
