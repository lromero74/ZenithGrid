#!/usr/bin/env bash
#
# steal-watch.sh — CPU-steal watchdog for virtualized prod hosts.
#
# Samples /proc/stat twice and computes steal% over the interval. Exits 1
# (alert-worthy) when steal% >= threshold on enough consecutive runs —
# sustained contention, not one noisy sample. State lives in STATE_FILE.
#
#   STEAL_THRESHOLD_PCT (default 20) — steal% that counts as a bad sample
#   STEAL_BAD_RUNS      (default 3)  — consecutive bad samples before alerting
#   STEAL_INTERVAL_SEC  (default 10) — seconds between the two /proc/stat reads
#   STATE_FILE          (default /var/tmp/steal-watch.state, ubuntu-writable)
#
# No secrets here. Alert delivery (email) is the caller's job: this script
# only decides and prints. Designed to run from systemd (see
# deployment/steal-watch.{service,timer}) every 5 minutes.
set -euo pipefail

THRESHOLD="${STEAL_THRESHOLD_PCT:-20}"
BAD_RUNS="${STEAL_BAD_RUNS:-3}"
INTERVAL="${STEAL_INTERVAL_SEC:-10}"
STATE_FILE="${STATE_FILE:-/var/tmp/steal-watch.state}"

read_steal_idle_total() {
    # prints: steal idle total (jiffies, aggregate cpu line)
    awk '/^cpu /{print $9, $5, $2+$3+$4+$5+$6+$7+$8+$9+$10}' /proc/stat
}

read -r s1 i1 t1 < <(read_steal_idle_total)
sleep "$INTERVAL"
read -r s2 i2 t2 < <(read_steal_idle_total)

dt=$((t2 - t1))
ds=$((s2 - s1))
PCT=0
[ "$dt" -gt 0 ] && PCT=$((ds * 100 / dt))

COUNT=0
[ -f "$STATE_FILE" ] && COUNT=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
case "$COUNT" in ''|*[!0-9]*) COUNT=0;; esac

if [ "$PCT" -ge "$THRESHOLD" ]; then
    COUNT=$((COUNT + 1))
    echo "$COUNT" > "$STATE_FILE"
    echo "STEAL-BAD steal=${PCT}% consecutive=${COUNT}/${BAD_RUNS}"
    if [ "$COUNT" -ge "$BAD_RUNS" ]; then
        echo "STEAL-ALERT steal=${PCT}% sustained over ${COUNT} checks"
        exit 1
    fi
    exit 0
else
    [ "$COUNT" -gt 0 ] && echo "STEAL-RECOVERED steal=${PCT}% (was ${COUNT} bad)"
    echo 0 > "$STATE_FILE"
    echo "STEAL-OK steal=${PCT}%"
fi
