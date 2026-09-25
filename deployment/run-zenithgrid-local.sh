#!/usr/bin/env bash
set -euo pipefail

pg_pid=""
redis_pid=""
web_pid=""
trader_pid=""

cleanup() {
  pkill -TERM -f '[u]vicorn app.main:app --host 127.0.0.1 --port 8101' 2>/dev/null || true
  pkill -TERM -f '[u]vicorn app.main:app --host 127.0.0.1 --port 8100' 2>/dev/null || true
  for pid in "$trader_pid" "$web_pid" "$redis_pid" "$pg_pid"; do
    [ -n "$pid" ] && kill -TERM "$pid" 2>/dev/null || true
  done
  wait || true
}

trap 'cleanup; exit 0' TERM INT
trap cleanup EXIT

# Only this stack writes this data directory, so a postmaster that is
# already running here is an orphan of a previous stack instance (distrobox
# teardown does not reliably stop it). Stop it cleanly instead of crash-looping
# on "lock file postmaster.pid already exists".
if /usr/pgsql-16/bin/pg_ctl -D /home/louis/zenithgrid-postgres-data status >/dev/null 2>&1; then
  echo "run-zenithgrid-local: stopping orphaned postmaster before start" >&2
  /usr/pgsql-16/bin/pg_ctl -D /home/louis/zenithgrid-postgres-data stop -m fast -t 60
fi
/usr/pgsql-16/bin/postgres -D /home/louis/zenithgrid-postgres-data &
pg_pid=$!
/usr/bin/valkey-server /home/louis/zenithgrid-redis-data/valkey.conf &
redis_pid=$!

for attempt in $(seq 1 30); do
  if /usr/pgsql-16/bin/pg_isready -h 127.0.0.1 -p 5433 -q \
    && /usr/bin/valkey-cli -h 127.0.0.1 -p 6379 ping | grep -qx PONG; then
    break
  fi
  sleep 1
done
/usr/pgsql-16/bin/pg_isready -h 127.0.0.1 -p 5433 -q
/usr/bin/valkey-cli -h 127.0.0.1 -p 6379 ping | grep -qx PONG

cd /home/louis/ZenithGrid/backend
set -a
source .env.banmonitor
set +a

PROCESS_ROLE=web venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8100 &
web_pid=$!

(
  while true; do
    PROCESS_ROLE=trader venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8101 || true
    sleep 10
  done
) &
trader_pid=$!

# A temporary trader lease conflict must not interrupt web login/API service.
wait -n "$web_pid" "$redis_pid" "$pg_pid"
