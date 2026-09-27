#!/usr/bin/env bash
# PostgreSQL 16 for ZenithGrid, run by zenithgrid-postgres.service in zenith-box.
set -euo pipefail
# Only this unit writes this data directory, so a running postmaster here is an
# orphan of a previous instance (distrobox teardown does not reliably stop it).
if /usr/pgsql-16/bin/pg_ctl -D /home/louis/zenithgrid-postgres-data status >/dev/null 2>&1; then
  echo "run-postgres: stopping orphaned postmaster before start" >&2
  /usr/pgsql-16/bin/pg_ctl -D /home/louis/zenithgrid-postgres-data stop -m fast -t 60
fi
exec /usr/pgsql-16/bin/postgres -D /home/louis/zenithgrid-postgres-data
