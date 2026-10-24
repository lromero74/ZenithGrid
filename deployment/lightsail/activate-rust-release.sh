#!/usr/bin/env bash
# Activate a staged Rust web binary on Lightsail's native systemd service.
# Run on Lightsail as ubuntu after the Python web release is installed. This
# restarts only Rust web; trader, shadow stream, and DB stay put. The exact
# release route map is installed only after Rust health passes.
set -euo pipefail

BASE="${ZENITH_RS_BASE:-/home/ubuntu/ZenithGrid-rs}"
TAG="${1:-}"
APP_VERSION="${2:-}"
RUST_BASE="${ZENITH_RUST_BASE_URL:-http://127.0.0.1:8200}"
HEALTH_PY="${ZENITH_PYTHON_HEALTH_URL:-http://127.0.0.1:8100/api/health}"
HEALTH_RS="${ZENITH_RUST_HEALTH_URL:-$RUST_BASE/api/health}"
BRAND_URL="${ZENITH_RUST_BRAND_URL:-$RUST_BASE/api/brand}"
NGINX_RUST_MAP="${ZENITH_NGINX_RUST_MAP:-/etc/nginx/zenithgrid/rust-routes.conf}"
NGINX_HOST="${ZENITH_NGINX_HOST:-bigtruckincrypto.com}"
REQUIRE_BRAND_IMAGE=0
ROLLBACK_MODE=0

die() { echo "ERROR: $*" >&2; exit 1; }

if [ "$TAG" = "--rollback" ]; then
    ROLLBACK_MODE=1
    [ -n "$APP_VERSION" ] || die "usage: $0 --rollback vX.Y.Z"
    TARGET=$(readlink -f "$BASE/previous" 2>/dev/null || true)
    [ -n "$TARGET" ] && [ -x "$TARGET/zenith-server" ] || die "previous Rust release is unavailable"
    EXPECTED_TAG=$(basename "$TARGET")
