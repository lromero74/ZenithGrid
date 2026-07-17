"""
Tests for pair_processor.process_bot_pair().

Tests single pair processing: candle fetching, indicator calculation delegation,
signal generation, strategy dispatch, position handling, and DB commit behavior.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.monitor.pair_processor import (
    _execute_trades,
    _log_indicator_evaluations,
    _rest_entry_authorization,
    process_bot_pair,
)
from app.market_stream.decision_comparison import candle_input_fingerprint, decision_state_fingerprint
from app.market_stream.entry_authorizer import FinalEntryAuthorizer
from app.utils.timeutil import utcnow


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_bot(
    bot_id=1,
    name="PairBot",
    strategy_type="macd_dca",
    is_active=True,
    account_id=10,
    user_id=1,
    strategy_config=None,
    split_budget_across_pairs=False,
):
    bot = MagicMock()
    bot.id = bot_id
    bot.name = name
    bot.strategy_type = strategy_type
    bot.is_active = is_active
    bot.account_id = account_id
    bot.user_id = user_id
    bot.strategy_config = strategy_config or {
        "max_concurrent_deals": 2,
        "max_safety_orders": 5,
        "timeframe": "FIVE_MINUTE",
        "max_simultaneous_same_pair": 1,
    }
    bot.split_budget_across_pairs = split_budget_across_pairs
    return bot


def _make_position(
    pos_id=1,
    bot_id=1,
    product_id="ETH-BTC",
    status="open",
    strategy_config_snapshot=None,
):
    pos = MagicMock()
    pos.id = pos_id
    pos.bot_id = bot_id
    pos.product_id = product_id
    pos.status = status
    pos.strategy_config_snapshot = strategy_config_snapshot
    pos.trades = []
    return pos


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


def _make_strategy(signal_data=None):
    strategy = MagicMock()
    strategy.analyze_signal = AsyncMock(
        return_value=signal_data or {
            "signal_type": "hold",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "reasoning": "Technical analysis",
        }
    )
    strategy.config = {}
    return strategy


def _make_engine_result(action="none", reason="No signal"):
    return {"action": action, "reason": reason}


# ===========================================================================
# Class: TestPairProcessorHappyPath
# ===========================================================================


class TestPairProcessorHappyPath:
    """Tests for normal single pair processing flow."""

    @pytest.mark.asyncio
    async def test_no_position_processes_entry_signal(self, db_session):
        """Bot with no position processes base order entry."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(
                return_value=_make_engine_result("buy", "Base order triggered")
            )
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result["action"] == "buy"
        mock_engine_inst.process_signal.assert_called_once()

    @pytest.mark.asyncio
    async def test_with_existing_position_processes_dca_and_exit(self, db_session):
        """Bot with existing position processes DCA/exit signals."""
        monitor = _make_monitor()
        bot = _make_bot()
        pos = _make_position(strategy_config_snapshot={"max_safety_orders": 5, "timeframe": "FIVE_MINUTE"})
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[pos],
        ), patch(
            "app.trading_engine.position_manager.all_positions_exhausted_safety_orders",
            return_value=False,
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(
                return_value=_make_engine_result("sell", "Take profit hit")
            )
            MockEngine.return_value = mock_engine_inst

            db_session.commit = AsyncMock()

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result["action"] == "sell"

    @pytest.mark.asyncio
    async def test_pre_analyzed_signal_skips_strategy_analysis(self, db_session):
        """When pre_analyzed_signal is provided, strategy.analyze_signal is NOT called."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy()

        pre_signal = {"signal_type": "buy", "confidence": 90, "reasoning": "AI says buy"}

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(
                return_value=_make_engine_result("buy", "Entry triggered")
            )
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            result = await process_bot_pair(
                monitor, db_session, bot, "ETH-BTC",
                pre_analyzed_signal=pre_signal,
                pair_data={"current_price": 0.051, "candles": [], "candles_by_timeframe": {}},
            )

        # Strategy's analyze_signal should NOT have been called
        strategy.analyze_signal.assert_not_called()
        assert result["action"] == "buy"


# ===========================================================================
# Class: TestPairProcessorPairData
# ===========================================================================


class TestPairProcessorPairData:
    """Tests for market data handling (candle fetching, pair_data usage)."""

    @pytest.mark.asyncio
    async def test_uses_provided_pair_data(self, db_session):
        """When pair_data is provided, no candle fetching occurs."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy()

        pair_data = {
            "current_price": 0.060,
            "candles": [{"close": 0.060}],
            "candles_by_timeframe": {"FIVE_MINUTE": [{"close": 0.060}]},
        }

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(
                monitor, db_session, bot, "ETH-BTC",
                pair_data=pair_data,
            )

        # Should not fetch candles since pair_data was provided
        monitor.get_candles_cached.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetches_candles_when_no_pair_data(self, db_session):
        """When no pair_data, candles are fetched from exchange."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        monitor.get_candles_cached.assert_called()

    @pytest.mark.asyncio
    async def test_skips_live_spread_fetch_for_plain_candle_strategies(self, db_session):
        """Candle-only strategies should not pay for a live ticker spread lookup."""
        monitor = _make_monitor()
        monitor.exchange.get_ticker = AsyncMock(side_effect=AssertionError("ticker not needed"))
        bot = _make_bot(strategy_type="macd_dca")
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        monitor.exchange.get_ticker.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_uses_cycle_preloaded_market_data(self, db_session):
        """When the monitor has a cycle snapshot, pair processing reuses it."""
        monitor = _make_monitor()
        monitor._cycle_market_data_cache = {
            "ETH-BTC": {
                "current_price": 0.072,
                "candles": [{"close": 0.072}],
                "candles_by_timeframe": {"FIVE_MINUTE": [{"close": 0.072}]},
            }
        }
        bot = _make_bot()
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        monitor.get_candles_cached.assert_not_called()
        monitor.exchange.get_current_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_candles_returns_error(self, db_session):
        """When no candles available, returns error."""
        monitor = _make_monitor()
        monitor.get_candles_cached = AsyncMock(return_value=[])

        bot = _make_bot()
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ):
            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert "error" in result
        assert "No candles" in result["error"]


# ===========================================================================
# Class: TestPairProcessorStrategyConfig
# ===========================================================================


class TestPairProcessorStrategyConfig:
    """Tests for strategy config handling (frozen vs current, split budget)."""

    @pytest.mark.asyncio
    async def test_uses_frozen_config_from_position(self, db_session):
        """When position has strategy_config_snapshot, it's used instead of bot config."""
        monitor = _make_monitor()
        bot = _make_bot()
        frozen_config = {"max_safety_orders": 3, "timeframe": "ONE_HOUR", "max_simultaneous_same_pair": 1}
        pos = _make_position(strategy_config_snapshot=frozen_config)

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[pos],
        ), patch(
            "app.trading_engine.position_manager.all_positions_exhausted_safety_orders",
            return_value=False,
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=_make_strategy(),
        ) as mock_reg, patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # StrategyRegistry.get_strategy should be called with frozen config (+ user_id)
        call_args = mock_reg.call_args[0]
        passed_config = call_args[1]
        assert passed_config["max_safety_orders"] == 3

    @pytest.mark.asyncio
    async def test_splits_budget_across_deals(self, db_session):
        """When split_budget_across_pairs is True, percentage params are divided."""
        monitor = _make_monitor()
        bot = _make_bot(
            split_budget_across_pairs=True,
            strategy_config={
                "max_concurrent_deals": 2,
                "max_safety_orders": 5,
                "timeframe": "FIVE_MINUTE",
                "base_order_percentage": 10.0,
                "safety_order_percentage": 5.0,
                "max_btc_usage_percentage": 20.0,
                "max_simultaneous_same_pair": 1,
            },
        )

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],  # No position -> uses current bot config
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=_make_strategy(),
        ) as mock_reg, patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # The config passed to StrategyRegistry should have split percentages
        call_args = mock_reg.call_args[0]
        passed_config = call_args[1]
        assert passed_config["base_order_percentage"] == pytest.approx(5.0)
        assert passed_config["safety_order_percentage"] == pytest.approx(2.5)
        assert passed_config["max_btc_usage_percentage"] == pytest.approx(10.0)

    @pytest.mark.asyncio
    async def test_unknown_strategy_returns_error(self, db_session):
        """When strategy_type is unknown, returns error dict."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_type="nonexistent_strategy")

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            side_effect=ValueError("Unknown strategy: nonexistent_strategy"),
        ):
            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert "error" in result


# ===========================================================================
# Class: TestPairProcessorCommitBehavior
# ===========================================================================


class TestPairProcessorCommitBehavior:
    """Tests for commit parameter behavior."""

    @pytest.mark.asyncio
    async def test_commit_true_commits_session(self, db_session):
        """Default commit=True commits the DB session."""
        monitor = _make_monitor()
        bot = _make_bot()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=_make_strategy(),
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC", commit=True)

        db_session.commit.assert_called()

    @pytest.mark.asyncio
    async def test_commit_false_does_not_commit(self, db_session):
        """commit=False skips the final DB commit (for batch mode)."""
        monitor = _make_monitor()
        bot = _make_bot()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=_make_strategy(),
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(
                monitor, db_session, bot, "ETH-BTC",
                pre_analyzed_signal={"signal_type": "hold"},
                pair_data={"current_price": 0.05, "candles": [{"close": 0.05}], "candles_by_timeframe": {}},
                commit=False,
            )

        db_session.commit.assert_not_called()

    @pytest.mark.asyncio
    async def test_existing_position_commits_once_not_twice(self, db_session):
        """Position with previous_indicators should only trigger ONE commit (final).

        Previously, pair_processor committed mid-processing to persist
        previous_indicators, then again at the end. The mid-processing
        commit is unnecessary (final commit handles it) and causes
        SQLite write lock contention under concurrent bot tasks.
        """
        monitor = _make_monitor()
        bot = _make_bot()
        pos = _make_position(
            strategy_config_snapshot={"max_safety_orders": 5, "timeframe": "FIVE_MINUTE"}
        )
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[pos],
        ), patch(
            "app.trading_engine.position_manager.all_positions_exhausted_safety_orders",
            return_value=False,
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(
                return_value=_make_engine_result()
            )
            MockEngine.return_value = mock_engine_inst

            db_session.commit = AsyncMock()

            await process_bot_pair(
                monitor, db_session, bot, "ETH-BTC", commit=True
            )

        # Exactly one commit: the final one. No mid-processing commit.
        assert db_session.commit.call_count == 1


# ===========================================================================
# Class: TestPairProcessorIndicatorCache
# ===========================================================================


class TestPairProcessorIndicatorCache:
    """Tests for previous_indicators_cache update logic."""

    @pytest.mark.asyncio
    async def test_updates_indicator_cache(self, db_session):
        """When signal_data contains indicators, cache is updated."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy({
            "signal_type": "hold",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "indicators": {"rsi": 55.0, "macd_histogram": 0.002},
        })

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # Check that the cache was updated
        cache_key = (bot.account_id, bot.id, "ETH-BTC")
        assert cache_key in monitor._previous_indicators_cache
        assert monitor._previous_indicators_cache[cache_key]["rsi"] == 55.0

    @pytest.mark.asyncio
    async def test_previous_indicator_cache_does_not_read_another_account_scope(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot()
        bot.account_id = 20
        monitor._previous_indicators_cache[(10, bot.id, "ETH-BTC")] = {"rsi": 5.0}
        strategy = _make_strategy({
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "indicators": {"rsi": 55.0},
        })

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch("app.monitor.pair_processor.StrategyTradingEngine") as engine_class:
            engine_class.return_value.process_signal = AsyncMock(return_value=_make_engine_result())
            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert strategy.analyze_signal.await_args.kwargs["previous_indicators_cache"] is None
        assert monitor._previous_indicators_cache[(10, bot.id, "ETH-BTC")] == {"rsi": 5.0}
        assert monitor._previous_indicators_cache[(20, bot.id, "ETH-BTC")] == {"rsi": 55.0}


class TestRestDecisionComparisonObservation:
    @pytest.mark.asyncio
    async def test_observation_is_submitted_before_execution_without_changing_result(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot(
            strategy_type="indicator_based",
            strategy_config={
                "base_order_conditions": [
                    {"type": "rsi", "timeframe": "TEN_MINUTE", "operator": "less_than", "value": 30},
                ],
            },
        )
        interval = 600
        lookback = 149
        end = (int(utcnow().timestamp()) // interval) * interval
        candles = [
            {
                "start": end - ((lookback - index) * interval),
                "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 2,
            }
            for index in range(lookback)
        ]
        monitor.get_candles_cached = AsyncMock(return_value=candles)
        monitor._previous_indicators_cache[(bot.account_id, bot.id, "ETH-BTC")] = {}
        events = []
        recorder = MagicMock()
        recorder.submit.side_effect = lambda observation: events.append(("observe", observation)) or True
        monitor._rest_decision_recorder = recorder
        strategy = _make_strategy({
            "signal_type": "indicator_based_check",
            "base_order_signal": True,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "indicators": {"rsi_14": 20.0},
        })

        async def analyze(*args, **kwargs):
            events.append(("analyze", None))
            return strategy.analyze_signal.return_value

        strategy.analyze_signal.side_effect = analyze
        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch("app.monitor.pair_processor.StrategyTradingEngine") as engine_class:
            async def execute(*args, **kwargs):
                events.append(("execute", None))
                return _make_engine_result()

            engine_class.return_value.process_signal = AsyncMock(side_effect=execute)
            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result == _make_engine_result()
        assert [event[0] for event in events] == ["analyze", "observe", "execute"]
        observation = recorder.submit.call_args.args[0]
        assert observation.route.account_id == bot.account_id
        assert observation.route.category_user_id == bot.user_id
        assert observation.source == "rest"
        assert observation.input_fingerprint == candle_input_fingerprint(
            "ETH-BTC",
            {"TEN_MINUTE": candles},
            {"TEN_MINUTE": lookback},
            as_of_end=end,
            current_price=100.5,
        )
        assert observation.route.timeframe == "TEN_MINUTE"
        assert observation.prior_fingerprint == decision_state_fingerprint("prior", None)

    @pytest.mark.asyncio
    async def test_observer_failure_cannot_change_authoritative_trade_result(self, db_session):
        monitor = _make_monitor()
        monitor._rest_decision_recorder = MagicMock()
        monitor._rest_decision_recorder.submit.side_effect = RuntimeError("queue unavailable")
        bot = _make_bot()
        strategy = _make_strategy()
        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch("app.monitor.pair_processor.StrategyTradingEngine") as engine_class:
            engine_class.return_value.process_signal = AsyncMock(return_value=_make_engine_result())
            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result == _make_engine_result()
        engine_class.return_value.process_signal.assert_awaited_once()


# ===========================================================================
# Class: TestPairProcessorSyntheticPctThreshold
# ===========================================================================


class TestPairProcessorSyntheticPctThreshold:
    """Tests for max_synthetic_pct gap-fill threshold."""

    @pytest.mark.asyncio
    async def test_skips_pair_when_gap_fill_too_high(self, db_session):
        """When gap_fill_pct exceeds max_synthetic_pct, pair is skipped."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_deals": 2,
            "max_safety_orders": 5,
            "timeframe": "FIVE_MINUTE",
            "max_synthetic_pct": 30.0,
            "max_simultaneous_same_pair": 1,
        })
        strategy = _make_strategy({
            "signal_type": "hold",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "indicators": {"gap_fill_pct": 50.0},  # 50% > 30% threshold
        })

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ):
            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result["action"] == "none"
        assert "Synthetic candle" in result["reason"]

    @pytest.mark.asyncio
    async def test_processes_pair_when_gap_fill_below_threshold(self, db_session):
        """When gap_fill_pct is below max_synthetic_pct, pair is processed normally."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_deals": 2,
            "max_safety_orders": 5,
            "timeframe": "FIVE_MINUTE",
            "max_synthetic_pct": 50.0,
            "max_simultaneous_same_pair": 1,
        })
        strategy = _make_strategy({
            "signal_type": "hold",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "indicators": {"gap_fill_pct": 20.0},  # 20% < 50% threshold
        })

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(
                return_value=_make_engine_result("none", "No signal")
            )
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result["action"] == "none"
        assert "Synthetic candle" not in result.get("reason", "")


# ===========================================================================
# Class: TestPairProcessorSimultaneousDeals
# ===========================================================================


class TestPairProcessorSimultaneousDeals:
    def test_rest_entry_authorization_uses_exact_account_and_supported_exchange(self):
        monitor = _make_monitor()
        monitor.exchange.supports_stable_order_identity = True
        monitor._final_entry_authorizer = FinalEntryAuthorizer(AsyncMock())
        bot = _make_bot(account_id=10, user_id=7)

        session = _rest_entry_authorization(
            monitor,
            bot,
            "ETH-BTC",
            {"FIVE_MINUTE": [{"start": 1_784_067_000}]},
        )

        assert session.matches_scope(10, bot.id, 7, "ETH-BTC") is True
        assert session.request.decision_token == session.stable_order_identity

        monitor.exchange.supports_stable_order_identity = False
        assert _rest_entry_authorization(
            monitor,
            bot,
            "ETH-BTC",
            {},
        ) is None

        monitor.exchange.supports_stable_order_identity = True
        monitor._final_entry_authorizer = None
        with pytest.raises(RuntimeError, match="process-owned entry authorizer"):
            _rest_entry_authorization(
                monitor,
                bot,
                "ETH-BTC",
                {"FIVE_MINUTE": [{"start": 1_784_067_000}]},
            )

    def test_rest_entry_authorization_uses_latest_closed_candle(self):
        monitor = _make_monitor()
        monitor.exchange.supports_stable_order_identity = True
        monitor._final_entry_authorizer = FinalEntryAuthorizer(AsyncMock())
        bot = _make_bot(account_id=10, user_id=7)

        with patch("app.monitor.pair_processor.utcnow") as now:
            now.return_value.timestamp.return_value = 1_784_067_090
            session = _rest_entry_authorization(
                monitor,
                bot,
                "ETH-BTC",
                {
                    "ONE_MINUTE": [
                        {"start": 1_784_067_000},
                        {"start": 1_784_067_060},
                    ],
                },
            )

        assert session.request.decision.candle_start == 1_784_067_000

    @pytest.mark.asyncio
    async def test_rest_new_entry_forwards_shared_final_authorization(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy()
        entry_authorization = MagicMock()

        with (
            patch(
                "app.monitor.pair_processor._rest_entry_authorization",
                return_value=entry_authorization,
            ),
            patch("app.monitor.pair_processor.StrategyTradingEngine") as engine_class,
        ):
            engine_class.return_value.process_signal = AsyncMock(return_value=_make_engine_result())
            await _execute_trades(
                monitor,
                db_session,
                bot,
                "ETH-BTC",
                strategy,
                [],
                0.05,
                {"FIVE_MINUTE": [{"start": 1_784_067_000}]},
                {"base_order_signal": True},
                [],
                bot.strategy_config,
            )

        assert engine_class.return_value.process_signal.await_args.kwargs[
            "entry_authorization"
        ] is entry_authorization

    """Tests for simultaneous same-pair deal opening."""

    @pytest.mark.asyncio
    async def test_opens_simultaneous_deal_when_sos_exhausted(self, db_session):
        """When all existing positions exhausted SOs, new simultaneous deal is evaluated."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_deals": 2,
            "max_safety_orders": 2,
            "timeframe": "FIVE_MINUTE",
            "max_simultaneous_same_pair": 3,
        })
        pos = _make_position(strategy_config_snapshot={
            "max_safety_orders": 2, "timeframe": "FIVE_MINUTE", "max_simultaneous_same_pair": 3
        })
        strategy = _make_strategy({
            "signal_type": "hold",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
        })

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[pos],
        ), patch(
            "app.trading_engine.position_manager.all_positions_exhausted_safety_orders",
            return_value=True,
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            engine_instances = []

            def make_engine(*args, **kwargs):
                inst = MagicMock()
                inst.process_signal = AsyncMock(return_value=_make_engine_result())
                engine_instances.append(inst)
                return inst

            MockEngine.side_effect = make_engine

            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # Should create 2 engines: one for existing position, one for new simultaneous deal
        assert len(engine_instances) == 2

    @pytest.mark.asyncio
    async def test_stream_owner_blocks_rest_new_entry_but_keeps_existing_position_management(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_deals": 2,
            "max_safety_orders": 2,
            "timeframe": "FIVE_MINUTE",
            "max_simultaneous_same_pair": 3,
        })
        position = _make_position(strategy_config_snapshot=bot.strategy_config.copy())
        position.strategy_config_snapshot["ownership_marker"] = "frozen-position"
        bot.strategy_config["ownership_marker"] = "current-entry"
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[position],
        ), patch(
            "app.trading_engine.position_manager.all_positions_exhausted_safety_orders",
            return_value=True,
        ), patch(
            "app.monitor.pair_processor.rest_owns_new_entries",
            return_value=False,
        ) as ownership_fence, patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as engine_class:
            engine_class.return_value.process_signal = AsyncMock(return_value=_make_engine_result())

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert engine_class.call_count == 1
        ownership_fence.assert_called_once()
        assert ownership_fence.call_args.args[:3] == (bot.account_id, bot.id, bot.user_id)
        assert ownership_fence.call_args.kwargs["strategy_config"] == bot.strategy_config
        engine_class.return_value.process_signal.assert_awaited_once()
        assert engine_class.return_value.process_signal.await_args.kwargs["position_override"] is position

    @pytest.mark.asyncio
    async def test_stream_owner_blocks_rest_new_entry_when_pair_has_no_position(self, db_session):
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.rest_owns_new_entries",
            return_value=False,
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as engine_class:
            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result == {"action": "none", "reason": "REST new-entry ownership disabled"}
        engine_class.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_simultaneous_deal_when_sos_not_exhausted(self, db_session):
        """When SOs not exhausted, no simultaneous deal is opened."""
        monitor = _make_monitor()
        bot = _make_bot(strategy_config={
            "max_concurrent_deals": 2,
            "max_safety_orders": 5,
            "timeframe": "FIVE_MINUTE",
            "max_simultaneous_same_pair": 3,
        })
        pos = _make_position(strategy_config_snapshot={
            "max_safety_orders": 5, "timeframe": "FIVE_MINUTE", "max_simultaneous_same_pair": 3
        })
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[pos],
        ), patch(
            "app.trading_engine.position_manager.all_positions_exhausted_safety_orders",
            return_value=False,  # Not exhausted
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_inst = MagicMock()
            mock_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_inst

            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # Only 1 engine: for the existing position. No simultaneous deal.
        assert MockEngine.call_count == 1


# ===========================================================================
# Class: TestPairProcessorErrorHandling
# ===========================================================================


class TestPairProcessorErrorHandling:
    """Tests for exception handling in process_bot_pair."""

    @pytest.mark.asyncio
    async def test_exception_returns_error_dict(self, db_session):
        """Top-level exceptions are caught and returned as error dict."""
        monitor = _make_monitor()
        bot = _make_bot()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            side_effect=RuntimeError("DB connection lost"),
        ):
            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert "error" in result
        assert "DB connection lost" in result["error"]

    @pytest.mark.asyncio
    async def test_null_signal_returns_no_signal(self, db_session):
        """When strategy returns None signal, result is 'no signal'."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = MagicMock()
        strategy.analyze_signal = AsyncMock(return_value=None)

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ):
            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            result = await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        assert result["action"] == "none"
        assert "No signal" in result["reason"]


# ===========================================================================
# Class: TestPairProcessorAILogging
# ===========================================================================


class TestPairProcessorAILogging:
    """Tests for AI decision logging in pair processing."""

    @pytest.mark.asyncio
    async def test_logs_ai_decision_with_reasoning(self, db_session):
        """AI decisions with reasoning are logged to database."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy({
            "signal_type": "buy",
            "confidence": 85,
            "reasoning": "Strong bullish divergence",
            "base_order_signal": True,
            "safety_order_signal": False,
            "take_profit_signal": False,
        })

        mock_pos_result = MagicMock()
        mock_pos_result.scalars.return_value.all.return_value = []

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=mock_pos_result)
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        monitor.log_ai_decision.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_ai_log_for_technical_only(self, db_session):
        """Technical-only check (reasoning == 'Technical-only check (no AI)') skips AI log."""
        monitor = _make_monitor()
        bot = _make_bot()
        strategy = _make_strategy({
            "signal_type": "hold",
            "reasoning": "Technical-only check (no AI)",
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
        })

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            return_value=strategy,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        monitor.log_ai_decision.assert_not_called()


# ===========================================================================
# Class: TestBudgetSplitPercentageAdjustment
# ===========================================================================


class TestBudgetSplitPercentageAdjustment:
    """Tests for the budget split percentage adjustment logic in pair_processor.

    When split_budget_across_pairs is True, pair_processor adjusts percentage-based
    parameters. With auto_calculate_order_sizes enabled, these adjustments must be
    skipped to avoid double-counting the budget split.
    """

    @pytest.mark.asyncio
    async def test_auto_calculate_skips_percentage_adjustment(self, db_session):
        """When auto_calculate is on, safety_order_percentage must NOT be divided.

        This was the root cause of RSI Runner 3x base order bug: pair_processor
        divided safety_order_percentage by max_concurrent_deals (100/10=10), which
        corrupted the multiplier in calculate_base_order_size() from 4.0 to 1.3.
        """
        monitor = _make_monitor()
        bot = _make_bot(
            split_budget_across_pairs=True,
            strategy_config={
                "max_concurrent_deals": 10,
                "max_safety_orders": 2,
                "safety_order_type": "percentage_of_base",
                "safety_order_percentage": 100,
                "safety_order_volume_scale": 2,
                "auto_calculate_order_sizes": True,
                "base_order_type": "fixed",
                "base_order_percentage": 30,
                "timeframe": "FIVE_MINUTE",
            },
        )

        captured_config = {}

        def capture_strategy_config(strategy_type, config):
            captured_config.update(config)
            return _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            side_effect=capture_strategy_config,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # With auto_calculate, percentages must NOT be divided
        assert captured_config["safety_order_percentage"] == 100, \
            "safety_order_percentage should NOT be divided when auto_calculate is on"
        assert captured_config["base_order_percentage"] == 30, \
            "base_order_percentage should NOT be divided when auto_calculate is on"

    @pytest.mark.asyncio
    async def test_manual_sizing_applies_percentage_adjustment(self, db_session):
        """When auto_calculate is off, percentage params ARE divided by max_concurrent_deals."""
        monitor = _make_monitor()
        bot = _make_bot(
            split_budget_across_pairs=True,
            strategy_config={
                "max_concurrent_deals": 10,
                "max_safety_orders": 2,
                "safety_order_type": "percentage_of_base",
                "safety_order_percentage": 100,
                "safety_order_volume_scale": 2,
                "auto_calculate_order_sizes": False,
                "base_order_type": "percentage",
                "base_order_percentage": 30,
                "timeframe": "FIVE_MINUTE",
            },
        )

        captured_config = {}

        def capture_strategy_config(strategy_type, config):
            captured_config.update(config)
            return _make_strategy()

        with patch(
            "app.trading_engine.position_manager.get_active_positions_for_pair",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "app.monitor.pair_processor.StrategyRegistry.get_strategy",
            side_effect=capture_strategy_config,
        ), patch(
            "app.monitor.pair_processor.StrategyTradingEngine",
        ) as MockEngine:
            mock_engine_inst = MagicMock()
            mock_engine_inst.process_signal = AsyncMock(return_value=_make_engine_result())
            MockEngine.return_value = mock_engine_inst

            db_session.execute = AsyncMock(return_value=MagicMock(
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[])))
            ))
            db_session.commit = AsyncMock()

            await process_bot_pair(monitor, db_session, bot, "ETH-BTC")

        # Without auto_calculate, percentages ARE divided
        assert captured_config["safety_order_percentage"] == 10.0, \
            "safety_order_percentage should be divided by 10 when auto_calculate is off"
        assert captured_config["base_order_percentage"] == 3.0, \
            "base_order_percentage should be divided by 10 when auto_calculate is off"


# ===========================================================================
# Class: TestLogIndicatorEvaluationsFiltering
# ===========================================================================


class TestLogIndicatorEvaluationsFiltering:
    """Tests for _log_indicator_evaluations skip-logging optimization.

    When no signal fires and no position exists, indicator logs are pure noise
    that overwhelm SQLite with write lock contention. The function should skip
    logging in that case.
    """

    @pytest.mark.asyncio
    async def test_skips_logging_no_signal_no_position(self, db_session):
        """No signal + no position = skip logging (the common 88% case)."""
        bot = _make_bot()
        signal_data = {
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "condition_details": {
                "base_order": [{"indicator": "rsi", "met": False}],
            },
        }

        with patch(
            "app.monitor.pair_processor.log_indicator_evaluation",
            new_callable=AsyncMock,
        ) as mock_log:
            await _log_indicator_evaluations(
                db=db_session, bot=bot, product_id="ETH-USD",
                signal_data=signal_data, current_price=3000.0,
                existing_position=None, indicators={"rsi": 45.0},
            )

        mock_log.assert_not_called()

    @pytest.mark.asyncio
    async def test_logs_when_base_order_signal_fires(self, db_session):
        """Base order signal = always log, even without position."""
        bot = _make_bot()
        signal_data = {
            "base_order_signal": True,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "condition_details": {
                "base_order": [{"indicator": "rsi", "met": True}],
            },
        }

        with patch(
            "app.monitor.pair_processor.log_indicator_evaluation",
            new_callable=AsyncMock,
        ) as mock_log:
            await _log_indicator_evaluations(
                db=db_session, bot=bot, product_id="ETH-USD",
                signal_data=signal_data, current_price=3000.0,
                existing_position=None, indicators={"rsi": 28.0},
            )

        mock_log.assert_called_once()

    @pytest.mark.asyncio
    async def test_logs_when_position_exists_no_signal(self, db_session):
        """Open position + no signal = still log (DCA/TP eval matters)."""
        bot = _make_bot()
        pos = _make_position()
        signal_data = {
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            "condition_details": {
                "safety_order": [{"indicator": "rsi", "met": False}],
                "take_profit": [{"indicator": "price_above_avg", "met": False}],
            },
        }

        with patch(
            "app.monitor.pair_processor.log_indicator_evaluation",
            new_callable=AsyncMock,
        ) as mock_log:
            await _log_indicator_evaluations(
                db=db_session, bot=bot, product_id="ETH-USD",
                signal_data=signal_data, current_price=3000.0,
                existing_position=pos, indicators={"rsi": 55.0},
            )

        assert mock_log.call_count >= 1

    @pytest.mark.asyncio
    async def test_logs_when_safety_order_signal_fires(self, db_session):
        """Safety order signal + position = always log."""
        bot = _make_bot()
        pos = _make_position()
        signal_data = {
            "base_order_signal": False,
            "safety_order_signal": True,
            "take_profit_signal": False,
            "condition_details": {
                "safety_order": [{"indicator": "rsi", "met": True}],
            },
        }

        with patch(
            "app.monitor.pair_processor.log_indicator_evaluation",
            new_callable=AsyncMock,
        ) as mock_log:
            await _log_indicator_evaluations(
                db=db_session, bot=bot, product_id="ETH-USD",
                signal_data=signal_data, current_price=3000.0,
                existing_position=pos, indicators={"rsi": 22.0},
            )

        mock_log.assert_called_once()

    @pytest.mark.asyncio
    async def test_skips_when_no_condition_details(self, db_session):
        """No condition_details at all = early return (pre-existing behavior)."""
        bot = _make_bot()
        signal_data = {
            "base_order_signal": False,
            "safety_order_signal": False,
            "take_profit_signal": False,
            # No condition_details key
        }

        with patch(
            "app.monitor.pair_processor.log_indicator_evaluation",
            new_callable=AsyncMock,
        ) as mock_log:
            await _log_indicator_evaluations(
                db=db_session, bot=bot, product_id="ETH-USD",
                signal_data=signal_data, current_price=3000.0,
                existing_position=None, indicators={},
            )

        mock_log.assert_not_called()
