#!/usr/bin/env bash
# Proof-of-concept: compile the backend + embedded frontend into a single
# standalone Nuitka binary. Local macOS only for now -- no licensing, no
# code signing, no cross-platform matrix. First slice of the
# executable-licensing PRP (docs/PRPs/executable-licensing.md).
#
# Requires python3.12 (Nuitka's Python 3.14 support is unverified; 3.12 was
# confirmed working in scratch/nuitka-spike/). Uses a dedicated venv under
# deployment/.nuitka-build-venv, kept separate from the app's normal
# backend/venv so the build toolchain (Nuitka + a C compiler) never leaks
# into the dev/prod runtime environment.
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
BUILD_VENV="$REPO_ROOT/deployment/.nuitka-build-venv"
OUTPUT_DIR="$REPO_ROOT/deployment/dist-binary"

command -v python3.12 >/dev/null || {
    echo "python3.12 is required (not the ambient python3) -- install via Homebrew" >&2
    exit 1
}

echo "Preparing build venv ($BUILD_VENV)..."
if [ ! -d "$BUILD_VENV" ]; then
    python3.12 -m venv "$BUILD_VENV"
fi
"$BUILD_VENV/bin/pip" install --upgrade pip -q
"$BUILD_VENV/bin/pip" install -r "$REPO_ROOT/backend/requirements.txt" -q
"$BUILD_VENV/bin/pip" install nuitka -q

echo "Building frontend..."
(cd "$REPO_ROOT/frontend" && npm ci && npm run build)

echo "Writing VERSION file (baked-in version string for the frozen binary)..."
git -C "$REPO_ROOT" describe --tags --always > "$REPO_ROOT/VERSION"

echo "Compiling with Nuitka (this takes a while -- large dependency set)..."
rm -rf "$OUTPUT_DIR"
mkdir -p "$OUTPUT_DIR"
(
    cd "$REPO_ROOT/backend"
    "$BUILD_VENV/bin/python3" -m nuitka \
        --onefile \
        --assume-yes-for-downloads \
        --enable-plugin=numpy \
        --include-data-dir="$REPO_ROOT/frontend/dist=frontend_dist" \
        --include-data-file="$REPO_ROOT/VERSION=VERSION" \
        --output-dir="$OUTPUT_DIR" \
        --output-filename=zenithgrid \
        app/main.py
)
rm -f "$REPO_ROOT/VERSION"

BINARY="$OUTPUT_DIR/zenithgrid"
[ -x "$BINARY" ] || { echo "build did not produce an executable at $BINARY" >&2; exit 1; }

# A dev/prod backend already listening on 8100 would make the checks below
# silently pass against THAT process instead of the binary we just built --
# refuse to "verify" against a process we didn't start.
if curl -sf -m 2 http://127.0.0.1:8100/api/health > /dev/null 2>&1; then
    echo "port 8100 is already serving something -- stop it first (e.g. ./bot.sh stop" >&2
    echo "or launchctl unload ~/Library/LaunchAgents/com.zenithgrid.backend.plist) so this" >&2
    echo "script verifies the binary it just built, not an already-running process" >&2
    exit 1
fi

echo "Verifying: launching binary and checking health + SPA..."
# .env lives in backend/ and pydantic-settings resolves env_file relative to
# CWD, not the binary's location -- run from there so config loads correctly.
(cd "$REPO_ROOT/backend" && "$BINARY" > "$OUTPUT_DIR/run.log" 2>&1) &
BIN_PID=$!
# $BIN_PID is the subshell, not the binary directly -- pkill by path as a
# belt-and-braces cleanup in case signal forwarding doesn't take down the
# actual binary process.
cleanup() { kill "$BIN_PID" 2>/dev/null || true; pkill -f "$BINARY" 2>/dev/null || true; }
trap cleanup EXIT

ATTEMPTS=0
until curl -sf -m 2 http://127.0.0.1:8100/api/health > /dev/null 2>&1; do
    ATTEMPTS=$((ATTEMPTS + 1))
    if [ "$ATTEMPTS" -ge 60 ]; then
        echo "binary did not become healthy within 60s -- see $OUTPUT_DIR/run.log" >&2
        cat "$OUTPUT_DIR/run.log" >&2
        exit 1
    fi
    sleep 1
done

HEALTH=$(curl -sf http://127.0.0.1:8100/api/health)
echo "health: $HEALTH"

SPA_STATUS=$(curl -s -o /tmp/zenithgrid-spa-check.html -w "%{http_code}" http://127.0.0.1:8100/)
if [ "$SPA_STATUS" != "200" ] || ! grep -q "<div id=\"root\"" /tmp/zenithgrid-spa-check.html 2>/dev/null; then
    echo "SPA root did not return the expected index.html (status $SPA_STATUS)" >&2
    exit 1
fi
echo "SPA root: OK ($SPA_STATUS)"

cleanup
trap - EXIT

echo ""
echo "Build succeeded: $BINARY"
ls -lh "$BINARY"
