# Production Host Switch Checklist

This is the canonical end-to-end checklist for moving ZenithGrid production
between `fedora.local` and Lightsail, in either direction (production is on fedora.local since 2026-11-21; Lightsail is deleted). Keep host-specific
commands, service names, ports, backup paths, and ingress details in
[`DEPLOYMENT.md`](DEPLOYMENT.md) and [`DB_BACKUPS.md`](DB_BACKUPS.md); update
this checklist whenever a real cutover reveals a missing prerequisite.
Migration orchestration should implement these stages as resumable states with
explicit gates, not as one opaque command.

> **As of 2026-11-21 production is on fedora.local.** Lightsail was deleted that
> day (cost). The Lightsail-target sections below ("Promotion to Lightsail", the
> `ship-*-lightsail.sh` tooling, the `zenithgrid-prod` alias and `98.82.198.202`
> IP) are DORMANT: kept as a runbook for a possible future Lightsail return, not
> a description of current state. The 2026-11-21 Lightsail-to-Fedora move is
> recorded under "Failback to Fedora.local" below.

## Current production status

The current host, versions, warmup state, branding readiness, reboot requirement,
and deployment verification status live in [`DEPLOYMENT.md`](DEPLOYMENT.md).
This document remains the durable host-switch checklist; record newly discovered
switch prerequisites here, and keep time-sensitive execution notes out of the
checklist.

Historical execution observations follow for incident context (all of them predate the 2026-11-21 return to fedora.local).

The earlier observations below are historical snapshots. The chronology is
retained to explain the package reboot and warmup decisions.

### Follow-up observation (2026-10-24 01:22 UTC)

- The trader process had restarted and was still restoring history; once
  startup completed, `:8101/api/health` returned HTTP 200 with role `trader`,
  and the Rust web health endpoint on `:8200` returned HTTP 200. The stream
  health timestamp was fresh with 10,706 messages, zero sequence gaps, and no
  429 events at the sample. Python warmup had restarted at 9.2% (489/3,117
  series ready, 1,420 gaps); no trade row had been recorded in the preceding
  hour, and the trader health initially showed no bot cycles. Continue the
  watcher and do not call warmup/trading gates complete from this sample.
- The operator began an Ubuntu `apt upgrade` on production. Do not deploy or
  restart services until package activity has ended, systemd has no pending
  jobs, and post-upgrade health has been rechecked.

### Package-upgrade follow-up (2026-10-24 01:33 UTC)

- The operator reported the upgrade complete. Read-only checks found no active
  apt/dpkg transaction and no systemd jobs. `needrestart -b` reports the
  installed kernel is `7.0.0-1012-aws` while `7.0.0-1014-aws` is installed,
  and `/var/run/reboot-required` is present. The host reboot remains pending.
- At 01:32 UTC, Python web and Rust web health returned 200, but the trader
  process had just restarted and was still restoring history; `:8101` was not
  listening yet. A warmup sample showed 7.1% progress, 490 gaps, 0 REST 429s,
  and 0 completed evaluations. Keep monitoring; schedule the required host
  reboot only after trader readiness and warmup/trading are stable, then
  restart warmup monitoring from the new process start.
- The watcher reached 7.8% by 01:40 UTC, with history gaps decreasing to 591
  and 0 REST 429s. Active live gaps rose to 9 and the trader log showed one
  blocked evaluation per minute in the recent samples. Evaluation count is
  increasing, but fresh trading remains unconfirmed; keep the rollout held.

### Health regression and release gate (2026-10-24 02:55 UTC)

- The package transaction and systemd jobs remain clear; the host is running,
  has no failed units, OOM events, or disk pressure. Python web/trader and Rust
  web return HTTP 200. The required kernel reboot is still pending.
- Trader logs now show repeated blocked evaluation snapshots, bot cycles stale
  by about 300 seconds, and delayed candle checkpoint delivery. Latest trade
  row is 23:31 UTC; fresh trading is unverified. The Rust shadow stream remains
  paused under the existing independent REST-budget safety gate.
