"""
T-pair-error-isolation: one pair's exception must never abort siblings.

A single failing pair (ticker 404 / exchange raise on one product, batch AI
outage) must not starve a bot's other pairs — especially exits on open
positions. Matches the sequential path's convention: per-pair
``{product_id: {"error"}}`` results, exits evaluated even when the scan fails.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.monitor.batch_analyzer import process_bot_batch
from app.monitor.multi_bot_monitor import MultiBotMonitor


# ---------------------------------------------------------------------------
# Helpers (mirror tests/monitor/test_batch_analyzer.py conventions)
# ---------------------------------------------------------------------------


def _make_bot(
    bot_id=1,
    name="IsoBot",
    strategy_type="macd_dca",
    is_active=True,
    account_id=10,
    user_id=1,
    strategy_config=None,
    product_ids=None,
    budget_percentage=10.0,
    split_budget_across_pairs=False,
):
    bot = MagicMock()
    bot.id = bot_id
    bot.name = name
    bot.strategy_type = strategy_type
    bot.is_active = is_active
    bot.account_id = account_id
    bot.user_id = user_id
    bot.strategy_config = strategy_config if strategy_config is not None else {"max_concurrent_deals": 3}
    bot.budget_percentage = budget_percentage
    bot.split_budget_across_pairs = split_budget_across_pairs
    bot.bot_rebalancer_enabled = False
    bot.bot_rebalancer_target_pct = 0.0
    bot.market_type = "spot"
    bot.exchange_type = "cex"

    products = []
    for pid in (product_ids or ["ETH-USD", "STORJ-USD"]):
        bp = MagicMock()
        bp.product_id = pid
        products.append(bp)
    bot.products = products
    bot.get_trading_pairs = MagicMock(return_value=[bp.product_id for bp in products])
    bot.get_quote_currency = MagicMock(return_value="USD")
    bot.get_reserved_balance = MagicMock(return_value=50.0)
    return bot


def _make_position(pos_id=1, bot_id=1, product_id="ETH-USD", status="open", total_quote_spent=10.0):
    pos = MagicMock()
    pos.id = pos_id
    pos.bot_id = bot_id
    pos.product_id = product_id
    pos.status = status
    pos.total_quote_spent = total_quote_spent
    pos.total_quantity = 1.0
    pos.trades = []
    pos.last_error_message = None
    pos.last_error_timestamp = None
    return pos


def _make_candles(price=100.0, count=50):
    return [
        {"open": price, "high": price * 1.01, "low": price * 0.99, "close": price, "volume": 1000}
    ] * count


def _make_monitor():
    monitor = MagicMock()
    monitor.exchange = MagicMock()
    monitor.exchange.calculate_market_budget = AsyncMock(return_value=500.0)
    monitor.exchange.get_balance = AsyncMock(return_value={"available": "400.0"})
    monitor.exchange.get_product_stats = AsyncMock(return_value={"volume_24h": 1_000_000.0})
    monitor.get_candles_cached = AsyncMock(side_effect=lambda pid, gran, look: _make_candles())
    monitor.log_ai_decision = AsyncMock(return_value=MagicMock(position_id=None))
    monitor.execute_trading_logic = AsyncMock(return_value={"action": "none", "reason": "No signal"})
    return monitor


def _mock_db(db_session):
    db_session.refresh = AsyncMock()
    db_session.commit = AsyncMock()
    db_session.rollback = AsyncMock()
    return db_session


@pytest.fixture(autouse=True)
def _no_telemetry():
    with patch("app.monitor.bot_runner.update_bot_scan_telemetry", new_callable=AsyncMock):
        yield


# ===========================================================================
# (a) Batch path: process_bot_batch
# ===========================================================================


class TestBatchPathPairIsolation:
    """One bad pair must not abort sibling pairs in the batch path."""

    @pytest.mark.asyncio
    async def test_one_pair_ticker_404_does_not_abort_siblings(self, db_session):
        """Ticker 404 on STORJ-USD: siblings still evaluated, no top-level error."""
        monitor = _make_monitor()

        async def _candles(product_id, granularity, lookback):
            if product_id == "STORJ-USD":
                raise Exception("404 Product not found: STORJ-USD")
            return _make_candles()

        monitor.get_candles_cached = AsyncMock(side_effect=_candles)
        bot = _make_bot(product_ids=["ETH-USD", "STORJ-USD", "BTC-USD"])
        strategy = MagicMock()
        strategy.config = {}
        strategy.analyze_multiple_pairs_batch = AsyncMock(return_value={})
        _mock_db(db_session)

        with patch("app.trading_engine.position_manager.get_active_positions", new_callable=AsyncMock,
                   return_value=[]), \
             patch("app.monitor.batch_analyzer.prepare_market_context", return_value={}), \
             patch("app.monitor.batch_analyzer.asyncio.sleep", new_callable=AsyncMock):
            result = await process_bot_batch(
                monitor, db_session, bot, ["ETH-USD", "STORJ-USD", "BTC-USD"], strategy
            )

        assert "error" not in result
        assert "ETH-USD" in result
        assert "BTC-USD" in result
        assert "STORJ-USD" not in result  # position-less failed pair is dropped, siblings continue
        assert monitor.execute_trading_logic.call_count == 2

    @pytest.mark.asyncio
    async def test_batch_ai_failure_still_evaluates_exits(self, db_session):
        """Batch AI outage: held pair (exit) still evaluated, per-pair results, no top-level error."""
        monitor = _make_monitor()
        bot = _make_bot(product_ids=["ETH-USD", "STORJ-USD"])
        held = _make_position(product_id="ETH-USD")
        strategy = MagicMock()
        strategy.config = {}
        strategy.analyze_multiple_pairs_batch = AsyncMock(side_effect=Exception("AI batch outage"))
        _mock_db(db_session)

        with patch("app.trading_engine.position_manager.get_active_positions", new_callable=AsyncMock,
                   return_value=[held]), \
             patch("app.monitor.batch_analyzer.prepare_market_context", return_value={}), \
             patch("app.monitor.batch_analyzer.asyncio.sleep", new_callable=AsyncMock):
            result = await process_bot_batch(
                monitor, db_session, bot, ["ETH-USD", "STORJ-USD"], strategy
            )

        # The scan failed, but exits must still be evaluated — never a bare whole-bot error.
        assert "error" not in result
        evaluated = {call.args[2] for call in monitor.execute_trading_logic.call_args_list}
        assert "ETH-USD" in evaluated  # open position: exit/DCA evaluation ran
        assert "ETH-USD" in result
        assert "STORJ-USD" in result
        strategy.analyze_multiple_pairs_batch.assert_called_once()


# ===========================================================================
# (b) Pre-pair setup: process_bot pair resolution
# ===========================================================================


class TestPrePairSetupIsolation:
    """A pair-resolution fault must fail closed to held pairs, not abort the bot."""

    @pytest.mark.asyncio
    async def test_pair_resolution_failure_still_evaluates_held_pairs(self, db_session):
        """404 escaping pair resolution: open-position pair still dispatched, no top-level error."""
        exchange = MagicMock()
        exchange.calculate_market_budget = AsyncMock(return_value=500.0)
        exchange.get_balance = AsyncMock(return_value={"available": "400.0"})
        monitor = MultiBotMonitor(exchange=exchange)
        bot = _make_bot(product_ids=["ETH-USD", "STORJ-USD"])
        held = _make_position(product_id="ETH-USD")

        dispatched = []

        async def _fake_sequential(_runner, _bot, pairs, _positions, _skip_ai, account_eligible=None, **_kw):
            dispatched.extend(pairs)
            return {pid: {"action": "none", "reason": "setup-fallback"} for pid in pairs}

        strategy = MagicMock(spec=[])  # no batch support -> sequential dispatch
        with patch("app.trading_engine.position_manager.get_active_positions", new_callable=AsyncMock,
                   return_value=[held]), \
             patch("app.monitor.scannable_pairs.get_available_trading_products",
                   new_callable=AsyncMock,
                   side_effect=Exception("404 Product not found: STORJ-USD")), \
             patch("app.monitor.bot_runner.rest_owns_new_entries", return_value=True), \
             patch("app.monitor.bot_runner.stream_account_eligible",
                   new_callable=AsyncMock, return_value=True), \
             patch("app.monitor.bot_runner.StrategyRegistry.get_strategy", return_value=strategy), \
             patch("app.monitor.bot_runner._process_pairs_sequentially", side_effect=_fake_sequential):
            result = await monitor.process_bot(db_session, bot)

        assert "error" not in result
        assert dispatched == ["ETH-USD"]  # fail closed: held pair kept, bad pair cannot starve it
        assert "ETH-USD" in result
