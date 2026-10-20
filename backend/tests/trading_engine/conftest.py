"""Shared fixtures for trading-engine tests."""

from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def _exchange_minimums_satisfied():
    """Sells in these tests use loose exchange mocks with no real product minimums.

    The partial-vs-full remainder check consults ``validate_order_size``; default
    it to "meets minimums" so only tests that care override it.
    """
    with patch("app.services.order_validation.validate_order_size", new=AsyncMock(return_value=(True, None))):
        yield
