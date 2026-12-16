#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
VERSION="${1:-}"
MODE="${2:---backend}"
SSH_TARGET="${SSH_TARGET:-}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-420}"

[[ "$VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9]+)*$ ]] || {
    echo "usage: $0 VERSION [--backend|--app-only|--web-only|--frontend-only]" >&2
    exit 1
}
[ "$MODE" = "--backend" ] || [ "$MODE" = "--app-only" ] || \
    [ "$MODE" = "--web-only" ] || [ "$MODE" = "--frontend-only" ] || {
    echo "invalid mode: $MODE" >&2
    exit 1
}
[ -n "$SSH_TARGET" ] || {
    echo "SSH_TARGET must name the Lightsail host explicitly (see docs/DEPLOYMENT.md)" >&2
    exit 1
}
[[ "$HEALTH_TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]] || {
    echo "HEALTH_TIMEOUT_SECONDS must be a positive integer" >&2
    exit 1
}

[ -z "$(git -C "$REPO_ROOT" status --porcelain)" ] || {
    echo "working tree must be clean before shipping" >&2
    exit 1
}
[ "$(git -C "$REPO_ROOT" describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*' 2>/dev/null)" = "$VERSION" ] || {
    echo "HEAD must be tagged $VERSION before shipping" >&2
    exit 1
}

if [ "$MODE" = "--web-only" ]; then
    ssh "$SSH_TARGET" 'systemctl is-enabled --quiet zenithgrid-web.service || {
        echo "zenithgrid-web.service is not enabled; refusing web-only deploy" >&2
        exit 1
    }'
elif [ "$MODE" = "--app-only" ]; then
    ssh "$SSH_TARGET" 'systemctl is-enabled --quiet zenithgrid-web.service && \
        systemctl is-enabled --quiet zenithgrid-trader.service || {
        echo "split web/trader services are not enabled; refusing app-only deploy" >&2
        exit 1
    }'
fi

BUILD_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/zenithgrid-${VERSION}.XXXXXX")
trap 'rm -rf "$BUILD_ROOT"' EXIT
RELEASE_BUNDLE="$BUILD_ROOT/release.bundle"

echo "Creating an off-host Git bundle for $VERSION..."
(cd "$REPO_ROOT" && git bundle create "$RELEASE_BUNDLE" "refs/tags/$VERSION")

echo "Building $VERSION frontend artifact locally..."
(cd "$REPO_ROOT/frontend" && npm run build -- --outDir "$BUILD_ROOT/frontend" --emptyOutDir)
[ -f "$BUILD_ROOT/frontend/index.html" ]
[ -d "$BUILD_ROOT/frontend/assets" ]

echo "Uploading immutable frontend artifact..."
ssh "$SSH_TARGET" "mkdir -p ~/ZenithGrid/frontend/releases/$VERSION"
rsync -az --delete "$BUILD_ROOT/frontend/" \
    "$SSH_TARGET:ZenithGrid/frontend/releases/$VERSION/"

echo "Transferring the release bundle and updating the production checkout..."
rsync -az "$RELEASE_BUNDLE" "$SSH_TARGET:/tmp/zenithgrid-$VERSION.bundle"
ssh "$SSH_TARGET" "set -eu && git -C ~/ZenithGrid diff --quiet && git -C ~/ZenithGrid diff --cached --quiet && git -C ~/ZenithGrid fetch /tmp/zenithgrid-$VERSION.bundle refs/tags/$VERSION:refs/tags/$VERSION && git -C ~/ZenithGrid checkout --detach $VERSION && test \"\$(git -C ~/ZenithGrid describe --tags --exact-match)\" = $VERSION && rm -f /tmp/zenithgrid-$VERSION.bundle && bash ~/ZenithGrid/deployment/activate-frontend-release.sh $VERSION"