- Warmup briefly reached 14.9%, four history gaps, and zero live gaps at 02:01,
  then regressed at 02:02 to 503 gaps/20 live gaps. At 02:03 it measured 13.8%,
  426 gaps/16 live gaps, zero 429s, and one blocked evaluation per minute.
  By 02:29 it had recovered to 20.5%, 33 history gaps, and zero live gaps,
  but one blocked evaluation/minute continues and the latest trade row remains
  23:31 UTC. Keep watching and diagnose the trader/data path before reboot or
  deploy.
- Local release gates: v3 selected critical path 10,255 passed, 88 skipped,
  3 xfailed; Rust fmt, Clippy with warnings denied, and cargo tests passed.
  Full Rust differential parity finished 2,321 passed/1 failed: malformed
  `x..y` filename response differs (Python 400 Invalid filename, Rust 404 Image
  not found). Rust now matches filename behavior, applies Python's `.gif`,
  `.ico`, `.jpeg`, `.jpg`, `.png`, `.svg`, `.webp` allowlist before cache/S3
  access, and matches hidden `.jpg` suffix behavior. Independent review found
  no remaining S3 security blocker. Focused tests (14 unit, 4 HTTP, 9 parity)
  and cargo gates pass; final full differential parity completed with 2,326
  passed and zero failures.
  These do not override the live production health gate.
- The active Lightsail web, trader, and Rust web services were initially
  disabled at boot. They are now enabled and remain active; PostgreSQL,
  Redis, nginx, and the database-backup timer were already enabled. The paused
  Rust shadow-stream unit remains disabled. Before a planned reboot, verify
  this exact enablement split again and verify Fedora still has no trader.
