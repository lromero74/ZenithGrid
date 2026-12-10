"""
Tests for backend/app/position_routers/position_actions_router.py

Covers endpoints:
- POST /{position_id}/cancel
- POST /{position_id}/force-close
- PATCH /{position_id}/settings
- POST /{position_id}/resize-budget
- POST /resize-all-budgets
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from app.models import Account, Bot, Position, User


# =============================================================================
# Helpers
# =============================================================================


async def _create_user_with_account(db_session, email="actions@example.com"):
    """Create a test user with an active CEX account."""
    user = User(
        email=email,
        hashed_password="hashed",
        is_active=True,
        created_at=utcnow(),
    )
    db_session.add(user)
    await db_session.flush()

    account = Account(
        user_id=user.id,
        name="Test Account",
        type="cex",
        exchange="coinbase",
        is_active=True,
    )
    db_session.add(account)
    await db_session.flush()

    return user, account


async def _create_bot(db_session, user, account, **overrides):
    """Create a test bot."""
    defaults = dict(
        user_id=user.id,
        account_id=account.id,
        name="Test Bot",
        strategy_type="macd_dca",
        strategy_config={"base_order_fixed": 0.01, "take_profit_percentage": 1.5},
    )
    defaults.update(overrides)
    bot = Bot(**defaults)
    db_session.add(bot)
    await db_session.flush()
    return bot


async def _create_position(db_session, account, bot=None, **overrides):
    """Create a test position with sensible defaults."""
    defaults = dict(
        bot_id=bot.id if bot else None,
        account_id=account.id,
        product_id="ETH-BTC",
        status="open",
        opened_at=utcnow(),
        initial_quote_balance=1.0,
        max_quote_allowed=0.25,
        total_quote_spent=0.01,
        total_base_acquired=0.5,
        average_buy_price=0.02,
    )
    defaults.update(overrides)
    position = Position(**defaults)
    db_session.add(position)
    await db_session.flush()
    return position


# =============================================================================
# POST /{position_id}/cancel
# =============================================================================


class TestCancelPosition:
    """Tests for cancel_position endpoint."""

    @pytest.mark.asyncio
    async def test_cancel_open_position_succeeds(self, db_session):
        """Happy path: cancelling an open position marks it as cancelled."""
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session)
        pos = await _create_position(db_session, account, status="open")

        result = await cancel_position(
            position_id=pos.id,
            db=db_session,
            current_user=user,
        )

        assert result["message"] == f"Position {pos.id} cancelled successfully"
        assert result["outcome"] == "cancelled"
        assert pos.status == "cancelled"
        assert pos.closed_at is not None

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_position_limit_close", new_callable=AsyncMock)
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_without_exchange_client_keeps_legacy_database_cancel_behavior(
        self, mock_cancel_orders, mock_cancel_limit, mock_get_client, db_session,
    ):
        from app.models import PendingOrder
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="cancel_missing_client@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        pending = PendingOrder(
            position_id=pos.id, bot_id=bot.id, order_id="order-without-client", product_id=pos.product_id,
            side="BUY", order_type="LIMIT", limit_price=1.0, quote_amount=1.0,
            base_amount=1.0, trade_type="safety_order_1", status="pending",
        )
        db_session.add(pending)
        await db_session.commit()
        mock_get_client.return_value = None

        result = await cancel_position(position_id=pos.id, db=db_session, current_user=user)

        assert result == {
            "outcome": "cancelled",
            "message": f"Position {pos.id} cancelled successfully",
        }
        assert pos.status == "cancelled"
        assert pending.status == "pending"
        mock_cancel_orders.assert_not_awaited()
        mock_cancel_limit.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_cancel_position_cancels_exchange_orders(
        self, mock_get_client, db_session,
    ):
        """Cancel must cancel resting limit-close on the exchange first."""
        from datetime import datetime
        from app.models import PendingOrder
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="cancel_ex@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        pos.closing_via_limit = True
        pos.limit_close_order_id = "lim-cancel-1"
        db_session.add(PendingOrder(
            position_id=pos.id, bot_id=bot.id, order_id="entry-cancel-1",
            product_id=pos.product_id, side="BUY", order_type="LIMIT",
            limit_price=1.0, quote_amount=1.0, base_amount=1.0,
            trade_type="safety_order_1", status="pending",
            created_at=datetime(2026, 1, 1),
        ))
        await db_session.flush()

        mock_exchange = AsyncMock()
        mock_exchange.cancel_order = AsyncMock(return_value={})
        mock_get_client.return_value = mock_exchange

        result = await cancel_position(
            position_id=pos.id, db=db_session, current_user=user,
        )
        assert "cancelled successfully" in result["message"]
        cancelled_ids = {c.args[0] for c in mock_exchange.cancel_order.await_args_list}
        assert "lim-cancel-1" in cancelled_ids
        assert "entry-cancel-1" in cancelled_ids
        assert pos.status == "cancelled"
        assert pos.closing_via_limit is False

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_exchange_failure_returns_502_and_leaves_position_open(
        self, mock_cancel_orders, mock_get_client, db_session,
    ):
        from app.position_routers.position_actions_router import cancel_position
        from app.models import PendingOrder

        user, account = await _create_user_with_account(db_session, email="cancel_unconfirmed@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        pending = PendingOrder(
            position_id=pos.id, bot_id=bot.id, order_id="entry-unconfirmed",
            product_id=pos.product_id, side="BUY", order_type="LIMIT", limit_price=1.0,
            quote_amount=1.0, base_amount=1.0, trade_type="safety_order_1", status="pending",
        )
        db_session.add(pending)
        await db_session.flush()
        await db_session.commit()
        position_id, pending_id = pos.id, pending.id
        mock_get_client.return_value = AsyncMock()
        mock_cancel_orders.return_value = {"attempted": 1, "cancelled": 0, "failed": 1}

        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(position_id=pos.id, db=db_session, current_user=user)

        assert exc_info.value.status_code == 502
        persisted_pos = await db_session.scalar(select(Position).where(Position.id == position_id))
        persisted_order = await db_session.scalar(select(PendingOrder).where(PendingOrder.id == pending_id))
        assert persisted_pos.status == "open"
        assert persisted_order.status == "pending"

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_exception_returns_502_and_leaves_position_open(
        self, mock_cancel_orders, mock_get_client, db_session,
    ):
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="cancel_exception@example.com")
        pos = await _create_position(db_session, account, status="open")
        await db_session.commit()
        position_id = pos.id
        mock_get_client.return_value = AsyncMock()
        mock_cancel_orders.side_effect = RuntimeError("exchange timeout")

        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(position_id=position_id, db=db_session, current_user=user)

        assert exc_info.value.status_code == 502
        persisted_pos = await db_session.scalar(select(Position).where(Position.id == position_id))
        assert persisted_pos.status == "open"

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_position_limit_close", new_callable=AsyncMock)
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_closed_fill_with_other_failed_order_returns_502_and_commits_confirmed_cancel(
        self, mock_cancel_orders, mock_cancel_limit, mock_get_client, db_session,
    ):
        from app.models import PendingOrder
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="closed_fill_partial_cancel@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        confirmed = PendingOrder(
            position_id=pos.id, bot_id=bot.id, order_id="confirmed-close", product_id=pos.product_id,
            side="BUY", order_type="LIMIT", limit_price=1.0, quote_amount=1.0,
            base_amount=1.0, trade_type="safety_order_1", status="pending",
        )
        unconfirmed = PendingOrder(
            position_id=pos.id, bot_id=bot.id, order_id="unconfirmed-close", product_id=pos.product_id,
            side="SELL", order_type="LIMIT", limit_price=2.0, quote_amount=1.0,
            base_amount=0.5, trade_type="take_profit", status="pending",
        )
        db_session.add_all([confirmed, unconfirmed])
        await db_session.commit()
        position_id, confirmed_id, unconfirmed_id = pos.id, confirmed.id, unconfirmed.id
        mock_get_client.return_value = AsyncMock()
        mock_cancel_limit.return_value = True

        async def close_after_fill(db, *_args, **_kwargs):
            pos.status = "closed"
            pos.closed_at = utcnow()
            confirmed.status = "canceled"
            confirmed.canceled_at = utcnow()
            await db.flush()
            return {"attempted": 2, "cancelled": 1, "failed": 1}

        mock_cancel_orders.side_effect = close_after_fill
        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(position_id=position_id, db=db_session, current_user=user)

        assert exc_info.value.status_code == 502
        assert "closed by filled orders" in exc_info.value.detail.lower()
        assert "could not be confirmed cancelled" in exc_info.value.detail.lower()
        # Simulate request teardown. If the handler skipped its commit, this rollback
        # discards flushed helper statuses and the assertions below observe old values.
        await db_session.rollback()
        persisted_pos = await db_session.scalar(select(Position).where(Position.id == position_id))
        persisted_confirmed = await db_session.scalar(select(PendingOrder).where(PendingOrder.id == confirmed_id))
        persisted_unconfirmed = await db_session.scalar(select(PendingOrder).where(PendingOrder.id == unconfirmed_id))
        assert persisted_pos.status == "closed"
        assert persisted_confirmed.status == "canceled"
        assert persisted_unconfirmed.status == "pending"

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_position_limit_close", new_callable=AsyncMock)
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_closed_fill_with_failed_limit_order_returns_502(
        self, mock_cancel_orders, mock_cancel_limit, mock_get_client, db_session, async_engine,
    ):
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="closed_fill_limit_cancel@example.com")
        pos = await _create_position(
            db_session, account, status="open", closing_via_limit=True, limit_close_order_id="limit-resting-1",
        )
        await db_session.commit()
        mock_get_client.return_value = AsyncMock()
        mock_cancel_orders.return_value = {"attempted": 0, "cancelled": 0, "failed": 0}

        async def close_after_fill(*_args, **_kwargs):
            pos.status = "closed"
            pos.closed_at = utcnow()
            await db_session.flush()
            return {"attempted": 0, "cancelled": 0, "failed": 0}

        async def fail_limit_cancel(_exchange, position):
            position.closing_via_limit = False
            position.limit_close_order_id = None
            return False

        mock_cancel_orders.side_effect = close_after_fill
        mock_cancel_limit.side_effect = fail_limit_cancel
        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(position_id=pos.id, db=db_session, current_user=user)

        assert exc_info.value.status_code == 502
        assert "closed by filled orders" in exc_info.value.detail.lower()
        assert "limit-close order" in exc_info.value.detail.lower()
        mock_cancel_limit.assert_awaited_once()
        async with async_sessionmaker(async_engine, expire_on_commit=False)() as fresh_db:
            persisted_pos = await fresh_db.get(Position, pos.id)
        assert persisted_pos.status == "closed"
        assert persisted_pos.closing_via_limit is True
        assert persisted_pos.limit_close_order_id == "limit-resting-1"

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_position_limit_close", new_callable=AsyncMock)
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_closed_fill_with_all_orders_confirmed_commits_before_return(
        self, mock_cancel_orders, mock_cancel_limit, mock_get_client, db_session,
    ):
        from app.models import PendingOrder
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="closed_fill_all_cancelled@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        confirmed = PendingOrder(
            position_id=pos.id, bot_id=bot.id, order_id="confirmed-before-close", product_id=pos.product_id,
            side="BUY", order_type="LIMIT", limit_price=1.0, quote_amount=1.0,
            base_amount=1.0, trade_type="safety_order_1", status="pending",
        )
        db_session.add(confirmed)
        await db_session.commit()
        position_id, order_id = pos.id, confirmed.id
        mock_get_client.return_value = AsyncMock()
        mock_cancel_limit.return_value = True

        async def close_after_fill(db, *_args, **_kwargs):
            pos.status = "closed"
            pos.closed_at = utcnow()
            confirmed.status = "canceled"
            confirmed.canceled_at = utcnow()
            await db.flush()
            return {"attempted": 1, "cancelled": 1, "failed": 0}

        mock_cancel_orders.side_effect = close_after_fill
        result = await cancel_position(position_id=position_id, db=db_session, current_user=user)

        assert result["outcome"] == "already_closed"
        await db_session.rollback()
        persisted_pos = await db_session.scalar(select(Position).where(Position.id == position_id))
        persisted_order = await db_session.scalar(select(PendingOrder).where(PendingOrder.id == order_id))
        assert persisted_pos.status == "closed"
        assert persisted_order.status == "canceled"

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_cancel_paper_account_without_resting_orders_still_succeeds(self, mock_get_client, db_session):
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="paper_cancel_unchanged@example.com")
        account.exchange = "paper"
        account.is_paper_trading = True
        pos = await _create_position(db_session, account, status="open")
        mock_get_client.return_value = AsyncMock()

        result = await cancel_position(position_id=pos.id, db=db_session, current_user=user)

        assert result["outcome"] == "cancelled"
        assert pos.status == "cancelled"

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    @patch("app.services.pending_order_cancel.cancel_position_limit_close", new_callable=AsyncMock)
    @patch("app.services.pending_order_cancel.cancel_pending_orders_on_exchange", new_callable=AsyncMock)
    async def test_cancel_closed_by_ladder_returns_already_closed_outcome(
        self, mock_cancel_orders, mock_cancel_limit, mock_get_client, db_session,
    ):
        from app.position_routers.position_actions_router import cancel_position

        user, account = await _create_user_with_account(db_session, email="cancel_filled_ladder@example.com")
        pos = await _create_position(db_session, account, status="open")
        mock_get_client.return_value = AsyncMock()
        mock_cancel_orders.return_value = {"attempted": 1, "cancelled": 1, "failed": 0}
        mock_cancel_limit.return_value = True

        async def close_by_fill(*_args, **_kwargs):
            pos.status = "closed"
            pos.closed_at = utcnow()
            await db_session.commit()
            return {"attempted": 1, "cancelled": 1, "failed": 0}

        mock_cancel_orders.side_effect = close_by_fill
        result = await cancel_position(position_id=pos.id, db=db_session, current_user=user)

        assert result["outcome"] == "already_closed"
        assert "filled" in result["message"].lower()
        await db_session.refresh(pos)
        assert pos.status == "closed"

    @pytest.mark.asyncio
    async def test_cancel_position_not_found(self, db_session):
        """Failure: cancelling a non-existent position returns 404."""
        from app.position_routers.position_actions_router import cancel_position
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="cancel404@example.com")

        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(
                position_id=99999,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_cancel_closed_position_returns_400(self, db_session):
        """Edge case: cancelling a non-open position returns 400."""
        from app.position_routers.position_actions_router import cancel_position
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="cancel400@example.com")
        pos = await _create_position(db_session, account, status="closed")

        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "not open" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_cancel_position_owned_by_other_user_returns_404(self, db_session):
        """Security: cannot cancel another user's position."""
        from app.position_routers.position_actions_router import cancel_position
        from fastapi import HTTPException

        user1, account1 = await _create_user_with_account(db_session, email="owner@example.com")
        user2, account2 = await _create_user_with_account(db_session, email="other@example.com")
        pos = await _create_position(db_session, account1, status="open")

        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(
                position_id=pos.id,
                db=db_session,
                current_user=user2,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_cancel_user_with_no_accounts_returns_404(self, db_session):
        """Edge case: user with no accounts gets 404."""
        from app.position_routers.position_actions_router import cancel_position
        from fastapi import HTTPException

        user = User(
            email="noaccount@example.com",
            hashed_password="hashed",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user)
        await db_session.flush()

        with pytest.raises(HTTPException) as exc_info:
            await cancel_position(
                position_id=1,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 404


# =============================================================================
# POST /{position_id}/force-close
# =============================================================================


class TestForceClosePosition:
    """Tests for force_close_position endpoint."""

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_succeeds(self, mock_get_client, mock_registry, mock_engine_cls, db_session):
        """Happy path: force closing an open position executes sell and returns profit."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_ok@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange

        mock_strategy = MagicMock()
        mock_registry.get_strategy.return_value = mock_strategy

        mock_engine_instance = AsyncMock()
        mock_engine_instance.execute_sell = AsyncMock(return_value=(MagicMock(), 0.005, 2.5))
        mock_engine_cls.return_value = mock_engine_instance

        result = await force_close_position(
            position_id=pos.id,
            db=db_session,
            current_user=user,
        )

        assert result["message"] == f"Position {pos.id} closed successfully"
        assert result["profit_quote"] == 0.005
        assert result["profit_percentage"] == 2.5
        mock_exchange.get_current_price.assert_awaited_once_with("ETH-BTC")
        assert mock_engine_instance.execute_sell.await_args.kwargs.get("force_market") is True

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_cancels_limit_and_force_markets(
        self, mock_get_client, mock_registry, mock_engine_cls, db_session,
    ):
        """Force-close cancels resting limit-close then force_market sells."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_lim@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        pos.closing_via_limit = True
        pos.limit_close_order_id = "lim-fc-1"
        await db_session.flush()

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_exchange.cancel_order = AsyncMock(return_value={})
        mock_get_client.return_value = mock_exchange
        mock_registry.get_strategy.return_value = MagicMock()

        mock_engine = AsyncMock()
        mock_engine.execute_sell = AsyncMock(return_value=(MagicMock(), 0.001, 1.0))
        mock_engine_cls.return_value = mock_engine

        result = await force_close_position(
            position_id=pos.id, db=db_session, current_user=user,
        )
        assert "closed successfully" in result["message"]
        mock_exchange.cancel_order.assert_any_await("lim-fc-1")
        assert mock_engine.execute_sell.await_args.kwargs.get("force_market") is True
        sold_pos = mock_engine.execute_sell.await_args.kwargs["position"]
        assert sold_pos.closing_via_limit is False

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_no_trade_returns_409(
        self, mock_get_client, mock_registry, mock_engine_cls, db_session,
    ):
        """Do not claim closed when execute_sell returns no trade."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_none@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange
        mock_registry.get_strategy.return_value = MagicMock()
        mock_engine = AsyncMock()
        mock_engine.execute_sell = AsyncMock(return_value=(None, 0.0, 0.0))
        mock_engine_cls.return_value = mock_engine

        with pytest.raises(HTTPException) as exc_info:
            await force_close_position(
                position_id=pos.id, db=db_session, current_user=user,
            )
        assert exc_info.value.status_code == 409

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.close_position_at_market", new_callable=AsyncMock)
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_base_reserved_by_resting_steps_is_409_naming_cause(
        self, mock_get_client, mock_close, db_session,
    ):
        """All base reserved (ladder step cancel failed): 409 saying so, never a success body."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_resv@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        ex = AsyncMock()
        ex.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = ex
        mock_close.return_value = (None, 0.0, 0.0)  # what close_position_at_market returns when held

        with pytest.raises(HTTPException) as exc_info:
            await force_close_position(position_id=pos.id, db=db_session, current_user=user)
        assert exc_info.value.status_code == 409
        assert "reserved" in exc_info.value.detail and "retry" in exc_info.value.detail.lower()
        assert pos.status == "open"

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_dust_close_is_success_not_409(
        self, mock_get_client, mock_registry, mock_engine_cls, db_session,
    ):
        """execute_sell closes the deal as dust (no trade): that is success, and exit_reason is manual."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_dust@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange
        mock_registry.get_strategy.return_value = MagicMock()

        async def dust_close(position, **kwargs):
            position.status = "closed"
            return None, 0.0, 0.0

        mock_engine = AsyncMock()
        mock_engine.execute_sell = AsyncMock(side_effect=dust_close)
        mock_engine_cls.return_value = mock_engine

        result = await force_close_position(position_id=pos.id, db=db_session, current_user=user)
        assert "closed successfully" in result["message"]
        assert pos.exit_reason == "manual"

    class _LimitOnlyError(Exception):
        """Mimics the httpx.HTTPStatusError Coinbase raises for a limit-only book."""
        def __init__(self):
            super().__init__("Client error '400 Bad Request'")
            import types as _t
            self.response = _t.SimpleNamespace(
                text='{"error":"INVALID_ARGUMENT","error_details":'
                     '"Orderbook is in limit only mode - please use limit order type"}'
            )

    @pytest.mark.asyncio
    @patch("app.services.order_validation.get_product_minimums", new_callable=AsyncMock)
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_limit_only_auto_falls_back_to_limit(
        self, mock_get_client, mock_registry, mock_engine_cls, mock_minimums, db_session
    ):
        """A market close rejected for limit-only auto-places a marketable limit
        close at the best bid — instead of failing."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_fb@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open", total_base_acquired=6.82)
        await db_session.commit()  # commit so the fallback's rollback doesn't wipe it

        mock_minimums.return_value = {"base_increment": "0.01"}
        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_exchange.get_ticker = AsyncMock(return_value={"best_bid": "0.028", "best_ask": "0.029"})
        mock_exchange.create_limit_order = AsyncMock(return_value={"order_id": "lim-fb-1"})
        mock_get_client.return_value = mock_exchange
        mock_registry.get_strategy.return_value = MagicMock()

        mock_engine = AsyncMock()
        mock_engine.execute_sell = AsyncMock(side_effect=self._LimitOnlyError())
        mock_engine_cls.return_value = mock_engine

        result = await force_close_position(position_id=pos.id, db=db_session, current_user=user)
        assert result["fallback"] == "limit_only_limit_close"
        assert result["order_id"] == "lim-fb-1"
        assert result["limit_price"] == pytest.approx(0.028)  # placed at the bid
        mock_exchange.create_limit_order.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_limit_only_no_bid_returns_clear_409(
        self, mock_get_client, mock_registry, mock_engine_cls, db_session
    ):
        """When limit-only AND no bid is available to fall back to, return a
        clear 409 (not a generic 500)."""
        from fastapi import HTTPException
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_nobid@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")
        await db_session.commit()

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_exchange.get_ticker = AsyncMock(return_value={"best_bid": "0", "best_ask": "0"})
        mock_get_client.return_value = mock_exchange
        mock_registry.get_strategy.return_value = MagicMock()

        mock_engine = AsyncMock()
        mock_engine.execute_sell = AsyncMock(side_effect=self._LimitOnlyError())
        mock_engine_cls.return_value = mock_engine

        with pytest.raises(HTTPException) as exc:
            await force_close_position(position_id=pos.id, db=db_session, current_user=user)
        assert exc.value.status_code == 409
        assert "limit" in exc.value.detail.lower()

    @pytest.mark.asyncio
    async def test_force_close_position_not_found(self, db_session):
        """Failure: force closing non-existent position returns 404."""
        from app.position_routers.position_actions_router import force_close_position
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="fc_404@example.com")

        with pytest.raises(HTTPException) as exc_info:
            await force_close_position(
                position_id=99999,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_force_close_closed_position_returns_400(self, db_session):
        """Edge case: force closing an already-closed position returns 400."""
        from app.position_routers.position_actions_router import force_close_position
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="fc_closed@example.com")
        pos = await _create_position(db_session, account, status="closed")

        with pytest.raises(HTTPException) as exc_info:
            await force_close_position(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_slippage_guard_blocks(self, mock_get_client, mock_registry, mock_engine_cls, db_session):
        """Slippage guard enabled and blocks → returns requires_confirmation."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_slip@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(
            db_session, account, bot=bot, status="open",
            strategy_config_snapshot={"slippage_guard": True, "take_profit_percentage": 1.5},
        )

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange

        with patch(
            "app.trading_engine.book_depth_guard.check_sell_slippage",
            new_callable=AsyncMock,
            return_value=(False, "VWAP profit 0.8% < TP 1.5%"),
        ):
            result = await force_close_position(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )

        assert result["requires_confirmation"] is True
        assert "VWAP profit" in result["slippage_warning"]
        # Engine should NOT have been called
        mock_engine_cls.assert_not_called()

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_slippage_guard_skip(self, mock_get_client, mock_registry, mock_engine_cls, db_session):
        """Slippage guard enabled but skip=True → close proceeds."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_skip@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(
            db_session, account, bot=bot, status="open",
            strategy_config_snapshot={"slippage_guard": True, "take_profit_percentage": 1.5},
        )

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange

        mock_strategy = MagicMock()
        mock_registry.get_strategy.return_value = mock_strategy

        mock_engine_instance = AsyncMock()
        mock_engine_instance.execute_sell = AsyncMock(return_value=(MagicMock(), 0.005, 2.5))
        mock_engine_cls.return_value = mock_engine_instance

        result = await force_close_position(
            position_id=pos.id,
            skip_slippage_guard=True,
            db=db_session,
            current_user=user,
        )

        assert result["message"] == f"Position {pos.id} closed successfully"
        assert result["profit_quote"] == 0.005

    @pytest.mark.asyncio
    @patch("app.trading_engine.position_close_service.StrategyTradingEngine")
    @patch("app.strategies.StrategyRegistry")
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_slippage_guard_passes(self, mock_get_client, mock_registry, mock_engine_cls, db_session):
        """Slippage guard enabled and passes → close proceeds normally."""
        from app.position_routers.position_actions_router import force_close_position

        user, account = await _create_user_with_account(db_session, email="fc_pass@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(
            db_session, account, bot=bot, status="open",
            strategy_config_snapshot={"slippage_guard": True, "take_profit_percentage": 1.5},
        )

        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange

        mock_strategy = MagicMock()
        mock_registry.get_strategy.return_value = mock_strategy

        mock_engine_instance = AsyncMock()
        mock_engine_instance.execute_sell = AsyncMock(return_value=(MagicMock(), 0.01, 5.0))
        mock_engine_cls.return_value = mock_engine_instance

        with patch(
            "app.trading_engine.book_depth_guard.check_sell_slippage",
            new_callable=AsyncMock,
            return_value=(True, None),
        ):
            result = await force_close_position(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )

        assert result["message"] == f"Position {pos.id} closed successfully"
        assert result["profit_quote"] == 0.01

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.get_exchange_client_for_account")
    async def test_force_close_position_no_bot_returns_404(self, mock_get_client, db_session):
        """Edge case: position with no associated bot returns 404."""
        from app.position_routers.position_actions_router import force_close_position
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="fc_nobot@example.com")
        pos = await _create_position(db_session, account, bot=None, status="open")
        mock_exchange = AsyncMock()
        mock_exchange.get_current_price = AsyncMock(return_value=0.03)
        mock_get_client.return_value = mock_exchange

        with pytest.raises(HTTPException) as exc_info:
            await force_close_position(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 404
        assert "Bot not found" in exc_info.value.detail


# =============================================================================
# PATCH /{position_id}/settings
# =============================================================================


class TestUpdatePositionSettings:
    """Tests for update_position_settings endpoint."""

    @pytest.mark.asyncio
    async def test_update_take_profit_succeeds(self, db_session):
        """Happy path: updating take_profit_percentage works."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="settings_ok@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"take_profit_percentage": 1.5},
        )

        settings = UpdatePositionSettingsRequest(take_profit_percentage=3.0)
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        assert "updated successfully" in result["message"]
        assert len(result["updated_fields"]) == 1
        assert result["new_config"]["take_profit_percentage"] == 3.0

    @pytest.mark.asyncio
    async def test_update_multiple_settings(self, db_session):
        """Happy path: updating multiple settings at once."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="settings_multi@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={},
        )

        settings = UpdatePositionSettingsRequest(
            take_profit_percentage=5.0,
            max_safety_orders=8,
            stop_loss_enabled=True,
            stop_loss_percentage=10.0,
        )
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        assert len(result["updated_fields"]) == 4
        assert result["new_config"]["take_profit_percentage"] == 5.0
        assert result["new_config"]["max_safety_orders"] == 8
        assert result["new_config"]["stop_loss_enabled"] is True
        assert result["new_config"]["stop_loss_percentage"] == 10.0

    @pytest.mark.asyncio
    async def test_update_no_settings_provided_returns_400(self, db_session):
        """Failure: providing no settings returns 400."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="settings_empty@example.com")
        pos = await _create_position(db_session, account, status="open")

        settings = UpdatePositionSettingsRequest()  # All None
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=settings,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "No settings provided" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_update_settings_closed_position_returns_400(self, db_session):
        """Edge case: updating settings on a closed position returns 400."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="settings_closed@example.com")
        pos = await _create_position(db_session, account, status="closed")

        settings = UpdatePositionSettingsRequest(take_profit_percentage=5.0)
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=settings,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "open positions" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_update_settings_null_config_snapshot(self, db_session):
        """Edge case: position with no existing config snapshot gets one created."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="settings_null@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot=None,
        )

        settings = UpdatePositionSettingsRequest(take_profit_percentage=2.0)
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        assert result["new_config"]["take_profit_percentage"] == 2.0

    @pytest.mark.asyncio
    async def test_update_persists_to_database(self, db_session):
        """Regression: verify changes actually persist after commit (not just in response)."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from sqlalchemy import select
        from app.models import Position

        user, account = await _create_user_with_account(db_session, email="settings_persist@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 2, "take_profit_percentage": 1.5},
        )

        settings = UpdatePositionSettingsRequest(max_safety_orders=5)
        await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        # Fresh query — verify the change actually persisted
        result = await db_session.execute(select(Position).where(Position.id == pos.id))
        refreshed = result.scalars().first()
        assert refreshed.strategy_config_snapshot["max_safety_orders"] == 5
        # Unchanged fields should still be there
        assert refreshed.strategy_config_snapshot["take_profit_percentage"] == 1.5

    @pytest.mark.asyncio
    async def test_recommend_resize_budget_when_max_safety_orders_changes(self, db_session):
        """A deal edit changing budget math returns a recommendation and writes nothing."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from sqlalchemy import select
        from app.models import Position

        user, account = await _create_user_with_account(db_session, email="resize_auto@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={
                "max_safety_orders": 2,
                "take_profit_percentage": 1.5,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            },
            max_quote_allowed=0.03,  # base + 2 safety orders
        )

        settings = UpdatePositionSettingsRequest(max_safety_orders=5)
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        # Response carries the recommendation for the Apply / Keep-current prompt
        assert "budget_recommendation" in result
        rec = result["budget_recommendation"]
        assert rec["old_budget"] == pytest.approx(0.03)
        assert rec["recommended_budget"] > 0.03  # Budget should have grown
        assert "budget_resized" not in result  # no silent writes anymore

        # The deal edit itself is saved, but max_quote_allowed is untouched
        db_result = await db_session.execute(select(Position).where(Position.id == pos.id))
        refreshed = db_result.scalars().first()
        assert refreshed.strategy_config_snapshot["max_safety_orders"] == 5
        assert refreshed.max_quote_allowed == pytest.approx(0.03)

    @pytest.mark.asyncio
    async def test_apply_resize_budget_after_recommendation_writes(self, db_session):
        """Apply reuses POST /resize-budget and writes the recommended budget."""
        from app.position_routers.position_actions_router import (
            resize_position_budget,
            update_position_settings,
        )
        from app.schemas.position import UpdatePositionSettingsRequest
        from sqlalchemy import select
        from app.models import Position

        user, account = await _create_user_with_account(db_session, email="resize_apply@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={
                "max_safety_orders": 2,
                "take_profit_percentage": 1.5,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            },
            max_quote_allowed=0.03,
        )

        edit = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(max_safety_orders=5),
            db=db_session,
            current_user=user,
        )
        recommended = edit["budget_recommendation"]["recommended_budget"]

        applied = await resize_position_budget(
            position_id=pos.id,
            db=db_session,
            current_user=user,
        )
        assert applied["new_max"] == pytest.approx(recommended)

        db_result = await db_session.execute(select(Position).where(Position.id == pos.id))
        refreshed = db_result.scalars().first()
        assert refreshed.max_quote_allowed == pytest.approx(recommended)

    @pytest.mark.asyncio
    async def test_no_recommendation_when_only_take_profit_changes(self, db_session):
        """Budget recommendation is absent when only non-budget fields change."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="resize_no@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"take_profit_percentage": 1.5, "max_safety_orders": 3},
            max_quote_allowed=0.05,
        )

        settings = UpdatePositionSettingsRequest(take_profit_percentage=3.0)
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        assert "budget_recommendation" not in result
        assert "budget_resized" not in result

    @pytest.mark.asyncio
    async def test_no_recommendation_when_only_grace_changes(self, db_session):
        """Grace-only edits never prompt: grace does not count toward planned budget."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from sqlalchemy import select
        from app.models import Position

        user, account = await _create_user_with_account(db_session, email="resize_grace@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={
                "max_safety_orders": 2,
                "grace_safety_orders": 0,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            },
            max_quote_allowed=0.03,
        )

        settings = UpdatePositionSettingsRequest(grace_safety_orders=2)
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        assert "budget_recommendation" not in result
        assert "budget_resized" not in result

        db_result = await db_session.execute(select(Position).where(Position.id == pos.id))
        refreshed = db_result.scalars().first()
        assert refreshed.strategy_config_snapshot["grace_safety_orders"] == 2
        assert refreshed.max_quote_allowed == pytest.approx(0.03)

    @pytest.mark.asyncio
    async def test_recommendation_reports_old_and_recommended_budget(self, db_session):
        """Recommendation response includes old and recommended budget for transparency."""
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="resize_report@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={
                "max_safety_orders": 1,
                "base_order_btc": 0.01,
                "safety_order_btc": 0.01,
                "volume_scale": 1.0,
            },
            max_quote_allowed=0.02,  # base + 1 SO
        )

        settings = UpdatePositionSettingsRequest(max_safety_orders=4)
        result = await update_position_settings(
            position_id=pos.id,
            settings=settings,
            db=db_session,
            current_user=user,
        )

        rec = result["budget_recommendation"]
        assert rec["old_budget"] == pytest.approx(0.02)
        assert rec["recommended_budget"] > rec["old_budget"]


# =============================================================================
# POST /{position_id}/resize-budget
# =============================================================================


class TestResizePositionBudget:
    """Tests for resize_position_budget endpoint."""

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.05)
    async def test_resize_budget_succeeds(self, mock_resize, db_session):
        """Happy path: resizing budget updates max_quote_allowed."""
        from app.position_routers.position_actions_router import resize_position_budget

        user, account = await _create_user_with_account(db_session, email="resize_ok@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(
            db_session, account, bot=bot, status="open",
            product_id="ETH-BTC",
            max_quote_allowed=0.01,
        )

        result = await resize_position_budget(
            position_id=pos.id,
            db=db_session,
            current_user=user,
        )

        assert result["message"] == f"Position {pos.id} budget resized"
        assert result["old_max"] == 0.01
        assert result["new_max"] == 0.05
        assert result["quote_currency"] == "BTC"
        assert pos.max_quote_allowed == 0.05

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.0)
    async def test_resize_budget_zero_returns_400(self, mock_resize, db_session):
        """Failure: compute returning 0 means we can't determine base order size."""
        from app.position_routers.position_actions_router import resize_position_budget
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="resize_zero@example.com")
        bot = await _create_bot(db_session, user, account)
        pos = await _create_position(db_session, account, bot=bot, status="open")

        with pytest.raises(HTTPException) as exc_info:
            await resize_position_budget(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "base order size" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_resize_budget_closed_position_returns_400(self, db_session):
        """Edge case: resizing a closed position returns 400."""
        from app.position_routers.position_actions_router import resize_position_budget
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="resize_closed@example.com")
        pos = await _create_position(db_session, account, status="closed")

        with pytest.raises(HTTPException) as exc_info:
            await resize_position_budget(
                position_id=pos.id,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.10)
    async def test_resize_budget_usd_pair_quote_currency(self, mock_resize, db_session):
        """Edge case: USD pair returns USD as quote currency."""
        from app.position_routers.position_actions_router import resize_position_budget

        user, account = await _create_user_with_account(db_session, email="resize_usd@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            product_id="SOL-USD",
            max_quote_allowed=50.0,
        )

        result = await resize_position_budget(
            position_id=pos.id,
            db=db_session,
            current_user=user,
        )

        assert result["quote_currency"] == "USD"


