"""Tests for place_limit_close — the shared limit-close primitive used by both
the manual limit-close endpoint and the market-close limit-only fallback."""
import types
from unittest.mock import AsyncMock, patch

import pytest

from app.services import limit_close_service as svc


def _position():
    return types.SimpleNamespace(
        id=5, bot_id=2, product_id="OMNI-USD", total_base_acquired=6.82,
        closing_via_limit=False, limit_close_order_id=None,
    )


@pytest.mark.asyncio
async def test_places_limit_close_and_marks_position():
    """Happy path: rounds size, submits the limit sell, records the order, and
    marks the position closing_via_limit."""
    db = AsyncMock()
    db.add = lambda obj: None  # sync
    exchange = AsyncMock()
    exchange.create_limit_order = AsyncMock(return_value={"order_id": "lim-1"})
    pos = _position()

    with patch.object(svc.order_validation, "get_product_minimums",
                      AsyncMock(return_value={"base_increment": "0.01"})):
        order_id = await svc.place_limit_close(db, exchange, pos, 0.028, is_manual=False)

    assert order_id == "lim-1"
    assert pos.closing_via_limit is True
    assert pos.limit_close_order_id == "lim-1"
    # size floored to the 0.01 increment: 6.82 -> 6.82 (already aligned)
    _, kwargs = exchange.create_limit_order.call_args
    assert kwargs["side"] == "SELL"
    assert kwargs["limit_price"] == 0.028


@pytest.mark.asyncio
async def test_success_response_id_wins_over_top_level():
    """Failure (pre-fix): reversed priority took top-level first.

    The shared extract_order_id standard is success_response-first.
    """
    db = AsyncMock()
    db.add = lambda obj: None
    exchange = AsyncMock()
    exchange.create_limit_order = AsyncMock(return_value={
        "order_id": "top-level",
        "success_response": {"order_id": "nested-1"},
    })
    pos = _position()

    with patch.object(svc.order_validation, "get_product_minimums",
                      AsyncMock(return_value={"base_increment": "0.01"})):
        order_id = await svc.place_limit_close(db, exchange, pos, 0.028)

    assert order_id == "nested-1"
    assert pos.limit_close_order_id == "nested-1"


@pytest.mark.asyncio
async def test_size_floored_to_base_increment():
    """Edge case: unaligned size rounds down, never up."""
    db = AsyncMock()
    db.add = lambda obj: None
    exchange = AsyncMock()
    exchange.create_limit_order = AsyncMock(return_value={"order_id": "lim-2"})
    pos = _position()
    pos.total_base_acquired = 6.829

    with patch.object(svc.order_validation, "get_product_minimums",
                      AsyncMock(return_value={"base_increment": "0.01"})):
        await svc.place_limit_close(db, exchange, pos, 0.028)

    _, kwargs = exchange.create_limit_order.call_args
    assert kwargs["size"] == str(6.82)


@pytest.mark.asyncio
async def test_manual_flag_and_time_in_force_recorded():
    """Edge case: manual/auto flag and TIF land on the PendingOrder."""
    seen = {}
    db = AsyncMock()
    db.add = lambda obj: seen.setdefault("order", obj)
    exchange = AsyncMock()
    exchange.create_limit_order = AsyncMock(return_value={"order_id": "lim-3"})
    pos = _position()

    with patch.object(svc.order_validation, "get_product_minimums",
                      AsyncMock(return_value={"base_increment": "0.01"})):
        await svc.place_limit_close(
            db, exchange, pos, 0.028, is_manual=True, time_in_force="ioc",
        )

    assert seen["order"].is_manual is True
    assert seen["order"].time_in_force == "ioc"
    assert seen["order"].trade_type == "limit_close"


@pytest.mark.asyncio
async def test_raises_valueerror_when_exchange_rejects():
    """Failure: no order_id in the response → ValueError carrying the reason
    (so callers can surface a clear message / fall through)."""
    db = AsyncMock()
    db.add = lambda obj: None
    exchange = AsyncMock()
    exchange.create_limit_order = AsyncMock(return_value={
        "error_response": {"error": "INVALID_ARGUMENT", "message": "Orderbook is in limit only mode"}
    })
    pos = _position()

    with patch.object(svc.order_validation, "get_product_minimums",
                      AsyncMock(return_value={"base_increment": "0.01"})):
        with pytest.raises(ValueError, match="limit only mode"):
            await svc.place_limit_close(db, exchange, pos, 0.028)
    assert pos.closing_via_limit is False  # not marked on failure
