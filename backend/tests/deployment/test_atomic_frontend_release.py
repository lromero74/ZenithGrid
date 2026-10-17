"""Tests for atomic frontend release activation and rollback."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[3] / "deployment" / "activate-frontend-release.sh"


def _has_passwordless_sudo() -> bool:
    """activate-frontend-release.sh publishes the nginx root via sudo. Without
    passwordless sudo (e.g. a dev laptop or CI shell) the script exits non-zero
    after the symlink swap, so the success-path tests can't run there."""
    if shutil.which("sudo") is None:
        return False
    return subprocess.run(
        ["sudo", "-n", "true"], capture_output=True
    ).returncode == 0


requires_sudo = pytest.mark.skipif(
    not _has_passwordless_sudo(),
    reason="needs passwordless sudo (script publishes the nginx root via sudo)",
)


def _make_release(frontend_root: Path, version: str, *, assets: bool = True) -> None:
    release = frontend_root / "releases" / version
    release.mkdir(parents=True)
    (release / "index.html").write_text(f"<html>{version}</html>")
    if assets:
        (release / "assets").mkdir()


def _run(frontend_root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "FRONTEND_ROOT": str(frontend_root)}
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@requires_sudo
def test_activation_migrates_legacy_dist_and_switches_symlink_atomically(tmp_path):
    frontend_root = tmp_path / "frontend"
    legacy_dist = frontend_root / "dist"
    legacy_dist.mkdir(parents=True)
    (legacy_dist / "index.html").write_text("legacy")
    _make_release(frontend_root, "v3.4.5")

    result = _run(frontend_root, "v3.4.5")

    assert result.returncode == 0, result.stderr
    assert (frontend_root / "dist").is_symlink()
    assert os.readlink(frontend_root / "dist") == "releases/v3.4.5"
    assert "legacy-" in (frontend_root / ".previous-frontend-release").read_text()


@requires_sudo
def test_rollback_switches_to_previous_release_and_records_current(tmp_path):
    frontend_root = tmp_path / "frontend"
    _make_release(frontend_root, "v3.4.4")
    _make_release(frontend_root, "v3.4.5")
    os.symlink("releases/v3.4.4", frontend_root / "dist")
    assert _run(frontend_root, "v3.4.5").returncode == 0

    result = _run(frontend_root, "--rollback")

    assert result.returncode == 0, result.stderr
    assert os.readlink(frontend_root / "dist") == "releases/v3.4.4"
    assert (frontend_root / ".previous-frontend-release").read_text().strip() == "releases/v3.4.5"


def test_activation_rejects_incomplete_artifact(tmp_path):
    frontend_root = tmp_path / "frontend"
    _make_release(frontend_root, "v3.4.5", assets=False)

    result = _run(frontend_root, "v3.4.5")

    assert result.returncode != 0
    assert "assets directory" in result.stderr
    assert not (frontend_root / "dist").exists()


# --- pruning -----------------------------------------------------------------

def _versions(frontend_root: Path) -> set:
    return {p.name for p in (frontend_root / "releases").iterdir()}


def _run_keep(frontend_root: Path, keep: str, *args: str) -> subprocess.CompletedProcess:
    # Fake sudo (runs the command, skips chown) and a temp nginx root, so these
    # tests need neither real sudo nor root.
    shim = frontend_root.parent / "shim"
    shim.mkdir(exist_ok=True)
    (shim / "sudo").write_text('#!/bin/sh\n[ "$1" = chown ] && exit 0\nexec "$@"\n')
    (shim / "sudo").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}",
        "FRONTEND_ROOT": str(frontend_root),
        "FRONTEND_RELEASES_KEEP": keep,
        "NGINX_FRONTEND_ROOT": str(frontend_root.parent / "nginx-root"),
    }
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, check=False)


def test_activation_prunes_to_newest_keep_by_version_order(tmp_path):
    frontend_root = tmp_path / "frontend"
    for v in ["v3.2.0", "v3.9.0", "v3.10.0", "v3.11.0", "v3.12.0", "v3.13.0"]:
        _make_release(frontend_root, v)
    os.symlink("releases/v3.13.0", frontend_root / "dist")

    result = _run_keep(frontend_root, "3", "v3.12.0")

    assert result.returncode == 0, result.stderr
    # newest 3 by sort -V: 3.11, 3.12, 3.13 (3.9 < 3.10 numerically, not lexically)
    assert _versions(frontend_root) == {"v3.11.0", "v3.12.0", "v3.13.0"}
    assert "Pruned" in result.stdout


def test_active_and_previous_kept_even_when_old(tmp_path):
    frontend_root = tmp_path / "frontend"
    for v in ["v3.1.0", "v3.2.0", "v3.50.0", "v3.51.0", "v3.52.0"]:
        _make_release(frontend_root, v)
    os.symlink("releases/v3.1.0", frontend_root / "dist")

    result = _run_keep(frontend_root, "1", "v3.2.0")

    assert result.returncode == 0, result.stderr
    # keep=1 newest (3.52), active (3.2), previous (3.1)
    assert _versions(frontend_root) == {"v3.1.0", "v3.2.0", "v3.52.0"}
    rollback = _run_keep(frontend_root, "1", "--rollback")
    assert rollback.returncode == 0, rollback.stderr
    assert os.readlink(frontend_root / "dist") == "releases/v3.1.0"


def test_prune_ignores_non_matching_names_and_symlinks(tmp_path):
    frontend_root = tmp_path / "frontend"
    for v in ["v3.1.0", "v3.2.0", "v3.3.0"]:
        _make_release(frontend_root, v)
    releases = frontend_root / "releases"
    (releases / "legacy-20260101000000").mkdir()
    (releases / "notes").mkdir()
    (releases / "stray-file").write_text("x")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, releases / "v0.0.1")
    os.symlink("releases/v3.3.0", frontend_root / "dist")

    result = _run_keep(frontend_root, "1", "v3.2.0")

    assert result.returncode == 0, result.stderr
    names = _versions(frontend_root)
    assert {"legacy-20260101000000", "notes", "stray-file", "v0.0.1"} <= names
    assert "v3.1.0" not in names
    assert outside.exists()


def test_failed_activation_prunes_nothing(tmp_path):
    frontend_root = tmp_path / "frontend"
    for v in ["v3.1.0", "v3.2.0", "v3.3.0"]:
        _make_release(frontend_root, v)
    _make_release(frontend_root, "v3.4.0", assets=False)

    result = _run_keep(frontend_root, "1", "v3.4.0")

    assert result.returncode != 0
    assert _versions(frontend_root) == {"v3.1.0", "v3.2.0", "v3.3.0", "v3.4.0"}
