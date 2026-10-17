"""Tests for scripts/prune_parity_clusters.py (dev-machine cleanup tool)."""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "prune_parity_clusters.py"
spec = importlib.util.spec_from_file_location("prune_parity_clusters", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _cluster(home: Path, name: str, *, age_h: float = 48, pid: int | None = None) -> Path:
    d = home / name
    d.mkdir()
    (d / "PG_VERSION").write_text("16")
    if pid is not None:
        (d / "postmaster.pid").write_text(f"{pid}\n/data\n")
    t = time.time() - age_h * 3600
    os.utime(d, (t, t))
    return d


def _run(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(home)}
    return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, capture_output=True, text=True)


def test_dry_run_deletes_nothing(tmp_path):
    old = _cluster(tmp_path, ".zenith-parity-pg-old")
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert old.exists()
    assert "WOULD DELETE" in result.stdout and "dry-run" in result.stdout


def test_yes_deletes_old_but_skips_recent_live_and_unrelated(tmp_path):
    old = _cluster(tmp_path, ".zenith-parity-pg-old")
    stale_pid = _cluster(tmp_path, ".zenith-parity-pg-stale", pid=2_000_000_000)
    recent = _cluster(tmp_path, ".zenith-parity-pg-new", age_h=1)
    live = _cluster(tmp_path, ".zenith-parity-pg-live", pid=os.getpid())
    other = tmp_path / "keepme"
    other.mkdir()
    result = _run(tmp_path, "--yes")
    assert result.returncode == 0, result.stderr
    assert not old.exists() and not stale_pid.exists()
    assert recent.exists() and live.exists() and other.exists()
    assert "live postmaster" in result.stdout and "modified within 24h" in result.stdout


def test_no_clusters_is_clean(tmp_path):
    result = _run(tmp_path, "--yes")
    assert result.returncode == 0
    assert "0.00 GB" in result.stdout
