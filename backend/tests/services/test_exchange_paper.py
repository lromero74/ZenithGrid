"""Tests for app.services.exchange_paper.exchange_is_paper."""

import pytest
from unittest.mock import AsyncMock, MagicMock

from app.services.exchange_paper import exchange_is_paper


class TestExchangeIsPaper:
    @pytest.mark.asyncio
    async def test_missing_method_false(self):
        """No is_paper_trading → False."""
        assert await exchange_is_paper(object()) is False

    @pytest.mark.asyncio
    async def test_sync_true(self):
        """Happy: sync method returns True."""
        ex = MagicMock()
        ex.is_paper_trading = MagicMock(return_value=True)
        assert await exchange_is_paper(ex) is True

    @pytest.mark.asyncio
    async def test_sync_false(self):
        ex = MagicMock()
        ex.is_paper_trading = MagicMock(return_value=False)
        assert await exchange_is_paper(ex) is False

    @pytest.mark.asyncio
    async def test_async_true(self):
        """Async is_paper_trading is awaited."""
        ex = MagicMock()
        ex.is_paper_trading = AsyncMock(return_value=True)
        assert await exchange_is_paper(ex) is True
        ex.is_paper_trading.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_async_false(self):
        ex = MagicMock()
        ex.is_paper_trading = AsyncMock(return_value=False)
        assert await exchange_is_paper(ex) is False
