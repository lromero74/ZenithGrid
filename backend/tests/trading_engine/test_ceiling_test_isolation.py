import pytest
"""Regression: test execution order must not leak ceiling slots across files.

test_speculative_preflight.py drives _run_new_position_preflight directly;
an admitted evaluation reserves a per-bot ceiling slot that only the full
decide flow releases. Without isolation, the stranded slot made the next
file's buys fail with 'Max concurrent deals (1/1)'. The global
_isolate_ceiling_reservations fixture clears that state; this test pins
the previously failing file order by running both files in a subprocess.
"""

import subprocess
import sys
from pathlib import Path
pytestmark = pytest.mark.usefixtures("offline_public_api")


def test_speculative_before_signal_processor_passes():
    backend = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/trading_engine/test_speculative_preflight.py",
            "tests/trading_engine/test_signal_processor.py",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=backend,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert proc.returncode == 0, (
        "speculative_preflight before signal_processor failed:\n"
        + proc.stdout[-3000:]
        + proc.stderr[-1000:]
    )