# =============================================================================
# POST /resize-all-budgets
# =============================================================================


class TestResizeAllBudgets:
    """Tests for resize_all_budgets endpoint."""

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.05)
    async def test_resize_all_budgets_updates_positions(self, mock_resize, db_session):
        """Happy path: resizes all open positions for the user."""
        from app.position_routers.position_actions_router import resize_all_budgets

        user, account = await _create_user_with_account(db_session, email="resize_all@example.com")
        bot = await _create_bot(db_session, user, account)
        await _create_position(
            db_session, account, bot=bot, status="open",
            max_quote_allowed=0.01,
        )
        await _create_position(
            db_session, account, bot=bot, status="open",
            max_quote_allowed=0.02,
            product_id="SOL-BTC",
        )

        result = await resize_all_budgets(
            db=db_session,
            current_user=user,
        )

        assert result["updated_count"] == 2
        assert result["total_count"] == 2
        assert len(result["results"]) == 2

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.0)
    async def test_resize_all_budgets_skips_when_compute_returns_zero(self, mock_resize, db_session):
        """Edge case: positions where budget cannot be computed are skipped."""
        from app.position_routers.position_actions_router import resize_all_budgets

        user, account = await _create_user_with_account(db_session, email="resize_all_skip@example.com")
        await _create_position(db_session, account, status="open", max_quote_allowed=0.01)

        result = await resize_all_budgets(
            db=db_session,
            current_user=user,
        )

        assert result["updated_count"] == 0
        assert result["total_count"] == 1
        assert result["results"][0].get("skipped") is not None

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.05)
    async def test_resize_all_budgets_skips_unchanged(self, mock_resize, db_session):
        """Edge case: positions with budget already at target are skipped."""
        from app.position_routers.position_actions_router import resize_all_budgets

        user, account = await _create_user_with_account(db_session, email="resize_all_same@example.com")
        # max_quote_allowed already matches the mocked resize value
        await _create_position(
            db_session, account, status="open",
            max_quote_allowed=0.05,
        )

        result = await resize_all_budgets(
            db=db_session,
            current_user=user,
        )

        # The budget difference is < 0.000000015, so it should be skipped
        assert result["updated_count"] == 0

    @pytest.mark.asyncio
    async def test_resize_all_budgets_no_open_positions(self, db_session):
        """Edge case: user with no open positions returns empty results."""
        from app.position_routers.position_actions_router import resize_all_budgets

        user, account = await _create_user_with_account(db_session, email="resize_all_empty@example.com")
        # Only closed positions
        await _create_position(db_session, account, status="closed")

        result = await resize_all_budgets(
            db=db_session,
            current_user=user,
        )

        assert result["total_count"] == 0
        assert result["updated_count"] == 0
        assert "already have correct budgets" in result["message"]

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.05)
    async def test_resize_all_budgets_filters_by_account_id(self, mock_resize, db_session):
        """Only positions on the specified account are resized."""
        from app.position_routers.position_actions_router import resize_all_budgets

        user, account1 = await _create_user_with_account(db_session, email="resize_acct@example.com")
        # Create a second account for the same user
        account2 = Account(
            user_id=user.id, name="Second Account", type="cex",
            exchange="coinbase", is_active=True, created_at=utcnow(),
        )
        db_session.add(account2)
        await db_session.flush()

        bot1 = await _create_bot(db_session, user, account1)
        bot2 = await _create_bot(db_session, user, account2, name="Test Bot 2")
        await _create_position(
            db_session, account1, bot=bot1, status="open", max_quote_allowed=0.01,
        )
        await _create_position(
            db_session, account2, bot=bot2, status="open", max_quote_allowed=0.01,
            product_id="SOL-BTC",
        )

        # Resize only account1's positions
        result = await resize_all_budgets(
            account_id=account1.id, db=db_session, current_user=user,
        )

        assert result["total_count"] == 1
        assert result["updated_count"] == 1
        assert result["results"][0]["pair"] == "ETH-BTC"

    @pytest.mark.asyncio
    async def test_resize_all_budgets_rejects_other_users_account(self, db_session):
        """Passing another user's account_id returns 404."""
        from app.position_routers.position_actions_router import resize_all_budgets

        user1, account1 = await _create_user_with_account(db_session, email="resize_u1@example.com")
        user2, account2 = await _create_user_with_account(db_session, email="resize_u2@example.com")

        with pytest.raises(HTTPException) as exc_info:
            await resize_all_budgets(
                account_id=account2.id, db=db_session, current_user=user1,
            )
        assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    @patch("app.position_routers.position_actions_router.compute_resize_budget", return_value=0.99)
    async def test_resize_all_budgets_empty_writable_ids_does_not_touch_other_users(
        self, mock_resize, db_session,
    ):
        """REGRESSION (sweep v2.160.4): when caller has no writable accounts and no
        account_id param, the query must NOT fall through to a global rewrite.
        Previously the filter was skipped entirely, rewriting max_quote_allowed on every
        open position across all users.
        """
        from app.position_routers.position_actions_router import resize_all_budgets

        # User A has NO accounts at all — writable_ids will be [].
        user_a = User(
            email="resize_empty_a@example.com",
            hashed_password="hashed",
            is_active=True,
            created_at=utcnow(),
        )
        db_session.add(user_a)
        await db_session.flush()

        # User B has an open position with a known budget.
        user_b, account_b = await _create_user_with_account(db_session, email="resize_empty_b@example.com")
        position_b = await _create_position(
            db_session, account_b, status="open", max_quote_allowed=0.25,
        )
        original_max = position_b.max_quote_allowed

        # Call as user A with no account_id param — must not touch user B's position.
        result = await resize_all_budgets(db=db_session, current_user=user_a)

        # Refresh user B's position to verify it was not mutated.
        await db_session.refresh(position_b)
        assert position_b.max_quote_allowed == original_max
        assert result["total_count"] == 0
        assert result["updated_count"] == 0


