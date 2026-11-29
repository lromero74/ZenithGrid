#!/usr/bin/env bash
# Recycle zenith-box ONLY when its runtime is genuinely broken.
#
# 2026-11-26 incident: a host `dnf update -y` (selinux-policy 44.11->44.12)
# desynced podman/crun. `podman ps` still said "Up 7 days" but the container
# init was gone, `podman exec`/`distrobox enter` failed, the orphaned postmaster
# rejected every connection with "the database system is in recovery mode", and
# the trader latched failed. HTTP health alone cannot see this: web kept
# answering 200 while the DB was wedged.
#
# Rule: act only on container unenterability (decisive, and the container is
# already broken), never on HTTP health. That keeps the dangerous shared-container
# recycle away from normal deploy restarts. Rate-limited to 3 recycles/hour.
set -uo pipefail

BOX=zenith-box
LOCK=/tmp/zenithgrid-container-guard.lock
STATE=/tmp/zenithgrid-container-guard.recycles
MAX_PER_HOUR=3

exec 9>"$LOCK"
flock -n 9 || { echo "[container-guard] another run in progress"; exit 0; }

log() { echo "[container-guard] $*"; }

enterable() { podman exec "$BOX" /bin/true >/dev/null 2>&1; }

enterable && exit 0
# Re-probe once: never race a legitimate operator restart.
sleep 5
enterable && exit 0

now=$(date +%s)
if [[ -f "$STATE" ]]; then
  count=$(awk -v now="$now" '$1 > now-3600' "$STATE" | grep -c . || true)
else
  count=0
fi
if (( count >= MAX_PER_HOUR )); then
  log "CRITICAL: ${count} recycles in the last hour; not recycling again. Human attention needed."
  exit 1
fi

state=$(podman inspect "$BOX" --format "{{.State.Status}}" 2>/dev/null || echo unknown)
log "container not enterable (podman state=$state); recycling"
echo "$now" >> "$STATE"

systemctl --user stop zenithgrid-web zenithgrid-trader >/dev/null 2>&1 || true
podman stop "$BOX" >/dev/null 2>&1 || true
sleep 2
if ! podman start "$BOX" >/dev/null 2>&1; then
  log "CRITICAL: podman start $BOX failed"
  exit 1
fi
for _ in $(seq 1 30); do enterable && break; sleep 1; done
if ! enterable; then
  log "CRITICAL: $BOX still not enterable after recycle"
  exit 1
fi

systemctl --user reset-failed zenithgrid.target zenithgrid-postgres.service \
  zenithgrid-redis.service zenithgrid-web.service zenithgrid-trader.service >/dev/null 2>&1 || true
systemctl --user start zenithgrid.target >/dev/null 2>&1 || true
log "recycled and restarted zenithgrid.target"
exit 0
