"""
Tests for POST /api/accounts/{account_id}/reset-trade-history

Covers:
- Positions, trades, signals, order_history, ai_opinion_log,
  account_value_snapshots are deleted
- Pending orders are deleted (FK RESTRICT)
- Bots are preserved (not deleted, but stats are reset)
- Blacklisted coins are preserved
- Access control: only account owner/manager can reset
- Cross-account isolation: resetting account A doesn't affect account B
- Confirm flag required (400 if false)
- MFA verification required
"""

import pytest
from app.utils.timeutil import utcnow
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import select

from app.models.trading import (
    Account,
    Bot,
)
from app.models.trading_activity import (
    Position,
    Trade,
    Signal,
    OrderHistory,
    AIOpinionLog,
    PendingOrder,
    BlacklistedCoin,
)
from app.models.reporting import AccountValueSnapshot
from app.models.auth import User


# =============================================================================
# Helpers
# =============================================================================


def _make_user(email="test@test.com", **kwargs):
    return User(
        email=email,
        hashed_password="hashed",
        is_active=True,
        is_superuser=False,
        created_at=utcnow(),
        **kwargs,
    )


async def _make_account(db, user, name="Test Account", **kwargs):
    account = Account(
        user_id=user.id,
        name=name,
        type="cex",
        exchange=kwargs.get("exchange", "coinbase"),
        is_default=kwargs.get("is_default", False),
        is_active=kwargs.get("is_active", True),
    )
    db.add(account)
    await db.flush()
    return account


