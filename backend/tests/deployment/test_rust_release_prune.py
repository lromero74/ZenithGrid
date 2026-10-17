"""Tests for deployment/prune-releases.sh as used by ship-rust.sh (rust-X.Y.Z dirs)."""

import os
import subprocess
from pathlib import Path

PRUNE = Path(__file__).resolve().parents[3] / "deployment" / "prune-releases.sh"
SHIP = Path(__file__).resolve().parents[3] / "deployment" / "rust" / "ship-rust.sh"


def _prune(root: Path, keep: str, *protected: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(PRUNE), str(root), "rust-[0-9]*", keep, *protected],
        capture_output=True, text=True, check=False,
    )


def _mk(root: Path, *names: str) -> None:
    for n in names:
        (root / n).mkdir(parents=True)
        (root / n / "zenith-server").write_text("bin")


def test_keeps_newest_n_by_version_sort(tmp_path):
    _mk(tmp_path, "rust-0.2.0", "rust-0.9.0", "rust-0.10.0", "rust-0.11.0")
    result = _prune(tmp_path, "2")
    assert result.returncode == 0, result.stderr
    assert {p.name for p in tmp_path.iterdir()} == {"rust-0.10.0", "rust-0.11.0"}


def test_protected_current_and_previous_survive(tmp_path):
    _mk(tmp_path, "rust-0.1.0", "rust-0.2.0", "rust-0.3.0", "rust-0.4.0")
    result = _prune(tmp_path, "1", "rust-0.1.0", "rust-0.2.0")
    assert result.returncode == 0, result.stderr
    assert {p.name for p in tmp_path.iterdir()} == {"rust-0.1.0", "rust-0.2.0", "rust-0.4.0"}


def test_non_matching_entries_and_symlinks_untouched(tmp_path):
    _mk(tmp_path, "rust-0.1.0", "rust-0.2.0")
    (tmp_path / "other").mkdir()
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    os.symlink(outside, tmp_path / "rust-0.0.1")
    result = _prune(tmp_path, "1")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "other").is_dir()
    assert (tmp_path / "rust-0.0.1").is_symlink() and outside.exists()
    assert not (tmp_path / "rust-0.1.0").exists()


def test_missing_root_is_noop_and_bad_keep_fails(tmp_path):
    assert _prune(tmp_path / "nope", "5").returncode == 0
    assert _prune(tmp_path, "abc").returncode != 0


def test_ship_rust_uses_shared_helper_after_activation():
    text = SHIP.read_text()
    assert "prune-releases.sh" in text
    assert text.index("== activate") < text.index("== prune old releases")
