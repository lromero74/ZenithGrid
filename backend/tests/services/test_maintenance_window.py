"""Coinbase maintenance-window detection from the public product catalog."""

from unittest.mock import AsyncMock

import pytest

from app.services import maintenance_window
from app.services.maintenance_window import catalog_shows_maintenance, maintenance_status

pytestmark = pytest.mark.usefixtures("offline_public_api")


@pytest.fixture(autouse=True)
def _reset_episode_state():
    maintenance_window._episode_started_at = None
    yield
    maintenance_window._episode_started_at = None


def _catalog(total, offline):
    return [
        {"product_id": f"P{i}-USD", "status": "offline" if i < offline else "online"}
        for i in range(total)
    ]


def _mock_catalog(monkeypatch, fetch):
    monkeypatch.setattr(
        maintenance_window.public_market_data, "list_products_for_valuation", fetch,
    )


def test_catalog_shows_maintenance_when_most_products_offline():
    assert catalog_shows_maintenance(_catalog(200, 200)) is True
    assert catalog_shows_maintenance(_catalog(200, 120)) is True


def test_catalog_shows_maintenance_ignores_a_few_offline_products():
    assert catalog_shows_maintenance(_catalog(200, 1)) is False
    assert catalog_shows_maintenance(_catalog(200, 60)) is False
    assert catalog_shows_maintenance(_catalog(200, 0)) is False


def test_catalog_shows_maintenance_fails_open_on_small_or_missing_catalog():
    # A partial catalog (e.g. a glitch returning a handful of delisted
    # products) must never read as an exchange-wide maintenance window.
    assert catalog_shows_maintenance(_catalog(40, 40)) is False
    assert catalog_shows_maintenance([]) is False
    assert catalog_shows_maintenance(None) is False


@pytest.mark.asyncio
async def test_maintenance_status_reports_episode_start_and_keeps_it(monkeypatch):
    _mock_catalog(monkeypatch, AsyncMock(return_value=_catalog(200, 200)))

    first = await maintenance_status()
    second = await maintenance_status()

    assert first["active"] is True
    assert first["started_at"] is not None
    assert second == first


@pytest.mark.asyncio
async def test_maintenance_status_clears_and_next_episode_gets_new_start(monkeypatch):
    fetch = AsyncMock(return_value=_catalog(200, 200))
    _mock_catalog(monkeypatch, fetch)
    first = await maintenance_status()
    assert first["active"] is True

    fetch.return_value = _catalog(200, 0)
    assert await maintenance_status() == {"active": False, "started_at": None}

    fetch.return_value = _catalog(200, 200)
    again = await maintenance_status()
    assert again["active"] is True
    assert again["started_at"] is not None
    assert again["started_at"] != first["started_at"]


@pytest.mark.asyncio
async def test_maintenance_status_fails_open_when_catalog_unavailable(monkeypatch):
    _mock_catalog(monkeypatch, AsyncMock(side_effect=RuntimeError("catalog unavailable")))

    assert await maintenance_status() == {"active": False, "started_at": None}


@pytest.mark.asyncio
async def test_maintenance_window_endpoint_returns_service_status(monkeypatch):
    from app.routers import system_router

    monkeypatch.setattr(
        system_router.maintenance_window, "maintenance_status",
        AsyncMock(return_value={"active": True, "started_at": "2026-12-19T15:00:00+00:00"}),
    )

    result = await system_router.get_maintenance_window(current_user=object())

    assert result == {"active": True, "started_at": "2026-12-19T15:00:00+00:00"}