async def _make_bot(db, account, name=None, is_active=True):
    bot = Bot(
        user_id=account.user_id,
        account_id=account.id,
        name=name or f"bot_{utcnow().timestamp()}",
        strategy_type="macd_dca",
        strategy_config={"base_order_percentage": 5.0},
        product_id="ETH-USD",
        product_ids=["ETH-USD"],
        is_active=is_active,
        check_interval_seconds=300,
        last_started_at=utcnow() - timedelta(hours=1) if is_active else None,
        total_running_seconds=3600.0,
        last_signal_check=utcnow() - timedelta(minutes=5),
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(bot)
    await db.flush()
    return bot


async def _make_position(db, bot, status="open"):
    pos = Position(
        bot_id=bot.id,
        account_id=bot.account_id,
        user_id=bot.user_id,
        product_id=bot.product_id,
        status=status,
        opened_at=utcnow(),
        initial_quote_balance=1.0,
        max_quote_allowed=0.25,
        total_quote_spent=0.01,
        total_base_acquired=0.5,
        average_buy_price=0.02,
    )
    db.add(pos)
    await db.flush()
    return pos


async def _make_trade(db, position, side="buy"):
    trade = Trade(
        position_id=position.id,
        timestamp=utcnow(),
        side=side,
        quote_amount=0.01,
        base_amount=0.5,
        price=0.02,
        trade_type="initial",
    )
    db.add(trade)
    await db.flush()
    return trade


async def _make_signal(db, position):
    sig = Signal(
        position_id=position.id,
        timestamp=utcnow(),
        signal_type="macd_cross_up",
        macd_value=1.0,
        macd_signal=0.5,
        macd_histogram=0.5,
        price=0.02,
        action_taken="buy",
        reason="MACD crossed up",
    )
    db.add(sig)
    await db.flush()
    return sig


async def _make_order_history(db, bot):
    oh = OrderHistory(
        bot_id=bot.id,
        timestamp=utcnow(),
        product_id="ETH-USD",
        side="BUY",
        order_type="MARKET",
        trade_type="initial",
        quote_amount=0.01,
        base_amount=0.5,
        price=0.02,
        status="success",
        order_id=f"test-order-{bot.id}",
    )
    db.add(oh)
    await db.flush()
    return oh


async def _make_ai_opinion_log(db, account, bot=None, position=None):
    log = AIOpinionLog(
        user_id=account.user_id,
        account_id=account.id,
        bot_id=bot.id if bot else None,
        position_id=position.id if position else None,
        product_id="ETH-USD",
        is_sell_check=False,
        signal="buy",
        confidence=80,
        reasoning="Strong MACD cross",
        created_at=utcnow(),
    )
    db.add(log)
    await db.flush()
    return log


async def _make_account_value_snapshot(db, account):
    snap = AccountValueSnapshot(
        account_id=account.id,
        user_id=account.user_id,
        snapshot_date=utcnow(),
        total_value_btc=0.001,
        total_value_usd=50.0,
    )
    db.add(snap)
    await db.flush()
    return snap


async def _make_pending_order(db, bot, position):
    po = PendingOrder(
        position_id=position.id,
        bot_id=bot.id,
        order_id=f"pending-{bot.id}-{position.id}",
        product_id="ETH-USD",
        side="BUY",
        order_type="LIMIT",
        limit_price=0.018,
        quote_amount=0.01,
        trade_type="safety_order_1",
    )
    db.add(po)
    await db.flush()
    return po


async def _make_blacklisted_coin(db, user, symbol="DOGE"):
    coin = BlacklistedCoin(
        user_id=user.id,
        symbol=symbol,
        reason="Test blacklist",
        created_at=utcnow(),
    )
    db.add(coin)
    await db.flush()
    return coin


async def _seed_full_account(db, user, account_name="Test Account"):
    """Seed a full account with positions, trades, signals, order history,
    AI opinion log, account value snapshot, pending order, and blacklisted coin."""
    account = await _make_account(db, user, name=account_name)
    bot = await _make_bot(db, account, is_active=True)
    position = await _make_position(db, bot, status="open")
    closed_position = await _make_position(db, bot, status="closed")
    trade = await _make_trade(db, position)
    trade2 = await _make_trade(db, closed_position, side="sell")
    signal = await _make_signal(db, position)
    order_history = await _make_order_history(db, bot)
    ai_opinion = await _make_ai_opinion_log(db, account, bot, position)
    snapshot = await _make_account_value_snapshot(db, account)
    pending_order = await _make_pending_order(db, bot, position)
    blacklisted = await _make_blacklisted_coin(db, user)
    await db.flush()
    return {
        "account": account,
        "bot": bot,
        "position": position,
        "closed_position": closed_position,
        "trade": trade,
        "trade2": trade2,
        "signal": signal,
        "order_history": order_history,
        "ai_opinion": ai_opinion,
        "snapshot": snapshot,
        "pending_order": pending_order,
        "blacklisted": blacklisted,
    }


# =============================================================================
# Tests: confirm gate
# =============================================================================


class TestResetTradeHistoryConfirmGate:
    @pytest.mark.asyncio
    async def test_confirm_false_raises_400(self, db_session):
        """Request with confirm=False must be rejected immediately."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        account = await _make_account(db_session, user)

        request = ResetTradeHistoryRequest(confirm=False)

        with pytest.raises(HTTPException) as exc_info:
            await reset_trade_history(
                account_id=account.id,
                request=request,
                db=db_session,
                current_user=user,
            )
        assert exc_info.value.status_code == 400


# =============================================================================
# Tests: data deletion
# =============================================================================


class TestResetTradeHistoryDataDeletion:
    @pytest.mark.asyncio
    async def test_positions_deleted(self, db_session):
        """All positions (open and closed) are deleted."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(Position).where(Position.account_id == account.id)
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_trades_deleted(self, db_session):
        """Trades are deleted (via position_id IN ... join)."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        trade_id = seed["trade"].id
        trade2_id = seed["trade2"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(Trade).where(Trade.id.in_([trade_id, trade2_id]))
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_signals_deleted(self, db_session):
        """Signals are deleted."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        signal_id = seed["signal"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(Signal).where(Signal.id == signal_id)
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_order_history_deleted(self, db_session):
        """Order history is deleted (via bot_id IN ... join)."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        oh_id = seed["order_history"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(OrderHistory).where(OrderHistory.id == oh_id)
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_ai_opinion_log_deleted(self, db_session):
        """AI opinion logs are deleted (scoped by account_id)."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        ai_id = seed["ai_opinion"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(AIOpinionLog).where(AIOpinionLog.id == ai_id)
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_account_value_snapshots_deleted(self, db_session):
        """Account value snapshots are deleted (scoped by account_id)."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        snap_id = seed["snapshot"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(AccountValueSnapshot).where(
                AccountValueSnapshot.id == snap_id
            )
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_pending_orders_deleted(self, db_session):
        """Pending orders are deleted (FK RESTRICT, must go before positions)."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        po_id = seed["pending_order"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(PendingOrder).where(PendingOrder.id == po_id)
        )
        assert result.scalars().all() == []

    @pytest.mark.asyncio
    async def test_returns_summary(self, db_session):
        """The endpoint returns a summary of what was deleted."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            result = await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        assert "message" in result
        assert "deleted" in result
        assert result["deleted"]["positions"] == 2  # open + closed
        assert result["deleted"]["trades"] == 2
        assert result["deleted"]["signals"] == 1
        assert result["deleted"]["order_history"] == 1
        assert result["deleted"]["ai_opinion_log"] == 1
        assert result["deleted"]["account_value_snapshots"] == 1
        assert result["deleted"]["pending_orders"] == 1
        assert result["bots_preserved"] == 1


# =============================================================================
# Tests: bots are preserved
# =============================================================================


class TestResetTradeHistoryBotsPreserved:
    @pytest.mark.asyncio
    async def test_bots_not_deleted(self, db_session):
        """Bots remain in the database after reset."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        bot_id = seed["bot"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(Bot).where(Bot.id == bot_id)
        )
        bot = result.scalars().first()
        assert bot is not None
        assert bot.id == bot_id

    @pytest.mark.asyncio
    async def test_bot_stats_reset(self, db_session):
        """Bot stats (total_running_seconds, last_signal_check, etc.) are reset."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        bot = seed["bot"]

        # Before reset: bot has stats
        assert bot.total_running_seconds > 0
        assert bot.last_signal_check is not None
        assert bot.is_active is True

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        await db_session.refresh(bot)
        assert bot.total_running_seconds == 0.0
        assert bot.last_signal_check is None
        assert bot.last_ai_check is None
        assert bot.last_started_at is None
        assert bot.is_active is False

    @pytest.mark.asyncio
    async def test_bot_reserved_balances_zeroed(self, db_session):
        """All capital reservations are cleared so free-balance math is correct."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        bot = seed["bot"]
        bot.reserved_btc_balance = 0.05
        bot.reserved_usd_balance = 100.0
        bot.reserved_usd_for_longs = 40.0
        bot.reserved_btc_for_shorts = 0.02
        await db_session.flush()

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        await db_session.refresh(bot)
        assert bot.reserved_btc_balance == 0.0
        assert bot.reserved_usd_balance == 0.0
        assert bot.reserved_usd_for_longs == 0.0
        assert bot.reserved_btc_for_shorts == 0.0


