"""git describe hardening for deployment shell guards.

A release commit can carry several tags at once (vX.Y.Z, rust-X.Y.Z,
frontend-vX.Y.Z-rc.N). Plain `git describe --tags --exact-match` may
report a non-release tag, so every guard that means "HEAD is on a
release tag" must scope describe with --match/--exclude. These tests
pin the hardened command in each script and run the extracted guard
against real throwaway repos.
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
V_GUARD = "git describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'"
RUST_GUARD = "git describe --tags --exact-match --match 'rust-[0-9]*.[0-9]*.[0-9]*'"

STREAM_SCRIPTS = [
    "deployment/enable-stream-execution.sh",
    "deployment/enable-stream-paper-canary.sh",
    "deployment/exercise-stream-recovery.sh",
    "deployment/rollback-stream-execution.sh",
]


def _guard_line(relpath):
    for line in (ROOT / relpath).read_text(encoding="utf-8").splitlines():
        if "git describe --tags --exact-match" in line:
            return line.strip()
    raise AssertionError(f"no describe guard in {relpath}")


def _repo(tmp_path, tags):
    tmp_path.mkdir(parents=True, exist_ok=True)

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "f.txt").write_text("x")
    git("add", ".")
    git("commit", "-qm", "c1")
    for tag in tags:
        git("tag", tag)
    return tmp_path


def _run_guard(line, cwd, env=None):
    return subprocess.run(
        ["bash", "-c", line], cwd=cwd, capture_output=True, text=True, env=env
    ).returncode


@pytest.mark.parametrize("relpath", STREAM_SCRIPTS)
def test_stream_guard_is_v_scoped(relpath):
    assert V_GUARD in (ROOT / relpath).read_text(encoding="utf-8")


@pytest.mark.parametrize("relpath", STREAM_SCRIPTS)
def test_stream_guard_passes_on_v_tag_and_fails_on_rust_only(relpath, tmp_path):
    line = _guard_line(relpath)
    v_repo = _repo(tmp_path / "v", ["v5.0.2", "rust-0.9.87"])
    rust_repo = _repo(tmp_path / "r", ["rust-0.9.87"])
    assert _run_guard(line, v_repo) == 0
    assert _run_guard(line, rust_repo) != 0


def test_build_binary_version_is_v_scoped():
    source = (ROOT / "deployment" / "build-binary.sh").read_text(encoding="utf-8")
    assert "describe --tags --always --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'" in source


def test_ship_rust_guard_is_rust_scoped():
    source = (ROOT / "deployment" / "rust" / "ship-rust.sh").read_text(encoding="utf-8")
    assert RUST_GUARD in source


def test_ship_rust_guard_matches_rust_tag_on_shared_commit(tmp_path):
    line = _guard_line("deployment/rust/ship-rust.sh")
    repo = _repo(tmp_path, ["v5.0.2", "rust-0.9.87"])
    env = {**os.environ, "TAG": "rust-0.9.87"}
    assert _run_guard(line, repo, env=env) == 0


def test_dormant_lightsail_guards_are_scoped():
    rust = (ROOT / "deployment" / "rust" / "ship-rust-lightsail.sh").read_text(encoding="utf-8")
    app = (ROOT / "deployment" / "ship-lightsail.sh").read_text(encoding="utf-8")
    assert RUST_GUARD in rust
    # ship-lightsail runs git -C "$REPO_ROOT" describe, so match the tail.
    assert "describe --tags --exact-match --match 'v[0-9]*.[0-9]*.[0-9]*' --exclude '*-*'" in app
