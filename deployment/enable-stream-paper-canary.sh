#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$ROOT_DIR/deployment/rollback-stream-execution.sh"

usage() {
    echo "Usage: sudo deployment/enable-stream-paper-canary.sh --route ACCOUNT:BOT:USER --resource-budget-reviewed --yes" >&2
}

rollback_after_failure() {
    local reason="$1"
    echo "$reason; invoking fail-closed global stream rollback." >&2
    if [[ "${web_was_active:-0}" -eq 1 ]]; then
        systemctl stop "$web_unit" || true
    fi
    if ! "$ROOT_DIR/deployment/rollback-stream-execution.sh" --yes; then
        echo "Automatic rollback failed; application services remain stopped for operator inspection." >&2
        exit 1
    fi
    if [[ "${web_was_active:-0}" -eq 1 ]]; then
        if ! systemctl start "$web_unit"; then
            echo "REST handback succeeded, but $web_unit could not be restored." >&2
            exit 1
        fi
        local restored_web_health=""
        for _attempt in $(seq 1 60); do
            if restored_web_health="$(curl --fail --silent --show-error "$web_health_url")"; then
                break
            fi
            sleep 1
        done
        if [[ -z "$restored_web_health" ]]; then
            systemctl stop "$web_unit" || true
            echo "REST handback succeeded, but $web_unit failed health verification and was stopped." >&2
            exit 1
        fi
    fi
    exit 1
}

main() {
    local route=""
    local resource_budget_reviewed=0
    local confirmed=0
    while (($#)); do
        case "$1" in
            --route)
                [[ $# -ge 2 ]] || { usage; exit 2; }
                route="$2"
                shift 2
                ;;
            --resource-budget-reviewed)
                resource_budget_reviewed=1
                shift
                ;;
            --yes)
                confirmed=1
                shift
                ;;
            *)
                usage
                exit 2
                ;;
        esac
    done
    if [[ -z "$route" || "$resource_budget_reviewed" -ne 1 || "$confirmed" -ne 1 ]]; then
        usage
        exit 2
    fi
    if [[ "$EUID" -ne 0 ]]; then
        echo "Paper stream canary activation must run as root via sudo." >&2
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
        echo "Unable to inspect the production checkout; refusing paper stream canary activation." >&2
        exit 2
    fi
    if [[ -n "$checkout_changes" ]]; then
        echo "Production checkout must be clean before paper stream canary activation." >&2
        exit 2
    fi

    local topology
    if ! topology="$(select_trading_topology)"; then
        exit 2
    fi
    local trading_unit
    local health_url
    IFS='|' read -r trading_unit health_url <<<"$topology"
    local web_unit=""
    local web_health_url="http://127.0.0.1:8100/api/health"
    local web_was_active=0
    if [[ "$trading_unit" == "zenithgrid-trader.service" ]]; then
        web_unit="zenithgrid-web.service"
        if systemctl is-active --quiet zenithgrid-web.service; then
            web_was_active=1
        fi
    fi

    echo "Validating Phase 3 evidence and exact paper route..."
    local preflight_json
    if ! preflight_json="$(
        cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/preflight_stream_paper_canary.py \
            --route "$route" --resource-budget-reviewed --json
    )"; then
        echo "Paper canary preflight failed; no service or environment change was made." >&2
        exit 1
    fi
    echo "$preflight_json"
    local product_count
    product_count="$(
        printf '%s' "$preflight_json" | "$ROOT_DIR/backend/venv/bin/python3" -c \
            'import json, sys; print(json.load(sys.stdin)["product_count"])'
    )"
    local subscription_fingerprint
    subscription_fingerprint="$(
        printf '%s' "$preflight_json" | "$ROOT_DIR/backend/venv/bin/python3" -c \
            'import json, sys; print(json.load(sys.stdin)["subscription_fingerprint"])'
    )"

    local backup_file="$ENV_FILE.stream-paper-canary.$(date -u +%Y%m%dT%H%M%SZ).bak"
    cp --archive "$ENV_FILE" "$backup_file"
    echo "Environment backup: $backup_file"

    echo "Stopping $trading_unit before exact-route activation..."
    systemctl stop "$trading_unit"
    if [[ "$web_was_active" -eq 1 ]]; then
        echo "Stopping $web_unit to close the split-web position race..."
        systemctl stop "$web_unit"
    fi
    if ! (
        cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/rollback_stream_execution.py --execute --json
    ); then
        echo "Stopped-service fence check failed; $trading_unit remains stopped and $ENV_FILE is unchanged." >&2
        exit 1
    fi

    echo "Revalidating the exact paper route after trading stopped..."
    local stopped_preflight_json
    if ! stopped_preflight_json="$(
        cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/preflight_stream_paper_canary.py \
            --route "$route" --resource-budget-reviewed --json
    )"; then
        echo "Stopped paper canary preflight failed; $trading_unit remains stopped and $ENV_FILE is unchanged." >&2
        exit 1
    fi
    if [[ "$stopped_preflight_json" != "$preflight_json" ]]; then
        echo "Paper canary changed between live and stopped preflight; configuration remains unchanged." >&2
        exit 1
    fi

    local tmp_env
    tmp_env="$(mktemp "$ENV_FILE.paper-canary.XXXXXX")"
    trap 'rm -f "$tmp_env"' EXIT
    awk -v route="$route" '
    BEGIN {
        desired["STREAM_MARKET_DATA_ENABLED"] = "true"
        desired["STREAM_SHADOW_MODE"] = "false"
        desired["STREAM_SHADOW_EVALUATION_ENABLED"] = "false"
        desired["STREAM_EXECUTION_ENABLED"] = "true"
        desired["STREAM_CANARY_ROUTES"] = route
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

    echo "Starting $trading_unit with exact paper stream ownership..."
    if ! systemctl start "$trading_unit"; then
        rollback_after_failure "Paper canary trading service failed to start"
    fi

    local health_json=""
    for _attempt in $(seq 1 60); do
        if health_json="$(curl --fail --silent --show-error "$health_url")"; then
            break
        fi
        sleep 1
    done
    if [[ -z "$health_json" ]]; then
        rollback_after_failure "Paper canary trading service health verification failed"
    fi
    echo "$health_json"

    local verification=""
    for _attempt in $(seq 1 60); do
        if verification="$(
            cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/verify_stream_paper_canary.py \
                --route "$route" --expected-products "$product_count" \
                --expected-fingerprint "$subscription_fingerprint" --json 2>&1
        )"; then
            break
        fi
        sleep 1
    done
    if [[ -z "$verification" ]] || ! grep -q '"renewal_running": true' <<<"$verification"; then
        echo "$verification" >&2
        rollback_after_failure "Paper canary stream-owned route activation failed"
    fi
    echo "$verification"
    if [[ "$web_was_active" -eq 1 ]]; then
        echo "Restoring $web_unit after exact-route verification..."
        if ! systemctl start "$web_unit"; then
            rollback_after_failure "Paper canary split web service failed to start"
        fi
        local web_health_json=""
        for _attempt in $(seq 1 60); do
            if web_health_json="$(curl --fail --silent --show-error "$web_health_url")"; then
                break
            fi
            sleep 1
        done
        if [[ -z "$web_health_json" ]]; then
            rollback_after_failure "Paper canary split web service health verification failed"
        fi
        echo "$web_health_json"
    fi
    echo "Paper stream canary is active for exact route $route across $product_count leased products."
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
