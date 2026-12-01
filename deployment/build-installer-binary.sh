#!/usr/bin/env bash
# Compiles installer/web_server.py into a standalone Nuitka binary
# (zenithgrid-installer), packaged alongside the zenithgrid app binary from
# build-binary.sh so a fresh machine can install without any Python/Node
# already present. Second slice of the executable-licensing PRP
# (docs/PRPs/executable-licensing.md) -- see deployment/README-binary-build.md
# for what was learned building both binaries.
#
# Reuses the same dedicated build venv as build-binary.sh
# (deployment/.nuitka-build-venv) -- run that script first, or this one will
# create the venv itself if missing.
#
# Local macOS only for now, matching build-binary.sh's scope.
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
"$VENV_PY" -m pip install nuitka -q

mkdir -p "$OUTPUT_DIR"

echo "Compiling installer with Nuitka..."
# installer/web_server.py does `sys.path.insert(0, PROJECT_ROOT); import setup`
# at runtime -- Nuitka's static import-following does NOT resolve this
# parent-directory pattern automatically (confirmed empirically in
# scratch/nuitka-spike/: it silently fails to bundle setup.py, producing a
# binary that raises ModuleNotFoundError at runtime). The fix is exporting
# PYTHONPATH so Nuitka's own module resolution can find it, plus an explicit
# --include-module to force bundling it.
PYTHONPATH="$REPO_ROOT" "$VENV_PY" -m nuitka \
    --onefile \
    --assume-yes-for-downloads \
    --include-module=setup \
    --include-data-file="$REPO_ROOT/installer/index.html=index.html" \
    --output-dir="$OUTPUT_DIR" \
    --output-filename=zenithgrid-installer \
    "$REPO_ROOT/installer/web_server.py"

BINARY="$OUTPUT_DIR/zenithgrid-installer"
[ -x "$BINARY" ] || { echo "build did not produce an executable at $BINARY" >&2; exit 1; }

echo "Verifying: launching the installer binary and checking it serves the wizard page..."
# Run it from a throwaway CWD -- the installer's own PROJECT_ROOT is computed
# from its (compiled) __file__ / containing_dir, not CWD, so this proves it
# doesn't accidentally depend on being launched from inside the repo.
VERIFY_DIR=$(mktemp -d "${TMPDIR:-/tmp}/zenithgrid-installer-verify.XXXXXX")
LOG_FILE=$(mktemp "${TMPDIR:-/tmp}/zenithgrid-installer-verify.XXXXXX.log")

# PYTHONUNBUFFERED: stdout is block-buffered (not line-buffered) once
# redirected to a file/pipe instead of a TTY -- without this, the wizard-URL
# grep below never sees the printed URL until the buffer happens to flush,
# which effectively never happens for a short-lived verification run
# (confirmed empirically: the log stayed completely empty for 10+ seconds
# without this, despite the server being up and serving requests correctly).
(cd "$VERIFY_DIR" && exec env PYTHONUNBUFFERED=1 "$BINARY" --no-browser > "$LOG_FILE" 2>&1) &
BIN_PID=$!
# Best-effort hard kill that also works on Windows, where Git Bash `kill`
# may only take down the subshell while the native .exe child survives
# (leaving its CWD locked and the later rm -rf failing).
hard_kill() {
    kill -9 "$1" 2>/dev/null || true
    case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*|Windows_NT*)
        taskkill //F //PID "$1" 2>/dev/null || true
        taskkill //F //IM "$(basename "$BINARY")" 2>/dev/null || true
        ;;
    esac
}
cleanup() {
    hard_kill "$BIN_PID"
    pkill -f "$BINARY" 2>/dev/null || true
    # Wait for the server to actually exit: on Windows a running process
    # locks its working directory, so rm -rf fails with "Device or resource
    # busy" if we delete too early.
    for _ in $(seq 1 15); do
        kill -0 "$BIN_PID" 2>/dev/null || break
        sleep 1
    done
    hard_kill "$BIN_PID"
    rm -rf "$VERIFY_DIR" "$LOG_FILE"
}
trap cleanup EXIT

URL=""
ATTEMPTS=0
until [ -n "$URL" ]; do
    # `|| true`: under `set -e -o pipefail`, grep finding no match yet (the
    # expected case on early iterations, before the binary finishes
    # starting) would otherwise abort the whole script instead of retrying.
    URL=$(grep -oE 'http://127\.0\.0\.1:[0-9]+/\?token=[A-Za-z0-9_-]+' "$LOG_FILE" 2>/dev/null | head -1) || true
    ATTEMPTS=$((ATTEMPTS + 1))
    if [ "$ATTEMPTS" -ge 30 ]; then
        echo "installer binary did not print its wizard URL within 30s -- see $LOG_FILE" >&2
        cat "$LOG_FILE" >&2
        exit 1
    fi
    [ -n "$URL" ] || sleep 1
done

WIZARD_HTML=$(curl -sf -m 5 "$URL")
if ! echo "$WIZARD_HTML" | grep -q "ZenithGrid"; then
    echo "wizard page did not contain expected content" >&2
    exit 1
fi
echo "Wizard page served correctly at $URL"

cleanup
trap - EXIT

echo ""
echo "Build succeeded: $BINARY"
ls -lh "$BINARY"
