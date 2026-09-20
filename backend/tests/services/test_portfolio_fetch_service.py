"""
Tests for backend/app/services/portfolio_fetch_service.py

Covers _get_paper_portfolio()'s delegation to the shared, bounded-concurrency
paper valuation helper.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class TestGetPaperPortfolio:
    """Tests for _get_paper_portfolio().

    Regression: this used to re-price every paper balance itself with a
    serial COIN-BTC then COIN-USD lookup per currency — confirmed live at
    155s for a demo account with 267 distinct balances. It must now delegate
    to paper_valuation_service.build_paper_holdings_and_totals(), the same
    bounded-concurrency path the dashboard summary already uses (CLAUDE.md
    rule 13: one authoritative implementation, not a mirrored copy).
    """

    @pytest.mark.asyncio
    async def test_delegates_to_shared_valuation_helper(self):
        """Happy path: result comes from the shared helper, called with the
        client's account, plus an is_paper_trading flag."""
        from app.services.portfolio_fetch_service import _get_paper_portfolio

        client = MagicMock()
        client.account = MagicMock(name="paper-account")

        shared_result = {
            "btc_usd_price": 80000.0,
            "total_usd_value": 1000.0,
            "total_btc_value": 0.0125,
            "holdings": [{"asset": "USD", "usd_value": 1000.0}],
            "holdings_count": 1,
        }
        with patch(
            "app.services.portfolio_fetch_service.build_paper_holdings_and_totals",
            AsyncMock(return_value=shared_result),
        ) as mock_helper:
            result = await _get_paper_portfolio(client)

        mock_helper.assert_awaited_once_with(client.account)
        assert result["is_paper_trading"] is True
        assert result["total_usd_value"] == 1000.0
        assert result["holdings_count"] == 1

    @pytest.mark.asyncio
    async def test_never_calls_client_get_current_price_directly(self):
        """Failure-mode guard: _get_paper_portfolio must not re-introduce its
        own per-currency price fetch — that's exactly the bug being fixed.
        """
        from app.services.portfolio_fetch_service import _get_paper_portfolio

        client = MagicMock()
        client.account = MagicMock()
        client.get_current_price = AsyncMock(
            side_effect=AssertionError("must not fetch prices directly — delegate to the shared helper")
        )

        with patch(
            "app.services.portfolio_fetch_service.build_paper_holdings_and_totals",
            AsyncMock(return_value={
                "btc_usd_price": 0.0, "total_usd_value": 0.0, "total_btc_value": 0.0,
                "holdings": [], "holdings_count": 0,
            }),
        ):
            await _get_paper_portfolio(client)

        client.get_current_price.assert_not_called()
