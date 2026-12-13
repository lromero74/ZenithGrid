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
#
# A container that is not running at all (crashed, OOM-killed, exited) is also
# not enterable, so it is recycled like a wedged one; the guard does not special-case
# a stopped container.
#
# Exit codes: 0 = healthy, or recycled and stack restarted;
# 1 = could not fix it (rate limit reached, podman start failed, container still
# not enterable, or zenithgrid.target failed to start).
#
# Test overrides (defaults are the production values):
#   ZENITHGRID_CONTAINER_GUARD_LOCK, ZENITHGRID_CONTAINER_GUARD_STATE,
#   ZENITHGRID_CONTAINER_GUARD_PROBE_RETRY_SECONDS,
#   ZENITHGRID_CONTAINER_GUARD_ENTER_TIMEOUT_SECONDS
set -uo pipefail

BOX=zenith-box
LOCK=${ZENITHGRID_CONTAINER_GUARD_LOCK:-/tmp/zenithgrid-container-guard.lock}
STATE=${ZENITHGRID_CONTAINER_GUARD_STATE:-/tmp/zenithgrid-container-guard.recycles}
PROBE_RETRY_SECONDS=${ZENITHGRID_CONTAINER_GUARD_PROBE_RETRY_SECONDS:-5}
ENTER_TIMEOUT_SECONDS=${ZENITHGRID_CONTAINER_GUARD_ENTER_TIMEOUT_SECONDS:-30}
MAX_PER_HOUR=3

exec 9>"$LOCK"
flock -n 9 || { echo "[container-guard] another run in progress"; exit 0; }

log() { echo "[container-guard] $*"; }

enterable() { podman exec "$BOX" /bin/true >/dev/null 2>&1; }

enterable && exit 0
# Re-probe once: never race a legitimate operator restart.
sleep "$PROBE_RETRY_SECONDS"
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
for _ in $(seq 1 "$ENTER_TIMEOUT_SECONDS"); do enterable && break; sleep 1; done
if ! enterable; then
  log "CRITICAL: $BOX still not enterable after recycle"
  exit 1
fi

systemctl --user reset-failed zenithgrid.target zenithgrid-postgres.service \
  zenithgrid-redis.service zenithgrid-web.service zenithgrid-trader.service >/dev/null 2>&1 || true
if ! systemctl --user start zenithgrid.target >/dev/null 2>&1; then
  log "CRITICAL: zenithgrid.target failed to start after recycle"
  exit 1
fi
log "recycled and restarted zenithgrid.target"
exit 0
