"""Tests for deployment/rust/perf_report.py rendering docs/RUST_PERF.md.

A route whose Python baseline errored on every request (for example the
bot-log routes in rust-0.9.90) records p50/p99 as None. The report must
render those rows as n/a instead of crashing the whole regeneration.
"""

import importlib.util
import json
from pathlib import Path

PERF_REPORT = Path(__file__).resolve().parents[3] / "deployment" / "rust" / "perf_report.py"

spec = importlib.util.spec_from_file_location("perf_report", PERF_REPORT)
assert spec and spec.loader
perf_report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf_report)


def _side(p50, p99, rps):
    return {"requests": 400, "errors": 0, "p50_ms": p50, "p95_ms": p99,
            "p99_ms": p99, "mean_ms": p50, "rps": rps}


def _run(routes):
    return {
        "tag": "rust-9.9.9",
        "measured_at": "2026-12-16T00:00:00Z",
        "ledger": {"routes": 415, "verified": 324},
        "load": {"requests": 400, "concurrency": 8},
        "rss_kb": {"python_web": 102400, "rust": 51200},
        "routes": routes,
    }


def _render(tmp_path, monkeypatch, routes):
    (tmp_path / "rust-9.9.9.json").write_text(json.dumps(_run(routes)))
    monkeypatch.setattr(perf_report, "DATA", tmp_path)
    return perf_report.render()


def test_render_python_none_p50_renders_na(tmp_path, monkeypatch):
    out = _render(tmp_path, monkeypatch, {
        "/api/health": {"python": _side(10.0, 20.0, 100.0), "rust": _side(1.0, 2.0, 1000.0)},
        "/api/bots/{bot_id}/logs": {
            "python": _side(None, None, 0.0), "rust": _side(4.067, 11.141, 1799.7),
        },
    })
    assert "None" not in out
    assert "| `GET /api/bots/{bot_id}/logs` | n/a / n/a | 4.067 / 11.141 | n/a | 0.0 | 1799.7 |" in out
    # Medians come from the one comparable route only.
    assert "| rust-9.9.9 | 324/415 | 2 | 10.0x | 10.0x | 10.0x | 100 MiB / 50 MiB |" in out
    assert "| `GET /api/health` | 10.0 / 20.0 | 1.0 / 2.0 | 10.0x | 100.0 | 1000.0 |" in out


def test_render_all_routes_none_median_is_na(tmp_path, monkeypatch):
    out = _render(tmp_path, monkeypatch, {
        "/api/bots/{bot_id}/logs": {
            "python": _side(None, None, 0.0), "rust": _side(None, None, 0.0),
        },
    })
    assert "None" not in out
    assert "| rust-9.9.9 | 324/415 | 1 | n/a | n/a | n/a | 100 MiB / 50 MiB |" in out
