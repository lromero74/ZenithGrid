"""Parity: app/routers/system_router.py."""

import pytest


@pytest.mark.covers("GET /api/health", "GET /api/health/version")
@pytest.mark.parametrize("path", ["/api/health", "/api/health/version"])
def test_health(pair, path):
    pair.call("GET", path, ignore={"started_at"}).assert_same()


@pytest.mark.covers("GET /api/")
def test_root(pair):
    pair.call("GET", "/api/", ignore={"startup_time"}).assert_same()


@pytest.mark.covers("GET /api/brand")
def test_brand(pair):
    pair.call("GET", "/api/brand").assert_same()
