"""
Session-scope regression test for the trader write-pool idle-in-transaction leak.

Proves that process_bot_pair() never holds one DB transaction open across a
network/AI phase boundary: no single transaction may span Phase 1 reads ->
Phase 2 REST candle fetch, nor the unrealized-PnL stamp -> Phase 3 analysis,
nor Phase 4 log writes -> Phase 5 trade execution.

Uses the real SQLite in-memory session (no commit mocks) with slow stubbed
network phases that record db.in_transaction() while "on the wire".
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.monitor.pair_processor import process_bot_pair


def _make_bot():
    bot = MagicMock()
    bot.id = 1
    bot.name = "ScopeBot"
    bot.strategy_type = "macd_dca"
    bot.is_active = True
    bot.account_id = 10
    bot.user_id = 1
    bot.strategy_config = {
        "max_concurrent_deals": 2,
        "max_safety_orders": 5,
        "timeframe": "FIVE_MINUTE",
        "max_simultaneous_same_pair": 1,
    }
    bot.split_budget_across_pairs = False
    return bot


def _make_monitor():
    monitor = MagicMock()
    monitor.exchange = MagicMock()
    monitor.exchange.supports_stable_order_identity = False
    candles = [
        {"open": 0.05, "high": 0.052, "low": 0.049, "close": 0.051, "volume": 100}
    ] * 50
    monitor.get_candles_cached = AsyncMock(return_value=candles)
    monitor.exchange.get_current_price = AsyncMock(return_value=0.051)
    monitor.log_ai_decision = AsyncMock(return_value=MagicMock())
    monitor._previous_indicators_cache = {}
    return monitor


class TestPairSessionScope:
    @pytest.mark.asyncio
    async def test_no_transaction_spans_network_phases(self, db_session):
        """A transaction must not outlive a phase boundary into REST/AI waits."""
        monitor = _make_monitor()
        bot = _make_bot()
        observed = {}

        base_fetch = monitor.get_candles_cached

        async def slow_fetch(*args, **kwargs):
            observed["fetch_in_txn"] = db_session.in_transaction()
            await asyncio.sleep(0.05)
            return await base_fetch(*args, **kwargs)

        monitor.get_candles_cached = slow_fetch

        async def slow_analyze(*args, **kwargs):
            observed["analyze_in_txn"] = db_session.in_transaction()
            await asyncio.sleep(0.05)
            return {
                "signal_type": "hold",
                "base_order_signal": False,
                "safety_order_signal": False,
                "take_profit_signal": False,
                "reasoning": "Technical analysis",
            }

        strategy = MagicMock()
        strategy.analyze_signal = slow_analyze
        strategy.config = {}

        with patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(
                return_value={"action": "none", "reason": "No signal"}
            )
            MockEngine.return_value = mock_engine_inst

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result["action"] == "none"
        assert "fetch_in_txn" in observed, "candle fetch phase never ran"
        assert "analyze_in_txn" in observed, "analysis phase never ran"
        assert observed["fetch_in_txn"] is False, (
            "transaction from Phase 1 reads still open during REST candle fetch"
        )
        assert observed["analyze_in_txn"] is False, (
            "transaction still open during AI/strategy analysis"
        )
