#!/usr/bin/env bash
# bootstrap-host.sh — take a bare Fedora-family host from a fresh clone to a
# full ZenithGrid build toolchain (self-build Phase 1).
#
# Supported target: Fedora-family hosts only (dnf-based; /etc/os-release
# identifies as fedora or fedora-like). Other distros are out of scope.
#
# Installs:
#   - dnf packages: git, python3 + python3.12, postgresql-server, valkey
#     (the Redis successor Fedora ships and production runs), distrobox,
#     podman, curl, gcc, xz. The verification pass asserts the PostgreSQL
#     major is 16, matching production, and fails loud otherwise.
#   - Rust via rustup; the toolchain is pinned by rust-toolchain.toml at the
#     repo root (this script reads the pin from that file, never a copy)
#   - Node, pinned by frontend/.nvmrc (read from that file), from the
#     official nodejs.org tarball, SHA256-verified, user-level in ~/.local
#   - zig via the pinned ziglang PyPI package, plus a `zig` shim in
#     ~/.local/bin
#   - cargo-zigbuild at the pinned version — skipped when the correct
#     version is already installed, which is what makes re-runs cheap
#
# Idempotent: re-running skips whatever is already at its pinned version.
# Ends with a fail-loud verification pass; `bootstrap-host.sh verify` runs
# that pass alone.
set -euo pipefail

ZIGLANG_VERSION="0.17.1"         # PyPI package "ziglang" (pin verified on PyPI)
CARGO_ZIGBUILD_VERSION="0.25.0"
PYTHON_PIN="3.12"
PG_MAJOR_PIN="16"

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

rust_pin() { sed -n 's/^channel *= *"\([^"]*\)".*/\1/p' "$ROOT/rust-toolchain.toml" | head -1; }
node_pin() { tr -d 'v \t\r\n' <"$ROOT/frontend/.nvmrc"; }

zigbuild_version() {
    command -v cargo-zigbuild >/dev/null 2>&1 || return 0
    cargo-zigbuild --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true
}

find_initdb() {
    if command -v initdb >/dev/null 2>&1; then
        command -v initdb
    elif [ -x /usr/lib/pgsql/bin/initdb ]; then
        echo /usr/lib/pgsql/bin/initdb
    elif command -v pg_config >/dev/null 2>&1; then
        echo "$(pg_config --bindir)/initdb"
    fi
}

# ---------------------------------------------------------------- verify ---
VERIFY_FAILS=0

report() { # name expected actual
    if [ -n "$3" ] && [ "$2" = "$3" ]; then
        say "ok   $1 $3"
    else
        printf 'FAIL %s: expected %s, got %s\n' "$1" "$2" "${3:-missing}" >&2
        VERIFY_FAILS=$((VERIFY_FAILS + 1))
    fi
}

verify() {
    VERIFY_FAILS=0
    report rustc "$(rust_pin)" \
        "$(rustc --version 2>/dev/null | awk '{print $2}' || true)"
    report cargo-zigbuild "$CARGO_ZIGBUILD_VERSION" "$(zigbuild_version)"
    report node "$(node_pin)" \
        "$(node --version 2>/dev/null | tr -d 'v' || true)"
    report python "Python $PYTHON_PIN" \
        "$(python3.12 --version 2>/dev/null | sed -n 's/^\(Python [0-9]*\.[0-9]*\).*/\1/p' || true)"
    report zig "$ZIGLANG_VERSION" \
        "$(zig version 2>/dev/null || true)"

    local initdb pg_major=""
    initdb=$(find_initdb)
    [ -n "$initdb" ] && pg_major=$("$initdb" --version 2>/dev/null | sed -n 's/.*(PostgreSQL) \([0-9]*\).*/\1/p' || true)
    report PostgreSQL "$PG_MAJOR_PIN" "$pg_major"

    local tool
    for tool in git distrobox podman valkey-server; do
        if command -v "$tool" >/dev/null 2>&1; then
            say "ok   $tool present"
        else
            printf 'FAIL %s: expected present, got missing\n' "$tool" >&2
            VERIFY_FAILS=$((VERIFY_FAILS + 1))
        fi
    done

    [ "$VERIFY_FAILS" -eq 0 ] || return 1
    say "verification passed: toolchain matches every pin"
}

