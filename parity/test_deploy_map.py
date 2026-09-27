"""deployment/rust/nginx_rust_map.py: only verified Rust routes are mapped."""

import importlib.util
import re
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "nginx_rust_map", Path(__file__).resolve().parent.parent / "deployment/rust/nginx_rust_map.py",
)
nginx_rust_map = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nginx_rust_map)


def _matches(pattern: str, method: str, uri: str) -> bool:
    return re.match(pattern[1:], f"{method} {uri}") is not None


def test_only_verified_routes_are_mapped():
    ledger = {"routes": [
        {"method": "GET", "path": "/api/health", "rust": True, "covered": True},
        {"method": "GET", "path": "/api/bots", "rust": True, "covered": False},
        {"method": "POST", "path": "/api/bots", "rust": False, "covered": False},
        {"method": "WS", "path": "/ws", "rust": True, "covered": True},
    ]}
    conf = nginx_rust_map.render(ledger)
    assert '"~^GET /api/health$" zg_rust;' in conf
    assert "/api/bots" not in conf
    assert "/ws" not in conf
    assert "default zg_python;" in conf


def test_path_params_match_one_segment_and_path_params_many():
    one = nginx_rust_map.route_regex("GET", "/api/bots/{bot_id}")
    assert _matches(one, "GET", "/api/bots/42")
    assert not _matches(one, "GET", "/api/bots/42/logs")
    assert not _matches(one, "POST", "/api/bots/42")
    many = nginx_rust_map.route_regex("GET", "/static/{file:path}")
    assert _matches(many, "GET", "/static/a/b.png")


def test_zenithgrid_server_block_listens_on_loopback_only():
    """Public traffic arrives only through the Cloudflare tunnel (localhost:80).
    A LAN or IPv6-reachable listener would bypass Cloudflare and let a caller
    forge CF-Connecting-IP past every per-IP rate limit."""
    conf = (Path(__file__).resolve().parent.parent / "deployment/rust/nginx-zenithgrid-fedora.conf").read_text()
    listens = re.findall(r"^\s*listen\s+([^;]+);", conf, flags=re.MULTILINE)
    assert listens, "no listen directives found"
    assert sorted(listens) == ["127.0.0.1:80", "[::1]:80"], listens
