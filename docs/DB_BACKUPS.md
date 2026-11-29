# Production DB Backups

> **2026-11-28: S3 path RETIRED — `zenithgrid-db-backup.timer` is off,
> `s3://zenithgrid-db-backups/zenithgrid/` was wiped, and Postgres
> `archive_command` was neutered to `/bin/true` (it was still shipping a 16 MB
> WAL segment every ~30 s after the wipe). Backups now come from the laptop
> pull: `~/bin/pull-backups.sh` on Louis's Mac — uncompressed `pg_dump -Fd -j2
> -Z0` staged 1x/day on fedora, rsync deltas only, over Tailscale every 6h via
> launchd (`com.lromero.pull-backups`); 7 daily dirs + 4 weekly `cp -al` dirs in
> `~/.localbackups/zenithgrid/`, archive TOC validated every run. Do not
> re-enable the S3 path without revisiting the backup story.**
>
> **WAL rate (2026-11-28): ~336 KB/s ≈ 29 GB/day** (`stream_candle_history`
> ~23M updates, `indicator_logs` insert+delete churn). WAL-based incremental
> backup would move 30x more than full dumps — hence the rsync-delta method
> above. The write rate itself needs investigation (Redis for tick state?).

## Live path: laptop pull (since 2026-11-28)

The live backup is the laptop pull, run by `~/bin/pull-backups.sh` on Louis's Mac
(launchd job `com.lromero.pull-backups`, every 6 hours, `StartInterval` 21600).
It is read-only against production: the only remote commands are `pg_dump` and
staging-file cleanup.

- **Stage on fedora:** `distrobox enter --name zenith-box -- pg_dump -h /tmp -p 5433 -d zenithgrid -Fd -j2 -Z0`
  into `~/.backup-staging/zg-YYYY-MM-DD` (uncompressed, so rsync sends only changed blocks).
- **Pull over Tailscale:** `rsync -a --partial --delete` from fedora into the laptop.
  Interrupted transfers resume; each stage retries 3 times.
- **Layout:** `~/.localbackups/zenithgrid/daily-YYYY-MM-DD/` (directory-format dump).
  Retention: 7 dailies and 4 Sunday weeklies (`weekly-YYYY-MM-DD/`), both hardlinked.
- **Check:** the archive table of contents is validated every run (`pg_restore --list`).
- **Log:** `~/.localbackups/pull-backups.log`.

### Restore from a local daily dump

```bash
# Restore into a scratch database on a machine you control, never on production:
pg_restore -Fd -j4 -d <scratch_db> ~/.localbackups/zenithgrid/daily-YYYY-MM-DD
# Check the table of contents first if you only want to inspect it:
pg_restore --list -Fd ~/.localbackups/zenithgrid/daily-YYYY-MM-DD >/dev/null
```

Use `/opt/homebrew/opt/postgresql@16/bin/pg_restore` if `pg_restore` is not on PATH.
`pg_restore --list` never connects to a database.

## RETIRED 2026-11-28 (S3 path), kept for a possible return

Everything from here to the Lightsail section describes the S3 path. It is retired:
the timer is off and the bucket was wiped. The text is kept, not deleted, in case
the S3 path comes back.

Nightly full `pg_dump -Fc` to S3 plus continuous WAL archiving for
point-in-time differentials. Host-agnostic: the same script and timer run
wherever prod lives. Production has been fedora.local (zenith-box `:5433`) since 2026-11-21; the Lightsail host (`:5432`) was deleted that day and its sections below are DORMANT, kept for a possible return.
RETIRED: on Fedora the full backup was `zenithgrid-db-backup.service` (user unit; the timer is now OFF, see the live path above) and WAL `archive_mode=on` ships to `s3://zenithgrid-db-backups/zenithgrid/wal/` (verified 0 failures 2026-11-21; a manual full backup `daily/zenithgrid-2026-11-21.dump`, about 701 MB, succeeded that day).
Typical cost is under $0.50/mo (see [Cost](#cost)).

Host promotion/failback ordering, including WAL-writer isolation and backup
timer ownership, is maintained in the [production host switch
checklist](PRODUCTION_HOST_SWITCH.md).

## How it works

| Layer | What | Where | Retention |
|-------|------|-------|-----------|
| Full | `scripts/prod-db-backup.sh` → `pg_dump -Fc` → `s3://zenithgrid-db-backups/zenithgrid/{daily,weekly}/` (Sundays go to `weekly/`) | `zenithgrid-db-backup.timer`, 03:00 UTC | dailies 14d, weeklies 60d (bucket lifecycle) |
| Differential | Postgres `archive_command` ships each 16MB WAL segment to `s3://zenithgrid-db-backups/zenithgrid/wal/` within minutes of it filling | `postgresql.conf` via `ALTER SYSTEM` (needs a Postgres restart to enable) | 15d (bucket lifecycle) |

Restoring yesterday's full plus WAL gives any-minute PITR inside the window.

## Secrets (read this before touching anything)

- No secret lives in git. The IAM user `zenithgrid-db-backup` has an inline
  policy allowing only `PutObject`/`GetObject`/`ListBucket`/
  `AbortMultipartUpload` on `arn:aws:s3:::zenithgrid-db-backups/zenithgrid/*`
  — no console, no other services, key rotation = delete + recreate in IAM.
- Each host has its own key pair, stored only in mode-600 files, never in the
  repo. On Lightsail (DORMANT, deleted 2026-11-21), the backup script used
  `/home/ubuntu/.config/zenithgrid-backup/aws-creds` and Postgres WAL archiving
  used `/var/lib/postgresql/.aws-creds`.
- Fedora (production) uses `/home/louis/.config/zenithgrid-backup/aws-creds` for both the
  full-backup script and the WAL `archive_command`. The Fedora PostgreSQL
  process runs as `louis` inside `zenith-box`, and the host home is mounted
  there; a second credential copy under `/var/lib/pgsql` is not needed.
- The database role password is host-specific and lives only in that host's
  protected app config plus its protected `pgpass`. Preserve the target's
  `DATABASE_URL` credentials during a host move, or update the target role
  password in lockstep; never copy a source host's URL password and assume it
  matches. Backup units point `BACKEND_ENV` at a password-free file containing
  only `DATABASE_URL=postgresql://zenithgrid_app@127.0.0.1:<port>/zenithgrid`
  and set `PGPASSFILE` to the host-only mode-600 `pgpass`. This keeps passwords
  out of `pg_dump` argv and logs. Confirm ownership and mode without printing
  file contents.
- The backup script extracts `DATABASE_URL`
  from `backend/.env` with grep (the file is never sourced — it holds a
  multi-line PEM that breaks sourcing and systemd `EnvironmentFile`).

## Setup on Lightsail (DORMANT since 2026-11-21; done 2026-09-23, host deleted for cost)

Each host gets its **own** access key on the `zenithgrid-db-backup` IAM user
(create + install per host, never print or reuse keys across hosts). The
Lightsail unit template is `deployment/lightsail/zenithgrid-db-backup.service`;
Fedora uses `deployment/fedora/zenithgrid-db-backup.service`. Both use the
password-free backup environment file and host-specific `PGPASSFILE`.

```bash
# 1. tools + creds dir
sudo apt-get install -y awscli
mkdir -p ~/.config/zenithgrid-backup && chmod 700 ~/.config/zenithgrid-backup
# write the AWS key pair into ~/.config/zenithgrid-backup/aws-creds (600):
#   [default]
#   aws_access_key_id = ...
#   aws_secret_access_key = ...
#   region = us-east-1
sudo sh -c 'printf "[default]\nregion = us-east-1\n" > /var/lib/postgresql/.aws-creds'
# append the SAME key pair to /var/lib/postgresql/.aws-creds, then:
sudo chown postgres:postgres /var/lib/postgresql/.aws-creds && sudo chmod 600 /var/lib/postgresql/.aws-creds

# 2. ship this repo's script + units, install the timer
sudo cp deployment/zenithgrid-db-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now zenithgrid-db-backup.timer

# 3. enable WAL archiving (needs a Postgres restart: stop web+trader first)
sudo systemctl stop zenithgrid-web.service zenithgrid-trader.service
sudo -u postgres psql -c "ALTER SYSTEM SET archive_mode = on;"
sudo -u postgres psql -c "ALTER SYSTEM SET archive_command = 'AWS_SHARED_CREDENTIALS_FILE=/var/lib/postgresql/.aws-creds aws s3 cp %p s3://zenithgrid-db-backups/zenithgrid/wal/%f';"
sudo systemctl restart postgresql
sudo -u postgres psql -tAc "SHOW archive_mode; SHOW archive_command;"
sudo systemctl start zenithgrid-web.service zenithgrid-trader.service

# 4. prove archiving works: force a segment switch, look for it in S3
sudo -u postgres psql -tAc "SELECT pg_switch_wal();"
AWS_SHARED_CREDENTIALS_FILE=~/.config/zenithgrid-backup/aws-creds \
  aws s3 ls s3://zenithgrid-db-backups/zenithgrid/wal/ --recursive | tail -3
```

## Fedora production backup service (S3 path, RETIRED 2026-11-28)

Fedora runs PostgreSQL inside `zenith-box` on port `5433`. Both the backup
script and the WAL archive command use the Fedora host credential file at
`/home/louis/.config/zenithgrid-backup/aws-creds` (mode `600`, owned by
`louis`). The PostgreSQL process runs as `louis`, and the host home is mounted
inside the Distrobox. Its per-service user unit is tracked at
`deployment/fedora/zenithgrid-db-backup.service`. Install it and
`deployment/zenithgrid-db-backup.timer` to `~/.config/systemd/user/`, then
reload the user manager and enable the timer. The service uses
`distrobox enter --no-tty`, depends on `zenithgrid-postgres.service`, and has a
finite start timeout so a Distrobox log-follow hang cannot leave a backup
job activating indefinitely.

On 2026-10-23, the Fedora service completed and verified
`zenithgrid/daily/zenithgrid-2026-10-23.dump` at 360,159,021 bytes. The 16 MiB
WAL segment `00000001000000A900000021` was also verified in S3.

## Restore (S3 path, RETIRED 2026-11-28; use the live restore above)

Full (overwrites the target DB — stop web+trader first, back up first):

```bash
export AWS_SHARED_CREDENTIALS_FILE=~/.config/zenithgrid-backup/aws-creds
aws s3 cp s3://zenithgrid-db-backups/zenithgrid/daily/zenithgrid-YYYY-MM-DD.dump /tmp/restore.dump
sudo -u postgres psql -c "DROP DATABASE zenithgrid;" -c "CREATE DATABASE zenithgrid OWNER zenithgrid_app;"
pg_restore --no-owner -h 127.0.0.1 -U zenithgrid_app -d zenithgrid /tmp/restore.dump
```

PITR: restore the nearest earlier full to a scratch DB, then replay WAL with
`restore_command = 'aws s3 cp s3://zenithgrid-db-backups/zenithgrid/wal/%f %p'`
and `recovery_target_time`. Practice this on a scratch database, not prod.

## Drill

Monthly: restore the latest full into a database named `zenithgrid_drill`,
count rows in `auth.users` / `trading.bots` / `trading.positions`, drop it.
An untested backup is not a backup — record each drill in the ops log
(`docs/ops-log.md` or the release notes).

## Cost

S3 Standard us-east-1 ($0.023/GB): ~6–9GB retained (14 dailies + 8 weeklies +
15d WAL) ≈ $0.15–0.20/mo; ~1k PUTs ≈ $0.01; one monthly drill download ≈
$0.01. Total ≈ **$0.20–0.50/mo**. Deliberately no bucket versioning (lifecycle
rules expire instead) and no permanent WAL retention.
