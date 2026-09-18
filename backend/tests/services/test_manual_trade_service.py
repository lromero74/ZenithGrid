"""Tests for backend/app/services/manual_trade_service.py.

Covers the user-initiated market-sell path: account resolution, input
validation, balance clamping, order-id extraction, and fill summary.
Exchange, DB, and precision lookups are mocked.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.services import manual_trade_service as mts


def _db_with_account(account=None):
    result = MagicMock()
    result.scalar_one_or_none.return_value = account
    db = AsyncMock()
    db.execute = AsyncMock(return_value=result)
    return db


def _account(account_id=7):
    return SimpleNamespace(id=account_id)


def _user(user_id=1):
    return SimpleNamespace(id=user_id, email="trader@example.com")


def _exchange(balance="5", order=None):
    exchange = AsyncMock()
    exchange.get_balance = AsyncMock(return_value={"available": balance})
    exchange.create_market_order = AsyncMock(return_value=order if order is not None else {
        "success_response": {"order_id": "OID-9", "filled_size": "4.9", "filled_value": "100"},
    })
    return exchange


def _patches(db, exchange):
    return (
        patch.object(mts, "manager_account_ids", return_value=[7]),
        patch.object(mts, "get_exchange_client_for_account", return_value=exchange),
        patch("app.product_precision.get_base_precision", return_value=8),
    )


class TestExecuteMarketSell:
    """Tests for execute_market_sell."""

    @pytest.mark.asyncio
    async def test_success_returns_fill_summary(self):
        """Happy path: full-size sale within balance."""
        db = _db_with_account(_account())
        exchange = _exchange(balance="5")
        p1, p2, p3 = _patches(db, exchange)
        with p1, p2, p3:
            result = await mts.execute_market_sell(
                db, _user(), product_id="ETH-USD", size=1.0,
            )
        assert result["success"] is True
        assert result["order_id"] == "OID-9"
        assert result["product_id"] == "ETH-USD"
        assert result["side"] == "SELL"
        assert result["clamped"] is False
        _, kwargs = exchange.create_market_order.call_args
        assert kwargs["side"] == "SELL"
        assert kwargs["size"] == str(1.0)

    @pytest.mark.asyncio
    async def test_oversize_request_clamps_to_balance(self):
        """Edge case: request above wallet clamps with haircut flag."""
        db = _db_with_account(_account())
        exchange = _exchange(balance="5")
        p1, p2, p3 = _patches(db, exchange)
        with p1, p2, p3:
            result = await mts.execute_market_sell(
                db, _user(), product_id="ETH-USD", size=100.0,
            )
        assert result["success"] is True
        assert result["clamped"] is True
        assert result["requested_size"] == 100.0
        assert float(result["size"]) < 100.0

    @pytest.mark.asyncio
    async def test_missing_order_id_returns_400(self):
        """Failure: exchange reply without id surfaces the engine error."""
        db = _db_with_account(_account())
        exchange = _exchange(order={"error_response": {"message": "rejected"}})
        p1, p2, p3 = _patches(db, exchange)
        with p1, p2, p3:
            with pytest.raises(HTTPException) as exc_info:
                await mts.execute_market_sell(
                    db, _user(), product_id="ETH-USD", size=1.0,
                )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_no_account_returns_404(self):
        """Failure: user without a trading account cannot sell."""
        db = _db_with_account(None)
        exchange = _exchange()
        p1, p2, p3 = _patches(db, exchange)
        with p1, p2, p3:
            with pytest.raises(HTTPException) as exc_info:
                await mts.execute_market_sell(
                    db, _user(), product_id="ETH-USD", size=1.0,
                )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_bad_product_and_size_rejected(self):
        """Failure: malformed product and non-positive size are 400s."""
        db = _db_with_account(_account())
        exchange = _exchange()
        p1, p2, p3 = _patches(db, exchange)
        with p1, p2, p3:
            with pytest.raises(HTTPException) as exc_info:
                await mts.execute_market_sell(
                    db, _user(), product_id="ETHUSD", size=1.0,
                )
            assert exc_info.value.status_code == 400
            with pytest.raises(HTTPException) as exc_info:
                await mts.execute_market_sell(
                    db, _user(), product_id="ETH-USD", size=0,
                )
            assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_zero_balance_rejected(self):
        """Failure: empty wallet refuses the sale before submitting."""
        db = _db_with_account(_account())
        exchange = _exchange(balance="0")
        p1, p2, p3 = _patches(db, exchange)
        with p1, p2, p3:
            with pytest.raises(HTTPException) as exc_info:
                await mts.execute_market_sell(
                    db, _user(), product_id="ETH-USD", size=1.0,
                )
        assert exc_info.value.status_code == 400
        exchange.create_market_order.assert_not_awaited()
