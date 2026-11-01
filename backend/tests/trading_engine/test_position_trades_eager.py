"""Guard: per-cycle position queries must keep Position.trades eager-loaded.

``entry_trades_for_position()`` (safety_order_calculator.py) reads
``position.trades`` via getattr in the async monitor/strategy path
(pair_processor, signal_processor, strategies, rebalance). Without the
selectinload on these three queries that read lazy-loads inside the async
session -> MissingGreenlet on every cycle for every open position. The
stale "should_buy" comment previously on get_active_position understated
the real reader; these tests pin the load itself.
"""

import pytest
from sqlalchemy import inspect as sa_inspect

from app.models import Account, Bot, Position, Trade, User
from app.strategies.safety_order_calculator import entry_trades_for_position
from app.trading_engine.position_manager import (
    get_active_position,
    get_active_positions,
    get_active_positions_for_pair,
)
from app.utils.timeutil import utcnow


async def _seed_bot_with_position_and_trade(db_session):
    user = User(email="guard@example.com", hashed_password="hashed", is_active=True, created_at=utcnow())
    db_session.add(user)
    await db_session.flush()
    account = Account(user_id=user.id, name="A", type="cex", exchange="coinbase", is_active=True)
    db_session.add(account)
    await db_session.flush()
    bot = Bot(
        user_id=user.id,
        account_id=account.id,
        name="B",
        strategy_type="macd_dca",
        strategy_config={},
    )
    db_session.add(bot)
    await db_session.flush()
    position = Position(
        bot_id=bot.id,
        account_id=account.id,
        product_id="ETH-BTC",
        status="open",
        direction="long",
        opened_at=utcnow(),
        initial_quote_balance=1.0,
        max_quote_allowed=0.25,
        total_quote_spent=0.01,
        total_base_acquired=0.5,
        average_buy_price=0.02,
    )
    db_session.add(position)
    await db_session.flush()
    db_session.add(
        Trade(
            position_id=position.id,
            side="buy",
            quote_amount=0.01,
            base_amount=0.5,
            price=0.02,
            trade_type="initial",
        )
    )
    await db_session.flush()
    return bot


class TestPositionTradesEagerLoadGuard:
    @pytest.mark.asyncio
    async def test_per_cycle_queries_keep_trades_loaded(self, db_session):
        """All three per-cycle getters must return positions with trades loaded."""
        bot = await _seed_bot_with_position_and_trade(db_session)
        # Each getter is checked independently: expunge first so the instance
        # is created by THAT getter's own query, not reused from the
        # session identity map populated by an earlier getter.
        db_session.expunge_all()
        single = await get_active_position(db_session, bot, "ETH-BTC")
        assert single is not None
        assert "trades" not in sa_inspect(single).unloaded
        db_session.expunge_all()
        all_positions = await get_active_positions(db_session, bot)
        assert len(all_positions) == 1
        assert "trades" not in sa_inspect(all_positions[0]).unloaded
        db_session.expunge_all()
        pair_positions = await get_active_positions_for_pair(db_session, bot, "ETH-BTC")
        assert len(pair_positions) == 1
        assert "trades" not in sa_inspect(pair_positions[0]).unloaded

    @pytest.mark.asyncio
    async def test_entry_trades_for_position_needs_no_lazy_load(self, db_session):
        """The hot-path SO reader runs on a fetched position with no MissingGreenlet."""
        bot = await _seed_bot_with_position_and_trade(db_session)
        db_session.expunge_all()
        pair_positions = await get_active_positions_for_pair(db_session, bot, "ETH-BTC")
        assert len(pair_positions) == 1
        entries = entry_trades_for_position(pair_positions[0])
        assert len(entries) == 1
        assert entries[0].side == "buy"
