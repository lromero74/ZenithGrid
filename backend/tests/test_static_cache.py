"""
Tests for SPA cache-control headers.

Stale cached index.html references content-hashed chunk files that no longer
exist after a rebuild — clients then boot from a missing bundle and render a
blank screen. index.html must always revalidate (no-cache); hashed assets are
immutable and may be cached forever.
"""

import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse
from httpx import ASGITransport, AsyncClient

from app.static_cache import (
    ASSET_CACHE_CONTROL,
    HTML_CACHE_CONTROL,
    CachedStaticFiles,
    resolve_safe_static_path,
)


@pytest.fixture
def spa_app(tmp_path):
    """Mini app mirroring main.py's SPA serving setup."""
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log('hi')")
    index_html = tmp_path / "index.html"
    index_html.write_text("<html><body>app</body></html>")

    app = FastAPI()
    app.mount("/assets", CachedStaticFiles(directory=str(assets)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        return FileResponse(str(index_html), headers={"Cache-Control": HTML_CACHE_CONTROL})

    return app


@pytest.mark.asyncio
async def test_hashed_assets_are_immutable(spa_app):
    """Happy path: content-hashed assets get a long-lived immutable cache header."""
    transport = ASGITransport(app=spa_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/assets/index-abc123.js")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == ASSET_CACHE_CONTROL
    assert "immutable" in resp.headers["cache-control"]


@pytest.mark.asyncio
async def test_index_html_is_no_cache(spa_app):
    """Happy path: the SPA shell must always be revalidated by the browser."""
    transport = ASGITransport(app=spa_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == HTML_CACHE_CONTROL


@pytest.mark.asyncio
async def test_missing_asset_is_404_not_index(spa_app):
    """Failure case: a deleted hashed chunk must 404, not silently serve HTML."""
    transport = ASGITransport(app=spa_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/assets/index-deleted.js")
    assert resp.status_code == 404


class TestResolveSafeStaticPath:
    """Tests for resolve_safe_static_path() — path-traversal containment."""

    def test_happy_path_file_under_root(self, tmp_path):
        """Happy path: a real file directly under root resolves normally."""
        (tmp_path / "favicon.ico").write_bytes(b"x")
        result = resolve_safe_static_path(tmp_path, "favicon.ico")
        assert result == (tmp_path / "favicon.ico").resolve()

    def test_nested_file_under_root(self, tmp_path):
        """Edge case: a file in a subdirectory still resolves fine."""
        sub = tmp_path / "static"
        sub.mkdir()
        (sub / "logo.png").write_bytes(b"x")
        result = resolve_safe_static_path(tmp_path, "static/logo.png")
        assert result == (sub / "logo.png").resolve()

    def test_dotdot_traversal_blocked(self, tmp_path):
        """Failure: '../' segments escaping root return None."""
        outside = tmp_path.parent / "secret.txt"
        outside.write_bytes(b"top secret")
        try:
            result = resolve_safe_static_path(tmp_path, "../secret.txt")
            assert result is None
        finally:
            outside.unlink(missing_ok=True)

    def test_absolute_path_blocked(self, tmp_path):
        """Failure: an absolute path must not escape root."""
        result = resolve_safe_static_path(tmp_path, "/etc/passwd")
        assert result is None

    def test_symlink_escape_blocked(self, tmp_path):
        """Failure: a symlink inside root pointing outside root is blocked."""
        outside_dir = tmp_path.parent / "outside_target"
        outside_dir.mkdir(exist_ok=True)
        (outside_dir / "leak.txt").write_bytes(b"leaked")
        link = tmp_path / "escape"
        try:
            link.symlink_to(outside_dir)
            result = resolve_safe_static_path(tmp_path, "escape/leak.txt")
            assert result is None
        finally:
            link.unlink(missing_ok=True)
            (outside_dir / "leak.txt").unlink(missing_ok=True)
            outside_dir.rmdir()

    def test_empty_relative_path_returns_none(self, tmp_path):
        """Edge case: empty requested path yields no candidate file."""
        result = resolve_safe_static_path(tmp_path, "")
        assert result is None
