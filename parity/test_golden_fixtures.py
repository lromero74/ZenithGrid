"""Golden fixtures must match what the authoritative Python code produces now.

If v3 sizing math changes (dual-implementation rule), this fails until the
fixture is regenerated -- and then the Rust golden test fails until Rust is
updated to match.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

from golden_compare import first_json_mismatch

GOLDEN = Path(__file__).with_name("golden")


def test_indicators_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    IndicatorCalculator fills its result dict by iterating the required_indicators
    set, so without sort_keys=True the fixture's key order flips with the hash
    seed and the regenerated golden can byte-differ for order alone. Regenerate
    under two seeds, restore the committed bytes, and require all three match.
    """
    path = GOLDEN / "indicators.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_indicators.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_indicators.py output depends on PYTHONHASHSEED"
    # Float values come from numpy/libm, which rounds the last digit differently on Mac vs Linux CI,
    # so the freshness check is float-tolerant (the hash-seed check above stays byte-exact).
    mismatch = first_json_mismatch(outputs[0], committed)
    assert mismatch is None, f"parity/golden/indicators.json is stale: rerun gen_indicators.py ({mismatch})"


def test_shadow_indicator_signal_fixture_is_current_and_hash_seed_independent():
    """The Rust shadow runner's single-pair indicator/signal oracle must match what Python computes now.

    parity/golden/shadow_indicator_signal.json is consumed by
    backend-rs/tests/test_shadow_runner_paper_flag.rs. Regenerate under two hash seeds, restore the committed
    bytes, require the seeds to agree exactly and the result to match the committed file (float-tolerant, as
    for indicators.json: numpy/libm round the last digit differently on Mac and Linux).
    """
    path = GOLDEN / "shadow_indicator_signal.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_shadow_indicator_signal.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_shadow_indicator_signal.py output depends on PYTHONHASHSEED"
    mismatch = first_json_mismatch(outputs[0], committed)
    assert mismatch is None, (
        f"parity/golden/shadow_indicator_signal.json is stale: rerun gen_shadow_indicator_signal.py ({mismatch})")


def test_conditions_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    Required-indicator extraction returns sets (sorted explicitly in the
    generator); regenerate under two seeds, restore the committed bytes, and
    require all three to match.
    """
    path = GOLDEN / "conditions.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_conditions.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_conditions.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, "parity/golden/conditions.json is stale: rerun gen_conditions.py"


def test_strategy_helpers_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    The fixture is built by running the real strategy methods, whose
    required-indicator extraction returns sets and whose per-timeframe loop
    iterates a dict built from those sets; regenerate under two seeds, restore
    the committed bytes, and require all three to match.
    """
    path = GOLDEN / "strategy_helpers.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_strategy_helpers.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_strategy_helpers.py output depends on PYTHONHASHSEED"
    mismatch = first_json_mismatch(outputs[0], committed)  # float-tolerant: see the indicators test
    assert mismatch is None, (
        f"parity/golden/strategy_helpers.json is stale: rerun gen_strategy_helpers.py ({mismatch})")


def test_strategy_decisions_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    The fixture drives the strategy's condition machinery, whose
    required-indicator extraction returns sets; regenerate under two seeds,
    restore the committed bytes, and require all three to match.
    """
    path = GOLDEN / "strategy_decisions.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_strategy_decisions.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], (
        "gen_strategy_decisions.py output depends on PYTHONHASHSEED")
    assert outputs[0] == committed, (
        "parity/golden/strategy_decisions.json is stale: rerun gen_strategy_decisions.py")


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


def test_signal_sell_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    The sell-decision fixture drives the real signal-processor sell gate, whose
    indicator assembly walks dicts built from condition sets; regenerate under
    two seeds, restore the committed bytes, and require all three to match.
    """
    path = GOLDEN / "signal_sell.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_signal_sell.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_signal_sell.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, (
        "parity/golden/signal_sell.json is stale: rerun gen_signal_sell.py")


def test_signal_buy_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    The buy-decision fixture drives the real signal-processor buy path, whose
    strategy/condition machinery and blacklist walks depend on set/dict order;
    regenerate under two seeds, restore the committed bytes, and require all
    three to match.
    """
    path = GOLDEN / "signal_buy.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_signal_buy.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_signal_buy.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, (
        "parity/golden/signal_buy.json is stale: rerun gen_signal_buy.py")


def test_entry_gates_fixture_is_current_and_hash_seed_independent():
    """Named and seeded random entry-gate vectors must regenerate exactly."""
    paths = [GOLDEN / "entry_gates.json", GOLDEN / "entry_gates_random.json"]
    committed = [path.read_bytes() for path in paths]
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            result = subprocess.run(
                [sys.executable, str(GOLDEN / "gen_entry_gates.py")],
                check=True,
                capture_output=True,
                env=env,
            )
            assert result.stderr == b"", "gen_entry_gates.py must be stderr-quiet"
            outputs.append([path.read_bytes() for path in paths])
    finally:
        for path, data in zip(paths, committed):
            path.write_bytes(data)
    assert outputs[0] == outputs[1], "gen_entry_gates.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, "entry-gate golden files are stale: rerun gen_entry_gates.py"


def test_exit_guards_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    It drives the real trailing_stops / book_depth_guard functions over
    list/dict inputs; regenerate under two seeds, restore the committed bytes,
    and require all three to match.
    """
    path = GOLDEN / "exit_guards.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_exit_guards.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_exit_guards.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, (
        "parity/golden/exit_guards.json is stale: rerun gen_exit_guards.py")