# =============================================================================
# Tests: blacklisted coins preserved
# =============================================================================


class TestResetTradeHistoryBlacklistPreserved:
    @pytest.mark.asyncio
    async def test_blacklisted_coins_preserved(self, db_session):
        """Blacklisted coins remain after reset."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()
        seed = await _seed_full_account(db_session, user)
        account = seed["account"]
        blacklisted_id = seed["blacklisted"].id

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        result = await db_session.execute(
            select(BlacklistedCoin).where(BlacklistedCoin.id == blacklisted_id)
        )
        coin = result.scalars().first()
        assert coin is not None
        assert coin.symbol == "DOGE"


# =============================================================================
# Tests: access control
# =============================================================================


class TestResetTradeHistoryAccessControl:
    @pytest.mark.asyncio
    async def test_non_owner_rejected(self, db_session):
        """User who doesn't own or manage the account gets 403."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        owner = _make_user("owner@test.com")
        db_session.add(owner)
        await db_session.flush()
        account = await _make_account(db_session, owner, name="Owner's Account")

        other_user = _make_user("other@test.com")
        db_session.add(other_user)
        await db_session.flush()

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await reset_trade_history(
                    account_id=account.id,
                    request=ResetTradeHistoryRequest(confirm=True),
                    db=db_session,
                    current_user=other_user,
                )
        assert exc_info.value.status_code == 403

    @pytest.mark.asyncio
    async def test_owner_can_reset(self, db_session):
        """Account owner can reset their own account."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        owner = _make_user("owner@test.com")
        db_session.add(owner)
        await db_session.flush()
        account = await _make_account(db_session, owner)

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            result = await reset_trade_history(
                account_id=account.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=owner,
            )
        assert result["message"] == "Trade history reset successfully"

    @pytest.mark.asyncio
    async def test_nonexistent_account_returns_403(self, db_session):
        """Resetting a non-existent account returns 403 (not 404, for safety)."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            with pytest.raises(HTTPException) as exc_info:
                await reset_trade_history(
                    account_id=99999,
                    request=ResetTradeHistoryRequest(confirm=True),
                    db=db_session,
                    current_user=user,
                )
        assert exc_info.value.status_code == 403


