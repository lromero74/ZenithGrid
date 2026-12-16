#!/usr/bin/env bash
# Build, gate, upload, and activate Rust web on Lightsail from a tagged v4 tree.
# This is intentionally separate from ship-rust.sh, whose activation targets
# Fedora user services and Distrobox. Lightsail's shadow stream is not started.
# Usage: SSH_TARGET=zenithgrid-prod bash deployment/rust/ship-rust-lightsail.sh rust-X.Y.Z vX.Y.Z
# Add --require-brand-image for releases that are expected to publish a login background.
set -euo pipefail

TAG="${1:-}"
APP_VERSION="${2:-}"
SSH_TARGET="${SSH_TARGET:-}"
BRAND_FLAG="${3:-}"
ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"
SCRIPT_NAME=$(basename "$0")

[[ "$TAG" =~ ^rust-[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
    echo "usage: SSH_TARGET=zenithgrid-prod $SCRIPT_NAME rust-X.Y.Z vX.Y.Z [--require-brand-image]" >&2
    exit 1
}
[[ "$APP_VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || {
    echo "app version must look like vX.Y.Z" >&2
    exit 1
}
[ -z "$BRAND_FLAG" ] || [ "$BRAND_FLAG" = "--require-brand-image" ] || {
    echo "optional argument must be --require-brand-image" >&2
    exit 1
}
[ "$#" -le 3 ] || {
    echo "too many arguments" >&2
    exit 1
}
[ -n "$SSH_TARGET" ] || {
    echo "SSH_TARGET must be set explicitly (for example: zenithgrid-prod)" >&2
    exit 1
}
[ -z "$(git status --porcelain)" ] || {
    echo "working tree must be clean before shipping" >&2
    exit 1
}
[ "$(git describe --tags --exact-match --match 'rust-[0-9]*.[0-9]*.[0-9]*' 2>/dev/null)" = "$TAG" ] || {
    echo "HEAD must be tagged $TAG before shipping" >&2
    exit 1
}

export PATH="$HOME/.cargo/bin:$PATH"
echo "== Rust gates for $TAG"
(cd backend-rs && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test --quiet)
(cd parity && ../backend/venv/bin/python3 -m pytest -q)

echo "== Build static x86_64 Linux server and stream binaries"
(cd backend-rs && ZENITH_RELEASE="$TAG" cargo zigbuild --release --target x86_64-unknown-linux-musl)
ZENITH_RELEASE="$TAG" bash deployment/rust/check-build-warnings.sh

STAGE=$(mktemp -d "${TMPDIR:-/tmp}/zenithgrid-lightsail-${TAG}.XXXXXX")
REMOTE_RELEASE_DIR="ZenithGrid-rs/releases/$TAG"
REMOTE_STAGE_DIR="ZenithGrid-rs/releases/.${TAG}-staging-$$"
REMOTE_STAGE_CREATED=0
cleanup() {
    rm -rf "$STAGE"
    if [ "$REMOTE_STAGE_CREATED" = 1 ]; then
        ssh "$SSH_TARGET" "rm -rf ~/$REMOTE_STAGE_DIR" >/dev/null 2>&1 || true
    fi
}
trap cleanup EXIT
cp backend-rs/target/x86_64-unknown-linux-musl/release/zenith-server \
    backend-rs/target/x86_64-unknown-linux-musl/release/zenith-stream \
    parity/route_ledger.json deployment/lightsail/activate-rust-release.sh "$STAGE/"
python3 deployment/rust/nginx_rust_map.py parity/route_ledger.json > "$STAGE/rust-routes.conf"
chmod 755 "$STAGE/activate-rust-release.sh"
(cd "$STAGE" && shasum -a 256 zenith-server zenith-stream route_ledger.json rust-routes.conf activate-rust-release.sh > SHA256SUMS)

echo "== Stage immutable Rust release artifact on $SSH_TARGET"
ssh "$SSH_TARGET" "mkdir -p ~/ZenithGrid-rs/releases && mkdir ~/$REMOTE_STAGE_DIR"
REMOTE_STAGE_CREATED=1
rsync -az --delete "$STAGE/" "$SSH_TARGET:$REMOTE_STAGE_DIR/"
ssh "$SSH_TARGET" "set -eu
cd ~/$REMOTE_STAGE_DIR
shasum -a 256 -c SHA256SUMS
if [ -e ~/$REMOTE_RELEASE_DIR ] || [ -L ~/$REMOTE_RELEASE_DIR ]; then
    echo 'Rust release $TAG already exists; refusing to overwrite' >&2
    exit 1
fi
mv -nT ~/$REMOTE_STAGE_DIR ~/$REMOTE_RELEASE_DIR
test -d ~/$REMOTE_RELEASE_DIR
test ! -e ~/$REMOTE_STAGE_DIR"

echo "== Activate only the native Rust web service"
ssh "$SSH_TARGET" "cd ~/$REMOTE_RELEASE_DIR && \
    bash activate-rust-release.sh '$TAG' '$APP_VERSION' '$BRAND_FLAG'"

echo "Activated $TAG on $SSH_TARGET for app $APP_VERSION; Python trader was not restarted."
