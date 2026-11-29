#!/usr/bin/env bash
# Fedora watchdog honoring manager startup and leader lease expiry.
set -euo pipefail

grace_seconds=${ZENITHGRID_WATCHDOG_STARTUP_GRACE_SECONDS:-180}
poll_seconds=5
if [[ ! "$grace_seconds" =~ ^[1-9][0-9]{0,3}$ ]] || (( grace_seconds > 3600 )); then
    echo 'Startup grace must be an integer from 1 to 3600 seconds.' >&2
    exit 1
fi
consecutive_required=${ZENITHGRID_WATCHDOG_CONSECUTIVE:-3}
if [[ ! "$consecutive_required" =~ ^([1-9]|10)$ ]]; then
    echo 'Consecutive unhealthy checks must be an integer from 1 to 10.' >&2
    exit 1
fi
state_dir=${ZENITHGRID_WATCHDOG_STATE_DIR:-/tmp}
# shellcheck source=fedora/stack-unit.sh
source "$(dirname "$0")/fedora/stack-unit.sh"

# Per-unit count of consecutive unhealthy observations (reset by any healthy check).
unhealthy_count_file() {
    echo "$state_dir/zenithgrid-watchdog.$1.unhealthy"
}

read_unhealthy_count() {
    local file
    file=$(unhealthy_count_file "$1")
    if [[ -f "$file" ]] && [[ "$(cat "$file")" =~ ^[0-9]{1,3}$ ]]; then
        cat "$file"
    else
        echo 0
    fi
}

write_unhealthy_count() {
    echo "$2" > "$(unhealthy_count_file "$1")"
}

port_healthy() {
    local code
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:$1/api/health" || true)
    [[ "$code" == 200 ]]
}

ports_healthy() {
    local port
    for port in "$@"; do port_healthy "$port" || return 1; done
}

# recover UNIT PORT...: restart UNIT once if its ports are unhealthy, honoring
# startup grace (a fresh start may still be waiting out the leader lease TTL).
recover() {
    local unit=$1
    shift
    local state entered entered_seconds age_seconds elapsed
    state=$(systemctl --user show "$unit" --property=ActiveState --value)
    case "$state" in
        inactive|deactivating)
            echo "$unit is intentionally stopped; no recovery action."
            return 0
            ;;
        activating)
            echo "$unit is starting; defer to its startup supervision."
            return 0
            ;;
        active|failed) ;;
        *) echo "Unknown $unit state: $state; refusing recovery." >&2; return 1 ;;
    esac

    if ports_healthy "$@"; then
        write_unhealthy_count "$unit" 0
        echo "$unit is healthy."
        return 0
    fi

    if [[ "$state" == active ]]; then
        entered=$(systemctl --user show "$unit" --property=ActiveEnterTimestamp --value)
        if [[ -z "$entered" ]] || ! entered_seconds=$(date -d "$entered" +%s); then
            echo "Cannot determine $unit age; refusing an ambiguous restart." >&2
            return 1
        fi
        age_seconds=$(( $(date +%s) - entered_seconds ))
        if (( age_seconds < grace_seconds )); then
            echo "$unit startup grace: ${age_seconds}s elapsed of ${grace_seconds}s."
            return 0
        fi
    fi

    local unhealthy_count
    unhealthy_count=$(( $(read_unhealthy_count "$unit") + 1 ))
    if (( unhealthy_count < consecutive_required )); then
        write_unhealthy_count "$unit" "$unhealthy_count"
        echo "$unit unhealthy $unhealthy_count/$consecutive_required, not restarting yet."
        return 0
    fi
    write_unhealthy_count "$unit" 0

    echo "Restarting unhealthy $unit once; preserving the normal lease-expiry path."
    systemctl --user restart "$unit"
    for ((elapsed=0; elapsed < grace_seconds; elapsed+=poll_seconds)); do
        sleep "$poll_seconds"
        if ports_healthy "$@"; then
            echo "$unit recovered."
            return 0
        fi
    done
    echo "$unit did not recover within startup grace; inspect its logs. No container recycle attempted." >&2
    return 1
}

if [[ "$(zenithgrid_stack_unit)" == zenithgrid.target ]]; then
    # Per-service units: recover only the unhealthy role; data services stay up.
    status=0
    recover zenithgrid-web.service 8100 || status=1
    recover zenithgrid-trader.service 8101 || status=1
    exit "$status"
fi
recover zenithgrid-local.service 8100 8101
