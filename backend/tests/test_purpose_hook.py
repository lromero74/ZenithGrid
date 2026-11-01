"""Runs scripts/test_pre_commit_hook.sh (the PURPOSE.md pre-commit guard) so the critical-path
selector reaches it: the selector runs backend tests, not scripts/."""
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HOOK_TEST = REPO / "scripts" / "test_pre_commit_hook.sh"


def test_pre_commit_purpose_guard_passes():
    if shutil.which("bash") is None or shutil.which("git") is None:
        pytest.skip("bash and git are required to run the hook test")
    proc = subprocess.run(["bash", str(HOOK_TEST)], capture_output=True, text=True, timeout=300)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert "PASS: PURPOSE.md guard rejects staged PURPOSE.md" in out, out