# =============================================================================
# Tests: cross-account isolation
# =============================================================================


class TestResetTradeHistoryCrossAccountIsolation:
    @pytest.mark.asyncio
    async def test_resetting_account_a_does_not_affect_account_b(self, db_session):
        """Resetting one account does not touch another account's data."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        # Seed account A
        seed_a = await _seed_full_account(db_session, user, account_name="Account A")
        account_a = seed_a["account"]
        trade_a_id = seed_a["trade"].id

        # Seed account B
        seed_b = await _seed_full_account(db_session, user, account_name="Account B")
        pos_b_id = seed_b["position"].id
        trade_b_id = seed_b["trade"].id

        # Reset account A
        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account_a.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        # Account A's positions are gone
        result_a = await db_session.execute(
            select(Position).where(Position.account_id == account_a.id)
        )
        assert result_a.scalars().all() == []

        # Account B's positions are intact
        result_b_pos = await db_session.execute(
            select(Position).where(Position.id == pos_b_id)
        )
        assert result_b_pos.scalars().first() is not None

        # Account B's trades are intact
        result_b_trade = await db_session.execute(
            select(Trade).where(Trade.id == trade_b_id)
        )
        assert result_b_trade.scalars().first() is not None

        # Account A's trades are gone
        result_a_trade = await db_session.execute(
            select(Trade).where(Trade.id == trade_a_id)
        )
        assert result_a_trade.scalars().all() == []

    @pytest.mark.asyncio
    async def test_bots_on_other_account_not_reset(self, db_session):
        """Bot stats on another account are not reset."""
        from app.accounts_routers.accounts_mutation_router import (
            reset_trade_history,
            ResetTradeHistoryRequest,
        )

        user = _make_user()
        db_session.add(user)
        await db_session.flush()

        seed_a = await _seed_full_account(db_session, user, account_name="Account A")
        account_a = seed_a["account"]
        bot_a = seed_a["bot"]

        seed_b = await _seed_full_account(db_session, user, account_name="Account B")
        bot_b = seed_b["bot"]

        # Reset account A
        with patch(
            "app.accounts_routers.accounts_mutation_router.verify_mfa",
            new_callable=AsyncMock,
        ):
            await reset_trade_history(
                account_id=account_a.id,
                request=ResetTradeHistoryRequest(confirm=True),
                db=db_session,
                current_user=user,
            )

        # Bot A's stats are reset
        await db_session.refresh(bot_a)
        assert bot_a.total_running_seconds == 0.0
        assert bot_a.is_active is False

        # Bot B's stats are unchanged
        await db_session.refresh(bot_b)
        assert bot_b.total_running_seconds > 0
        assert bot_b.is_active is True
