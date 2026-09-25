"""Golden fixtures must match what the authoritative Python code produces now.

If v3 sizing math changes (dual-implementation rule), this fails until the
fixture is regenerated -- and then the Rust golden test fails until Rust is
updated to match.
"""

import json
import subprocess
import sys
from pathlib import Path

GOLDEN = Path(__file__).with_name("golden")


def test_sizing_fixture_is_current(tmp_path):
    committed = json.loads((GOLDEN / "sizing.json").read_text())
    subprocess.run([sys.executable, str(GOLDEN / "gen_sizing.py")], check=True, capture_output=True)
    regenerated = json.loads((GOLDEN / "sizing.json").read_text())
    (GOLDEN / "sizing.json").write_text(json.dumps(committed, indent=1) + "\n")
    assert regenerated == committed, "parity/golden/sizing.json is stale: rerun gen_sizing.py"
