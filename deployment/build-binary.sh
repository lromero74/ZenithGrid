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
git -C "$REPO_ROOT" describe --tags --always --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*' > "$REPO_ROOT/VERSION"

echo "Compiling with Nuitka (this takes a while -- large dependency set)..."
# --disable-ccache (below): CI runners are ephemeral, so ccache/clcache is
# always cold (0 hits observed) and only adds failure modes -- on
# windows-latest its preprocessor step died with "c1: fatal error C1083:
# Cannot open source file: 'C:/Program'" on files cl compiles fine directly.
rm -rf "$OUTPUT_DIR/zenithgrid" "$OUTPUT_DIR/main.dist" "$OUTPUT_DIR/main.build"
mkdir -p "$OUTPUT_DIR"
# MSVC runs out of heap (fatal error C1002) on the giant google-genai types
# translation unit when compiling the app on Windows: raise the compiler
# heap limit to the documented maximum (/Zm2000; /Zm1000 was measured
# insufficient for module.google.genai.types.c). Windows-only
# (CL is MSVC-specific).
NUITKA_EXTRA_ARGS=""
case "$(uname -s)" in
MINGW*|MSYS*|CYGWIN*|Windows_NT*)
    export CL="${CL:+$CL }/Zm2000"
    # Git Bash (MSYS2) rewrites POSIX-looking values in the environment of
    # the native processes it spawns: without this, /Zm2000 arrives at
    # cl.exe as "C:/Program Files/Git/Zm2000" and is ignored (D9024/D9027),
    # so the heap-limit fix silently does nothing and C1002 persists.
    export MSYS2_ENV_CONV_EXCL=CL
    # Windows runners OOM on the giant TUs: two of them died within 2s of
    # each other (box exhaustion -- C1002 persisted at the /Zm2000 maximum
    # with only 2 jobs, and --low-memory didn't move it). Serialize C
    # compilation there: one giant TU at a time gets the whole box. Slow
    # (~4h) but the only lever left short of toolchain surgery. macOS
    # compiles fine in parallel (already green), so leave it alone.
    NUITKA_EXTRA_ARGS="--jobs=1 --low-memory"
    ;;
Linux*)
    # Linux runners exhaust the same way under parallel C compilation:
    # run 49719152948 lost the ubuntu-latest runner mid-build ("The hosted
    # runner lost communication with the server", step cancelled at
    # 58m33s) while the serialized Windows leg and parallel macOS leg
    # survived. Serialize here too: one giant TU at a time.
    NUITKA_EXTRA_ARGS="--jobs=1 --low-memory"
    ;;
esac
(
    cd "$REPO_ROOT/backend"
    "$VENV_PY" -m nuitka \
        --standalone \
        --assume-yes-for-downloads \
        --disable-ccache \
        $NUITKA_EXTRA_ARGS \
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

# The frozen server pings Redis during startup and refuses to boot without
# it; CI runners have no Redis, so start a throwaway local one for
# verification (persistence off). Left running afterwards -- harmless on
# ephemeral runners and matches a normal dev machine.
case "$(uname -s)" in
Linux*)
    command -v redis-server >/dev/null || sudo apt-get install -y redis-server
    redis-server --daemonize yes --port 6379 --save '' --appendonly no
    ;;
Darwin*)
    command -v redis-server >/dev/null || brew install redis
    redis-server --daemonize yes --port 6379 --save '' --appendonly no
    ;;
MINGW*|MSYS*|CYGWIN*|Windows_NT*)
    if ! command -v redis-server >/dev/null; then
        choco install redis -y
        hash -r
    fi
    powershell.exe -NoProfile -Command "Start-Process redis-server -ArgumentList '--port','6379','--save','','--appendonly','no' -WindowStyle Hidden"
    ;;
esac
for i in $(seq 1 30); do
    if "$VENV_PY" -c "import socket; socket.create_connection(('127.0.0.1', 6379), timeout=1).close()"; then
        break
    fi
    if [ "$i" = 30 ]; then
        echo "throwaway redis did not start on 127.0.0.1:6379" >&2
        exit 1
    fi
    sleep 1
done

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
# verify-binary.py owns the whole launch/poll/terminate/cleanup cycle with
# real cross-platform process handles (no shell job-control, which breaks on
# Windows: Git Bash signals may not reach the native .exe, orphaning it and
# locking the files the later zip step needs).
# The frozen binary refuses to boot without a non-default JWT secret
# (main.py raises at startup); CI runners have no .env, so hand it a
# throwaway verify-only value. Never a real secret -- this only unlocks the
# health check on an ephemeral runner.
"$VENV_PY" "$REPO_ROOT/deployment/verify-binary.py" \
    --binary "$BINARY" --cwd "$REPO_ROOT/backend" \
    --env JWT_SECRET_KEY=verify-only-throwaway-not-a-real-secret \
    --poll-url http://127.0.0.1:8100/api/health \
    --expect-content '"status"' \
    --also-get http://127.0.0.1:8100/ \
    --also-expect '<div id="root"'

echo ""
echo "Build succeeded: $BINARY"
ls -lh "$BINARY"
