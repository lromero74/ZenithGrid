#!/usr/bin/env bash
# Compile the backend + embedded frontend into a standalone Nuitka build.
# Local macOS only for now -- no licensing, no code signing, no
# cross-platform matrix. First slice of the executable-licensing PRP
# (docs/PRPs/executable-licensing.md).
#
# Uses --standalone (a directory of files), NOT --onefile. --onefile was
# tried first and compiles/runs fine for normal serving, but its
# bootstrap/payload re-exec silently drops extra argv for this specific
# app's full dependency graph -- confirmed empirically: `zenithgrid.bin
# --init-db` fell through to normal serve mode instead of running --init-db,
# while the identical code under --standalone correctly received argv and
# raised on an unrecognized flag. Isolated spikes (plain script, FastAPI+
# uvicorn, the full heavy dependency set, matching --include-data-dir/
# --output-filename flags) could NOT reproduce this with --onefile -- it
# only showed up in the real ~5000-file compile, so the exact mechanism is
# unconfirmed. --standalone sidesteps it entirely and the CLI modes
# (--init-db/--create-admin) are load-bearing for the installer (Slice 2),
# so correctness wins over a single-file executable here. See
# deployment/README-binary-build.md.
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

PYTHON_BIN="${PYTHON_BIN:-python3.12}"
command -v "$PYTHON_BIN" >/dev/null || {
    echo "$PYTHON_BIN is required (not the ambient python3) -- install Python 3.12" >&2
    exit 1
}
# venv layout differs on Windows (Scripts\ instead of bin/)
VENV_PY="$BUILD_VENV/bin/python3"
case "$(uname -s)" in
MINGW*|MSYS*|CYGWIN*|Windows_NT*)
    VENV_PY="$BUILD_VENV/Scripts/python.exe"
    ;;
esac

echo "Preparing build venv ($BUILD_VENV)..."
if [ ! -d "$BUILD_VENV" ]; then
    "$PYTHON_BIN" -m venv "$BUILD_VENV"
fi
"$VENV_PY" -m pip install --upgrade pip -q
"$VENV_PY" -m pip install -r "$REPO_ROOT/backend/requirements.txt" -q
"$VENV_PY" -m pip install nuitka -q

echo "Building frontend..."
(cd "$REPO_ROOT/frontend" && npm ci && npm run build)

echo "Writing VERSION file (baked-in version string for the frozen binary)..."
git -C "$REPO_ROOT" describe --tags --always > "$REPO_ROOT/VERSION"

echo "Compiling with Nuitka (this takes a while -- large dependency set)..."
rm -rf "$OUTPUT_DIR/zenithgrid" "$OUTPUT_DIR/main.dist" "$OUTPUT_DIR/main.build"
mkdir -p "$OUTPUT_DIR"
(
    cd "$REPO_ROOT/backend"
    "$VENV_PY" -m nuitka \
        --standalone \
        --assume-yes-for-downloads \
        --enable-plugin=numpy \
        --include-data-dir="$REPO_ROOT/frontend/dist=frontend_dist" \
        --include-data-file="$REPO_ROOT/VERSION=VERSION" \
        --output-dir="$OUTPUT_DIR" \
        --output-filename=zenithgrid \
        app/main.py
)
rm -f "$REPO_ROOT/VERSION"

# Nuitka's --standalone mode always names the output dir "main.dist" (from
# the entry script's basename, not --output-filename) but the executable
# inside it correctly takes --output-filename verbatim (no .bin suffix --
# that's a quirk specific to onefile's intermediate build stage, confirmed
# empirically, not standalone-only builds). Normalize the dir name to a
# clean deployment/dist-binary/zenithgrid/zenithgrid so the installer's
# PROJECT_ROOT/zenithgrid/zenithgrid lookup convention doesn't have to know
# Nuitka's naming quirks.
mv "$OUTPUT_DIR/main.dist" "$OUTPUT_DIR/zenithgrid"
rm -rf "$OUTPUT_DIR/main.build"

BINARY="$OUTPUT_DIR/zenithgrid/zenithgrid"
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
(cd "$REPO_ROOT/backend" && exec "$BINARY" > "$OUTPUT_DIR/run.log" 2>&1) &
BIN_PID=$!
# exec makes BIN_PID the binary itself, not a subshell (on Windows a killed
# subshell would otherwise orphan the native .exe, whose locked files then
# break the later zip step). taskkill covers Git Bash shells whose `kill`
# cannot terminate native Windows processes.
hard_kill() {
    kill -9 "$1" 2>/dev/null || true
    case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*|Windows_NT*)
        taskkill //F //PID "$1" 2>/dev/null || true
        taskkill //F //IM "$(basename "$BINARY")" 2>/dev/null || true
        ;;
    esac
}
cleanup() { hard_kill "$BIN_PID"; pkill -f "$BINARY" 2>/dev/null || true; }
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
