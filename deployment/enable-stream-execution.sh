#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$ROOT_DIR/deployment/rollback-stream-execution.sh"

usage() {
    echo "Usage: deployment/enable-stream-execution.sh --route ACCOUNT:BOT:USER [--route ...] --resource-budget-reviewed --yes [--accept-incomplete-quantitative-evidence] [--allow-real] [--allow-open-positions] [--allow-inactive]" >&2
}

rollback_after_failure() {
    local reason="$1"
    echo "$reason; invoking fail-closed global stream rollback." >&2
    if [[ "${web_was_active:-0}" -eq 1 ]]; then
        service_stop "$web_unit" || true
    fi
    if ! "$ROOT_DIR/deployment/rollback-stream-execution.sh" --yes; then
        echo "Automatic rollback failed; application services remain stopped for operator inspection." >&2
        exit 1
    fi
    if [[ "${web_was_active:-0}" -eq 1 ]]; then
        if ! service_start "$web_unit"; then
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
            service_stop "$web_unit" || true
            echo "REST handback succeeded, but $web_unit failed health verification and was stopped." >&2
            exit 1
        fi
    fi
    exit 1
}

preflight_one() {
    local route="$1"
    cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/preflight_stream_paper_canary.py \
        --route "$route" \
        --resource-budget-reviewed \
        --json \
        "${preflight_extra[@]}"
}

