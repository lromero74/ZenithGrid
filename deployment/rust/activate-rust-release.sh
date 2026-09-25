#!/usr/bin/env bash
# Activate an uploaded Rust backend release on fedora.local (run ON the host).
#
#   bash activate-rust-release.sh rust-X.Y.Z   # activate an uploaded release
#   bash activate-rust-release.sh --rollback   # back to the previous release
#
# Release layout: ~/ZenithGrid-rs/releases/<tag>/{zenith-server,route_ledger.json,
# rust-routes.conf,zenithgrid-rs.service,nginx-zenithgrid-fedora.conf}
# `current` / `previous` are symlinks. Only zenithgrid-rs restarts; the Python
# stack (zenithgrid-local) is never touched. nginx reloads only after `nginx -t`.
set -euo pipefail

BASE="$HOME/ZenithGrid-rs"
UNIT_DIR="$HOME/.config/systemd/user"
NGX_DIR=/etc/nginx/zenithgrid

die() { echo "ERROR: $*" >&2; exit 1; }

if [ "${1:-}" = "--rollback" ]; then
    [ -L "$BASE/previous" ] || die "no previous release to roll back to"
    TAG=$(basename "$(readlink "$BASE/previous")")
else
    TAG="${1:?usage: activate-rust-release.sh rust-X.Y.Z | --rollback}"
fi
REL="$BASE/releases/$TAG"
[ -x "$REL/zenith-server" ] || die "release $TAG not uploaded ($REL/zenith-server missing)"

health() { curl -fsS --max-time 3 "http://127.0.0.1:$1/api/health"; }
PY_VERSION=$(health 8100 | python3 -c 'import json,sys;print(json.load(sys.stdin)["version"])') \
    || die "Python web (:8100) is not healthy; refusing to change routing"

# 1. Swap binary symlinks (keep the old one as `previous`).
if [ -L "$BASE/current" ] && [ "$(readlink "$BASE/current")" != "$REL" ]; then
    ln -sfn "$(readlink "$BASE/current")" "$BASE/previous"
fi
ln -sfn "$REL" "$BASE/current"

# 2. Unit file + restart only the Rust service.
mkdir -p "$UNIT_DIR"
cp "$REL/zenithgrid-rs.service" "$UNIT_DIR/zenithgrid-rs.service"
systemctl --user daemon-reload
systemctl --user enable --now zenithgrid-rs.service >/dev/null
systemctl --user restart zenithgrid-rs.service

for _ in $(seq 1 50); do health 8200 >/dev/null 2>&1 && break; sleep 0.2; done
RS=$(health 8200) || die "Rust backend failed its health check; run --rollback"
RS_VERSION=$(echo "$RS" | python3 -c 'import json,sys;print(json.load(sys.stdin)["version"])')
[ "$RS_VERSION" = "$PY_VERSION" ] || die "Rust reports version $RS_VERSION, Python $PY_VERSION"

# 3. nginx: install the site config + generated route map, test, reload.
sudo -n mkdir -p "$NGX_DIR"
sudo -n cp "$NGX_DIR/rust-routes.conf" "$NGX_DIR/rust-routes.conf.prev" 2>/dev/null || true
sudo -n cp /etc/nginx/conf.d/zenithgrid.conf "$NGX_DIR/zenithgrid.conf.prev"
sudo -n cp "$REL/rust-routes.conf" "$NGX_DIR/rust-routes.conf"
sudo -n cp "$REL/nginx-zenithgrid-fedora.conf" /etc/nginx/conf.d/zenithgrid.conf
if ! sudo -n nginx -t >/dev/null 2>&1; then
    sudo -n cp "$NGX_DIR/zenithgrid.conf.prev" /etc/nginx/conf.d/zenithgrid.conf
    [ -f "$NGX_DIR/rust-routes.conf.prev" ] && sudo -n cp "$NGX_DIR/rust-routes.conf.prev" "$NGX_DIR/rust-routes.conf"
    die "nginx -t failed; previous nginx config restored"
fi
sudo -n systemctl reload nginx

# 4. Verify through nginx: every mapped parameterless GET answers from Rust.
sleep 1
FAIL=0
while read -r path; do
    hdr=$(curl -s -o /dev/null -D - -H 'Host: bigtruckincrypto.com' "http://127.0.0.1$path" | tr -d '\r' \
        | awk -F': ' 'tolower($1)=="x-zenith-backend"{print $2}')
    if [ "$hdr" != "rust" ]; then echo "NOT served by Rust via nginx: GET $path"; FAIL=1; fi
done < <(python3 - "$REL/route_ledger.json" <<'PY'
import json, sys
for r in json.load(open(sys.argv[1]))["routes"]:
    if r["rust"] and r["covered"] and r["method"] == "GET" and "{" not in r["path"] and not r["auth"]:
        print(r["path"])
PY
)
[ "$FAIL" = 0 ] || die "routing verification failed"

# 5. Live parity smoke on real prod data (read-only GETs, both backends).
python3 "$REL/live_parity.py" "$REL/route_ledger.json" || die "live parity smoke failed; run --rollback"
echo "Activated $TAG (Rust $RS_VERSION) — $(python3 -c "import json;s=json.load(open('$REL/route_ledger.json'))['summary'];print(f\"{s['verified']}/{s['routes']} routes on Rust\")")"
