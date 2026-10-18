"""Smoke test for scripts/loadtest/run_loadtest.py (offline, paper-only load harness).

Runs the harness in a fresh interpreter (it points the app at its own throwaway
SQLite file before importing anything, which cannot be done inside this process).
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "loadtest" / "run_loadtest.py"

CYCLE_KEYS = {
    "bots_due", "wall_s", "cpu_s", "cpu_over_wall", "decision_ms", "order_ms", "orders",
    "order_errors", "loop_lag_ms", "exchange", "exit_vs_other",
}
EXCHANGE_KEYS = {
    "candle_calls", "unique_product_timeframes", "calls_per_unique_key", "demand_requests",
    "calls_by_method", "total_rest_calls", "unexpected_methods",
}


def _run(tmp_path, *extra):
    out = tmp_path / "result.json"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--bots", "3", "--products", "6", "--headroom", "1.0",
         "--out", str(out), *extra],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(out.read_text()), proc.stdout


def test_steady_one_cycle_reports_metrics_and_touches_no_network(tmp_path):
    result, stdout = _run(tmp_path, "--cycles", "1")

    assert result["scenario"] == "steady" and result["bots"] == 3
    cycle = result["cycles"][0]
    assert CYCLE_KEYS <= set(cycle)
    assert EXCHANGE_KEYS <= set(cycle["exchange"])
    assert {"p50", "p95", "p99"} <= set(cycle["decision_ms"])
    assert cycle["bots_due"] == 3
    assert cycle["exchange"]["candle_calls"] > 0
    assert cycle["decision_ms"]["n"] > 0
    assert cycle["exchange"]["unexpected_methods"] == {}
    # Zero real network: nothing reached (or tried to reach) a non-loopback host or a local socket.
    assert result["network_blocked"] == 0
    assert result["loopback_connections"] == 0
    assert result["logged_errors"] == 0, result["error_samples"]
    assert "scenario=steady" in stdout


def test_burst_scenario_places_entry_dca_and_exit_orders(tmp_path):
    result, _ = _run(tmp_path, "--burst")

    burst = result["cycles"][-1]
    assert burst["orders"]["exit"] > 0 and burst["orders"]["dca"] > 0 and burst["orders"]["entry"] > 0
    assert burst["exit_vs_other"]["exits"] == burst["orders"]["exit"]
    assert result["network_blocked"] == 0
