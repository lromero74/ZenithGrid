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


def test_zenithgrid_server_block_sends_security_headers():
    """HSTS, Permissions-Policy and the CSP are all enforced (the CSP went
    live after a clean Report-Only run)."""
    conf = (Path(__file__).resolve().parent.parent / "deployment/rust/nginx-zenithgrid-fedora.conf").read_text()
    assert re.search(r'add_header Strict-Transport-Security "max-age=\d+" always;', conf)
    assert 'add_header Permissions-Policy "geolocation=(), microphone=(), camera=(), payment=()" always;' in conf
    csp = re.search(r'add_header Content-Security-Policy "([^"]+)" always;', conf)
    assert csp and "default-src 'self'" in csp.group(1) and "frame-ancestors 'none'" in csp.group(1)


def test_locations_with_their_own_headers_repeat_the_security_headers():
    """A location that sets add_header stops inheriting server-level headers."""
    conf = (Path(__file__).resolve().parent.parent / "deployment/rust/nginx-zenithgrid-fedora.conf").read_text()
    for block in re.findall(r"    location [^{]+\{\n(?:.*\n)*?    \}\n", conf):
        if "add_header" in block:
            assert "Strict-Transport-Security" in block and "Content-Security-Policy" in block, block
            assert "Permissions-Policy" in block, block


def test_zenithgrid_csp_declares_object_base_and_form_directives():
    """Every CSP string spells out object-src/base-uri/form-action instead of
    relying on the default-src fallback (object-src 'none' is a genuine
    tightening: the app loads no plugins)."""
    conf = (Path(__file__).resolve().parent.parent / "deployment/rust/nginx-zenithgrid-fedora.conf").read_text()
    csps = re.findall(r'add_header Content-Security-Policy "([^"]+)" always;', conf)
    assert len(csps) == 4
    for csp in csps:
        assert "object-src 'none'" in csp
        assert "base-uri 'self'" in csp
        assert "form-action 'self'" in csp


def test_file_serving_locations_send_the_api_security_headers():
    """Static/HTML responses are served by nginx alone, so the template must
    stamp the same X-Frame-Options / Referrer-Policy / nosniff the FastAPI
    middleware puts on API responses."""
    conf = (Path(__file__).resolve().parent.parent / "deployment/rust/nginx-zenithgrid-fedora.conf").read_text()
    file_blocks = [
        block
        for block in re.findall(r"    location [^{]+\{\n(?:.*\n)*?    \}\n", conf)
        if "try_files" in block
    ]
    assert len(file_blocks) == 3
    for block in file_blocks:
        assert 'add_header X-Frame-Options "DENY" always;' in block
        assert 'add_header Referrer-Policy "strict-origin-when-cross-origin" always;' in block
        assert 'add_header X-Content-Type-Options "nosniff" always;' in block