# =============================================================================
# PATCH /{position_id}/settings  add_grace_orders (Edit Deal: add grace orders)
# =============================================================================


def _rsi_cond(tf="FIVE_MINUTE", cid="c1"):
    return {"id": cid, "type": "rsi", "operator": "less_than", "value": 30, "timeframe": tf}


class TestAddGraceOrders:
    """Edit Deal: adding orders after max safety orders are used up grows grace_safety_orders."""

    @pytest.mark.asyncio
    async def test_add_grace_grows_grace_only_and_keeps_budget(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="grace_grow@example.com")
        pos = await _create_position(
            db_session, account, status="open", max_quote_allowed=0.25,
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 1},
        )
        budget_before = pos.max_quote_allowed

        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(add_grace_orders=2),
            db=db_session,
            current_user=user,
        )

        assert result["new_config"]["grace_safety_orders"] == 3
        assert result["new_config"]["max_safety_orders"] == 4
        assert result["grace_safety_orders"] == 3
        assert result["safety_order_ceiling"] == 7
        assert "budget_resized" not in result
        await db_session.refresh(pos)
        assert pos.max_quote_allowed == budget_before

    @pytest.mark.asyncio
    async def test_new_grace_orders_inherit_latest_order_conditions(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from app.strategies.safety_order_calculator import resolve_safety_order_sets

        user, account = await _create_user_with_account(db_session, email="grace_inherit@example.com")
        escalated = [_rsi_cond(tf="ONE_HOUR")]
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={
                "max_safety_orders": 4, "grace_safety_orders": 1,
                "safety_order_conditions": [_rsi_cond()],
                "safety_order_overrides": [
                    {"order_number": 5, "mode": "escalate", "conditions": escalated},
                ],
            },
        )

        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(add_grace_orders=2),
            db=db_session,
            current_user=user,
        )

        sets = resolve_safety_order_sets(result["new_config"])
        assert sets[5]["conditions"] == escalated
        assert sets[6]["conditions"] == escalated
        assert sets[7]["conditions"] == escalated
        assert sets[6]["source"] == sets[5]["source"]
        # Inherited, not copied: the stored overrides still hold only order 5.
        stored = result["new_config"]["safety_order_overrides"]
        assert [e["order_number"] for e in stored] == [5]

    @pytest.mark.asyncio
    async def test_empty_snapshot_is_seeded_from_bot_config(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="grace_seed@example.com")
        bot = await _create_bot(db_session, user, account, strategy_config={
            "take_profit_percentage": 2.0, "max_safety_orders": 4, "grace_safety_orders": 0,
            "stop_loss_enabled": True,
        })
        pos = await _create_position(db_session, account, bot=bot, status="open",
                                     strategy_config_snapshot=None)

        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(add_grace_orders=1),
            db=db_session,
            current_user=user,
        )

        cfg = result["new_config"]
        assert cfg["grace_safety_orders"] == 1
        assert cfg["take_profit_percentage"] == 2.0
        assert cfg["stop_loss_enabled"] is True
        assert cfg["max_safety_orders"] == 4

    @pytest.mark.asyncio
    async def test_ceiling_over_preview_max_is_400(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="grace_cap@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 1},
        )
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(add_grace_orders=100),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "100" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_add_grace_with_changed_max_is_ambiguous_400(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="grace_amb@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 1},
        )
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(add_grace_orders=1, max_safety_orders=6),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "ambiguous" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_add_grace_on_closed_position_is_400(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="grace_closed@example.com")
        pos = await _create_position(db_session, account, status="closed")
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(add_grace_orders=1),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400

    @pytest.mark.asyncio
    async def test_add_grace_on_another_users_position_is_404(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        owner, owner_account = await _create_user_with_account(db_session, email="grace_owner@example.com")
        other, _ = await _create_user_with_account(db_session, email="grace_other@example.com")
        pos = await _create_position(
            db_session, owner_account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 0},
        )
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(add_grace_orders=1),
                db=db_session,
                current_user=other,
            )
        assert exc_info.value.status_code == 404

    def test_add_grace_rejects_zero_negative_and_non_integer(self):
        from pydantic import ValidationError
        from app.schemas.position import UpdatePositionSettingsRequest

        for bad in (0, -1, 2.5, "x"):
            with pytest.raises(ValidationError):
                UpdatePositionSettingsRequest(add_grace_orders=bad)