- Branding is confirmed not deployed: host checkout is `v3.63.28` and
  `/api/brand` via Python, Rust, and public ingress returns the default JSON
  with no login-background URL. The private bucket's `brand.json` references
  `hero.jpg`; app code must load it before the UI can show that image. The
  configured app IAM user in `.env` can read both private objects (verified
  with the app's credential path). The host shell's AWS CLI uses the Lightsail
  instance role, which is not granted access and correctly gets 403.
- The host did not reboot: it still runs kernel `7.0.0-1012-aws` and the
  reboot flag remains. The trader exited at 02:48 (status 70), then failed
  startup at 02:51 because stream route reconciliation was `busy`; systemd
  retried, and `:8101` returned HTTP 200 by 02:53. No lease was modified.
  Warmup restarted from the new process; by 03:07 it was 13.2%, 245 history
  gaps, 20 live gaps, zero 429s, one blocked evaluation/minute, and 92 completed
  evaluations. The timeout-resilient watcher is active. Keep reboot held until
  recovery is stable.

The approved Fedora → Lightsail move is in its post-DNS verification stage; use
this record as cutover state, then continue the reusable checklist below.

- Fedora trader was unexpectedly active even though disabled. It has now been
  stopped; Fedora Python/Rust app units, PostgreSQL, Valkey, and the backup
  timer are confirmed stopped/disabled. Recheck active state immediately before
  target trader start; disabled-at-boot is not proof that a process is stopped.
- Lightsail snapshot `zenithgrid-large-cutover-20261023-pre-apps` is available.
  PostgreSQL, Redis, nginx, Python web/trader, Rust web, and the backup timer
  are active; the Rust shadow stream is paused. Only the trader owns execution. DNS has been switched for the five inventoried production hostnames; all
  public HTTPS health checks returned 200.
- The 120/min canonical-close setting rejected startup for the restored bot
  universe. The live Fedora config ran at 300/min. Lightsail now uses 300/min
  for Python and Rust while keeping conservative REST warmup limits; its trader
  started successfully. This is a measured prerequisite, not a general
  recommendation to raise REST limits.
- Rust web live-parity smoke passed 129/129 comparable GET routes. Rust stream
  uses its separate `ZENITH_STREAM_*` controls; the unit was corrected from
  its 12-shard default to the conservative 6-shard setting before following
  requirements.
- The first warmup watcher raised ATTENTION at 00:38 UTC, then recorded three
  Coinbase 429s by 00:41; the effective budget fell to 153/minute. Python
  warmup had stalled near 13%, with 493 gaps and 0 live gaps. Rust shadow had 17 REST repair jobs
  in flight on an independent per-process budget, so it was paused at 00:42 to
  protect Python trading and warmup. The next two samples had no additional 429; the latest reached progress
  16.7%, gaps 152, and evaluations 107 (41→89→107). Python web/trader
  and Rust web remain active. Continue sampling; restart Rust shadow only after
  Python warmup stabilizes and its aggregate REST effect is planned.
  The trader health reports 3 bot cycles with one completed cycle each, no recent
  timeouts, but there are no fresh trade rows yet. Product 400/404 errors also
  appeared for some bot-configured markets. Keep monitoring; require completed
  warmup and fresh trades before declaring the move complete.
- Target full backup succeeded through the password-free backup URL plus
  mode-600 `PGPASSFILE`: S3 object `zenithgrid/daily/zenithgrid-2026-10-24.dump`,
  369,785,716 bytes. Target backup timer is enabled. A process-argument
  exposure during manual troubleshooting required rotating the target DB role
  password; both target checkout `.env` files and the protected pgpass now
  contain only the rotated target credential. Fedora credentials remain
  independent.

## Invariants and stop conditions

- At most one host may run a trading role. The Redis leader lease is local to
  each host and does not prevent cross-host split brain. When Python and Rust
  market streams run in shadow/primary side-by-side, their public Coinbase REST
  budgets are process-local; do not assume they share a global limit. During
  warmup, monitor aggregate REST demand and pause the non-trading shadow stream
  if it causes 429s until a coordinated budget is available.
- Never start a target trader until the source trader is stopped and the
  source app units are disabled. Never restore over a target database while
  an app or backup job can connect to it.
- Never let both PostgreSQL hosts archive to the shared
  `s3://zenithgrid-db-backups/zenithgrid/wal/` prefix. WAL segment names can
  collide. Stop and disable the source PostgreSQL service and backup timer
  after the final dump, before enabling target WAL archiving.
- Use S3 as the host-to-host relay for database dumps. Do not route a
  multi-gigabyte dump through the operator laptop. The Mac is on a cell tether:
  all large files go host to S3 to host, never through the operator laptop.
- Take a Lightsail snapshot only after traders and app services are stopped
  and disabled. For promotion to Lightsail, take the new safety snapshot after
  the final DB restore and before enabling target app units. Retain the
  pre-existing snapshot unless the operator separately approves deletion.
- Lightsail is a native Ubuntu deployment: systemd system units, PostgreSQL,
  Redis, nginx, Python, and Rust run directly on the VM. Do not use Distrobox
  on Lightsail. Fedora's Distrobox layout is specific to `fedora.local`.
- Stop if source health/trading is not understood, the final S3 object cannot
  be verified, row counts differ, target secrets/config are incomplete,
  required health/parity checks fail, or public DNS cannot be verified.

## Record before each cutover

- [ ] Record source, target, UTC start time, exact deployed Python and Rust
  tags, and the approval for the trading pause, snapshot retention, source
  end-state, and DNS timing.
- [ ] Record source `/api/health` roles and versions, latest trade time,
  recent trade count, bot count, open-position count, and PostgreSQL table
  counts needed for restore verification.
- [ ] Record stream warmup progress, live gaps, rate-limit events, and
  evaluation progress, plus Coinbase invalid-product HTTP 400/404 errors.
  Confirm which failures predate the switch. Start a watcher for the target
  immediately after any restart that resets warmup; keep watching through
  completion and fresh trading.
- [ ] Confirm current source and target service states, database versions,
  disk and memory headroom, backup timer state, WAL `archive_mode` and
  `archive_command`, and the exact credential file paths and permissions.
- [ ] Before any package or service restart, confirm no `apt`, `dpkg`, or
  unattended-upgrade transaction is active and `systemctl list-jobs` is empty.
  Record `/var/run/reboot-required` and `needrestart -b`; if a host reboot is
  required, schedule it only after the trader and warmup state are understood,
  verify every required active target unit is enabled at boot (including web,
  trader, Rust web, and the backup timer; keep the paused Rust shadow stream
  disabled), then verify the restart and track warmup from its new start.
- [ ] Verify that a recent S3 full dump exists with `HeadObject`, record its
  size and timestamp, and verify recent WAL objects. The migration dump below
  is still required because the recent full may predate the service stop.
- [ ] Verify the immutable release artifacts locally. Fedora uses versioned
  v3 tags; Rust uses its `rust-X.Y.Z` tag. Lightsail has no GitHub credentials,
  so deploy a verified artifact or Git bundle rather than relying on remote
  `git fetch`.
- [ ] Verify the operator SSH aliases before use. The (former) Lightsail production
  alias was `ssh zenithgrid-prod` (`98.82.198.202`; both gone since 2026-11-21).
  The Fedora production alias is `ssh fedora.local` (Tailscale-backed); keep SSH
  identity configuration on the operator workstation.
- [ ] Inventory every app hostname and DNS record. Current production records
  (since 2026-11-21 proxied CNAMEs to the Fedora tunnel; previously A records)
  are five proxied Cloudflare records: `bigtruckincrypto.com`,
  `www.bigtruckincrypto.com`, `bigtruckincryptobot.com`,
  `www.bigtruckincryptobot.com`, and `tradebot.romerotechsolutions.com`.
  `bigtruckingcrypto.com` (with an extra `g`) returned NXDOMAIN on 2026-10-23;
  do not create it as part of a host switch. DNS simplification is separate
  work.
- [ ] Ensure the required target backup IAM key is dedicated to that host,
  stored in its host-specific mode-600 file, and validated without printing
  credentials. Never reuse the Fedora key on Lightsail or vice versa.

## Promotion to Lightsail (DORMANT since 2026-11-21; Lightsail deleted for cost)

### 1. Quiesce Fedora and make the final dump

- [ ] Stop and disable Fedora Python web/trader and Rust web/stream user units.
  Keep PostgreSQL and Valkey available until the dump completes.
- [ ] Check for remaining ZenithGrid Uvicorn/Rust processes inside
  `zenith-box`; only stop confirmed ZenithGrid processes. Fedora may host
  unrelated Distrobox applications. A stopped wrapper can show systemd
  `failed` with exit 143 after SIGTERM; inspect its journal and confirm no app
  process remains instead of treating the label alone as proof of failure.
- [ ] Run a final custom-format `pg_dump -Fc` from the Fedora host after app
  roles have stopped. Upload it from Fedora to a unique S3 cutover prefix;
  record the key, byte size, ETag, and `HeadObject` result. Verify it is
  readable by `pg_restore --list` before restore.
- [ ] After that dump is verified, stop and disable Fedora PostgreSQL,
  Valkey, and the Fedora backup timer. Keep the host and on-disk data for
  rollback. This also prevents Fedora WAL from writing to the shared prefix.

### 2. Prepare Lightsail without starting application roles

- [ ] Start the stopped instance only after Fedora has no trading process.
- [ ] Verify the Ubuntu instance, static IP, firewall, free disk/memory,
  PostgreSQL 16, Redis, nginx, existing app-unit enablement, and the target's
  dedicated AWS backup credentials. Keep Python/Rust app services disabled.
- [ ] Inspect the existing checkout before changing it. If it is dirty,
  staged, contains untracked deployment files, or its tag is stale, preserve
  it under a dated rollback name; do not `git checkout` over it. This was
  observed on the 2026-10-23 standby (reported v3.53.3 with staged deletions
  and untracked files). Install a clean tagged checkout from a verified
  artifact/bundle, retaining `.env`, `.env.banmonitor`, and the old checkout
  until the new version is verified.
- [ ] Inventory runtime artifacts outside Git on the source host before the
  switch, including model weights and locally downloaded assets. Copy any
  required assets to the target and compare SHA-256 hashes. On 2026-10-24,
  Lightsail lacked the source's 115 MB `backend/tts_models` Kokoro model and
  voice file; without them read-aloud returns 503 if the external TTS fallback
  is unavailable.
- [ ] Compare the target virtualenv with the deployed tag's
  `backend/requirements.txt`. On 2026-10-23 the standby venv was 648 MB and
  the requirements had changed since its checked-out v3.53.3 tag; update the
  native venv from the target tag and verify the environment before enabling
  services.
- [ ] Transfer current secrets from `.env` and `.env.banmonitor` over SSH with
  restrictive permissions; do not print them or commit them. Merge the
  target's host-specific runtime settings instead of copying the source files
  wholesale. `DATABASE_URL` credentials are per-host: retain the target's
  database role password from its secure config (or change the target role in
  lockstep); never copy the source password blindly. Reconcile endpoints:
  Fedora uses `localhost:5433`; Lightsail PostgreSQL is `127.0.0.1:5432`. Set
  ownership to `ubuntu:ubuntu`, mode `600`, and verify only
  variable names/endpoints, never secret values. Prove database auth with the
  target backup before starting app roles.
- [ ] Configure the shared private brand source in the target `.env`:
  `ZENITH_BRANDING_S3_BUCKET=zenithgrid-branding-337185442097`, an empty
  `ZENITH_BRANDING_S3_PREFIX`, and `ZENITH_BRANDING_S3_REGION=us-east-1`.
  Verify the target's runtime IAM identity has `s3:GetObject` for the bucket;
  verify all Block Public Access settings remain enabled and anonymous object
  reads return 403. Never make the bucket or objects public. The API proxies
  brand images for browser use.
- [ ] Apply the Lightsail conservative warmup overlay to both `.env` and the
  systemd `EnvironmentFile`, since process environment overrides dotenv:
  `STREAM_REST_PROFILE=conservative`, `STREAM_CONNECTION_SHARDS=6`,
  `STREAM_EVALUATION_WORKERS=4`,
  `STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300`, and
  `STREAM_REPAIR_INTERVAL_SECONDS=60`. Python reads these settings from its
  dotenv/systemd EnvironmentFile. Rust stream has a separate configuration
  namespace: set and verify `ZENITH_STREAM_SHARDS=6`,
  `ZENITH_STREAM_CANONICAL_CLOSE_REQUESTS_PER_MINUTE=300`,
  `ZENITH_STREAM_REPAIR_INTERVAL_SECONDS=60`, and
  `ZENITH_STREAM_REST_PROFILE=conservative` in its system unit. Rust defaults
  to 12 shards, so copying the Python overlay alone is insufficient. The
  A 120/minute target setting failed startup: this restored bot universe
  requires more than 115 canonical transports after repair/replay reservations.
  The live Fedora trader used 300/minute and started successfully; use 300 on
  Lightsail while retaining the conservative REST profile, then require the
  same startup capacity guard to pass. The reverse move uses the Fedora
  `standard` profile from `DEPLOYMENT.md` and must explicitly reconcile the
  Rust unit values too.
- [ ] Stop the Lightsail backup timer and confirm every combined, Python, and
  Rust app unit is stopped/disabled before touching its existing database.
  Keep native PostgreSQL and Redis available for restore.
- [ ] Restore the final S3 dump into a freshly created `zenithgrid` database
  owned by `zenithgrid_app`. Compare recorded user/account/bot/trade/order/
  position counts, including open positions, and verify the expected schema
  revision before app start.
- [ ] After restore and WAL proof, issue a PostgreSQL checkpoint and stop
  PostgreSQL, Redis, and nginx for a clean snapshot point. Keep every app unit
  disabled. Create the new Lightsail safety snapshot and wait until AWS marks
  it `available`; retain the old
  `zenithgrid-large-fedora-failback-20260924` snapshot.
- [ ] Once the snapshot is available, restart PostgreSQL, Redis, and nginx,
  leaving Python and Rust app units disabled until application preflight is
  complete.

### 3. Install native services and prove readiness

- [ ] Install/enable Python web and trader as native systemd system units
  (`:8100` and `:8101`), plus the Rust web unit (`:8200`). Keep the Rust
  shadow-stream unit stopped unless the aggregate REST budget has been reviewed
  and warmup is stable; if started, it must stay in `shadow` and must never
  write primary keys or trade. If REST 429s rise, pause the shadow stream and
  prioritize Python warmup.
- [ ] Install the Lightsail nginx site with the exact Rust release's route map.
  Keep Python as fallback for unmapped paths and when Rust is unavailable. Run
  `nginx -t` before reload. Do not install Fedora's loopback-only tunnel nginx
  config on Lightsail; the Lightsail origin uses its native TLS site behind
  Cloudflare.
- [ ] Keep the release route map and Rust binary from the same tagged artifact.
  Use `deployment/rust/ship-rust-lightsail.sh`: it generates the map from that
  tag's `parity/route_ledger.json`, verifies its checksum, activates the native
  systemd Rust unit, tests/reloads nginx, and restores the prior map on failure.
  `deployment/rust/activate-rust-release.sh` targets Fedora user units; never
  aim it at Lightsail.
- [ ] Run the read-only Rust live-parity smoke against Python `:8100` and Rust
  `:8200` before enabling mapped routes. Verify mapped requests through nginx
  report the Rust backend and fallback routes still reach Python.
- [ ] Configure the Lightsail full-backup timer and PostgreSQL WAL archive
  command using Lightsail's own credentials: full backup file under
  `/home/ubuntu/.config/zenithgrid-backup/aws-creds`; WAL credentials under
  `/var/lib/postgresql/.aws-creds` owned by `postgres`, mode `600`. Confirm
  `archive_mode=on`, force `pg_switch_wal()`, and verify the new segment in
  S3. Never leave the Fedora WAL writer enabled at the same time.
- [ ] Start target Python web/trader and Rust web units. Start Rust shadow only
  after the REST-budget and warmup gate above passes. Verify both Python health
  roles and versions, Rust health, database connectivity, nginx route behavior,
  and fresh account-scoped bot telemetry. If shadow is running, also verify a
  fresh shadow-stream health timestamp with messages and zero pipeline errors.
- [ ] Run and verify a manual target full backup; verify the timer is enabled.
  Once target backup/WAL are proven, keep Fedora's full-backup timer disabled
  so it cannot replace the current daily dump with stale source data.
- [ ] Watch target warmup after startup. Report regressions, gaps, 429s,
  blocked evaluations, or plateaus as they happen. Require warmup completion
  and fresh trading before calling the move successful.
  `scripts/watch_warmup.py --host <ssh-alias> --log /tmp/warmup.log` supports
  Lightsail systemd/Redis and Fedora Distrobox/Valkey layouts.

### 4. Move public traffic and safe-state Fedora

- [ ] After target gates pass, update exactly the five inventoried Cloudflare
  records to the Lightsail static IP, preserving proxy status and any
  unrelated DNS records. Verify the API and frontend publicly over HTTPS for
  all five hostnames.
- [ ] Confirm fresh trades on Lightsail and verify the Fedora trader remains
  disabled. Stop/disable Fedora PostgreSQL, Valkey, Rust, Python, and backup
  timer units; retain the Fedora host and its data as the rollback source.
- [ ] Record final tags, row counts, snapshot IDs, backup/WAL proof, DNS state,
  public health, warmup/trading state, service enablement, and monthly cost
  delta in `DEPLOYMENT.md`, `DB_BACKUPS.md`, and `HANDOFF.md`.

## Failback to Fedora.local

Use the same single-writer sequence in reverse; do not boot a stale Fedora
database and start its trader.

- [ ] Record Lightsail health/trading and row counts; stop/disable its Python
  web/trader and Rust web/stream system units.
- [ ] Take a final Lightsail `pg_dump -Fc` after app stop and upload it from
  Lightsail to a unique S3 cutover prefix (use `aws s3 cp --only-show-errors`;
  `-q` is not valid in this AWS CLI). Verify size (HeadObject), ETag, and readability.
- [ ] Stop/disable Lightsail PostgreSQL, Redis, and its backup timer before
  Fedora PostgreSQL is allowed to archive WAL to the shared prefix. Preserve
  the stopped Lightsail instance and snapshots unless separately directed.
  Note: a stopped Lightsail instance keeps billing until it is deleted.
- [ ] Ensure Fedora's `zenith-box` Distrobox exists; start only its native
  Fedora user-unit wrappers for PostgreSQL and Valkey, then restore the S3
  dump on port `5433`. Fedora PostgreSQL runs as the mapped `louis` user, so
  both full-backup and WAL commands use the mode-600 host file
  `/home/louis/.config/zenithgrid-backup/aws-creds`; do not create a duplicate
  postgres-owned credential file.
- [ ] Compare DB row counts/schema, copy the current tagged code and secure
  config, verify Python dependencies, and install/verify Fedora user units
  under `zenithgrid.target`. Rust units run as user services in the Fedora
  topology; Distrobox process wrappers need `--no-tty` for noninteractive
  jobs, and orphan checks must only target ZenithGrid processes.
- [ ] Set and verify Fedora's `ZENITH_BRANDING_S3_BUCKET`,
  `ZENITH_BRANDING_S3_PREFIX`, and `ZENITH_BRANDING_S3_REGION` values and
  read-only S3 access to the private brand bucket before starting web roles.
- [ ] Configure and verify Fedora WAL archive settings and full-backup timer.
  Confirm `archive_command` uses the host credential path and test a forced
  WAL segment in S3 before enabling target app roles.
- [ ] Install Fedora's loopback-only nginx config and Rust route map, verify
  Rust live parity, and start Python web/trader plus Rust web/shadow units.
  Keep Lightsail app/database/backup units stopped and disabled.
- [ ] Verify both health roles, fresh stream telemetry, account-scoped bot
  telemetry, warmup completion, and fresh trading before switching DNS.
- [ ] Change the same five Cloudflare records back to the Fedora tunnel
  CNAME, verify all five public HTTPS names, and keep Lightsail app services
  disabled. Re-enable Fedora full-backup timer only after its manual backup
  and WAL checks pass.
- [ ] Record final state and update the same architecture/runbook documents.

### Observations: Lightsail to Fedora failback (2026-11-21)

Production moved from Lightsail `zenithgrid-xl` back to fedora.local for cost
(about $84/month plus a 160 GB snapshot). Sequence executed:

1. Preflight, then compare secrets by hashing variable values and printing only
   names. Only `DATABASE_URL` and the canonical-close setting differed, so no
   secret rotation was needed.
2. Non-disruptive Fedora prep (checkout, dependencies, frontend) while
   Lightsail kept trading.
3. Stop Lightsail apps; final `pg_dump -Fc`; upload to S3
   (`s3://zenithgrid-db-backups/zenithgrid/cutover-20261121/zenithgrid-final.dump`,
   723,329,686 bytes) with `aws s3 cp --only-show-errors` (`-q` is not valid in
   this AWS CLI); HeadObject size check; download on Fedora and compare sha256.
4. Rename the old Fedora DB (kept as `zenithgrid_stale_20261121`), create a fresh
   DB owned by `zenithgrid_app`, `pg_restore -O --role=zenithgrid_app -j4`, and
   an exact per-table row-count diff via `query_to_xml` (76 tables matched; 13
   users, 15 accounts, 32 bots, 4,072 positions, 10,396 trades).
5. Stop Lightsail PostgreSQL, Redis and the backup timer so only Fedora archives
   WAL; start Fedora web, then trader; start the warmup watcher immediately;
   force `pg_switch_wal` and verify the archive object.
6. DNS: change all five names from proxied A records to proxied CNAMEs to the
   Fedora tunnel via a Cloudflare PUT. The two `www` names showed 502 for a
   minute or two while Cloudflare propagated. Verify public HTTPS on all five.
7. Delete Lightsail: `delete-instance` auto-detaches the static IP, then
   `release-static-ip` explicitly (`delete-static-ip` did not remove it), then
   `delete-instance-snapshot`. A stopped instance keeps billing until deleted.

Deviation: DNS was switched before warmup completed, because Lightsail was
already stopped. Lessons: Distrobox commands with nested quotes fail; write the
script to a file and run `distrobox enter zenith-box --no-tty -- bash file`.
Lightsail-only files (paper-bot swap backup, G1 recorder scripts and recordings,
old unit files) were saved to `~/salvage-lightsail-20261121` on Fedora and in S3
as `.../cutover-20261121/lightsail-salvage-20261121.tgz`. The S3 cutover prefix
and host temp dumps are temporary relays and are cleaned up once Fedora is
stable.

## Automation design notes

Implement one idempotent stage per state transition, each with a recorded
start time and verification result: `preflight` → `source-apps-stopped` →
`final-dump-verified` → `source-db-and-backups-disabled` →
`target-db-restored` → `target-snapshot-available` →
`target-services-verified` → `target-backup-and-wal-verified` →
`dns-switched` → `public-traffic-verified` → `source-safe-stated`.
Each stage should re-check actual systemd/AWS/S3/DNS state before retrying,
never infer completion from a prior command's exit code alone, and refuse to
advance if both hosts could trade or archive WAL. Store no credentials in
logs or state records. Make rollback a separate explicit direction through
the same state machine, not an automatic “start the other host” handler.
