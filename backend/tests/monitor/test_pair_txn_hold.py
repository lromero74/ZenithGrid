"""Regression: per-pair eligibility SELECT must not hold a txn across trading.

Phase 5 of ``process_bot_pair`` resolves stream eligibility via
``stream_account_eligible`` (a DB SELECT) immediately before
``_execute_trades`` network calls. A per-pair SELECT left its transaction
open (idle in transaction) until the final commit, exhausting the write
pool. The fix resolves eligibility once per bot cycle in ``process_bot``
and threads it through as ``account_eligible``.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.monitor import pair_processor
from app.monitor.batch_analyzer import process_bot_batch
from app.monitor.multi_bot_monitor import MultiBotMonitor


def _make_pair_bot(**overrides):
    bot = MagicMock()
    bot.id = 1
    bot.name = "TxnBot"
    bot.strategy_type = "macd_dca"
    bot.is_active = True
    bot.account_id = 10
    bot.user_id = 1
    bot.market_type = "spot"
    bot.exchange_type = "cex"
    bot.strategy_config = {
        "max_concurrent_deals": 2,
        "max_safety_orders": 5,
        "timeframe": "FIVE_MINUTE",
        "max_simultaneous_same_pair": 1,
    }
    bot.split_budget_across_pairs = False
    bot.bot_rebalancer_enabled = False
    bot.bot_rebalancer_target_pct = 0.0
    for key, value in overrides.items():
        setattr(bot, key, value)
    return bot


def _make_pair_monitor():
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


def _make_hold_strategy():
    strategy = MagicMock()
    strategy.analyze_signal = AsyncMock(
        return_value={
            "signal_type": "hold",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "reasoning": "Technical analysis",
        }
    )
    strategy.config = {}
    return strategy


def _patch_pair_basics(strategy, positions=None):
    return (
        patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=list(positions or []),
        ),
        patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ),
    )


class TestPairTxnHold:
    @pytest.mark.asyncio
    async def test_given_eligible_never_queries_db(self, db_session):
        """(a) A caller-provided eligibility must be used verbatim, no SELECT."""
        monitor = _make_pair_monitor()
        bot = _make_pair_bot()
        strategy = _make_hold_strategy()
        pos_patch, reg_patch = _patch_pair_basics(strategy)
        with pos_patch, reg_patch, patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as mock_engine, patch(
            "app.monitor.pair_processor.stream_account_eligible",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_elig, patch(
            "app.monitor.pair_processor.rest_owns_new_entries",
            return_value=True,
        ) as mock_owns:
            mock_engine.return_value.process_signal = AsyncMock(
                return_value={"action": "none", "reason": "No signal"}
            )
            result = await pair_processor.process_bot_pair(
                monitor, db_session, bot, "ETH-BTC", account_eligible=False,
            )
        assert result["action"] == "none"
        mock_elig.assert_not_called()
        assert mock_owns.call_args.kwargs["account_eligible"] is False

    @pytest.mark.asyncio
    async def test_none_path_settles_before_trading(self, db_session):
        """(b) The None path queries once, then leaves no txn open for trading."""
        monitor = _make_pair_monitor()
        bot = _make_pair_bot()
        strategy = _make_hold_strategy()
        seen = {}
        pos_patch, reg_patch = _patch_pair_basics(strategy)

        async def _slow_trade(*args, **kwargs):
            seen["in_txn"] = db_session.in_transaction()
            await asyncio.sleep(0.05)
            return {"action": "none", "reason": "No signal"}

        with pos_patch, reg_patch, patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as mock_engine, patch(
            "app.monitor.pair_processor.stream_account_eligible",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_elig:
            mock_engine.return_value.process_signal = AsyncMock(side_effect=_slow_trade)
            result = await pair_processor.process_bot_pair(
                monitor, db_session, bot, "ETH-BTC",
            )
        assert result["action"] == "none"
        mock_elig.assert_awaited_once_with(db_session, bot.account_id)
        assert seen.get("in_txn") is False, (
            "eligibility SELECT txn still open during trade execution"
        )

    @pytest.mark.asyncio
    async def test_bot_runner_resolves_once_and_passes_to_every_pair(
        self, db_session,
    ):
        """(c) One eligibility check per bot cycle, forwarded to every pair."""
        monitor = MultiBotMonitor(exchange=MagicMock())
        bot = _make_pair_bot()
        bot.strategy_config = {"max_concurrent_deals": 5}
        bot.get_trading_pairs = MagicMock(return_value=["ETH-BTC", "SOL-BTC"])
        bot.get_quote_currency = MagicMock(return_value="BTC")
        bot.get_reserved_balance = MagicMock(return_value=0.05)
        products = []
        for pid in ("ETH-BTC", "SOL-BTC"):
            bp = MagicMock()
            bp.product_id = pid
            products.append(bp)
        bot.products = products

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)

        forwarded = []

        async def _fake_pair(_monitor, _db, _bot, product_id, **kwargs):
            forwarded.append((product_id, kwargs.get("account_eligible")))
            return {"action": "none", "pair": product_id}

        with patch(
            "app.monitor.bot_runner.rest_owns_new_entries", return_value=True,
        ), patch(
            "app.monitor.bot_runner.stream_account_eligible",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_elig, patch(
            "app.monitor.bot_runner.StrategyRegistry.get_strategy",
            return_value=MagicMock(spec=[]),
        ), patch(
            "app.monitor.scannable_pairs.get_available_trading_products",
            new_callable=AsyncMock,
            return_value={"ETH-BTC", "SOL-BTC"},
        ), patch(
            "app.monitor.bot_runner._process_bot_pair", side_effect=_fake_pair,
        ), patch(
            "app.monitor.multi_bot_monitor.asyncio.sleep", new_callable=AsyncMock,
        ), patch(
            "app.monitor.bot_runner.compute_pair_processing_delay", return_value=0,
        ):
            result = await monitor.process_bot(db_session, bot)

        mock_elig.assert_awaited_once_with(db_session, bot.account_id)
        assert set(result) == {"ETH-BTC", "SOL-BTC"}
        assert len(forwarded) == 2
        assert all(value is True for _, value in forwarded), (
            f"every pair must receive the single resolved value, got {forwarded}"
        )

    @pytest.mark.asyncio
    async def test_batch_path_passes_eligibility_through(self, db_session):
        """(d) The batch path forwards the value to every trade execution."""
        monitor = MagicMock()
        monitor.exchange = MagicMock()
        monitor.exchange.calculate_market_budget = AsyncMock(return_value=0.5)
        monitor.exchange.get_balance = AsyncMock(return_value={"available": "5000.0"})
        monitor.exchange.get_product_stats = AsyncMock(
            return_value={"volume_24h": 200.0}
        )
        candles = [
            {"open": 0.05, "high": 0.052, "low": 0.049, "close": 0.051, "volume": 100}
        ] * 50
        monitor.get_candles_cached = AsyncMock(return_value=candles)
        monitor.log_ai_decision = AsyncMock(return_value=MagicMock(position_id=None))
        monitor.execute_trading_logic = AsyncMock(
            return_value={"action": "none", "reason": "No signal"}
        )
        bot = _make_pair_bot()
        bot.strategy_config = {"max_concurrent_deals": 3}
        bot.get_trading_pairs = MagicMock(return_value=["ETH-BTC", "SOL-BTC"])
        bot.get_quote_currency = MagicMock(return_value="BTC")
        bot.get_reserved_balance = MagicMock(return_value=0.05)
        products = []
        for pid in ("ETH-BTC", "SOL-BTC"):
            bp = MagicMock()
            bp.product_id = pid
            products.append(bp)
        bot.products = products
        strategy = MagicMock()
        strategy.config = {}
        strategy.analyze_multiple_pairs_batch = AsyncMock(
            return_value={
                "ETH-BTC": {"signal_type": "hold", "confidence": 0, "reasoning": "ok"},
                "SOL-BTC": {"signal_type": "hold", "confidence": 0, "reasoning": "ok"},
            }
        )

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db_session.execute = AsyncMock(return_value=mock_result)
        db_session.refresh = AsyncMock()
        db_session.commit = AsyncMock()

        with patch(
            "app.monitor.batch_analyzer.prepare_market_context", return_value={},
        ), patch("app.monitor.batch_analyzer.asyncio.sleep", new_callable=AsyncMock):
            result = await process_bot_batch(
                monitor, db_session, bot, ["ETH-BTC", "SOL-BTC"], strategy,
                account_eligible=False,
            )

        assert set(result) == {"ETH-BTC", "SOL-BTC"}
        assert monitor.execute_trading_logic.call_count == 2
        for call in monitor.execute_trading_logic.call_args_list:
            assert call.kwargs["account_eligible"] is False
