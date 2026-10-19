"""
Tests for backend/app/trading_engine/signal_processor/sell_decision.py

Covers:
- _resolve_take_profit_mode: explicit mode, trailing fallback, minimum fallback, default fixed
- _verify_mark_profit_allows_sell: limit blocked when mark profit < floor, market passes
  through, short position mark profit, ticker failure fails closed
- _decide_and_execute_sell: limit close already pending (dedup), dust close path,
  slippage guard blocks sell
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.trading_engine.signal_processor.sell_decision import (
    _decide_and_execute_sell,
    _is_protective_exit,
    _resolve_take_profit_mode,
    _verify_mark_profit_allows_sell,
)
from app.trading_engine.trade_context import TradeContext


# ---------------------------------------------------------------------------
# Helpers (match patterns from test_signal_processor.py)
# ---------------------------------------------------------------------------


def _make_bot(**overrides):
    bot = MagicMock()
    bot.id = overrides.get("id", 1)
    bot.user_id = overrides.get("user_id", 10)
    bot.is_active = overrides.get("is_active", True)
    bot.strategy_type = overrides.get("strategy_type", "macd_dca")
    bot.strategy_config = overrides.get("strategy_config", {"max_concurrent_deals": 1})
    bot.budget_percentage = overrides.get("budget_percentage", 0.0)
    bot.split_budget_across_pairs = overrides.get("split_budget_across_pairs", False)
    bot.enable_soft_ceiling = overrides.get("enable_soft_ceiling", False)
    bot.reserved_btc_balance = overrides.get("reserved_btc_balance", 0.0)
    bot.reserved_usd_balance = overrides.get("reserved_usd_balance", 0.0)
    bot.last_signal_check = overrides.get("last_signal_check", None)
    bot.market_type = overrides.get("market_type", "spot")
    return bot


def _make_position(**overrides):
    pos = MagicMock()
    pos.id = overrides.get("id", 100)
    pos.user_id = overrides.get("user_id", 10)
    pos.product_id = overrides.get("product_id", "ETH-USD")
    pos.bot_id = overrides.get("bot_id", 1)
    pos.status = overrides.get("status", "open")
    pos.direction = overrides.get("direction", "long")
    pos.total_quote_spent = overrides.get("total_quote_spent", 1000.0)
    pos.total_base_acquired = overrides.get("total_base_acquired", 0.5)
    pos.average_buy_price = overrides.get("average_buy_price", 2000.0)
    pos.strategy_config_snapshot = overrides.get("strategy_config_snapshot", {})
    pos.closing_via_limit = overrides.get("closing_via_limit", False)
    pos.limit_close_order_id = overrides.get("limit_close_order_id", None)
    pos.max_quote_allowed = overrides.get("max_quote_allowed", None)
    pos.short_total_sold_base = overrides.get("short_total_sold_base", None)
    pos.short_total_sold_quote = overrides.get("short_total_sold_quote", None)
    pos.short_average_sell_price = overrides.get("short_average_sell_price", None)
    pos.entry_fees_quote = overrides.get("entry_fees_quote", 0.0)
    pos.product_type = overrides.get("product_type", "spot")
    pos.execution_override = overrides.get("execution_override", None)
    return pos


def _make_exchange(**overrides):
    exchange = AsyncMock()
    exchange.get_btc_usd_price = AsyncMock(return_value=50000.0)
    exchange.get_ticker = AsyncMock(return_value={
        "best_bid": "2999.0",
        "best_ask": "3001.0",
    })
    exchange.get_balance = AsyncMock(return_value={
        "available": "5000.00",
        "currency": "USD",
    })
    exchange.get_product = AsyncMock(return_value={
        "quote_min_size": "1.00",
        "base_min_size": "0.00000001",
        "quote_currency_id": "USD",
    })
    exchange.calculate_aggregate_usd_value = AsyncMock(return_value=10000.0)
    exchange.calculate_aggregate_btc_value = AsyncMock(return_value=1.0)
    exchange.calculate_market_budget = AsyncMock(return_value=10000.0)
    for k, v in overrides.items():
        setattr(exchange, k, v)
    return exchange


def _make_trading_client(**overrides):
    tc = AsyncMock()
    tc.get_quote_balance = AsyncMock(return_value=5000.0)
    tc.buy = AsyncMock(return_value={
        "success_response": {"order_id": "order-abc-123"},
        "error_response": {},
    })
    tc.invalidate_balance_cache = AsyncMock()
    for k, v in overrides.items():
        setattr(tc, k, v)
    return tc


def _make_strategy(**overrides):
    strategy = AsyncMock()
    strategy.config = overrides.get("config", {"max_concurrent_deals": 1})
    strategy.analyze_signal = AsyncMock(return_value={
        "signal_type": "buy",
        "confidence": 80,
        "direction": "long",
        "_already_logged": True,
    })
    strategy.should_buy = AsyncMock(return_value=(True, 100.0, "Signal strong"))
    strategy.should_sell = AsyncMock(return_value=(False, "Not at target"))
    strategy.should_sell_failsafe = AsyncMock(return_value=(False, "Not triggered"))
    for k, v in overrides.items():
        setattr(strategy, k, v)
    return strategy


def _make_db():
    """Create a mock DB session."""
    db = AsyncMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    scalars_mock = MagicMock()
    scalars_mock.all.return_value = []
    scalars_mock.first.return_value = None
    result_mock = MagicMock()
    result_mock.scalars.return_value = scalars_mock
    result_mock.first.return_value = None  # no resting limit ladder
    db.execute = AsyncMock(return_value=result_mock)
    return db


def _make_candles(count=30, base_price=3000.0):
    """Generate minimal candle data for tests."""
    return [
        {
            "open": base_price + i,
            "high": base_price + i + 10,
            "low": base_price + i - 10,
            "close": base_price + i + 5,
            "volume": 100.0,
        }
        for i in range(count)
    ]


def _make_ctx(**overrides):
    """Build a TradeContext with sensible defaults."""
    return TradeContext(
        db=overrides.get("db", _make_db()),
        exchange=overrides.get("exchange", _make_exchange()),
        trading_client=overrides.get("trading_client", _make_trading_client()),
        bot=overrides.get("bot", _make_bot()),
        product_id=overrides.get("product_id", "ETH-USD"),
        current_price=overrides.get("current_price", 3000.0),
        strategy=overrides.get("strategy", _make_strategy()),
    )


# ===========================================================================
# _resolve_take_profit_mode
# ===========================================================================


class TestResolveTakeProfitMode:
    """Tests for _resolve_take_profit_mode() — pure config resolver."""

    def test_explicit_mode_returned(self):
        """When take_profit_mode is explicitly set, it is returned as-is."""
        config = {"take_profit_mode": "trailing"}
        assert _resolve_take_profit_mode(config) == "trailing"

    def test_explicit_fixed_mode_returned(self):
        """Explicit 'fixed' mode is returned even when legacy flags are set."""
        config = {"take_profit_mode": "fixed", "trailing_take_profit": True}
        assert _resolve_take_profit_mode(config) == "fixed"

    def test_trailing_fallback_when_flag_set(self):
        """When no explicit mode but trailing_take_profit is True, returns 'trailing'."""
        config = {"trailing_take_profit": True}
        assert _resolve_take_profit_mode(config) == "trailing"

    def test_minimum_fallback_when_min_profit_set(self):
        """When no explicit mode but min_profit_for_conditions is set, returns 'minimum'."""
        config = {"min_profit_for_conditions": 1.5}
        assert _resolve_take_profit_mode(config) == "minimum"

    def test_default_fixed_when_nothing_set(self):
        """When nothing is set, defaults to 'fixed'."""
        assert _resolve_take_profit_mode({}) == "fixed"

    def test_default_fixed_with_empty_config(self):
        """Empty config dict defaults to 'fixed'."""
        assert _resolve_take_profit_mode(dict()) == "fixed"

    def test_trailing_takes_precedence_over_minimum(self):
        """trailing_take_profit is checked before min_profit_for_conditions."""
        config = {"trailing_take_profit": True, "min_profit_for_conditions": 2.0}
        assert _resolve_take_profit_mode(config) == "trailing"

    def test_none_explicit_mode_falls_through(self):
        """Explicit None for take_profit_mode falls through to legacy inference."""
        config = {"take_profit_mode": None, "trailing_take_profit": True}
        assert _resolve_take_profit_mode(config) == "trailing"


# ===========================================================================
# _verify_mark_profit_allows_sell
# ===========================================================================


class TestVerifyMarkProfitAllowsSell:
    """Tests for _verify_mark_profit_allows_sell() — mark-price gate for limit TP."""

    @pytest.mark.asyncio
    async def test_market_order_passes_through(self):
        """Market order type skips the mark-profit gate entirely."""
        ctx = _make_ctx()
        pos = _make_position()
        config = {"take_profit_order_type": "market"}
        allowed, reason = await _verify_mark_profit_allows_sell(ctx, pos, config)
        assert allowed is True
        assert reason == ""

    @pytest.mark.asyncio
    async def test_limit_order_blocked_when_mark_profit_below_floor(self):
        """Limit order with mark profit below the fee-adjusted floor is blocked."""
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={
            "best_bid": "2000",
            "best_ask": "2002",
        }))
        ctx = _make_ctx(exchange=exchange, current_price=2001.0)
        pos = _make_position(
            direction="long",
            total_base_acquired=0.5,
            total_quote_spent=1000.0,
        )
        config = {"take_profit_order_type": "limit", "take_profit_percentage": 3.0}
        with patch(
            "app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor",
            return_value=5.0,
        ):
            allowed, reason = await _verify_mark_profit_allows_sell(ctx, pos, config)
        # mark 2001: 0.5*2001 - 1000 = 0.5 on 1000 basis = 0.05% < 5% floor → blocked
        assert allowed is False
        assert "0.05%" in reason or "0.0" in reason

    @pytest.mark.asyncio
    async def test_limit_order_allowed_when_mark_profit_above_floor(self):
        """Limit order with mark profit above the floor is allowed."""
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={
            "best_bid": "2999",
            "best_ask": "3001",
        }))
        ctx = _make_ctx(exchange=exchange, current_price=3000.0)
        pos = _make_position(
            direction="long",
            total_base_acquired=0.5,
            total_quote_spent=1000.0,
        )
        config = {"take_profit_order_type": "limit", "take_profit_percentage": 3.0}
        with patch(
            "app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor",
            return_value=3.0,
        ):
            allowed, reason = await _verify_mark_profit_allows_sell(ctx, pos, config)
        # mark 3000: 0.5*3000 - 1000 = 500 on 1000 basis = 50% >= 3% → allowed
        assert allowed is True
        assert reason == ""

    @pytest.mark.asyncio
    async def test_post_only_limit_treated_as_limit(self):
        """Post-only limit orders are also gated by mark-profit check."""
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={
            "best_bid": "2000",
            "best_ask": "2002",
        }))
        ctx = _make_ctx(exchange=exchange, current_price=2001.0)
        pos = _make_position(
            direction="long",
            total_base_acquired=0.5,
            total_quote_spent=1000.0,
        )
        config = {"take_profit_order_type": "post_only_limit", "take_profit_percentage": 3.0}
        with patch(
            "app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor",
            return_value=5.0,
        ):
            allowed, reason = await _verify_mark_profit_allows_sell(ctx, pos, config)
        assert allowed is False

    @pytest.mark.asyncio
    async def test_short_position_mark_profit_uses_short_formula(self):
        """Short position mark profit uses short_total_sold_quote as basis."""
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={
            "best_bid": "2799",
            "best_ask": "2801",
        }))
        ctx = _make_ctx(exchange=exchange, current_price=2800.0)
        pos = _make_position(
            direction="short",
            short_total_sold_base=0.5,
            short_total_sold_quote=1500.0,
            total_base_acquired=0.0,
            total_quote_spent=0.0,
        )
        config = {"take_profit_order_type": "limit", "take_profit_percentage": 3.0}
        with patch(
            "app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor",
            return_value=3.0,
        ):
            allowed, reason = await _verify_mark_profit_allows_sell(ctx, pos, config)
        # mark 2800: 1500 - 0.5*2800 = 100 on 1500 basis = 6.67% >= 3% → allowed
        assert allowed is True
        assert reason == ""

    @pytest.mark.asyncio
    async def test_ticker_failure_fails_closed(self):
        """When exchange.get_ticker raises, the sell is blocked (fail closed)."""
        exchange = _make_exchange(get_ticker=AsyncMock(side_effect=RuntimeError("API down")))
        ctx = _make_ctx(exchange=exchange)
        pos = _make_position(
            direction="long",
            total_base_acquired=0.5,
            total_quote_spent=1000.0,
        )
        config = {"take_profit_order_type": "limit", "take_profit_percentage": 3.0}
        allowed, reason = await _verify_mark_profit_allows_sell(ctx, pos, config)
        assert allowed is False
        assert "verification failed" in reason.lower() or "api down" in reason.lower()

    @pytest.mark.asyncio
    async def test_zero_best_bid_uses_current_price(self):
        """When ticker has zero best_bid/best_ask, mark_price falls back to current_price."""
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={
            "best_bid": "0",
            "best_ask": "0",
        }))
        ctx = _make_ctx(exchange=exchange, current_price=3000.0)
        pos = _make_position(
            direction="long",
            total_base_acquired=0.5,
            total_quote_spent=1000.0,
        )
        config = {"take_profit_order_type": "limit", "take_profit_percentage": 3.0}
        with patch(
            "app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor",
            return_value=3.0,
        ):
            allowed, _ = await _verify_mark_profit_allows_sell(ctx, pos, config)
        # mark falls back to current_price 3000: 0.5*3000 - 1000 = 500 → 50% >= 3%
        assert allowed is True


# ===========================================================================
# _decide_and_execute_sell
# ===========================================================================


class TestDecideAndExecuteSell:
    """Tests for _decide_and_execute_sell() — sell decision + execution flow."""

    @pytest.mark.asyncio
    async def test_hold_when_strategy_says_no_sell(self):
        """When strategy.should_sell returns False, result is hold."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(False, "Not at target"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position()

        with patch(
            "app.trading_engine.signal_processor.sell_decision._record_signal",
            new_callable=AsyncMock,
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "hold"
        assert "Not at target" in result["reason"]

    @pytest.mark.asyncio
    async def test_limit_close_already_pending_dedup(self):
        """Position with closing_via_limit=True is deduped — no new sell executed."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(True, "TP reached"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position(
            closing_via_limit=True,
            limit_close_order_id="limit-close-001",
        )

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(True, ""),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ) as mock_record,
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
            ) as mock_execute,
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "hold"
        assert "Limit close order already pending" in result["reason"]
        mock_execute.assert_not_awaited()
        mock_record.assert_awaited()

    @pytest.mark.asyncio
    async def test_slippage_guard_blocks_sell(self):
        """When slippage guard blocks, sell is not executed and result is hold."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(True, "TP reached"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position(
            strategy_config_snapshot={
                "take_profit_order_type": "market",
                "slippage_guard": True,
            },
        )

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(True, ""),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.check_sell_slippage",
                new_callable=AsyncMock,
                return_value=(False, "VWAP slippage 2.5% > max 0.5%"),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ) as mock_record,
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
            ) as mock_execute,
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "hold"
        assert "Slippage guard" in result["reason"]
        mock_execute.assert_not_awaited()
        mock_record.assert_awaited()

    @pytest.mark.asyncio
    async def test_dust_close_path(self):
        """When _execute_position_close returns None trade and position is closed,
        it's a dust close — result action is 'sell' with 'Dust close' in reason."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(True, "TP reached"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position(status="open")

        async def mock_execute_close(ctx, position, signal_data, is_stop_loss):
            """Simulate dust close: sets position.status to closed."""
            pos.status = "closed"
            return (None, 0.17, 1.67)

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(True, ""),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
                side_effect=mock_execute_close,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ),
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "sell"
        assert "Dust close" in result["reason"]
        assert result["profit_pct"] == 1.67

    @pytest.mark.asyncio
    async def test_mark_profit_block_returns_hold(self):
        """When _verify_mark_profit_allows_sell blocks, result is hold."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(True, "TP reached"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position()

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(False, "mark profit 1.0% < 3.0%"),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ) as mock_record,
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
            ) as mock_execute,
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "hold"
        assert "Sell blocked" in result["reason"]
        mock_execute.assert_not_awaited()
        mock_record.assert_awaited()

    @pytest.mark.asyncio
    async def test_stop_loss_uses_force_market(self):
        """Stop-loss sell reason passes is_stop_loss=True to _execute_position_close."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(True, "Stop loss hit"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position()
        mock_trade = MagicMock()
        mock_trade.id = 42

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(True, ""),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
                return_value=(mock_trade, 100.0, 10.0),
            ) as mock_execute,
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.save_ai_log",
                new_callable=AsyncMock,
            ),
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "sell"
        # is_stop_loss / protective should be True for "Stop loss hit"
        assert mock_execute.await_args.args[3] is True


# ===========================================================================
# Protective exit detection + gate bypass (pass D)
# ===========================================================================


class TestIsProtectiveExit:
    def test_stop_loss_strings(self):
        assert _is_protective_exit("Stop loss triggered at -8%") is True
        assert _is_protective_exit("Trailing stop loss triggered at 1.2") is True

    def test_trailing_tp_strings(self):
        assert _is_protective_exit("Trailing TP triggered (profit: 5.0%)") is True
        assert _is_protective_exit(
            "Trailing take profit triggered: $1.0 <= trigger $1.1"
        ) is True

    def test_normal_tp_not_protective(self):
        assert _is_protective_exit("Take profit target reached (net of fees): 3.0%") is False
        assert _is_protective_exit("TP reached") is False

    def test_exit_kind_override(self):
        assert _is_protective_exit("whatever", {"exit_kind": "stop_loss"}) is True
        assert _is_protective_exit("Stop loss hit", {"exit_kind": "take_profit"}) is False
        assert _is_protective_exit("tv sell", {"exit_kind": "webhook"}) is True


class TestProtectiveExitGates:
    @pytest.mark.asyncio
    async def test_stop_loss_skips_mark_profit_gate_when_underwater(self):
        """Limit-TP config + underwater stop must NOT hold on mark-profit gate."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(
            return_value=(True, "Stop loss triggered at -8.00%"),
        )
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position(
            strategy_config_snapshot={"take_profit_order_type": "limit", "take_profit_percentage": 3.0},
            total_quote_spent=1000.0,
            total_base_acquired=0.4,  # underwater at price 3000
        )
        mock_trade = MagicMock()
        mock_trade.id = 99

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(False, "mark profit negative"),
            ) as mock_mark,
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
                return_value=(mock_trade, -80.0, -8.0),
            ) as mock_execute,
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.save_ai_log",
                new_callable=AsyncMock,
            ),
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "sell"
        mock_mark.assert_not_awaited()
        assert mock_execute.await_args.args[3] is True  # force_market / protective

    @pytest.mark.asyncio
    async def test_trailing_tp_uses_force_market(self):
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(
            return_value=(True, "Trailing TP triggered (profit: 5.20%)"),
        )
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position()
        mock_trade = MagicMock()
        mock_trade.id = 7

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(True, ""),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
                return_value=(mock_trade, 50.0, 5.2),
            ) as mock_execute,
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.save_ai_log",
                new_callable=AsyncMock,
            ),
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "sell"
        assert mock_execute.await_args.args[3] is True

    @pytest.mark.asyncio
    async def test_protective_cancels_resting_limit_close(self):
        """closing_via_limit + stop-loss cancels then force-markets (not hold)."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(
            return_value=(True, "Stop loss triggered at -5.00%"),
        )
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position(
            closing_via_limit=True,
            limit_close_order_id="lim-close-1",
            strategy_config_snapshot={"take_profit_order_type": "limit"},
        )
        mock_trade = MagicMock()
        mock_trade.id = 3

        with (
            patch(
                "app.services.pending_order_cancel.cancel_pending_orders_on_exchange",
                new_callable=AsyncMock,
            ) as mock_cancel_pending,
            patch(
                "app.services.pending_order_cancel.cancel_position_limit_close",
                new_callable=AsyncMock,
            ) as mock_cancel_limit,
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
                return_value=(mock_trade, -50.0, -5.0),
            ) as mock_execute,
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.save_ai_log",
                new_callable=AsyncMock,
            ),
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "sell"
        mock_cancel_pending.assert_awaited()
        mock_cancel_limit.assert_awaited()
        assert mock_execute.await_args.args[3] is True

    @pytest.mark.asyncio
    async def test_non_protective_limit_close_still_deduped(self):
        """Normal TP with closing_via_limit still holds (no double limit)."""
        strategy = _make_strategy()
        strategy.should_sell = AsyncMock(return_value=(True, "Take profit target reached"))
        ctx = _make_ctx(strategy=strategy)
        pos = _make_position(
            closing_via_limit=True,
            limit_close_order_id="lim-1",
            strategy_config_snapshot={"take_profit_order_type": "market"},
        )

        with (
            patch(
                "app.trading_engine.signal_processor.sell_decision._verify_mark_profit_allows_sell",
                new_callable=AsyncMock,
                return_value=(True, ""),
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._execute_position_close",
                new_callable=AsyncMock,
            ) as mock_execute,
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ),
        ):
            result = await _decide_and_execute_sell(ctx, pos, {}, _make_candles(), None)

        assert result["action"] == "hold"
        assert "Limit close order already pending" in result["reason"]
        mock_execute.assert_not_awaited()
