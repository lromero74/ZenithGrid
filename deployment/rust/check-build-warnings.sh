#!/usr/bin/env bash
# Regression gate for T-objcopy-warning: the musl ship build
# (`cargo zigbuild --release --target x86_64-unknown-linux-musl`, same flags
# as deployment/rust/ship-rust.sh) must emit zero warnings. Linker/objcopy
# noise hides real link problems in the shipped binaries, so any `warning:`
# line fails this check.
set -euo pipefail
ROOT=$(git rev-parse --show-toplevel)
cd "$ROOT"
export PATH="$HOME/.cargo/bin:$PATH"
LOG=$(mktemp "${TMPDIR:-/tmp}/zigbuild-warnings.XXXXXX")
cleanup() { rm -f "$LOG"; }
trap cleanup EXIT
(cd backend-rs && ZENITH_RELEASE="${ZENITH_RELEASE:-}" cargo zigbuild --release --target x86_64-unknown-linux-musl >"$LOG" 2>&1) || {
    echo "build FAILED -- log:" >&2
    cat "$LOG" >&2
    exit 1
}
if grep -E "^[[:space:]]*(warning|error)" "$LOG"; then
    echo "build emitted warnings -- failing (see lines above)" >&2
    exit 1
fi
echo "no build warnings"