# --------------------------------------------------------------- install ---
check_fedora() {
    local f="${BOOTSTRAP_OS_RELEASE_FILE:-/etc/os-release}" id like
    [ -f "$f" ] || die "cannot read $f"
    id=$(sed -n 's/^ID=//p' "$f" | tr -d '"')
    like=$(sed -n 's/^ID_LIKE=//p' "$f" | tr -d '"')
    case " $id $like " in
        *" fedora "*) ;;
        *) die "unsupported host: $f does not identify a Fedora-family system (ID=$id ID_LIKE=$like)" ;;
    esac
}

install_packages() {
    say "== dnf packages"
    # shellcheck disable=SC2086
    $SUDO dnf install -y git python3 python3.12 postgresql-server valkey \
        distrobox podman curl gcc xz
}

install_rust() {
    say "== rust (rustup, toolchain from rust-toolchain.toml)"
    if ! command -v rustup >/dev/null 2>&1; then
        curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs |
            sh -s -- -y --default-toolchain none
    fi
    (cd "$ROOT" && rustup toolchain install)
}

install_node() {
    local want arch base tmp
    want=$(node_pin)
    if command -v node >/dev/null 2>&1 && [ "$(node --version)" = "v$want" ]; then
        say "== node $want already installed, skipping"
        return
    fi
    say "== node $want (official tarball, SHA256-verified)"
    case "$(uname -m)" in
        x86_64) arch=x64 ;;
        aarch64) arch=arm64 ;;
        *) die "unsupported architecture: $(uname -m)" ;;
    esac
    base="node-v$want-linux-$arch"
    tmp=$(mktemp -d)
    curl -fsSL -o "$tmp/$base.tar.xz" "https://nodejs.org/dist/v$want/$base.tar.xz"
    curl -fsSL -o "$tmp/SHASUMS256.txt" "https://nodejs.org/dist/v$want/SHASUMS256.txt"
    (cd "$tmp" && grep " $base.tar.xz\$" SHASUMS256.txt | sha256sum -c -)
    mkdir -p "$HOME/.local/share" "$HOME/.local/bin"
    rm -rf "${HOME:?}/.local/share/$base"
    tar -xJf "$tmp/$base.tar.xz" -C "$HOME/.local/share"
    ln -sf "$HOME/.local/share/$base/bin/node" "$HOME/.local/bin/node"
    ln -sf "$HOME/.local/share/$base/bin/npm" "$HOME/.local/bin/npm"
    ln -sf "$HOME/.local/share/$base/bin/npx" "$HOME/.local/bin/npx"
    rm -rf "$tmp"
}

install_zig() {
    say "== zig (ziglang==$ZIGLANG_VERSION via pip)"
    python3.12 -m pip --version >/dev/null 2>&1 ||
        python3.12 -m ensurepip --default-pip >/dev/null
    if [ "$(python3.12 -m ziglang version 2>/dev/null || true)" != "$ZIGLANG_VERSION" ]; then
        python3.12 -m pip install --user "ziglang==$ZIGLANG_VERSION"
    else
        say "ziglang $ZIGLANG_VERSION already installed, skipping"
    fi
    mkdir -p "$HOME/.local/bin"
    printf '#!/bin/sh\nexec python3.12 -m ziglang "$@"\n' >"$HOME/.local/bin/zig"
    chmod +x "$HOME/.local/bin/zig"
}

install_zigbuild() {
    if [ "$(zigbuild_version)" = "$CARGO_ZIGBUILD_VERSION" ]; then
        say "== cargo-zigbuild $CARGO_ZIGBUILD_VERSION already installed, skipping"
        return
    fi
    say "== cargo-zigbuild $CARGO_ZIGBUILD_VERSION (cargo install --locked)"
    (cd "$ROOT" && cargo install --locked --version "$CARGO_ZIGBUILD_VERSION" cargo-zigbuild)
}

main() {
    case "${1:-all}" in
        verify)
            verify
            ;;
        all)
            check_fedora
            install_packages
            install_rust
            install_node
            install_zig
            install_zigbuild
            verify || die "bootstrap verification failed (see FAIL lines above)"
            say "bootstrap complete. Ensure \$HOME/.cargo/bin and \$HOME/.local/bin are on your PATH."
            ;;
        *)
            die "usage: $0 [verify]"
            ;;
    esac
}

main "$@"
