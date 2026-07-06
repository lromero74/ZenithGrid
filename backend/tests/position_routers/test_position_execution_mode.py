"""Tests for POST /{position_id}/execution-mode (per-deal market <-> post-only).

Covers the happy toggle, invalid input, the cancel-on-toggle of a resting order,
and — critically — multi-user isolation: a user must not be able to toggle a
position on an account they can't access.
"""
import pytest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.models import Account, Bot, PendingOrder, Position, User
from app.position_routers.position_limit_orders_router import set_execution_mode
from app.position_routers.schemas import ExecutionModeRequest
from app.utils.timeutil import utcnow


async def _user_account(db_session, email):
    user = User(email=email, hashed_password="x", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Acct", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    return user, account


async def _position(db_session, account, **overrides):
    defaults = dict(
        account_id=account.id, product_id="ETH-BTC", status="open", opened_at=utcnow(),
        initial_quote_balance=1.0, max_quote_allowed=0.25,
        total_quote_spent=0.01, total_base_acquired=0.5, average_buy_price=0.02,
    )
    defaults.update(overrides)
    pos = Position(**defaults)
    db_session.add(pos)
    await db_session.flush()
    return pos


@pytest.mark.asyncio
async def test_set_post_only_then_clear(db_session):
    """Happy path: set post_only_limit, then clear back to None (bot default)."""
    user, account = await _user_account(db_session, "exec_ok@example.com")
    pos = await _position(db_session, account)

    res = await set_execution_mode(pos.id, ExecutionModeRequest(mode="post_only_limit"),
                                   db=db_session, current_user=user)
    assert res["execution_override"] == "post_only_limit"
    assert pos.execution_override == "post_only_limit"

    res = await set_execution_mode(pos.id, ExecutionModeRequest(mode=None),
                                   db=db_session, current_user=user)
    assert res["execution_override"] is None
    assert pos.execution_override is None


@pytest.mark.asyncio
async def test_invalid_mode_returns_400(db_session):
    """Failure: a junk mode is rejected before touching the position."""
    user, account = await _user_account(db_session, "exec_bad@example.com")
    pos = await _position(db_session, account)
    with pytest.raises(HTTPException) as exc:
        await set_execution_mode(pos.id, ExecutionModeRequest(mode="taker_now"),
                                 db=db_session, current_user=user)
    assert exc.value.status_code == 400
    assert pos.execution_override is None  # unchanged


@pytest.mark.asyncio
async def test_cross_user_cannot_toggle_returns_404(db_session):
    """Multi-user isolation: user B must not toggle user A's position."""
    user_a, account_a = await _user_account(db_session, "owner_a@example.com")
    pos = await _position(db_session, account_a)
    user_b, _ = await _user_account(db_session, "stranger_b@example.com")

    with pytest.raises(HTTPException) as exc:
        await set_execution_mode(pos.id, ExecutionModeRequest(mode="post_only_limit"),
                                 db=db_session, current_user=user_b)
    assert exc.value.status_code == 404
    assert pos.execution_override is None  # B's attempt left A's deal untouched


@pytest.mark.asyncio
async def test_toggle_cancels_resting_limit_order(db_session):
    """Edge: switching mode cancels a resting limit close so it re-places anew."""
    user, account = await _user_account(db_session, "exec_cancel@example.com")
    bot = Bot(user_id=user.id, account_id=account.id, name="B", strategy_type="macd_dca",
              strategy_config={})
    db_session.add(bot)
    await db_session.flush()
    pos = await _position(db_session, account, bot_id=bot.id,
                          closing_via_limit=True, limit_close_order_id="ord-xyz")
    po = PendingOrder(position_id=pos.id, bot_id=bot.id, order_id="ord-xyz", product_id="ETH-BTC",
                      side="SELL", order_type="LIMIT", limit_price=0.02, quote_amount=0.01,
                      base_amount=0.5, trade_type="limit_close", status="pending", created_at=utcnow())
    db_session.add(po)
    await db_session.flush()

    mock_exch = AsyncMock()
    mock_exch.cancel_order = AsyncMock(return_value={"success": True})
    with patch("app.position_routers.position_limit_orders_router._exchange_for_position",
               AsyncMock(return_value=mock_exch)):
        res = await set_execution_mode(pos.id, ExecutionModeRequest(mode="market"),
                                       db=db_session, current_user=user)

    assert res["canceled_resting_order"] is True
    assert pos.closing_via_limit is False
    assert pos.limit_close_order_id is None
    assert po.status == "canceled"
    mock_exch.cancel_order.assert_awaited_once_with("ord-xyz")


@pytest.mark.asyncio
async def test_multi_account_user_cancels_on_the_positions_own_account(db_session):
    """Account isolation (CLAUDE.md rule 12): a user who owns TWO accounts must
    have the resting order canceled via the POSITION's account exchange, not a
    default/other account. Asserts _exchange_for_position gets the account-B pos."""
    user, account_a = await _user_account(db_session, "multi_acct@example.com")
    account_b = Account(user_id=user.id, name="AcctB", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account_b)
    await db_session.flush()
    bot_b = Bot(user_id=user.id, account_id=account_b.id, name="Bb", strategy_type="macd_dca",
                strategy_config={})
    db_session.add(bot_b)
    await db_session.flush()

    pos_b = await _position(db_session, account_b, bot_id=bot_b.id,
                            closing_via_limit=True, limit_close_order_id="ord-b")
    po = PendingOrder(position_id=pos_b.id, bot_id=bot_b.id, order_id="ord-b", product_id="ETH-BTC", side="SELL",
                      order_type="LIMIT", limit_price=0.02, quote_amount=0.01, base_amount=0.5,
                      trade_type="limit_close", status="pending", created_at=utcnow())
    db_session.add(po)
    await db_session.flush()

    seen = {}

    async def _capture(db, position):
        seen["account_id"] = position.account_id
        exch = AsyncMock()
        exch.cancel_order = AsyncMock(return_value={"success": True})
        return exch

    with patch("app.position_routers.position_limit_orders_router._exchange_for_position", _capture):
        await set_execution_mode(pos_b.id, ExecutionModeRequest(mode="post_only_limit"),
                                 db=db_session, current_user=user)

    # Must resolve the exchange for account B (the position's account), not account A.
    assert seen["account_id"] == account_b.id
    assert account_b.id != account_a.id
