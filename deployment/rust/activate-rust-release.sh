#!/usr/bin/env bash
# Activate an uploaded Rust backend release on fedora.local (run ON the host).
#
#   bash activate-rust-release.sh rust-X.Y.Z   # activate an uploaded release
#   bash activate-rust-release.sh --rollback   # back to the previous release
#
# Release layout: ~/ZenithGrid-rs/releases/<tag>/{zenith-server,zenith-stream,
# route_ledger.json,rust-routes.conf,zenithgrid-rs.service,
# zenithgrid-stream-rs.service,nginx-zenithgrid-fedora.conf}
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

# Wait up to 60 s: a startup can be delayed ~16 s when the S3 brand read times out.
for _ in $(seq 1 300); do health 8200 >/dev/null 2>&1 && break; sleep 0.2; done
RS=$(health 8200) || die "Rust backend failed its health check; run --rollback"
RS_VERSION=$(echo "$RS" | python3 -c 'import json,sys;print(json.load(sys.stdin)["version"])')
[ "$RS_VERSION" = "$PY_VERSION" ] || die "Rust reports version $RS_VERSION, Python $PY_VERSION"

# Live parity smoke on real prod data, BEFORE any routing change: it talks to
# :8100 and :8200 directly. On failure, put the previous binary back so nginx
# keeps serving already-verified behavior, then stop.
if ! python3 "$REL/live_parity.py" "$REL/route_ledger.json"; then
    if [ -L "$BASE/previous" ]; then
        ln -sfn "$(readlink "$BASE/previous")" "$BASE/current"
        systemctl --user restart zenithgrid-rs.service
        die "live parity smoke failed; restored $(basename "$(readlink "$BASE/current")"), routing unchanged"
    fi
    systemctl --user stop zenithgrid-rs.service
    die "live parity smoke failed; no previous release, Rust stopped (nginx falls back to Python)"
fi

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

# 5. Shadow market stream (never trades, never writes Python's keys). A failure
# here stops only the shadow unit; the web activation above stands.
if [ -x "$REL/zenith-stream" ]; then
    cp "$REL/zenithgrid-stream-rs.service" "$UNIT_DIR/zenithgrid-stream-rs.service"
    systemctl --user daemon-reload
    systemctl --user enable zenithgrid-stream-rs.service >/dev/null
    STARTED=$(date -u +%s)
    systemctl --user restart zenithgrid-stream-rs.service
    OK=0
    for _ in $(seq 1 45); do
        sleep 2
        if distrobox enter zenith-box -- redis-cli -p 6379 --raw get zenith:market-stream-rs:health 2>/dev/null \
            | python3 -c '
import json, sys
from datetime import datetime
h = json.loads(sys.stdin.read() or "null")
started = datetime.fromisoformat(h["started_at"]).timestamp() if h else 0
fresh = h and started >= float(sys.argv[1]) - 5
sys.exit(0 if fresh and h["messages"] > 0 and h["pipeline_errors"] == 0 else 1)
' "$STARTED"; then OK=1; break; fi
    done
    if [ "$OK" != 1 ]; then
        systemctl --user stop zenithgrid-stream-rs.service
        die "shadow stream did not report healthy within 90s; stopped it (web activation kept)"
    fi
    echo "Shadow stream healthy (zenith:market-stream-rs:health)"
fi

echo "Activated $TAG (Rust $RS_VERSION) — $(python3 -c "import json;s=json.load(open('$REL/route_ledger.json'))['summary'];print(f\"{s['verified']}/{s['routes']} routes on Rust\")")"
