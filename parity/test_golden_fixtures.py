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


def test_stream_candle_fixture_is_current():
    """Rebuild the stream golden from the committed recording with today's
    Python; a v3 change to parsing/candle building must regenerate it (and
    then the Rust golden test must pass against it)."""
    import gzip

    path = Path(__file__).with_name("stream") / "candle_golden.json.gz"
    committed = gzip.open(path, "rb").read()
    subprocess.run([sys.executable, str(path.with_name("gen_candle_golden.py"))], check=True, capture_output=True)
    regenerated = gzip.open(path, "rb").read()
    with gzip.open(path, "wb", compresslevel=9) as fh:
        fh.write(committed)
    assert json.loads(regenerated) == json.loads(committed), "parity/stream/candle_golden.json.gz is stale"