if [ "$MODE" = "--backend" ]; then
    echo "Stopping backend before migrating (never migrate against a running process)..."
    ssh "$SSH_TARGET" 'if systemctl is-enabled --quiet zenithgrid-web.service && \
        systemctl is-enabled --quiet zenithgrid-trader.service; then
        sudo systemctl stop zenithgrid-trader.service zenithgrid-web.service
    else
        sudo systemctl stop zenithgrid.service
    fi'

    echo "Backing up database and running migrations..."
    ssh "$SSH_TARGET" 'cd ~/ZenithGrid && backend/venv/bin/python3 update.py --migrate-only --yes'

    echo "Starting backend..."
    ssh "$SSH_TARGET" 'if systemctl is-enabled --quiet zenithgrid-web.service && \
        systemctl is-enabled --quiet zenithgrid-trader.service; then
        sudo systemctl start zenithgrid-trader.service zenithgrid-web.service
    else
        sudo systemctl start zenithgrid.service
    fi'
elif [ "$MODE" = "--app-only" ]; then
    echo "Restarting web and trader services without database migrations..."
    ssh "$SSH_TARGET" 'set -eu
    systemctl is-enabled --quiet zenithgrid-web.service || {
        echo "zenithgrid-web.service is not enabled; refusing web-only deploy" >&2
        exit 1
    }
    systemctl is-enabled --quiet zenithgrid-trader.service || {
        echo "zenithgrid-trader.service is not enabled; refusing web-only deploy" >&2
        exit 1
    }
    sudo systemctl restart zenithgrid-web.service zenithgrid-trader.service'
elif [ "$MODE" = "--web-only" ]; then
    echo "Restarting only the Python web service; trader warmup will continue..."
    ssh "$SSH_TARGET" 'set -eu
    systemctl is-enabled --quiet zenithgrid-web.service || {
        echo "zenithgrid-web.service is not enabled; refusing web-only deploy" >&2
        exit 1
    }
    sudo systemctl restart zenithgrid-web.service'
fi

echo "Verifying production..."
ssh "$SSH_TARGET" bash -s -- "$MODE" "$VERSION" "$HEALTH_TIMEOUT_SECONDS" <<'REMOTE'
set -eu
MODE=$1
VERSION=$2
HEALTH_TIMEOUT_SECONDS=$3
[[ "$HEALTH_TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]] || {
    echo "HEALTH_TIMEOUT_SECONDS must be a positive integer" >&2
    exit 1
}
if [ "$MODE" = "--web-only" ]; then
    expected_services="zenithgrid-web.service"
    health_urls="http://127.0.0.1:8100/api/health|web"
elif systemctl is-enabled --quiet zenithgrid-web.service && \
    systemctl is-enabled --quiet zenithgrid-trader.service; then
    expected_services="zenithgrid-web.service zenithgrid-trader.service"
    health_urls="http://127.0.0.1:8100/api/health|web http://127.0.0.1:8101/api/health|trader"
else
    expected_services="zenithgrid.service"
    health_urls="http://127.0.0.1:8100/api/health|combined"
fi
deadline=$((SECONDS + HEALTH_TIMEOUT_SECONDS))
attempt=0
while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    healthy=true
    output=""
    for health_target in $health_urls; do
        url=${health_target%|*}
        role=${health_target#*|}
        # Quiet curl during startup race — only final failure is noisy
        response=$(curl -fsS --connect-timeout 2 --max-time 5 "$url" 2>/dev/null) \
            || { healthy=false; break; }
        if [ "$MODE" = "--frontend-only" ]; then
            echo "$response" | grep -q "\"process_role\":\"$role\"" || { healthy=false; break; }
        else
            printf '%s' "$response" | python3 -c '
import json, sys
value = json.load(sys.stdin)
sys.exit(0 if value.get("process_role") == sys.argv[1]
         and value.get("version") == sys.argv[2] else 1)
' "$role" "$VERSION" || { healthy=false; break; }
        fi
        output="$output$response\n"
    done
    if [ "$healthy" = true ]; then
        printf "%b" "$output"
        exit 0
    fi
    if [ "$attempt" -eq 1 ]; then
        echo "Waiting for backend health (startup grace)..." >&2
    fi
    sleep 5
done
echo "ZenithGrid did not become healthy within $HEALTH_TIMEOUT_SECONDS seconds" >&2
for service in $expected_services; do
    journalctl -u "$service" --no-pager -n 40 >&2
done
exit 1
REMOTE
echo
echo "Deployed $VERSION ($MODE)"