class TestAddGraceCeilingBoundary:
    @pytest.mark.asyncio
    async def test_ceiling_exactly_at_preview_max_is_allowed(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from app.services.bot_validation_service import SO_PREVIEW_MAX_COUNT

        user, account = await _create_user_with_account(db_session, email="grace_edge@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": SO_PREVIEW_MAX_COUNT - 5},
        )
        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(add_grace_orders=1),
            db=db_session,
            current_user=user,
        )
        assert result["safety_order_ceiling"] == SO_PREVIEW_MAX_COUNT

    @pytest.mark.asyncio
    async def test_ceiling_one_over_preview_max_is_rejected(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from app.services.bot_validation_service import SO_PREVIEW_MAX_COUNT
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="grace_edge2@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": SO_PREVIEW_MAX_COUNT - 4},
        )
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(add_grace_orders=1),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400


class TestSetGraceOrders:
    """Edit Deal: setting the absolute grace total, up and down to zero."""

    @pytest.mark.asyncio
    async def test_set_grace_up_then_down_to_zero(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="grace_set@example.com")
        pos = await _create_position(
            db_session, account, status="open", max_quote_allowed=0.25,
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 1},
        )
        budget_before = pos.max_quote_allowed

        up = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(grace_safety_orders=5),
            db=db_session,
            current_user=user,
        )
        assert up["new_config"]["grace_safety_orders"] == 5
        assert up["grace_safety_orders"] == 5
        assert up["safety_order_ceiling"] == 9
        assert up["updated_fields"] == ["grace_safety_orders: 1 → 5"]
        assert "budget_resized" not in up

        down = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(grace_safety_orders=0),
            db=db_session,
            current_user=user,
        )
        assert down["new_config"]["grace_safety_orders"] == 0
        assert down["grace_safety_orders"] == 0
        assert down["safety_order_ceiling"] == 4
        assert down["updated_fields"] == ["grace_safety_orders: 5 → 0"]
        assert "budget_resized" not in down

        await db_session.refresh(pos)
        assert pos.strategy_config_snapshot["grace_safety_orders"] == 0
        assert pos.max_quote_allowed == budget_before

    @pytest.mark.asyncio
    async def test_set_grace_keeps_budget_and_trades(self, db_session):
        """A grace-only edit never resizes the budget and deletes no orders."""
        from app.models import Trade
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="grace_trim@example.com")
        pos = await _create_position(
            db_session, account, status="open", max_quote_allowed=0.25,
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 3},
        )
        db_session.add(Trade(
            position_id=pos.id, side="buy", base_amount=0.1,
            quote_amount=0.002, price=0.02, trade_type="dca",
        ))
        await db_session.flush()
        trades_before = (await db_session.execute(
            select(Trade).where(Trade.position_id == pos.id))).scalars().all()

        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(grace_safety_orders=0),
            db=db_session,
            current_user=user,
        )

        assert result["new_config"]["grace_safety_orders"] == 0
        assert "budget_resized" not in result
        await db_session.refresh(pos)
        assert pos.max_quote_allowed == 0.25
        trades_after = (await db_session.execute(
            select(Trade).where(Trade.position_id == pos.id))).scalars().all()
        assert [t.id for t in trades_after] == [t.id for t in trades_before]

    @pytest.mark.asyncio
    async def test_set_and_add_grace_combo_is_ambiguous_400(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="grace_both@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 1},
        )
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(add_grace_orders=1, grace_safety_orders=2),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert "ambiguous" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_set_grace_over_preview_max_is_400(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from app.services.bot_validation_service import SO_PREVIEW_MAX_COUNT
        from fastapi import HTTPException

        user, account = await _create_user_with_account(db_session, email="grace_setcap@example.com")
        pos = await _create_position(
            db_session, account, status="open",
            strategy_config_snapshot={"max_safety_orders": 4, "grace_safety_orders": 1},
        )
        with pytest.raises(HTTPException) as exc_info:
            await update_position_settings(
                position_id=pos.id,
                settings=UpdatePositionSettingsRequest(
                    grace_safety_orders=SO_PREVIEW_MAX_COUNT - 4 + 1),
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400
        assert str(SO_PREVIEW_MAX_COUNT + 1) in exc_info.value.detail

    def test_set_grace_rejects_negative_and_non_integer(self):
        from pydantic import ValidationError
        from app.schemas.position import UpdatePositionSettingsRequest

        for bad in (-1, 2.5, "x"):
            with pytest.raises(ValidationError):
                UpdatePositionSettingsRequest(grace_safety_orders=bad)
        # Zero is valid: removing all grace.
        assert UpdatePositionSettingsRequest(grace_safety_orders=0).grace_safety_orders == 0


class TestGraceSeedingMatchesEngine:
    """An empty snapshot is seeded with the config the engine itself would use (split-adjusted)."""

    @pytest.mark.asyncio
    async def test_empty_snapshot_seeds_split_budget_effective_config(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest
        from app.services.strategy_config import build_effective_strategy_config

        user, account = await _create_user_with_account(db_session, email="seed_split@example.com")
        bot = await _create_bot(
            db_session, user, account,
            split_budget_across_pairs=True,
            strategy_config={
                "base_order_percentage": 10.0, "safety_order_percentage": 6.0,
                "max_concurrent_deals": 2, "max_safety_orders": 4, "grace_safety_orders": 0,
                "take_profit_percentage": 2.0,
            },
        )
        pos = await _create_position(db_session, account, bot=bot, status="open",
                                     strategy_config_snapshot=None)
        effective = build_effective_strategy_config(bot, None)

        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(add_grace_orders=1),
            db=db_session,
            current_user=user,
        )

        cfg = result["new_config"]
        assert cfg["base_order_percentage"] == pytest.approx(5.0)
        assert cfg["base_order_percentage"] == effective["base_order_percentage"]
        assert cfg["safety_order_percentage"] == effective["safety_order_percentage"]
        assert "user_id" not in cfg
        assert cfg["grace_safety_orders"] == 1

    @pytest.mark.asyncio
    async def test_empty_snapshot_without_bot_seeds_nothing_but_the_edit(self, db_session):
        from app.position_routers.position_actions_router import update_position_settings
        from app.schemas.position import UpdatePositionSettingsRequest

        user, account = await _create_user_with_account(db_session, email="seed_nobot@example.com")
        pos = await _create_position(db_session, account, status="open",
                                     strategy_config_snapshot=None)

        result = await update_position_settings(
            position_id=pos.id,
            settings=UpdatePositionSettingsRequest(add_grace_orders=1),
            db=db_session,
            current_user=user,
        )

        assert result["new_config"] == {"grace_safety_orders": 1}
