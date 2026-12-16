#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT_DIR/backend/.env"

ensure_stream_tool_runtime() {
    if [[ -x "$ROOT_DIR/backend/venv/bin/python3" ]]; then
        return
    fi
    if ! command -v distrobox >/dev/null 2>&1; then
        echo "ZenithGrid stream tools require zenith-box or its backend venv." >&2
        exit 2
    fi
    exec distrobox enter zenith-box -- bash "$0" "$@"
}

service_is_active() {
    local unit="$1"
    if [[ "$unit" == user:* ]]; then
        systemctl --user is-active --quiet "${unit#user:}"
    else
        systemctl is-active --quiet "$unit" 2>/dev/null
    fi
}

service_is_enabled() {
    local unit="$1"
    if [[ "$unit" == user:* ]]; then
        systemctl --user is-enabled --quiet "${unit#user:}"
    else
        systemctl is-enabled --quiet "$unit" 2>/dev/null
    fi
}

service_stop() {
    local unit="$1"
    if [[ "$unit" == user:* ]]; then
        systemctl --user stop "${unit#user:}"
    else
        systemctl stop "$unit"
    fi
}

service_start() {
    local unit="$1"
    if [[ "$unit" == user:* ]]; then
        systemctl --user start "${unit#user:}"
    else
        systemctl start "$unit"
    fi
}

tracked_checkout_changes() {
    local entry
    git status --porcelain | while IFS= read -r entry; do
        case "$entry" in
            "?? frontend/.previous-frontend-release"|"?? frontend/dist"|"?? frontend/releases/")
                ;;
            *)
                printf '%s\n' "$entry"
                ;;
        esac
    done
}

select_trading_topology() {
    # fedora.local production uses split user units through zenith-box.
    local local_unit="user:zenithgrid-local.service"
    local user_trader_unit="user:zenithgrid-trader.service"
    local local_active=0
    local local_enabled=0
    local combined_active=0
    local trader_active=0
    local user_trader_active=0
    local combined_enabled=0
    local trader_enabled=0
    local user_trader_enabled=0
    service_is_active "$local_unit" && local_active=1
    service_is_enabled "$local_unit" && local_enabled=1
    service_is_active zenithgrid.service && combined_active=1
    service_is_active zenithgrid-trader.service && trader_active=1
    service_is_active "$user_trader_unit" && user_trader_active=1
    service_is_enabled zenithgrid.service && combined_enabled=1
    service_is_enabled zenithgrid-trader.service && trader_enabled=1
    service_is_enabled "$user_trader_unit" && user_trader_enabled=1

    if ((local_active + combined_active + trader_active + user_trader_active > 1)); then
        echo "Multiple ZenithGrid trading topologies are active; refusing ambiguous operation." >&2
        return 1
    fi
    if ((local_enabled + combined_enabled + trader_enabled + user_trader_enabled > 1)); then
        echo "Multiple ZenithGrid trading topologies are enabled; refusing ambiguous operation." >&2
        return 1
    fi
    if ((local_active == 1 || local_enabled == 1)); then
        printf '%s|%s\n' "$local_unit" "http://127.0.0.1:8101/api/health"
        return
    fi

    if ((combined_active + trader_active + user_trader_active > 1)); then
        echo "Both combined and split trader units are active; refusing ambiguous rollback." >&2
        return 1
    fi
    if ((combined_enabled + trader_enabled + user_trader_enabled > 1)); then
        echo "Both combined and split trader units are enabled; refusing ambiguous rollback." >&2
        return 1
    fi
    if ((combined_active == 1 && trader_enabled == 1)); then
        echo "Combined is active while split trader is enabled; refusing ambiguous rollback." >&2
        return 1
    fi
    if ((trader_active == 1 && combined_enabled == 1)); then
        echo "Split trader is active while combined is enabled; refusing ambiguous rollback." >&2
        return 1
    fi

    if ((user_trader_active == 1 || user_trader_enabled == 1)); then
        printf '%s|%s\n' "$user_trader_unit" "http://127.0.0.1:8101/api/health"
    elif ((trader_active == 1 || trader_enabled == 1)); then
        printf '%s|%s\n' "zenithgrid-trader.service" "http://127.0.0.1:8101/api/health"
    elif ((combined_active == 1 || combined_enabled == 1)); then
        printf '%s|%s\n' "zenithgrid.service" "http://127.0.0.1:8100/api/health"
    else
        echo "No active or enabled ZenithGrid trading service was found." >&2
        return 1
    fi
}

