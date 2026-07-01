"""Smoke tests for the GUI web installer's local server (installer/web_server.py)."""
import json
import pathlib
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))  # repo root
from installer import web_server  # noqa: E402


def _start():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web_server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def test_wizard_served_with_token_injected():
    httpd, port = _start()
    try:
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode()
        assert "ZenithGrid" in html
        assert "__SETUP_TOKEN__" not in html          # placeholder substituted
        assert web_server.TOKEN in html               # real token injected
    finally:
        httpd.shutdown()


def test_api_requires_token():
    httpd, port = _start()
    try:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/check", timeout=5)
            assert False, "expected 403 without token"
        except urllib.error.HTTPError as e:
            assert e.code == 403
        r = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/check?token={web_server.TOKEN}", timeout=5)
        data = json.loads(r.read())
        assert "python_ok" in data and "venv_exists" in data
        assert "os" in data and "homebrew_installed" in data
    finally:
        httpd.shutdown()


def test_api_check_os_and_homebrew_fields():
    httpd, port = _start()
    try:
        r = urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/check?token={web_server.TOKEN}", timeout=5
        )
        data = json.loads(r.read())
        assert data["os"] in ("darwin", "linux", "windows")
        assert isinstance(data["homebrew_installed"], bool)
        if data["os"] != "darwin":
            assert data["homebrew_installed"] is True  # always True on non-mac
    finally:
        httpd.shutdown()


def test_api_state_requires_token():
    httpd, port = _start()
    try:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5)
            assert False, "expected 403 without token"
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        httpd.shutdown()


def test_api_state_returns_fields():
    httpd, port = _start()
    try:
        r = urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/state?token={web_server.TOKEN}", timeout=10
        )
        data = json.loads(r.read())
        for field in ("venv_exists", "deps_installed", "node_modules", "env_exists", "db_exists", "homebrew_installed"):
            assert field in data, f"missing field: {field}"
        assert isinstance(data["deps_installed"], bool)
        assert isinstance(data["env_exists"], bool)
        assert isinstance(data["homebrew_installed"], bool)
    finally:
        httpd.shutdown()


def test_api_install_homebrew_rejects_on_linux():
    """On non-macOS the endpoint returns a streaming error event, not a 200 JSON body."""
    import platform
    if platform.system().lower() == "darwin":
        return  # only testable on Linux in CI
    httpd, port = _start()
    try:
        # The endpoint streams SSE — just confirm it doesn't 403 and returns 200
        r = urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/install-homebrew?token={web_server.TOKEN}", timeout=5
        )
        assert r.status == 200
        body = r.read().decode()
        assert "macOS-only" in body or "error" in body
    finally:
        httpd.shutdown()
