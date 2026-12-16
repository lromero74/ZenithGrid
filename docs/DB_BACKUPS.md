# Database Backups

How ZenithGrid production database backups work. Production is
**fedora.local** (since 2026-11-21); the database is PostgreSQL 16 on
`127.0.0.1:5433`, database `zenithgrid`, role `zenithgrid_app` (per-host
password in the host `.env`). Tables live in named schemas (`auth`,
`trading`, `reporting`, `content`, `system`); the app sets `search_path`
itself in `app/database.py`. `backend/trading.db` is the SQLite dev
default only.

## Current method: laptop pull (live)

Full backups come from the laptop pull: `~/bin/pull-backups.sh` on the
operator Mac stages an uncompressed `pg_dump -Fd -j2 -Z0` on fedora
(dumped once a day) and rsyncs it over Tailscale every 6 hours via
launchd (`com.lromero.pull-backups`). Retention is 7 daily directories
plus 4 weekly `cp -al` directories in `~/.localbackups/zenithgrid/`,
with the archive table of contents validated every run.

## Retired: S3 path (do not re-enable without revisiting the backup story)

The S3 path (`zenithgrid-db-backup.service` / `.timer`, WAL archiving to
the backup bucket) is **DISABLED since 2026-11-28 and the bucket was
wiped** (cost incident) — see `docs/DEPLOYMENT.md`. WAL archiving stays
off for the same reason: a measured ~336 KB/s firehose (~29 GB/day,
mostly `trading.stream_candle_history` churn and `system.indicator_logs`
insert+delete volume) also makes full `pg_dump -Fc` pulls cost ~0.9 GB
each, which is why the delta method above is preferred.

## Rules

- **Always back up before migrating**, and always stop services first.
  Never migrate against a running application.
- Dumps and restores of PostgreSQL use `pg_dump -Fc`. For a host move,
  restore on the target, verify row counts (open positions, bots)
  against pre-stop counts, and confirm `.env` is still the untouched
  original.
- Any local copy of a dump is `chmod 600`. Never print secrets or keys.
- A previous stale Fedora copy is kept as `zenithgrid_stale_20261121`
  on the same instance until dropped.