main() {
    local original_args=("$@")
    local routes=()
    local resource_budget_reviewed=0
    local confirmed=0
    local accept_incomplete=0
    local allow_real=0
    local allow_open=0
    local allow_inactive=0
    while (($#)); do
        case "$1" in
            --route)
                [[ $# -ge 2 ]] || { usage; exit 2; }
                routes+=("$2")
                shift 2
                ;;
            --resource-budget-reviewed)
                resource_budget_reviewed=1
                shift
                ;;
            --accept-incomplete-quantitative-evidence)
                accept_incomplete=1
                shift
                ;;
            --allow-real)
                allow_real=1
                shift
                ;;
            --allow-open-positions)
                allow_open=1
                shift
                ;;
            --allow-inactive)
                allow_inactive=1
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
    if [[ ${#routes[@]} -lt 1 || "$resource_budget_reviewed" -ne 1 || "$confirmed" -ne 1 ]]; then
        usage
        exit 2
    fi
    ensure_stream_tool_runtime "${original_args[@]}"
    if [[ ! -f "$ENV_FILE" ]]; then
        echo "Missing production environment file: $ENV_FILE" >&2
        exit 2
    fi

    cd "$ROOT_DIR"
    git describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*' >/dev/null
    local checkout_changes
    if ! checkout_changes="$(tracked_checkout_changes)"; then
        echo "Unable to inspect the production checkout; refusing stream execution activation." >&2
        exit 2
    fi
    if [[ -n "$checkout_changes" ]]; then
        echo "Production checkout must be clean before stream execution activation." >&2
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
    if [[ "$trading_unit" == "user:zenithgrid-trader.service" || "$trading_unit" == "zenithgrid-trader.service" ]]; then
        if [[ "$trading_unit" == "user:zenithgrid-trader.service" ]]; then
            web_unit="user:zenithgrid-web.service"
        else
            web_unit="zenithgrid-web.service"
        fi
        if service_is_active "$web_unit"; then
            web_was_active=1
        fi
    fi

    local preflight_extra=()
    [[ "$accept_incomplete" -eq 1 ]] && preflight_extra+=(--accept-incomplete-quantitative-evidence)
    [[ "$allow_real" -eq 1 ]] && preflight_extra+=(--allow-real)
    [[ "$allow_open" -eq 1 ]] && preflight_extra+=(--allow-open-positions)
    [[ "$allow_inactive" -eq 1 ]] && preflight_extra+=(--allow-inactive)

    echo "Validating stream execution routes..."
    local -a preflight_jsons=()
    local route
    for route in "${routes[@]}"; do
        local preflight_json
        if ! preflight_json="$(preflight_one "$route")"; then
            echo "Stream execution preflight failed for $route; no service or environment change was made." >&2
            exit 1
        fi
        echo "$preflight_json"
        preflight_jsons+=("$preflight_json")
    done

    local backup_file="$ENV_FILE.stream-execution.$(date -u +%Y%m%dT%H%M%SZ).bak"
    cp --archive "$ENV_FILE" "$backup_file"
    echo "Environment backup: $backup_file"

    echo "Stopping $trading_unit before stream ownership activation..."
    service_stop "$trading_unit"
    if [[ "$web_was_active" -eq 1 ]]; then
        echo "Stopping $web_unit to close the split-web position race..."
        service_stop "$web_unit"
    fi
    if ! (
        cd "$ROOT_DIR/backend" && venv/bin/python3 ../scripts/rollback_stream_execution.py --execute --json
    ); then
        echo "Stopped-service fence check failed; $trading_unit remains stopped and $ENV_FILE is unchanged." >&2
        exit 2
    fi

    echo "Revalidating routes after trading stopped..."
    local idx=0
    for route in "${routes[@]}"; do
        local stopped_preflight_json
        if ! stopped_preflight_json="$(preflight_one "$route")"; then
            echo "Stopped stream execution preflight failed for $route; $trading_unit remains stopped and $ENV_FILE is unchanged." >&2
            exit 1
        fi
        if [[ "$stopped_preflight_json" != "${preflight_jsons[$idx]}" ]]; then
            echo "Stream canary $route changed between live and stopped preflight; configuration remains unchanged." >&2
            exit 1
        fi
        idx=$((idx + 1))
    done

    local joined_routes
    joined_routes="$(IFS=,; echo "${routes[*]}")"
    local tmp_env
    tmp_env="$(mktemp "$ENV_FILE.stream-execution.XXXXXX")"
    trap 'rm -f "$tmp_env"' EXIT
    awk -v routes="$joined_routes" '
    BEGIN {
        desired["STREAM_MARKET_DATA_ENABLED"] = "true"
        desired["STREAM_SHADOW_MODE"] = "false"
        desired["STREAM_SHADOW_EVALUATION_ENABLED"] = "false"
        desired["STREAM_EXECUTION_ENABLED"] = "true"
        desired["STREAM_CANARY_ROUTES"] = routes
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

    echo "Starting $trading_unit with stream execution ownership..."
    if ! service_start "$trading_unit"; then
        rollback_after_failure "Stream execution trading service failed to start"
    fi

    local health_json=""
    for _attempt in $(seq 1 60); do
        if health_json="$(curl --fail --silent --show-error "$health_url")"; then
            break
        fi
        sleep 1
    done
    if [[ -z "$health_json" ]]; then
        rollback_after_failure "Stream execution trading service health verification failed"
    fi
    echo "$health_json"

    idx=0
    for route in "${routes[@]}"; do
        local product_count
        product_count="$(
            printf '%s' "${preflight_jsons[$idx]}" | "$ROOT_DIR/backend/venv/bin/python3" -c \
                'import json, sys; print(json.load(sys.stdin)["product_count"])'
        )"
        local subscription_fingerprint
        subscription_fingerprint="$(
            printf '%s' "${preflight_jsons[$idx]}" | "$ROOT_DIR/backend/venv/bin/python3" -c \
                'import json, sys; print(json.load(sys.stdin)["subscription_fingerprint"])'
        )"
        if [[ "$product_count" -gt 0 ]]; then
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
                rollback_after_failure "Stream-owned route activation failed for $route"
            fi
            echo "$verification"
        fi
        idx=$((idx + 1))
    done
    if [[ "$web_was_active" -eq 1 ]]; then
        echo "Restoring $web_unit after route verification..."
        if ! service_start "$web_unit"; then
            rollback_after_failure "Stream execution split web service failed to start"
        fi
        local web_health_json=""
        for _attempt in $(seq 1 60); do
            if web_health_json="$(curl --fail --silent --show-error "$web_health_url")"; then
                break
            fi
            sleep 1
        done
        if [[ -z "$web_health_json" ]]; then
            rollback_after_failure "Stream execution split web service health verification failed"
        fi
        echo "$web_health_json"
    fi
    echo "Stream execution is active for routes $joined_routes."
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
