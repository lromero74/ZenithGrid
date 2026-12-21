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
# Use the same C backend as build-binary.sh: MSVC dies with C1002 on large
# generated C files, so Windows and Linux compile with clang (--clang);
# macOS already defaults to clang. This binary's module set is small and
# never hit C1002 itself, but sharing the app binary's toolchain keeps the
# two builds from drifting apart.
NUITKA_EXTRA_ARGS=""
case "$(uname -s)" in
MINGW*|MSYS*|CYGWIN*|Windows_NT*|Linux*)
    NUITKA_EXTRA_ARGS="--clang"
    ;;
esac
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
    $NUITKA_EXTRA_ARGS \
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
# PYTHONUNBUFFERED: stdout is block-buffered (not line-buffered) once
# redirected to a file/pipe instead of a TTY.
"$VENV_PY" "$REPO_ROOT/deployment/verify-binary.py" \
    --binary "$BINARY" --cwd-new-tmp \
    --env PYTHONUNBUFFERED=1 \
    --url-pattern 'http://127\.0\.0\.1:[0-9]+/\?token=[A-Za-z0-9_-]+' \
    --expect-content 'ZenithGrid' \
    --args --no-browser

echo ""
echo "Build succeeded: $BINARY"
ls -lh "$BINARY"
