"""Tests for pending_order_cancel service."""
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from app.models import Account, Bot, PendingOrder, Position
from app.services.pending_order_cancel import (
    cancel_exchange_order_id,
    cancel_pending_orders_on_exchange,
    cancel_position_limit_close,
)


async def _seed(db, account_id=1, user_id=1):
    db.add(Account(
        id=account_id, user_id=user_id, name="A", type="cex", is_paper_trading=False,
    ))
    db.add(Bot(
        id=10, account_id=account_id, user_id=user_id, name="B",
        strategy_type="rsi", is_active=True,
    ))
    db.add(Position(
        id=100, account_id=account_id, bot_id=10, user_id=user_id,
        product_id="ETH-USD", status="open", total_base_acquired=1.0,
        total_quote_spent=1.0, average_buy_price=1.0, direction="long",
    ))
    db.add(PendingOrder(
        position_id=100, bot_id=10, order_id="exch-order-1",
        product_id="ETH-USD", side="BUY", order_type="LIMIT",
        limit_price=1.0, quote_amount=1.0, base_amount=1.0,
        trade_type="safety_order_1", status="pending",
        created_at=datetime(2026, 1, 1),
    ))
    await db.flush()


@pytest.mark.asyncio
async def test_cancel_pending_orders_calls_exchange_and_marks_cancelled(db_session):
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={"success": True})

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, account_id=1,
    )

    assert result["attempted"] == 1
    assert result["cancelled"] == 1
    exchange.cancel_order.assert_awaited_once_with("exch-order-1")

    po = (await db_session.execute(
        select(PendingOrder).where(PendingOrder.order_id == "exch-order-1")
    )).scalars().first()
    assert po.status == "canceled"
    assert po.canceled_at is not None


@pytest.mark.asyncio
async def test_cancel_pending_leaves_status_when_exchange_fails(db_session):
    """Failed exchange cancel must NOT mark DB canceled (monitors keep tracking)."""
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(side_effect=RuntimeError("exchange down"))
    exchange.get_order = AsyncMock(return_value={"status": "OPEN"})

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, account_id=1,
    )

    assert result["attempted"] == 1
    assert result["cancelled"] == 0
    assert result["failed"] == 1
    po = (await db_session.execute(
        select(PendingOrder).where(PendingOrder.order_id == "exch-order-1")
    )).scalars().first()
    assert po.status == "pending"


@pytest.mark.asyncio
async def test_cancel_pending_marks_canceled_when_already_terminal(db_session):
    """If cancel fails but get_order says CANCELLED, mark DB canceled."""
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(side_effect=RuntimeError("gone"))
    exchange.get_order = AsyncMock(return_value={"status": "CANCELLED"})

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, account_id=1,
    )
    assert result["cancelled"] == 1
    po = (await db_session.execute(
        select(PendingOrder).where(PendingOrder.order_id == "exch-order-1")
    )).scalars().first()
    assert po.status == "canceled"


@pytest.mark.asyncio
async def test_cancel_success_still_open_leaves_pending(db_session):
    """Cancel API ok but get_order still OPEN after poll → leave DB pending."""
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={"success": True})
    exchange.get_order = AsyncMock(return_value={"status": "OPEN"})

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, account_id=1,
    )
    assert result["cancelled"] == 0
    assert result["failed"] == 1
    # Poll retries get_order a few times
    assert exchange.get_order.await_count >= 2
    po = (await db_session.execute(
        select(PendingOrder).where(PendingOrder.order_id == "exch-order-1")
    )).scalars().first()
    assert po.status == "pending"


@pytest.mark.asyncio
async def test_cancel_success_becomes_terminal_during_poll(db_session):
    """Cancel ok, first get_order OPEN, later CANCELLED → mark canceled."""
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={"success": True})
    exchange.get_order = AsyncMock(
        side_effect=[
            {"status": "OPEN"},
            {"status": "CANCELLED"},
        ]
    )

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, account_id=1,
    )
    assert result["cancelled"] == 1
    po = (await db_session.execute(
        select(PendingOrder).where(PendingOrder.order_id == "exch-order-1")
    )).scalars().first()
    assert po.status == "canceled"


@pytest.mark.asyncio
async def test_cancel_success_confirmed_terminal_marks_canceled(db_session):
    """Cancel ok + get_order CANCELLED → mark canceled."""
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={"success": True})
    exchange.get_order = AsyncMock(return_value={"status": "CANCELLED"})

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, account_id=1,
    )
    assert result["cancelled"] == 1
    po = (await db_session.execute(
        select(PendingOrder).where(PendingOrder.order_id == "exch-order-1")
    )).scalars().first()
    assert po.status == "canceled"


@pytest.mark.asyncio
async def test_cancel_pending_orders_by_position_ids(db_session):
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={})

    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, position_ids=[100],
    )
    assert result["attempted"] == 1
    exchange.cancel_order.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancel_pending_orders_empty_position_ids(db_session):
    await _seed(db_session)
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock()
    result = await cancel_pending_orders_on_exchange(
        db_session, exchange, position_ids=[],
    )
    assert result == {"attempted": 0, "cancelled": 0, "failed": 0}
    exchange.cancel_order.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_position_limit_close_clears_flags():
    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={})
    position = MagicMock()
    position.closing_via_limit = True
    position.limit_close_order_id = "lim-99"

    ok = await cancel_position_limit_close(exchange, position)

    assert ok is True
    exchange.cancel_order.assert_awaited_once_with("lim-99")
    assert position.closing_via_limit is False
    assert position.limit_close_order_id is None


@pytest.mark.asyncio
async def test_cancel_exchange_order_id_no_exchange():
    assert await cancel_exchange_order_id(None, "x") is False
    assert await cancel_exchange_order_id(MagicMock(spec=[]), "x") is False


@pytest.mark.asyncio
async def test_cancel_pending_for_bots_groups_by_account(db_session):
    """cancel_pending_for_bots builds one exchange client per account."""
    from unittest.mock import patch
    from sqlalchemy import select

    from app.models import Bot
    from app.services.pending_order_cancel import cancel_pending_for_bots

    await _seed(db_session, account_id=1)
    bot = (await db_session.execute(select(Bot).where(Bot.id == 10))).scalars().first()

    exchange = MagicMock()
    exchange.cancel_order = AsyncMock(return_value={})

    with patch(
        "app.services.exchange_service.get_exchange_client_for_account",
        new_callable=AsyncMock,
        return_value=exchange,
    ) as mock_get:
        totals = await cancel_pending_for_bots(db_session, [bot])

    mock_get.assert_awaited_once_with(db_session, 1)
    exchange.cancel_order.assert_awaited_once_with("exch-order-1")
    assert totals["bots"] == 1
    assert totals["attempted"] == 1
