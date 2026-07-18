#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$ROOT_DIR/deployment/rollback-stream-execution.sh"

usage() {
    echo "Usage: sudo deployment/exercise-stream-recovery.sh --shard N --yes [--timeout-seconds N]" >&2
}

main() {
    local shard=""
    local timeout_seconds="600"
    local confirmed=0
    while (($#)); do
        case "$1" in
            --shard)
                [[ $# -ge 2 ]] || { usage; exit 2; }
                shard="$2"
                shift 2
                ;;
            --timeout-seconds)
                [[ $# -ge 2 ]] || { usage; exit 2; }
                timeout_seconds="$2"
                shift 2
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
    if [[ -z "$shard" || "$confirmed" -ne 1 ]]; then
        usage
        exit 2
    fi
    if [[ "$EUID" -ne 0 ]]; then
        echo "Stream recovery exercise must run as root via sudo." >&2
        exit 2
    fi
    if [[ "$(hostname -f | tr '[:upper:]' '[:lower:]')" == *"fedora.local"* ]]; then
        echo "Refusing to operate on the stopped fedora.local warm standby." >&2
        exit 2
    fi

    cd "$ROOT_DIR"
    git describe --tags --exact-match >/dev/null
    local checkout_changes
    if ! checkout_changes="$(tracked_checkout_changes)"; then
        echo "Unable to inspect the production checkout." >&2
        exit 2
    fi
    if [[ -n "$checkout_changes" ]]; then
        echo "Production checkout must be clean before a stream recovery exercise." >&2
        exit 2
    fi

    local topology
    topology="$(select_trading_topology)"
    local trading_unit
    local health_url
    IFS='|' read -r trading_unit health_url <<<"$topology"
    if ! systemctl is-active --quiet "$trading_unit"; then
        echo "$trading_unit must be active before a stream recovery exercise." >&2
        exit 2
    fi
    curl --fail --silent --show-error "$health_url" >/dev/null

    cd "$ROOT_DIR/backend"
    venv/bin/python3 ../scripts/exercise_stream_recovery.py \
        --shard "$shard" \
        --timeout-seconds "$timeout_seconds" \
        --yes \
        --json
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
