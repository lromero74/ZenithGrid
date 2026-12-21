"""
Tests for SecurityHeadersMiddleware in backend/app/main.py.

Verifies that all security headers are injected on every response,
including success, 404, and unhandled exception responses.
"""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.main import (
    SECURITY_HEADERS,
    SecurityHeadersMiddleware,
    ServerTimingMiddleware,
)
from fastapi.responses import JSONResponse

# Expected headers and their values.
# Note: X-XSS-Protection is intentionally NOT set — modern browsers ignore/deprecated it
# and in some cases it introduces vulnerabilities. CSP + X-Content-Type-Options replace it.
# Note: CSP, HSTS and Permissions-Policy are owned by nginx, not FastAPI —
# they are not asserted here. Permissions-Policy moved to nginx because it is
# the only setter present on every path (static files, the WebSocket
# handshake, and API routes served by the Rust backend, whose middleware sets
# no headers); when FastAPI set it too, proxied API responses carried it twice.
EXPECTED_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
}


@pytest.fixture
def app_with_middleware():
    """Create a minimal FastAPI app with SecurityHeadersMiddleware + 500 handler."""
    test_app = FastAPI()
    test_app.add_middleware(SecurityHeadersMiddleware)

    @test_app.exception_handler(Exception)
    async def _unhandled(_request, _exc):
        # Mirrors app.main.unhandled_exception_handler so 500s get headers.
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal error occurred"},
            headers=dict(SECURITY_HEADERS),
        )

    @test_app.get("/ok")
    async def ok_endpoint():
        return {"status": "ok"}

    @test_app.get("/error")
    async def error_endpoint():
        raise RuntimeError("something broke")

    return test_app


@pytest.fixture
def timing_client():
    test_app = FastAPI()
    test_app.add_middleware(ServerTimingMiddleware)

    @test_app.get("/ok")
    async def ok_endpoint():
        return {"status": "ok"}

    return TestClient(test_app)


@pytest.fixture
def client(app_with_middleware):
    """TestClient for the minimal app."""
    return TestClient(app_with_middleware, raise_server_exceptions=False)


class TestSecurityHeadersMiddleware:
    """Tests for SecurityHeadersMiddleware."""

    def test_security_headers_present_on_success(self, client):
        """Happy path: all 3 security headers are set on a 200 response."""
        response = client.get("/ok")
        assert response.status_code == 200
        for header, value in EXPECTED_HEADERS.items():
            assert response.headers.get(header) == value, (
                f"Expected {header}: {value}, "
                f"got {response.headers.get(header)}"
            )

    def test_security_headers_present_on_404(self, client):
        """Edge case: headers are present on 404 (non-existent route)."""
        response = client.get("/nonexistent")
        assert response.status_code == 404
        for header, value in EXPECTED_HEADERS.items():
            assert response.headers.get(header) == value, (
                f"Expected {header}: {value} on 404, "
                f"got {response.headers.get(header)}"
            )

    def test_security_headers_present_on_unhandled_exception(self, client):
        """Unhandled exceptions still carry security headers (pure ASGI middleware)."""
        response = client.get("/error")
        assert response.status_code == 500
        for header, value in EXPECTED_HEADERS.items():
            assert response.headers.get(header) == value, (
                f"Expected {header}: {value} on 500, "
                f"got {response.headers.get(header)}"
            )

    def test_all_expected_headers_present(self, client):
        """Verify each of the expected security headers is present."""
        response = client.get("/ok")
        for header in EXPECTED_HEADERS:
            assert header in response.headers, (
                f"Missing security header: {header}"
            )

    def test_permissions_policy_is_not_set_by_the_middleware(self, client):
        """Permissions-Policy is owned by nginx (single setter): if the app
        set it too, proxied API responses would carry the header twice."""
        response = client.get("/ok")
        assert response.status_code == 200
        assert "permissions-policy" not in response.headers


def test_server_timing_header_reports_application_duration(timing_client):
    response = timing_client.get("/ok")
    assert response.status_code == 200
    assert response.headers["server-timing"].startswith("app;dur=")
    assert float(response.headers["server-timing"].split("=")[1]) >= 0