stop_failed_restart() {
    local trading_unit="$1"
    local reason="$2"
    service_stop "$trading_unit" || true
    echo "$reason; $trading_unit was stopped again for fail-closed inspection." >&2
}

main() {
    local confirm="${1:-}"
    if [[ "$confirm" != "--yes" ]]; then
        echo "Usage: deployment/rollback-stream-execution.sh --yes" >&2
        exit 2
    fi
    ensure_stream_tool_runtime "$@"
    if [[ ! -f "$ENV_FILE" ]]; then
        echo "Missing production environment file: $ENV_FILE" >&2
        exit 2
    fi

    cd "$ROOT_DIR"
    git describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*' >/dev/null
    local checkout_changes
    if ! checkout_changes="$(tracked_checkout_changes)"; then
        echo "Unable to inspect the production checkout; refusing stream rollback." >&2
        exit 2
    fi
    if [[ -n "$checkout_changes" ]]; then
        echo "Production checkout must be clean before stream rollback." >&2
        exit 2
    fi

    local topology
    if ! topology="$(select_trading_topology)"; then
        exit 2
    fi
    local trading_unit
    local health_url
    IFS='|' read -r trading_unit health_url <<<"$topology"

    local backup_file="$ENV_FILE.stream-rollback.$(date -u +%Y%m%dT%H%M%SZ).bak"
    cp --archive "$ENV_FILE" "$backup_file"
    echo "Environment backup: $backup_file"

    echo "Stopping $trading_unit before exact-route handback..."
    service_stop "$trading_unit"

    echo "Handing durable stream routes back to REST..."
    if ! (cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/rollback_stream_execution.py --execute --json); then
        echo "Rollback failed closed; $trading_unit remains stopped and $ENV_FILE is unchanged." >&2
        exit 1
    fi

    local tmp_env
    tmp_env="$(mktemp "$ENV_FILE.rollback.XXXXXX")"
    trap 'rm -f "$tmp_env"' EXIT
    awk '
    BEGIN {
        desired["STREAM_MARKET_DATA_ENABLED"] = "false"
        desired["STREAM_SHADOW_MODE"] = "true"
        desired["STREAM_SHADOW_EVALUATION_ENABLED"] = "false"
        desired["STREAM_EXECUTION_ENABLED"] = "false"
        desired["STREAM_CANARY_ROUTES"] = ""
        desired["STREAM_CANARY_BOT_IDS"] = ""
        desired["STREAM_ACCEPTANCE_ROUTES"] = ""
    }
    {
        split($0, parts, "=")
        key = parts[1]
        if (key in desired) {
            if (!(key in emitted)) {
                print key "=" desired[key]
                emitted[key] = 1
            }
            next
        }
        print
    }
    END {
        for (key in desired) {
            if (!(key in emitted)) {
                print key "=" desired[key]
            }
        }
    }
    ' "$ENV_FILE" >"$tmp_env"
    chown --reference="$ENV_FILE" "$tmp_env"
    chmod --reference="$ENV_FILE" "$tmp_env"
    mv "$tmp_env" "$ENV_FILE"
    trap - EXIT

    echo "Starting $trading_unit with REST ownership..."
    if ! service_start "$trading_unit"; then
        stop_failed_restart "$trading_unit" "Trading service failed to start"
        exit 1
    fi

    local health_json=""
    for _attempt in $(seq 1 60); do
        if health_json="$(curl --fail --silent --show-error "$health_url")"; then
            break
        fi
        sleep 1
    done
    if [[ -z "$health_json" ]]; then
        stop_failed_restart "$trading_unit" "Trading service health verification failed"
        exit 1
    fi
    echo "$health_json"

    local rollback_status
    if ! rollback_status="$(
        cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/rollback_stream_execution.py --json
    )"; then
        stop_failed_restart "$trading_unit" "Post-restart ownership inspection failed"
        exit 1
    fi
    echo "$rollback_status"
    if ! grep -q '"stream_owned": 0' <<<"$rollback_status"; then
        stop_failed_restart "$trading_unit" "Durable stream ownership remains after rollback"
        exit 1
    fi

    echo "All stream execution routes are REST-owned; Coinbase stream ingestion is disabled."
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
