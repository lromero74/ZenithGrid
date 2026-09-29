"""nginx strangler map (deployment/rust/nginx_rust_map.py).

A mapped capture pattern (e.g. GET /api/positions/{position_id}) also
matches shadowed static paths (GET /api/positions/page-summary), and nginx
takes the first matching regex — so a python-side static path needs an
explicit exact entry, or traffic the ledger assigns to Python reaches Rust
anyway (2026-09-29: the Balances box 500d live despite a correct ledger).
"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "nginx_rust_map", ROOT / "deployment" / "rust" / "nginx_rust_map.py"
)
rust_map = importlib.util.module_from_spec(_spec)
sys.modules["nginx_rust_map"] = rust_map
_spec.loader.exec_module(rust_map)


def route(method, path, rust, covered=True):
    return {"method": method, "path": path, "auth": [], "rust": rust, "covered": covered}


LEDGER = {
    "routes": [
        route("GET", "/api/positions/{position_id}", True),
        route("GET", "/api/positions/page-summary", False),
        route("GET", "/api/positions/completed/stats", True),
        route("POST", "/api/positions/page-summary", False),
        route("GET", "/api/other/page-summary", False),
    ]
}


def test_shadows_detects_capture_swallowing_static():
    assert rust_map.shadows("/api/positions/{position_id}", "/api/positions/page-summary")
    assert not rust_map.shadows("/api/positions/{position_id}", "/api/positions/1/trades")
    assert not rust_map.shadows("/api/bots/{bot_id}", "/api/positions/page-summary")
    assert rust_map.shadows("/api/files/{p:path}", "/api/files/a/b/c")


def test_shadowed_python_static_gets_exact_entry():
    rendered = rust_map.render(LEDGER)
    assert '"GET /api/positions/page-summary" zg_python;' in rendered


def test_unshadowed_python_static_gets_no_entry():
    rendered = rust_map.render(LEDGER)
    assert "other/page-summary" not in rendered


def test_method_mismatch_gets_no_entry():
    rendered = rust_map.render(LEDGER)
    assert '"POST /api/positions/page-summary"' not in rendered


def test_rust_routes_unchanged():
    rendered = rust_map.render(LEDGER)
    assert '"~^GET /api/positions/[^/]+$" zg_rust;' in rendered
    assert '"~^GET /api/positions/completed/stats$" zg_rust;' in rendered
