"""Tests for the soft-block gate inside _decide_buy.

Gate sits AFTER the blacklist-category check, BEFORE strategy.should_buy.
New positions on blocked pairs are refused with the ceiling slot handed back;
DCA/adds to open positions are exempt.
"""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models import Account, Bot, Position, User
from app.services.soft_block_service import clear_soft_block_cache
from app.trading_engine.signal_processor import buy_ceiling_reservation as res
from app.utils.timeutil import utcnow


@pytest.fixture(autouse=True)
def _clear_soft_block_cache():
    clear_soft_block_cache()
    yield
    clear_soft_block_cache()


@pytest.fixture(autouse=True)
def _clean_slots():
    res._bot_ceiling_reservations.clear()
    res._ceiling_reservation_ctx.set(None)
    yield
    res._bot_ceiling_reservations.clear()
    res._ceiling_reservation_ctx.set(None)


def _reserve(bot_id: int) -> None:
    reservation = res._CeilingReservation(bot_id)
    res._ceiling_reservation_ctx.set(reservation)
    res._bot_ceiling_reservations[bot_id] = (
        res._bot_ceiling_reservations.get(bot_id, 0) + 1
    )


@pytest.fixture
async def gate_setup(db_session):
    """Account with one -50 loser pair and a configured soft block (n=1)."""
    from app.services.soft_block_service import set_soft_block_config

    now = utcnow()
    user = User(email="gate@example.com", hashed_password="x")
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="Gate", type="cex", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        name="Gate Bot", user_id=user.id, account_id=account.id,
        strategy_type="dca", strategy_config={}, product_id="LOSER-USD",
        is_active=True,
    )
    db_session.add(bot)
    await db_session.flush()
    db_session.add(Position(
        bot_id=bot.id, account_id=account.id, user_id=user.id,
        product_id="LOSER-USD", status="closed",
        opened_at=now - timedelta(days=6),
        closed_at=now - timedelta(days=5),
        profit_usd=-50.0, profit_quote=None,
        initial_quote_balance=100.0, max_quote_allowed=50.0,
        total_quote_spent=100.0, total_base_acquired=1.0,
    ))
    await set_soft_block_config(db_session, account.id, enabled=True, n=1)
    await db_session.flush()
    await db_session.commit()
    return {"user": user, "account": account, "bot": bot}


def _ctx(db, bot_row, product_id, strategy=None):
    from app.trading_engine.trade_context import TradeContext

    return TradeContext(
        db=db, exchange=MagicMock(), trading_client=MagicMock(), bot=bot_row,
        product_id=product_id, current_price=1.0, strategy=strategy,
    )


@pytest.mark.asyncio
class TestSoftBlockGate:
    async def test_evaluate_blocks_loser_new_position(self, db_session, gate_setup):
        from app.trading_engine.signal_processor.buy_decision import (
            _evaluate_soft_block,
        )

        ctx = _ctx(db_session, gate_setup["bot"], "LOSER-USD")
        reason = await _evaluate_soft_block(ctx, None)
        assert reason is not None
        assert "LOSER-USD" in reason
        assert "new deals only" in reason
        assert "open deals unaffected" in reason

    async def test_evaluate_exempts_dca(self, db_session, gate_setup):
        from app.trading_engine.signal_processor.buy_decision import (
            _evaluate_soft_block,
        )

        ctx = _ctx(db_session, gate_setup["bot"], "LOSER-USD")
        assert await _evaluate_soft_block(ctx, MagicMock()) is None

    async def test_evaluate_passes_winner_pair(self, db_session, gate_setup):
        from app.trading_engine.signal_processor.buy_decision import (
            _evaluate_soft_block,
        )

        ctx = _ctx(db_session, gate_setup["bot"], "WINNER-USD")
        assert await _evaluate_soft_block(ctx, None) is None

    async def test_decide_buy_blocks_and_releases_slot(self, db_session, gate_setup):
        from app.trading_engine.signal_processor import buy_decision as bd

        bot = gate_setup["bot"]
        strategy = MagicMock()
        strategy.should_buy = AsyncMock(return_value=(True, 5.0, "would buy"))
        ctx = _ctx(db_session, bot, "LOSER-USD", strategy=strategy)

        _reserve(bot.id)
        with patch.object(
            bd, "_run_new_position_preflight", AsyncMock(return_value=(False, "", 0)),
        ), patch.object(
            bd, "_evaluate_blacklist_category",
            AsyncMock(return_value=(True, "APPROVED", "")),
        ):
            ok, amount, reason = await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)

        assert ok is False and amount == 0
        assert "LOSER-USD" in reason
        strategy.should_buy.assert_not_awaited()
        assert res._bot_ceiling_reservations.get(bot.id, 0) == 0

    async def test_evaluate_fails_open_on_lookup_error(self, gate_setup):
        from app.trading_engine.signal_processor.buy_decision import (
            _evaluate_soft_block,
        )

        ctx = _ctx(MagicMock(), gate_setup["bot"], "LOSER-USD")
        ctx.db.execute = AsyncMock(side_effect=RuntimeError("db exploded"))
        assert await _evaluate_soft_block(ctx, None) is None

    async def test_decide_buy_passes_through_when_off(self, db_session, gate_setup):
        from app.services.soft_block_service import set_soft_block_config
        from app.trading_engine.signal_processor import buy_decision as bd

        s = gate_setup
        await set_soft_block_config(db_session, s["account"].id, enabled=True, n=0)
        strategy = MagicMock()
        strategy.should_buy = AsyncMock(return_value=(True, 5.0, "would buy"))
        ctx = _ctx(db_session, s["bot"], "LOSER-USD", strategy=strategy)

        with patch.object(
            bd, "_run_new_position_preflight", AsyncMock(return_value=(False, "", 0)),
        ), patch.object(
            bd, "_evaluate_blacklist_category",
            AsyncMock(return_value=(True, "APPROVED", "")),
        ), patch.object(
            bd, "_safe_new_deal_block", AsyncMock(return_value=None),
        ):
            ok, amount, _ = await bd._decide_buy(ctx, {"price": 1.0}, None, 100.0, None)

        assert ok is True and amount == 5.0
