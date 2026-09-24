# Production DB Backups

Nightly full `pg_dump -Fc` to S3 plus continuous WAL archiving for
point-in-time differentials. Host-agnostic: the same script and timer run
wherever prod lives (Lightsail `:5432`, fedora zenith-box `:5433`).
Typical cost is under $0.50/mo (see [Cost](#cost)).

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
- On the host, keys live in **two** 600 files, never in the repo:
  - `/home/ubuntu/.config/zenithgrid-backup/aws-creds` (backup script; ubuntu-owned)
  - `/var/lib/postgresql/.aws-creds` (WAL `archive_command`; postgres-owned)
- The DB password is never duplicated: the script extracts `DATABASE_URL`
  from `backend/.env` with grep (the file is never sourced — it holds a
  multi-line PEM that breaks sourcing and systemd `EnvironmentFile`).

## Setup on a host (done on Lightsail 2026-09-23, on fedora 2026-09-24)

Each host gets its **own** access key on the `zenithgrid-db-backup` IAM user
(create + install per host, never print or reuse keys across hosts). Fedora
differences are noted inline below.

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

Fedora differences: same files, but postgres runs in `zenith-box`
(`distrobox enter zenith-box -- …`), port is `5433`, and the creds/archive
paths live under `/home/louis/` instead of `/home/ubuntu/`.

## Restore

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
