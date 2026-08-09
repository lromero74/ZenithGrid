#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT_DIR/backend/.env"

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
    local combined_active=0
    local trader_active=0
    local combined_enabled=0
    local trader_enabled=0
    systemctl is-active --quiet zenithgrid.service && combined_active=1
    systemctl is-active --quiet zenithgrid-trader.service && trader_active=1
    systemctl is-enabled --quiet zenithgrid.service && combined_enabled=1
    systemctl is-enabled --quiet zenithgrid-trader.service && trader_enabled=1

    if ((combined_active + trader_active > 1)); then
        echo "Both combined and split trader units are active; refusing ambiguous rollback." >&2
        return 1
    fi
    if ((combined_enabled + trader_enabled > 1)); then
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

    if ((trader_active == 1 || trader_enabled == 1)); then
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
    systemctl stop "$trading_unit" || true
    echo "$reason; $trading_unit was stopped again for fail-closed inspection." >&2
}

main() {
    local confirm="${1:-}"
    if [[ "$confirm" != "--yes" ]]; then
        echo "Usage: sudo deployment/rollback-stream-execution.sh --yes" >&2
        exit 2
    fi
    if [[ "$EUID" -ne 0 ]]; then
        echo "Stream execution rollback must run as root via sudo." >&2
        exit 2
    fi
    if [[ "$(hostname -f | tr '[:upper:]' '[:lower:]')" == *"fedora.local"* ]]; then
        echo "Refusing to operate on the stopped fedora.local warm standby." >&2
        exit 2
    fi
    if [[ ! -f "$ENV_FILE" ]]; then
        echo "Missing production environment file: $ENV_FILE" >&2
        exit 2
    fi

    cd "$ROOT_DIR"
    git describe --tags --exact-match >/dev/null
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
    systemctl stop "$trading_unit"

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
    if ! systemctl start "$trading_unit"; then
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
