#!/usr/bin/env bash
# Fedora watchdog honoring manager startup and leader lease expiry.
set -euo pipefail

unit=zenithgrid-local.service
grace_seconds=${ZENITHGRID_WATCHDOG_STARTUP_GRACE_SECONDS:-180}
poll_seconds=5
if [[ ! "$grace_seconds" =~ ^[1-9][0-9]{0,3}$ ]] || (( grace_seconds > 3600 )); then
    echo 'Startup grace must be an integer from 1 to 3600 seconds.' >&2
    exit 1
fi

healthy() {
    local web trader
    web=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8100/api/health || true)
    trader=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8101/api/health || true)
    [[ "$web" == 200 && "$trader" == 200 ]]
}

state=$(systemctl --user show "$unit" --property=ActiveState --value)
case "$state" in
    inactive|deactivating)
        echo 'Manager is intentionally stopped; no recovery action.'
        exit 0
        ;;
    activating)
        echo 'Manager is starting; defer to its startup supervision.'
        exit 0
        ;;
    active|failed) ;;
    *) echo "Unknown manager state: $state; refusing recovery." >&2; exit 1 ;;
esac

if healthy; then
    echo 'Web and trader are healthy.'
    exit 0
fi

if [[ "$state" == active ]]; then
    entered=$(systemctl --user show "$unit" --property=ActiveEnterTimestamp --value)
    if [[ -z "$entered" ]] || ! entered_seconds=$(date -d "$entered" +%s); then
        echo 'Cannot determine manager age; refusing an ambiguous restart.' >&2
        exit 1
    fi
    age_seconds=$(( $(date +%s) - entered_seconds ))
    if (( age_seconds < grace_seconds )); then
        echo "Manager startup grace: ${age_seconds}s elapsed of ${grace_seconds}s."
        exit 0
    fi
fi

echo 'Restarting the unhealthy manager once; preserving the normal lease-expiry path.'
systemctl --user restart "$unit"
for ((elapsed=0; elapsed < grace_seconds; elapsed+=poll_seconds)); do
    sleep "$poll_seconds"
    if healthy; then
        echo 'Web and trader recovered.'
        exit 0
    fi
done

echo 'Manager did not recover within startup grace; inspect its logs. No container recycle attempted.' >&2
exit 1
