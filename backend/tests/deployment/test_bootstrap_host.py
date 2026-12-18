"""Tests for deployment/bootstrap-host.sh (self-build Phase 1).

The script's version-verification pass is exercised with stub tool binaries
on PATH that report configurable versions, so pass/fail behavior is tested
without a real toolchain. The full-run tests stub every package/network
touchpoint (sudo, dnf, curl, rustup, cargo, pip) and assert the
skip-if-correct behavior for the cargo-zigbuild install. Stub invocations
are logged one per line as "<tool> <args>" in $STUB_LOG.
"""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "deployment" / "bootstrap-host.sh"
TOOLCHAIN = ROOT / "rust-toolchain.toml"
NVMRC = ROOT / "frontend" / ".nvmrc"

RUST_PIN = "1.100.1"
NODE_PIN = "22.22.3"
ZIG_PIN = "0.17.1"
ZIGBUILD_PIN = "0.25.0"
PG_MAJOR = "16"


def _write_stub(bindir: Path, name: str, body: str) -> None:
    p = bindir / name
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(0o755)


def _stub_bin(tmp_path: Path) -> Path:
    """A bin dir whose tools report the pinned versions unless a test
    overrides one via a FAKE_* env var."""
    bindir = tmp_path / "stubbin"
    bindir.mkdir()
    _write_stub(bindir, "rustc", 'echo "rustc ${FAKE_RUSTC:-' + RUST_PIN + '} (deadbeef 2026-01-01)"')
    _write_stub(bindir, "cargo",
                'echo "cargo $@" >> "$STUB_LOG"\n'
                'if [ "$1" = "install" ]; then echo "' + ZIGBUILD_PIN + '" > "$STUB_STATE/zigbuild_version"; fi\n'
                'echo "cargo ${FAKE_RUSTC:-' + RUST_PIN + '} (deadbeef 2026-01-01)"')
    _write_stub(bindir, "cargo-zigbuild",
                'v="$(cat "$STUB_STATE/zigbuild_version" 2>/dev/null)"\n'
                'if [ -z "$v" ]; then v="${FAKE_ZIGBUILD:-' + ZIGBUILD_PIN + '}"; fi\n'
                'echo "cargo-zigbuild $v"')
    # Mimics the ~/.local/bin/zig shim the script installs.
    _write_stub(bindir, "zig",
                'if [ "$1" = "version" ]; then python3.12 -m ziglang version; fi')
    _write_stub(bindir, "node", 'echo "v${FAKE_NODE:-' + NODE_PIN + '}"')
    _write_stub(bindir, "python3.12",
                'if [ "$1" = "--version" ]; then echo "Python ${FAKE_PY:-3.12.7}"; exit 0; fi\n'
                'if [ "$*" = "-m ziglang version" ]; then echo "${FAKE_ZIG:-' + ZIG_PIN + '}"; exit 0; fi\n'
                'echo "python3.12 $@" >> "$STUB_LOG"\nexit 0')
    _write_stub(bindir, "initdb", 'echo "initdb (PostgreSQL) ${FAKE_PG:-' + PG_MAJOR + '.4}"')
    _write_stub(bindir, "rustup", 'echo "rustup $@" >> "$STUB_LOG"\nexit 0')
    _write_stub(bindir, "sudo", 'exec "$@"')
    _write_stub(bindir, "dnf", 'echo "dnf $@" >> "$STUB_LOG"\nexit 0')
    _write_stub(bindir, "curl", 'echo "curl $@" >> "$STUB_LOG"\nexit 0')
    for tool in ("git", "distrobox", "podman", "valkey-server"):
        _write_stub(bindir, tool, "exit 0")
    return bindir


def _env(tmp_path: Path, bindir: Path, **overrides: str) -> dict:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    os_release = tmp_path / "os-release"
    os_release.write_text('ID=fedora\nID_LIKE=""\n')
    env = {
        **os.environ,
        "PATH": f"{bindir}:/usr/bin:/bin",
        "HOME": str(home),
        "STUB_LOG": str(tmp_path / "stub.log"),
        "STUB_STATE": str(state),
        "BOOTSTRAP_OS_RELEASE_FILE": str(os_release),
    }
    env.update(overrides)
    return env


def _run(tmp_path: Path, *args: str, **overrides: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True, text=True, check=False,
        env=_env(tmp_path, _stub_bin(tmp_path), **overrides),
    )


def _log(tmp_path: Path) -> str:
    p = tmp_path / "stub.log"
    return p.read_text() if p.exists() else ""


def test_pin_files_exist_with_expected_versions():
    assert TOOLCHAIN.exists(), "rust-toolchain.toml missing"
    assert 'channel = "1.100.1"' in TOOLCHAIN.read_text()
    assert "x86_64-unknown-linux-musl" in TOOLCHAIN.read_text()
    assert NVMRC.exists(), "frontend/.nvmrc missing"
    assert NVMRC.read_text().strip() == "22.22.3"


def test_verify_passes_when_everything_matches(tmp_path):
    result = _run(tmp_path, "verify")
    assert result.returncode == 0, result.stdout + result.stderr


def test_verify_fails_on_wrong_rustc(tmp_path):
    result = _run(tmp_path, "verify", FAKE_RUSTC="1.85.0")
    assert result.returncode != 0
    assert "rustc" in (result.stdout + result.stderr)


def test_verify_fails_on_wrong_node(tmp_path):
    result = _run(tmp_path, "verify", FAKE_NODE="20.11.0")
    assert result.returncode != 0
    assert "node" in (result.stdout + result.stderr)


def test_verify_fails_on_wrong_python(tmp_path):
    result = _run(tmp_path, "verify", FAKE_PY="3.13.1")
    assert result.returncode != 0
    assert "python" in (result.stdout + result.stderr).lower()


def test_verify_fails_on_wrong_zig(tmp_path):
    result = _run(tmp_path, "verify", FAKE_ZIG="0.14.1")
    assert result.returncode != 0
    assert "zig" in (result.stdout + result.stderr)


def test_verify_fails_on_wrong_cargo_zigbuild(tmp_path):
    result = _run(tmp_path, "verify", FAKE_ZIGBUILD="0.19.0")
    assert result.returncode != 0
    assert "zigbuild" in (result.stdout + result.stderr)


def test_verify_fails_on_postgres_17(tmp_path):
    # Adversarial-review amendment: a future Fedora shipping PG 17 must
    # fail loud, because production and its dumps are PostgreSQL 16.
    result = _run(tmp_path, "verify", FAKE_PG="17.2")
    assert result.returncode != 0
    assert "ostgre" in (result.stdout + result.stderr)


def test_verify_fails_when_a_tool_is_missing(tmp_path):
    bindir = _stub_bin(tmp_path)
    (bindir / "node").unlink()
    result = subprocess.run(
        ["bash", str(SCRIPT), "verify"],
        capture_output=True, text=True, check=False,
        env=_env(tmp_path, bindir),
    )
    assert result.returncode != 0
    assert "node" in (result.stdout + result.stderr)


def test_full_run_skips_zigbuild_install_when_already_correct(tmp_path):
    result = _run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(
        line.startswith("cargo install") for line in _log(tmp_path).splitlines()
    ), _log(tmp_path)


def test_full_run_installs_zigbuild_when_version_is_wrong(tmp_path):
    result = _run(tmp_path, FAKE_ZIGBUILD="0.19.0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(
        line.startswith("cargo install") and "cargo-zigbuild" in line
        for line in _log(tmp_path).splitlines()
    ), _log(tmp_path)
