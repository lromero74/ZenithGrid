"""Golden fixtures must match what the authoritative Python code produces now.

If v3 sizing math changes (dual-implementation rule), this fails until the
fixture is regenerated -- and then the Rust golden test fails until Rust is
updated to match.
"""

import json
import os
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


def test_so_per_order_fixture_is_current_and_hash_seed_independent():
    """Per-safety-order conditions + grace-budget cap golden (Python-only).

    The generator drives the real strategy with synthetic data; regenerate
    under two seeds, restore the committed bytes, and require all three to
    match. Rust is untouched by this feature (no new kernels), so no Rust
    test consumes this file.
    """
    path = GOLDEN / "so_per_order.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_so_per_order.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], (
        "gen_so_per_order.py output depends on PYTHONHASHSEED")
    assert outputs[0] == committed, (
        "parity/golden/so_per_order.json is stale: rerun gen_so_per_order.py")


STREAM = Path(__file__).with_name("stream")


def _assert_gz_fixture_current(name: str, generator: str) -> None:
    """Regenerate a gzipped stream fixture with today's Python, restore the
    committed bytes, and fail if they differ (a v3 change must regenerate it,
    and then the Rust golden test must pass against it)."""
    import gzip

    path = STREAM / name
    committed = path.read_bytes()
    try:
        subprocess.run([sys.executable, str(STREAM / generator)], check=True, capture_output=True)
        regenerated = gzip.open(path, "rb").read()
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    stale = f"parity/stream/{name} is stale: rerun {generator}"
    assert json.loads(regenerated) == json.loads(gzip.decompress(committed)), stale


def test_stream_candle_fixture_is_current():
    _assert_gz_fixture_current("candle_golden.json.gz", "gen_candle_golden.py")


def test_stream_rollup_fixture_is_current():
    _assert_gz_fixture_current("rollup_golden.json.gz", "gen_rollup_golden.py")


def test_stream_connection_fixture_is_current():
    _assert_gz_fixture_current("connection_golden.json.gz", "gen_connection_golden.py")


def test_stream_store_fixture_is_current():
    _assert_gz_fixture_current("store_golden.json.gz", "gen_store_golden.py")


def test_stream_pipeline_fixture_is_current():
    _assert_gz_fixture_current("pipeline_golden.json.gz", "gen_pipeline_golden.py")


def test_stream_source_guard_fixture_is_current():
    _assert_gz_fixture_current("source_guard_golden.json.gz", "gen_source_guard_golden.py")


def test_stream_backfill_fixture_is_current():
    _assert_gz_fixture_current("backfill_golden.json.gz", "gen_backfill_golden.py")


def test_stream_rest_budget_fixture_is_current():
    _assert_gz_fixture_current("rest_budget_golden.json.gz", "gen_rest_budget_golden.py")


def test_stream_finalizer_fixture_is_current():
    _assert_gz_fixture_current("finalizer_golden.json.gz", "gen_finalizer_golden.py")


def test_stream_repair_fixture_is_current():
    _assert_gz_fixture_current("repair_golden.json.gz", "gen_repair_golden.py")


def test_stream_checkpoint_fixture_is_current():
    """Needs redis-server on PATH (the generator replays against a real one)."""
    _assert_gz_fixture_current("checkpoint_golden.json.gz", "gen_checkpoint_golden.py")


def test_rust_checkpoint_lua_is_pythons():
    """Both writers must run the identical history-merge script."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from app.market_stream.checkpoint import _SAVE_HISTORY_LUA

    rust = Path(__file__).resolve().parents[1] / "backend-rs" / "src" / "stream" / "save_history.lua"
    assert rust.read_text() == _SAVE_HISTORY_LUA, "backend-rs/src/stream/save_history.lua drifted from Python"