def test_exec_helpers_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    It drives the real execution-path helpers (and the cooldown math through a
    stub AsyncSession); regenerate under two seeds, restore the committed
    bytes, and require all three to match.
    """
    path = GOLDEN / "exec_helpers.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_exec_helpers.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_exec_helpers.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, (
        "parity/golden/exec_helpers.json is stale: rerun gen_exec_helpers.py")


def test_news_metrics_fixture_is_current_and_hash_seed_independent():
    """The generator must be byte-identical regardless of PYTHONHASHSEED.

    fetch_btc_rsi builds its candle URLs from utcnow_epoch(), so the
    generator must patch it to the frozen NOW along with utcnow/datetime;
    otherwise the RSI cases request real-clock URLs that match no recording
    and the output drifts day to day. Regenerate under two seeds, restore
    the committed bytes, and require all three to match.
    """
    path = GOLDEN / "news_metrics.json"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(GOLDEN / "gen_news_metrics.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_news_metrics.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, (
        "parity/golden/news_metrics.json is stale or time-drifted: rerun gen_news_metrics.py")


def test_sizing_fixture_is_current(tmp_path):
    committed = json.loads((GOLDEN / "sizing.json").read_text())
    subprocess.run([sys.executable, str(GOLDEN / "gen_sizing.py")], check=True, capture_output=True)
    regenerated = json.loads((GOLDEN / "sizing.json").read_text())
    (GOLDEN / "sizing.json").write_text(json.dumps(committed, indent=1) + "\n")
    assert regenerated == committed, "parity/golden/sizing.json is stale: rerun gen_sizing.py"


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


def test_stream_backfill_fixture_is_byte_identical():
    """The backfill .gz must be byte-deterministic, not just content-identical.

    gzip.open() embeds the current time in the gzip header, so every run
    rewrites the tracked fixture bytes although the decompressed content is
    the same. The generator must write with mtime=0: regenerate under two
    hash seeds, restore the committed bytes, and require all three to match
    byte-for-byte.
    """
    path = STREAM / "backfill_golden.json.gz"
    committed = path.read_bytes()
    outputs = []
    try:
        for seed in ("1", "2"):
            env = {**os.environ, "PYTHONHASHSEED": seed}
            subprocess.run([sys.executable, str(STREAM / "gen_backfill_golden.py")],
                           check=True, capture_output=True, env=env)
            outputs.append(path.read_bytes())
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert outputs[0] == outputs[1], "gen_backfill_golden.py output depends on PYTHONHASHSEED"
    assert outputs[0] == committed, (
        "parity/stream/backfill_golden.json.gz is not byte-identical across runs: "
        "the generator must write with mtime=0")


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


def test_email_fixture_is_current():
    """Rendered transactional emails + SES form body (Rust: tests/golden_email.rs)."""
    committed = (GOLDEN / "email.json").read_text()
    try:
        subprocess.run([sys.executable, str(GOLDEN / "gen_email.py")], check=True, capture_output=True)
        regenerated = (GOLDEN / "email.json").read_text()
    finally:
        (GOLDEN / "email.json").write_text(committed)
    assert json.loads(regenerated) == json.loads(committed), "parity/golden/email.json is stale: rerun gen_email.py"


def test_email_fixture_is_hermetic_to_machine_custom_brand(tmp_path, monkeypatch):
    """A machine-local (gitignored) custom brand must not change the golden.

    gen_email.py pins rendering to the committed template brand
    (branding/template/brand.json). Stage a white-label brand in a temp dir, point
    brand_service's own custom-brand constant at it (never the real
    branding/custom/), regenerate, and require byte-identical output. Without the
    pin in gen_email.py this picks up the temp brand and fails.
    """
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "brand.json").write_text(json.dumps({
        "name": "Romero Tech Solutions",
        "shortName": "Romero Tech Solutions",
        "tagline": "A Totally Different Platform",
        "copyright": "Romero Tech Solutions",
        "colors": {"primary": "#ff0000", "primaryHover": "#dd0000"},
    }))

    spec = importlib.util.spec_from_file_location("gen_email", GOLDEN / "gen_email.py")
    gen_email = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen_email)

    # Emulate a machine whose branding/custom/brand.json is this temp brand.
    monkeypatch.setattr(gen_email.brand_service, "_CUSTOM_DIR", custom)
    monkeypatch.setattr(gen_email.brand_service, "_brand_config", None)

    path = GOLDEN / "email.json"
    committed = path.read_bytes()
    try:
        gen_email.main()
        regenerated = path.read_bytes()
    finally:
        path.write_bytes(committed)  # byte-exact: never leave the fixture dirty
    assert regenerated == committed, (
        "gen_email.py leaked a machine-local custom brand into the golden: it must pin "
        "the committed template brand and ignore branding/custom/brand.json"
    )