else
    [[ "$TAG" =~ ^rust-[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "usage: $0 rust-X.Y.Z vX.Y.Z"
    [[ "$APP_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "expected app version must look like vX.Y.Z"
    TARGET="$BASE/releases/$TAG"
    [ -x "$TARGET/zenith-server" ] || die "staged binary missing: $TARGET/zenith-server"
    EXPECTED_TAG="$TAG"
fi

if [ "${3:-}" = "--require-brand-image" ]; then
    REQUIRE_BRAND_IMAGE=1
elif [ "$#" -gt 2 ] && [ -n "${3:-}" ]; then
    die "optional argument must be --require-brand-image"
fi

health_is_expected() {
    local url="$1" role="$2"
    curl -fsS --connect-timeout 2 --max-time 5 "$url" | python3 -c '
import json, sys
try:
    value = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if value.get("status") == "ok"
                 and value.get("process_role") == sys.argv[1]
                 and value.get("version") == sys.argv[2] else 1)
' "$role" "$APP_VERSION"
}

nginx_route_is_rust() {
    local path="$1" headers
    headers=$(curl -fsSk --connect-to "$NGINX_HOST:443:127.0.0.1:443" \
        -D - -o /dev/null "https://$NGINX_HOST$path") || return 1
    printf '%s\n' "$headers" | tr -d '\r' | awk -F': *' \
        'tolower($1) == "x-zenith-backend" && tolower($2) == "rust" { found=1 } END { exit !found }'
}

brand_image_is_served() {
    local brand image_ref image_path content_type
    nginx_route_is_rust "/api/brand" || return 1
    brand=$(curl -fsS --connect-timeout 2 --max-time 10 "$BRAND_URL") || return 1
    image_ref=$(printf '%s' "$brand" | python3 -c '
import json, sys
try:
    value = json.load(sys.stdin)
    image = value.get("images", {}).get("loginBackground", "")
except Exception:
    raise SystemExit(1)
if not isinstance(image, str) or not image:
    raise SystemExit(1)
if image.startswith(("http://", "https://")):
    raise SystemExit(1)
print(image)
') || return 1
    if [[ "$image_ref" == /api/brand/images/* ]]; then
        image_path="$image_ref"
    elif [[ "$image_ref" != */* ]]; then
        image_path="/api/brand/images/$image_ref"
    else
        return 1
    fi
    nginx_route_is_rust "$image_path" || return 1
    content_type=$(curl -fsS --connect-timeout 2 --max-time 10 -o /dev/null -w '%{content_type}' \
        "$RUST_BASE$image_path") || return 1
    [[ "$content_type" == image/* ]]
}

verify_release() {
    health_is_expected "$HEALTH_PY" web &&
        health_is_expected "$HEALTH_RS" web &&
        nginx_route_is_rust "/api/brand" || return 1
    [ "$REQUIRE_BRAND_IMAGE" = 0 ] || brand_image_is_served
}

restore_route_map() {
    local backup="$1"
    sudo -n cp "$backup" "$NGINX_RUST_MAP" || return 1
    sudo -n nginx -t >/dev/null 2>&1 || return 1
    sudo -n systemctl reload nginx
}

install_route_map() {
    local source="$1" backup="${NGINX_RUST_MAP}.prev" temporary="${NGINX_RUST_MAP}.next"
    [ -s "$source" ] || {
        echo "release nginx route map is missing or empty: $source" >&2
        return 1
    }
    sudo -n test -f "$NGINX_RUST_MAP" || {
        echo "current nginx route map is missing: $NGINX_RUST_MAP" >&2
        return 1
    }
    sudo -n cp "$NGINX_RUST_MAP" "$backup" || {
        echo "could not preserve current nginx route map" >&2
        return 1
    }
    if ! sudo -n install -m 0644 "$source" "$temporary" ||
        ! sudo -n mv "$temporary" "$NGINX_RUST_MAP"; then
        restore_route_map "$backup" || echo "WARNING: nginx route map restore failed" >&2
        echo "could not install release nginx route map" >&2
        return 1
    fi
    if ! sudo -n nginx -t >/dev/null 2>&1; then
        restore_route_map "$backup" || echo "WARNING: nginx route map restore failed" >&2
        echo "nginx -t failed; previous route map restored" >&2
        return 1
    fi
    if ! sudo -n systemctl reload nginx; then
        restore_route_map "$backup" || echo "WARNING: nginx route map restore failed" >&2
        echo "nginx reload failed; previous route map restored" >&2
        return 1
    fi
}

restore_previous_route_map() {
    local previous="$1" backup="${NGINX_RUST_MAP}.prev"
    if [ -s "$previous/rust-routes.conf" ]; then
        install_route_map "$previous/rust-routes.conf"
    elif [ -s "$backup" ]; then
        restore_route_map "$backup"
    else
        echo "previous Rust release has no route map and no saved nginx map exists" >&2
        return 1
    fi
}

rollback_after_failure() {
    local previous
    if [ "$ROLLBACK_MODE" = 1 ]; then
        previous=$(readlink -f "$BASE/previous" 2>/dev/null || true)
        if [ -z "$previous" ] || [ ! -x "$previous/zenith-server" ]; then
            echo "Rollback target failed and the prior Rust release is unavailable" >&2
            return 1
        fi
        ln -sfn "$previous" "$BASE/current"
        sudo -n systemctl restart zenithgrid-rs.service || return 1
        restore_previous_route_map "$previous" || return 1
        health_is_expected "$HEALTH_RS" web || return 1
        echo "Restored Rust to $(basename "$previous") after rollback failure" >&2
        return 0
    fi
    previous=$(readlink -f "$BASE/previous" 2>/dev/null || true)
    if [ -z "$previous" ] || [ ! -x "$previous/zenith-server" ]; then
        echo "No valid previous Rust binary; leaving current target for manual recovery" >&2
        return 1
    fi
    ln -sfn "$previous" "$BASE/current"
    sudo -n systemctl restart zenithgrid-rs.service || return 1
    restore_previous_route_map "$previous" || return 1
    for _ in $(seq 1 60); do
        if health_is_expected "$HEALTH_RS" web; then
            echo "Rolled back Rust to $(basename "$previous")" >&2
            return 0
        fi
        sleep 1
    done
    echo "Rust rollback did not become healthy; inspect zenithgrid-rs.service" >&2
    return 1
}

[ -L "$BASE/current" ] || die "current release symlink is missing: $BASE/current"
health_is_expected "$HEALTH_PY" web || die "Python web is not healthy at $APP_VERSION"

OLD=$(readlink -f "$BASE/current")
if [ "$ROLLBACK_MODE" = 1 ]; then
    [ "$OLD" != "$TARGET" ] || die "current already points to the previous release"
    ln -sfn "$OLD" "$BASE/previous"
else
    [ "$OLD" = "$TARGET" ] || ln -sfn "$OLD" "$BASE/previous"
fi
ln -sfn "$TARGET" "$BASE/current"
sudo -n systemctl restart zenithgrid-rs.service || {
    rollback_after_failure || true
    die "Rust service restart failed; rollback attempted"
}

for _ in $(seq 1 60); do
    if health_is_expected "$HEALTH_RS" web; then break; fi
    sleep 1
done

if ! health_is_expected "$HEALTH_RS" web; then
    rollback_after_failure || true
    die "Rust health check failed; rollback attempted"
fi

install_route_map "$TARGET/rust-routes.conf" || {
    rollback_after_failure || true
    die "nginx route-map activation failed; rollback attempted"
}

if ! verify_release; then
    rollback_after_failure || true
    die "health or required private S3 brand-image verification failed; rollback attempted"
fi

if [ "$REQUIRE_BRAND_IMAGE" = 1 ]; then
    echo "Activated $EXPECTED_TAG with app version $APP_VERSION; verified health, nginx routes, and private brand image."
else
    echo "Activated $EXPECTED_TAG with app version $APP_VERSION; verified health and nginx routes."
fi
