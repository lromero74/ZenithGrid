"""Parity: app/routers/system_router.py."""

import pytest


@pytest.mark.covers("GET /api/health", "GET /api/health/version")
@pytest.mark.parametrize("path", ["/api/health", "/api/health/version"])
def test_health(pair, path):
    pair.call("GET", path, ignore={"started_at"}).assert_same()
