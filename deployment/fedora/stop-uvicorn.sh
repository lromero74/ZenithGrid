#!/usr/bin/env bash
# Gracefully stop one ZenithGrid uvicorn role inside zenith-box:
#   stop-uvicorn.sh PORT GRACE_SECONDS
# TERM, then wait for the process to exit (the trader releases its trading
# lease and finishes in-flight work). The unit's ExecStopPost KILLs whatever
# is left after the grace period.
set -u
port="$1"
grace="$2"
pattern="[u]vicorn app.main:app --host 127.0.0.1 --port $port"
pkill -TERM -f "$pattern" || exit 0
for _ in $(seq 1 "$grace"); do
  pgrep -f "$pattern" >/dev/null || exit 0
  sleep 1
done
echo "stop-uvicorn: port $port still running after ${grace}s" >&2
