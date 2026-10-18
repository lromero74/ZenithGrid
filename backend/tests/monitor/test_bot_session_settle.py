"""Regression: the bot-level session must not stay idle-in-transaction
while the sequential pair phase runs (each pair opens its own session)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import text

from app.monitor.multi_bot_monitor import MultiBotMonitor
from tests.monitor.test_pair_txn_hold import _make_pair_bot


def _bot(pair_count):
    bot = _make_pair_bot()
    pairs = ["ETH-BTC", "SOL-BTC"][:pair_count]
    bot.strategy_config = {"max_concurrent_deals": 5}
    bot.get_trading_pairs = MagicMock(return_value=pairs)
    bot.get_quote_currency = MagicMock(return_value="BTC")
    bot.get_reserved_balance = MagicMock(return_value=0.05)
    products = []
    for pid in pairs:
        bp = MagicMock()
        bp.product_id = pid
        products.append(bp)
    bot.products = products
    return bot


async def _eligible_with_real_select(db, _account_id):
    await db.execute(text("SELECT 1"))  # opens a transaction on the real session
    return True


def _patches(strategy, extra):
    return (
        patch("app.monitor.bot_runner.rest_owns_new_entries", return_value=True),
        patch("app.monitor.bot_runner.stream_account_eligible", side_effect=_eligible_with_real_select),
        patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=strategy),
        patch("app.monitor.scannable_pairs.get_available_trading_products",
              new_callable=AsyncMock, return_value={"ETH-BTC", "SOL-BTC"}),
        *extra,
    )


class TestBotSessionSettle:
    @pytest.mark.asyncio
    async def test_sequential_path_settles_parent_session_before_pairs(self, db_session):
        seen = {}

        async def _fake_seq(_monitor, _bot, *_a, **_k):
            seen["in_txn"] = db_session.in_transaction()
            return {}

        monitor = MultiBotMonitor(exchange=MagicMock())
        ps = _patches(MagicMock(spec=[]), [
            patch("app.monitor.bot_runner._process_pairs_sequentially", side_effect=_fake_seq),
        ])
        with ps[0], ps[1], ps[2], ps[3], ps[4]:
            await monitor.process_bot(db_session, _bot(2))

        assert seen == {"in_txn": False}

    @pytest.mark.asyncio
    async def test_batch_path_does_not_settle(self, db_session):
        monitor = MultiBotMonitor(exchange=MagicMock())
        strategy = MagicMock()
        strategy.analyze_multiple_pairs_batch = AsyncMock()
        seen = {}

        async def _fake_batch(_m, db, *_a, **_k):
            seen["in_txn"] = db.in_transaction()
            return {}

        ps = _patches(strategy, [
            patch("app.monitor.bot_runner._process_bot_batch", side_effect=_fake_batch),
            patch("app.monitor.bot_runner._settle_pair_session", new_callable=AsyncMock),
        ])
        with ps[0], ps[1], ps[2], ps[3], ps[4], ps[5] as settle:
            await monitor.process_bot(db_session, _bot(2))

        settle.assert_not_awaited()
        assert seen == {"in_txn": True}
