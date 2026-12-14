"""Rust health wait in deployment/rust/activate-rust-release.sh.

A Rust startup can be delayed ~16 s when the S3 brand read times out, so the
post-restart health wait must outlast that (2026-12-13: a 10 s wait reported a
false activation failure). The script needs a live host (systemctl --user,
$HOME/ZenithGrid-rs), so the test extracts the wait loop itself and runs that
exact line in bash with stubbed `health` and `sleep`.
"""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ACTIVATOR = ROOT / "deployment" / "rust" / "activate-rust-release.sh"
MIN_WAIT_SECONDS = 60


def _wait_loop() -> str:
    loops = [
        line.strip()
        for line in ACTIVATOR.read_text().splitlines()
        if line.strip().startswith("for ") and "health 8200" in line
    ]
    assert len(loops) == 1, f"expected exactly one Rust health wait loop, got {loops}"
    return loops[0]


def _run_wait(tmp_path, healthy_on_attempt):
    """Run the real loop line; return (attempts, total seconds slept)."""
    attempts = tmp_path / "attempts"
    slept = tmp_path / "slept"
    attempts.touch()
    slept.touch()
    stubs = (
        f'health() {{ echo x >> "{attempts}"; '
        f'[ "$(wc -l < "{attempts}")" -ge {healthy_on_attempt} ]; }}\n'
        f'sleep() {{ echo "$1" >> "{slept}"; }}\n'
    )
    subprocess.run(["bash", "-c", stubs + _wait_loop()], check=True, timeout=30)
    count = len(attempts.read_text().split())
    total = sum(float(v) for v in slept.read_text().split())
    return count, total


def test_rust_health_wait_outlasts_a_delayed_startup(tmp_path):
    # Never healthy: the loop must keep waiting for at least MIN_WAIT_SECONDS.
    _, total = _run_wait(tmp_path, healthy_on_attempt=10**9)
    assert total >= MIN_WAIT_SECONDS


def test_rust_health_wait_covers_a_sixteen_second_startup(tmp_path):
    # Healthy only after ~16 s of 0.2 s polls (attempt 81 follows 80 sleeps).
    attempts, total = _run_wait(tmp_path, healthy_on_attempt=81)
    assert attempts == 81
    assert 15.9 <= total <= 16.1


def test_rust_health_wait_returns_immediately_when_already_healthy(tmp_path):
    attempts, total = _run_wait(tmp_path, healthy_on_attempt=1)
    assert attempts == 1
    assert total == 0
