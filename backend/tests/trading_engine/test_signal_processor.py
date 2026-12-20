"""
Tests for backend/app/trading_engine/signal_processor.py

Covers:
- _is_duplicate_failed_order: dedup logic for failed order logging
- _calculate_market_context_with_indicators: indicator calculation from candles
- process_signal: the main orchestrator (buy/sell/hold decisions)
"""

import pytest
from app.utils.timeutil import utcnow
from unittest.mock import AsyncMock, MagicMock, patch

from app.trading_engine.signal_processor import (
    _is_duplicate_failed_order,
    _calculate_market_context_with_indicators,
    process_signal,
)
from app.trading_engine.signal_processor.buy_decision import _decide_buy
from app.trading_engine.trade_context import TradeContext
pytestmark = pytest.mark.usefixtures("offline_public_api")


# ---------------------------------------------------------------------------
# Helpers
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

    def get_reserved_balance(aggregate_value=None):
        if bot.budget_percentage > 0 and aggregate_value is not None:
            return aggregate_value * (bot.budget_percentage / 100.0)
        return bot.reserved_usd_balance or bot.reserved_btc_balance

    bot.get_reserved_balance = MagicMock(side_effect=get_reserved_balance)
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
    pos.last_error_message = overrides.get("last_error_message", None)
    pos.last_error_timestamp = overrides.get("last_error_timestamp", None)
    return pos


def _make_exchange(**overrides):
    exchange = AsyncMock()
    # is_paper_trading is called SYNCHRONOUSLY in prod code; an AsyncMock here
    # returns an unawaited coroutine, which is truthy — silently flipping the
    # live path to paper (and warning about the never-awaited coroutine).
    exchange.is_paper_trading = MagicMock(return_value=False)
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
    """Create a mock DB session that supports SQLAlchemy-style query chains.

    process_signal does things like:
        result = await db.execute(query)
        open_positions = result.scalars().all()

    We need the mock chain to return sensible defaults.
    """
    db = AsyncMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    # Make db.execute() return a mock whose .scalars().all() returns []
    # and .scalars().first() returns None
    scalars_mock = MagicMock()
    scalars_mock.all.return_value = []
    scalars_mock.first.return_value = None

    result_mock = MagicMock()
    result_mock.scalars.return_value = scalars_mock
    result_mock.first.return_value = None  # no resting limit ladder

    db.execute = AsyncMock(return_value=result_mock)
    return db


@pytest.mark.asyncio
async def test_stopped_bot_dca_passes_product_rounding_limits_to_strategy():
    """Stopped-bot DCA derives drift tolerance from product precision, not a global fudge factor."""
    db = _make_db()
    exchange = _make_exchange()
    bot = _make_bot(is_active=False)
    strategy = _make_strategy()
    position = _make_position(product_id="GWEI-USD")
    ctx = TradeContext(
        db=db,
        exchange=exchange,
        trading_client=_make_trading_client(),
        bot=bot,
        product_id="GWEI-USD",
        current_price=0.108979,
        strategy=strategy,
    )

    with patch(
        "app.trading_engine.signal_processor.buy_decision.get_product_minimums",
        new_callable=AsyncMock,
        return_value={"base_increment": "1", "quote_increment": "0.01"},
    ):
        await _decide_buy(ctx, {"price": 0.108979}, position, 2.6684727472, None)

    kwargs = strategy.should_buy.await_args.kwargs
    assert kwargs["dca_rounding_tolerance"] == pytest.approx(0.108979)
    assert kwargs["quote_increment"] == pytest.approx(0.01)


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


# ---------------------------------------------------------------------------
# Common patches
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _patch_externals():
    """Patch external dependencies for all signal processor tests.

    log_order_to_history + log_indicator_evaluation are imported in the
    buy_gate_helpers submodule (log_indicator_evaluation also in buy_decision); save_ai_log is imported in both the
    top-level orchestrator and the sell_decision submodule, so both sites are patched.
    """
    with (
        patch("app.trading_engine.signal_processor.buy_gate_helpers.log_order_to_history", new_callable=AsyncMock),
        patch(
            "app.trading_engine.signal_processor.buy_gate_helpers.log_indicator_evaluation",
            new_callable=AsyncMock,
        ),
        patch("app.trading_engine.signal_processor.buy_decision.log_indicator_evaluation", new_callable=AsyncMock),
        patch("app.trading_engine.signal_processor.save_ai_log", new_callable=AsyncMock),
        patch("app.trading_engine.signal_processor.sell_decision.save_ai_log", new_callable=AsyncMock),
    ):
        yield


# ===========================================================================
# _is_duplicate_failed_order
# ===========================================================================


class TestIsDuplicateFailedOrder:
    """Tests for _is_duplicate_failed_order() — dedup logic for failed order logging."""

    @pytest.mark.asyncio
    async def test_no_previous_error_returns_false(self, db_session):
        """Happy path: no previous failed orders means not a duplicate."""
        result = await _is_duplicate_failed_order(
            db_session, bot_id=1, product_id="ETH-USD",
            trade_type="initial", error_message="Insufficient funds",
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_same_error_returns_true(self, db_session):
        """Edge case: same error message as last failed order is a duplicate."""
        from app.models import OrderHistory

        # Insert a previous failed order
        order = OrderHistory(
            bot_id=1,
            product_id="ETH-USD",
            side="BUY",
            order_type="MARKET",
            trade_type="initial",
            status="failed",
            error_message="Insufficient funds",
            quote_amount=100.0,
            price=3000.0,
            timestamp=utcnow(),
        )
        db_session.add(order)
        await db_session.commit()

        result = await _is_duplicate_failed_order(
            db_session, bot_id=1, product_id="ETH-USD",
            trade_type="initial", error_message="Insufficient funds",
        )
        assert result is True

    @pytest.mark.asyncio
    async def test_different_error_returns_false(self, db_session):
        """Edge case: different error message is not a duplicate."""
        from app.models import OrderHistory

        order = OrderHistory(
            bot_id=1,
            product_id="ETH-USD",
            side="BUY",
            order_type="MARKET",
            trade_type="initial",
            status="failed",
            error_message="Insufficient funds",
            quote_amount=100.0,
            price=3000.0,
            timestamp=utcnow(),
        )
        db_session.add(order)
        await db_session.commit()

        result = await _is_duplicate_failed_order(
            db_session, bot_id=1, product_id="ETH-USD",
            trade_type="initial", error_message="Order too small",  # Different error
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_with_position_filter(self, db_session):
        """Edge case: position-specific dedup only matches same position."""
        from app.models import OrderHistory

        pos = _make_position(id=200)

        order = OrderHistory(
            bot_id=1,
            product_id="ETH-USD",
            position_id=200,
            side="BUY",
            order_type="MARKET",
            trade_type="safety_order",
            status="failed",
            error_message="Budget exhausted",
            quote_amount=50.0,
            price=3000.0,
            timestamp=utcnow(),
        )
        db_session.add(order)
        await db_session.commit()

        # Same position, same error = duplicate
        result = await _is_duplicate_failed_order(
            db_session, bot_id=1, product_id="ETH-USD",
            trade_type="safety_order", error_message="Budget exhausted",
            position=pos,
        )
        assert result is True


# ===========================================================================
# _calculate_market_context_with_indicators
# ===========================================================================


class TestCalculateMarketContext:
    """Tests for _calculate_market_context_with_indicators()."""

    def test_empty_candles_returns_defaults(self):
        """Edge case: empty candle list returns neutral defaults."""
        result = _calculate_market_context_with_indicators([], 3000.0)

        assert result["price"] == 3000.0
        assert result["rsi"] == 50.0
        assert result["macd"] == 0.0
        assert result["bb_percent"] == 50.0

    def test_insufficient_candles_uses_defaults_for_timeframe(self):
        """Edge case: fewer than 20 candles sets defaults for that timeframe."""
        candles = _make_candles(count=10)  # not enough

        result = _calculate_market_context_with_indicators(candles, 3000.0)

        assert "FIVE_MINUTE_bb_percent" in result
        assert result["FIVE_MINUTE_bb_percent"] == 50.0

    def test_sufficient_candles_calculates_indicators(self):
        """Happy path: enough candles produces real indicator values."""
        candles = _make_candles(count=50, base_price=100.0)

        result = _calculate_market_context_with_indicators(candles, 150.0)

        # BB% should be computed (not default 50.0 necessarily, since price is above all candles)
        assert "FIVE_MINUTE_bb_percent" in result
        assert "FIVE_MINUTE_bb_upper_20_2" in result
        assert "FIVE_MINUTE_bb_lower_20_2" in result
        # RSI and MACD should also be calculated
        assert result["rsi"] != 50.0 or result["macd"] != 0.0  # at least one should change

    def test_multi_timeframe_support(self):
        """Happy path: indicators calculated for each timeframe."""
        candles_by_tf = {
            "THREE_MINUTE": _make_candles(count=30, base_price=100.0),
            "FIFTEEN_MINUTE": _make_candles(count=30, base_price=100.0),
        }

        result = _calculate_market_context_with_indicators([], 150.0, candles_by_tf)

        assert "THREE_MINUTE_bb_percent" in result
        assert "FIFTEEN_MINUTE_bb_percent" in result

    def test_exception_marks_timeframe_invalid_and_fabricates_nothing(self):
        """Failure (M2): a calculation exception must NOT synthesise neutral
        values — the timeframe is marked invalid and its BB keys stay absent,
        so downstream can refuse to trade on fabricated inputs."""
        # Candles with invalid data
        bad_candles = [{"close": "not_a_number"} for _ in range(25)]

        result = _calculate_market_context_with_indicators(
            bad_candles, 3000.0, {"BAD_TF": bad_candles}
        )

        assert result["BAD_TF_indicators_valid"] is False
        assert "BAD_TF_bb_percent" not in result
        assert "BAD_TF_bb_upper_20_2" not in result
        assert "BAD_TF_bb_lower_20_2" not in result

    def test_successful_calculation_marks_timeframe_valid(self):
        """Happy path: a timeframe that calculated cleanly is marked valid."""
        candles = _make_candles(count=50, base_price=100.0)

        result = _calculate_market_context_with_indicators(candles, 150.0)

        assert result["FIVE_MINUTE_indicators_valid"] is True


class TestResolveSellDecisionIndicatorGate:
    """M2 caller side: when a timeframe's indicators are marked invalid,
    the strategy sell evaluation is skipped for the cycle — except force
    (webhook/external) sells, which never wait on indicators."""

    def _strategy(self):
        strategy = MagicMock()
        strategy.should_sell = AsyncMock(return_value=(True, "TP hit"))
        return strategy

    @pytest.mark.asyncio
    async def test_invalid_indicators_skip_strategy_sell(self):
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy()
        context = {"price": 100.0, "FIVE_MINUTE_indicators_valid": False}

        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, MagicMock(), 100.0, context,
        )

        assert should_sell is False
        assert force is False
        assert "FIVE_MINUTE" in reason
        strategy.should_sell.assert_not_called()

    @pytest.mark.asyncio
    async def test_force_sell_ignores_invalid_indicators(self):
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy()
        context = {"price": 100.0, "FIVE_MINUTE_indicators_valid": False}

        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {"_webhook_force_sell": True}, MagicMock(), 100.0, context,
        )

        assert should_sell is True
        assert force is True
        strategy.should_sell.assert_not_called()

    @pytest.mark.asyncio
    async def test_valid_indicators_reach_strategy(self):
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy()
        context = {"price": 100.0, "FIVE_MINUTE_indicators_valid": True}

        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, MagicMock(), 100.0, context,
        )

        assert should_sell is True
        assert reason == "TP hit"
        strategy.should_sell.assert_called_once()


class TestResolveSellDecisionProtectiveExitsOnInvalidIndicators:
    """Regression (PR #111 overshoot): the M2 skip must not disable the
    price-based protective exits. Pattern TSL and the percentage
    trailing/fixed stops read only price + position fields, so a faulted
    indicator on ANY timeframe must never leave a breached stop unhonored.
    Indicator-driven exits (minimum-mode TP conditions) stay skipped."""

    def _strategy(self, config_overrides=None):
        from app.strategies.indicator_based import IndicatorBasedStrategy

        config = {
            "base_order_type": "percentage",
            "base_order_percentage": 10.0,
            "base_order_fixed": 0.001,
            "max_safety_orders": 5,
            "safety_order_type": "percentage_of_base",
            "safety_order_percentage": 50.0,
            "safety_order_volume_scale": 1.0,
            "safety_order_step_scale": 1.0,
            "price_deviation": 2.0,
            "take_profit_percentage": 3.0,
            "take_profit_mode": "fixed",
            "stop_loss_enabled": False,
            "stop_loss_percentage": -10.0,
            "trailing_stop_loss": False,
            "base_order_conditions": [],
            "base_order_logic": "and",
            "safety_order_conditions": [],
            "safety_order_logic": "and",
            "take_profit_conditions": [],
            "take_profit_logic": "and",
        }
        if config_overrides:
            config.update(config_overrides)
        with patch("app.strategies.indicator_based.IndicatorCalculator"), \
             patch("app.strategies.indicator_based.PhaseConditionEvaluator"), \
             patch("app.strategies.indicator_based.AISpotOpinionEvaluator"), \
             patch("app.strategies.indicator_based.BullFlagIndicatorEvaluator"):
            return IndicatorBasedStrategy(config)

    def _position(self, **overrides):
        pos = MagicMock()
        pos.average_buy_price = overrides.get("average_buy_price", 100.0)
        pos.total_quote_spent = overrides.get("total_quote_spent", 100.0)
        pos.total_base_acquired = overrides.get("total_base_acquired", 1.0)
        pos.short_total_sold_quote = overrides.get("short_total_sold_quote", 0.0)
        pos.short_total_sold_base = overrides.get("short_total_sold_base", 0.0)
        pos.entry_fees_quote = 0.0
        pos.direction = overrides.get("direction", "long")
        pos.entry_stop_loss = overrides.get("entry_stop_loss", None)
        pos.entry_take_profit_target = overrides.get("entry_take_profit_target", None)
        pos.highest_price_since_entry = overrides.get("highest_price_since_entry", None)
        pos.trailing_stop_loss_price = None
        pos.trailing_tp_active = False
        pos.highest_price_since_tp = None
        pos.tp_condition_armed = False
        pos.opened_at = overrides.get("opened_at", None)
        pos.id = 1
        return pos

    @pytest.mark.asyncio
    async def test_invalid_indicators_crossed_fixed_stop_still_sells(self):
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy({"stop_loss_enabled": True})
        position = self._position()
        context = {"price": 85.0, "FIVE_MINUTE_indicators_valid": False}

        # Price 85 vs avg 100 -> -15% profit, past the -10% fixed stop.
        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, position, 85.0, context,
        )

        assert should_sell is True
        assert force is False
        assert "Stop loss triggered" in reason

    @pytest.mark.asyncio
    async def test_invalid_indicators_crossed_trailing_stop_still_sells(self):
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy({
            "trailing_stop_loss": True, "trailing_stop_deviation": 5.0,
        })
        position = self._position(highest_price_since_entry=120.0)
        context = {"price": 110.0, "FIVE_MINUTE_indicators_valid": False}

        # Trailing stop sits at 120 * 0.95 = 114; price 110 has crossed it.
        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, position, 110.0, context,
        )

        assert should_sell is True
        assert force is False
        assert "Trailing stop loss triggered" in reason

    @pytest.mark.asyncio
    async def test_invalid_indicators_pattern_tsl_still_sells(self):
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy()
        position = self._position(entry_stop_loss=90.0)
        context = {"price": 88.0, "FIVE_MINUTE_indicators_valid": False}

        # Pattern position: price 88 is through the $90 pattern TSL.
        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, position, 88.0, context,
        )

        assert should_sell is True
        assert force is False
        assert "Pattern TSL triggered" in reason

    @pytest.mark.asyncio
    async def test_invalid_indicators_speculative_max_hold_still_sells(self):
        """The speculative max-hold exit is time-based, not indicator-based:
        it too must survive an indicator fault."""
        from datetime import timedelta

        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy({"speculative_max_hold_hours": 1})
        position = self._position(opened_at=utcnow() - timedelta(hours=2))
        context = {"price": 100.0, "FIVE_MINUTE_indicators_valid": False}

        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, position, 100.0, context,
        )

        assert should_sell is True
        assert force is False
        assert "Speculative max hold" in reason

    @pytest.mark.asyncio
    async def test_invalid_indicators_indicator_only_exit_stays_skipped(self):
        """Control: the ONLY pending exit is indicator-driven (minimum-mode
        TP conditions with the TP signal set). The M2 skip still applies to
        it — protective evaluation must not resurrect indicator exits."""
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy({
            "take_profit_mode": "minimum",
            "take_profit_conditions": [
                {"indicator": "rsi_14", "operator": ">", "value": 70},
            ],
        })
        position = self._position()
        signal_data = {"take_profit_signal": True}
        context = {"price": 110.0, "FIVE_MINUTE_indicators_valid": False}

        # Price 110 -> +10% profit, above the 3% TP floor, signal set: the
        # conditions exit would fire on a healthy cycle (see control below).
        should_sell, reason, force = await _resolve_sell_decision(
            strategy, signal_data, position, 110.0, context,
        )

        assert should_sell is False
        assert force is False

    @pytest.mark.asyncio
    async def test_valid_indicators_indicator_only_exit_fires(self):
        """Control pair for the skip test above: same position, same pending
        conditions exit, healthy indicators -> the exit DOES fire, proving
        the exit was genuinely pending and only the fault suppressed it."""
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy({
            "take_profit_mode": "minimum",
            "take_profit_conditions": [
                {"indicator": "rsi_14", "operator": ">", "value": 70},
            ],
        })
        position = self._position()
        signal_data = {"take_profit_signal": True}
        context = {"price": 110.0, "FIVE_MINUTE_indicators_valid": True}

        should_sell, reason, force = await _resolve_sell_decision(
            strategy, signal_data, position, 110.0, context,
        )

        assert should_sell is True
        assert "Take profit conditions met" in reason

    @pytest.mark.asyncio
    async def test_valid_indicators_crossed_fixed_stop_still_sells(self):
        """Control: healthy indicators + crossed fixed stop -> unchanged
        behavior, the full strategy evaluation sells."""
        from app.trading_engine.signal_processor.sell_decision import _resolve_sell_decision

        strategy = self._strategy({"stop_loss_enabled": True})
        position = self._position()
        context = {"price": 85.0, "FIVE_MINUTE_indicators_valid": True}

        should_sell, reason, force = await _resolve_sell_decision(
            strategy, {}, position, 85.0, context,
        )

        assert should_sell is True
        assert force is False
        assert "Stop loss triggered" in reason


# ===========================================================================
# process_signal — orchestrator tests
# ===========================================================================


class TestProcessSignal:
    """Tests for process_signal() — the main trading decision orchestrator."""

    @pytest.mark.asyncio
    async def test_no_signal_returns_none_action(self):
        """Edge case: strategy returns no signal -> no action."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot()
        strategy = _make_strategy()
        strategy.analyze_signal = AsyncMock(return_value=None)

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
            return_value=None,
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "none"
        assert "No signal" in result["reason"]

    @pytest.mark.asyncio
    async def test_bot_inactive_no_position_skips_buy(self):
        """Edge case: inactive bot with no position does not buy."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(is_active=False)
        strategy = _make_strategy()

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
            return_value=None,
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "none"

    @pytest.mark.asyncio
    async def test_buy_decision_with_new_position(self):
        """Happy path: buy signal with no existing position creates position and trade."""
        db = _make_db()
        exchange = _make_exchange()
        exchange.is_paper_trading = MagicMock(return_value=True)
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()

        mock_position = _make_position()
        mock_trade = MagicMock()
        mock_trade.id = 1
        mock_trade.order_id = "order-123"

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.get_open_positions_count",
                new_callable=AsyncMock,
                return_value=0,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.create_position",
                new_callable=AsyncMock,
                return_value=mock_position,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.execute_buy",
                new_callable=AsyncMock,
                return_value=mock_trade,
            ),
            patch(
                "app.services.order_validation.api_cache.get",
                new_callable=AsyncMock,
                return_value=None,  # cache miss → falls through to exchange.get_product
            ),
            patch(
                "app.services.order_validation.api_cache.set",
                new_callable=AsyncMock,
                return_value=None,
            ),
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "buy"
        assert result["trade"] == mock_trade

    @pytest.mark.asyncio
    async def test_soft_ceiling_uses_real_aggregate_for_percentage_budget(self):
        """Percentage-budget soft ceiling must not be calculated from 0 aggregate."""
        db = _make_db()
        exchange = _make_exchange()
        trading_client = _make_trading_client()
        bot = _make_bot(
            budget_percentage=15.0,
            enable_soft_ceiling=True,
            split_budget_across_pairs=True,
            strategy_config={
                "max_concurrent_deals": 20,
            },
        )
        strategy = _make_strategy(config={"max_concurrent_deals": 20})
        candles = _make_candles()

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
            return_value=None,
        ), patch(
            "app.trading_engine.signal_processor.calculate_soft_ceiling",
            new_callable=AsyncMock,
            return_value=2,
        ) as mock_ceiling, patch(
            "app.trading_engine.signal_processor._calculate_budget",
            new_callable=AsyncMock,
            return_value=(750.0, 10000.0),
        ), patch(
            "app.trading_engine.signal_processor._decide_buy",
            new_callable=AsyncMock,
            return_value=(False, 0.0, "No buy"),
        ):
            await process_signal(
                db=db,
                exchange=exchange,
                trading_client=trading_client,
                bot=bot,
                strategy=strategy,
                product_id="FET-USD",
                candles=candles,
                current_price=0.2,
                pre_analyzed_signal={"base_order_signal": True, "_already_logged": True},
            )

        mock_ceiling.assert_awaited_once()
        assert mock_ceiling.await_args.args[1] == 10000.0

    @pytest.mark.asyncio
    async def test_max_concurrent_deals_blocks_new_position(self):
        """Edge case: max concurrent deals reached blocks new buys."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(
            reserved_usd_balance=5000.0,
            strategy_config={"max_concurrent_deals": 2},
        )
        strategy = _make_strategy(config={"max_concurrent_deals": 2})
        # strategy.should_buy is never called because max deals check happens first

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.get_open_positions_count",
                new_callable=AsyncMock,
                return_value=2,  # already at max
            ),
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        # No buy action because max deals reached
        assert result["action"] != "buy"

    @pytest.mark.asyncio
    async def test_sell_decision_for_existing_position(self):
        """Happy path: sell signal for existing position executes sell."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(True, "Take profit hit"))

        existing_position = _make_position()
        mock_trade = MagicMock()
        mock_trade.id = 2

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=existing_position,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.execute_sell",
                new_callable=AsyncMock,
                return_value=(mock_trade, 150.0, 15.0),
            ),
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "sell"
        assert result["profit_quote"] == 150.0
        assert result["profit_percentage"] == 15.0

    @pytest.mark.asyncio
    async def test_hold_when_sell_not_triggered(self):
        """Happy path: position exists but sell not triggered -> hold."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy signal"))
        strategy.should_sell = AsyncMock(return_value=(False, "Not at target yet"))

        existing_position = _make_position()

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
            return_value=existing_position,
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "hold"
        assert "Not at target" in result["reason"]

    @pytest.mark.asyncio
    async def test_limit_sell_returns_limit_close_pending(self):
        """Edge case: limit sell places order, returns limit_close_pending."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(True, "Conditions met"))

        existing_position = _make_position()

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=existing_position,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.execute_sell",
                new_callable=AsyncMock,
                return_value=(None, 0.0, 0.0),  # None trade = limit order placed
            ),
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "limit_close_pending"

    @pytest.mark.asyncio
    async def test_buy_failure_marks_new_position_as_failed(self):
        """Failure: buy fails for new position -> position marked as failed."""
        db = _make_db()
        exchange = _make_exchange()
        exchange.is_paper_trading = MagicMock(return_value=True)
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()

        mock_position = _make_position()

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.get_open_positions_count",
                new_callable=AsyncMock,
                return_value=0,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.create_position",
                new_callable=AsyncMock,
                return_value=mock_position,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.execute_buy",
                new_callable=AsyncMock,
                side_effect=ValueError("Exchange rejected order"),
            ),
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "none"
        assert "Buy failed" in result["reason"]
        assert mock_position.status == "failed"

    @pytest.mark.asyncio
    async def test_position_override_used(self):
        """Edge case: position_override bypasses get_active_position lookup."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(False, "Holding"))

        override_pos = _make_position(id=999)

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
        ) as mock_get:
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
                position_override=override_pos,
            )

            # get_active_position should NOT be called
            mock_get.assert_not_awaited()

        assert result["action"] == "hold"

    @pytest.mark.asyncio
    async def test_pre_analyzed_signal_skips_analyze(self):
        """Edge case: pre_analyzed_signal skips strategy.analyze_signal call."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(False, "Not selling"))

        existing_position = _make_position()
        pre_signal = {
            "signal_type": "hold",
            "confidence": 60,
            "_already_logged": True,
        }

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
            return_value=existing_position,
        ):
            await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
                pre_analyzed_signal=pre_signal,
            )

        strategy.analyze_signal.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dca_buy_failure_does_not_raise(self):
        """Failure: DCA buy failure for existing position does not raise, returns none."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(True, 50.0, "DCA triggered"))

        existing_position = _make_position()

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=existing_position,
            ),
            patch(
                "app.trading_engine.signal_processor.buy_decision.execute_buy",
                new_callable=AsyncMock,
                side_effect=ValueError("Insufficient funds"),
            ),
        ):
            # Should NOT raise - DCA failures are caught
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "none"
        assert "DCA buy failed" in result["reason"]

    @pytest.mark.asyncio
    async def test_closing_via_limit_blocks_sell(self):
        """Edge case: position with pending limit close order blocks new sell signals."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(True, "TP reached"))

        existing_position = _make_position(
            closing_via_limit=True,
            limit_close_order_id="limit-close-001",
        )

        with patch(
            "app.trading_engine.signal_processor.get_active_position",
            new_callable=AsyncMock,
            return_value=existing_position,
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "hold"
        assert "Limit close order already pending" in result["reason"]

    @pytest.mark.asyncio
    async def test_dust_close_records_sell_signal(self):
        """Bug fix: trade=None + position closed -> dust close sell signal, not limit_close_pending."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(True, "TP reached"))

        # Position that execute_sell will dust-close (status becomes "closed")
        existing_position = _make_position(status="open")

        async def mock_execute_sell(**kwargs):
            """Simulate dust close: sets position.status to closed, returns (None, profit, pct)."""
            existing_position.status = "closed"
            return (None, 0.17, 1.67)

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=existing_position,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.execute_sell",
                new_callable=AsyncMock,
                side_effect=mock_execute_sell,
            ),
            patch(  # mock db: no ladder rows to look up
                "app.trading_engine.signal_processor.sell_decision.has_active_ladder",
                new_callable=AsyncMock, return_value=False,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision._record_signal",
                new_callable=AsyncMock,
            ) as mock_record,
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "sell"
        assert "Dust close" in result["reason"]
        assert result["profit_pct"] == 1.67
        # Verify _record_signal was called for the dust close
        mock_record.assert_called_once()

    @pytest.mark.asyncio
    async def test_limit_order_pending_when_position_still_open(self):
        """Edge case: trade=None + position still open -> limit_close_pending (not dust close)."""
        db = _make_db()
        exchange = _make_exchange()
        tc = _make_trading_client()
        bot = _make_bot(reserved_usd_balance=5000.0)
        strategy = _make_strategy()
        strategy.should_buy = AsyncMock(return_value=(False, 0, "No buy"))
        strategy.should_sell = AsyncMock(return_value=(True, "Conditions met"))

        # Position stays "open" after execute_sell (limit order placed)
        existing_position = _make_position(status="open")

        with (
            patch(
                "app.trading_engine.signal_processor.get_active_position",
                new_callable=AsyncMock,
                return_value=existing_position,
            ),
            patch(
                "app.trading_engine.signal_processor.sell_decision.execute_sell",
                new_callable=AsyncMock,
                return_value=(None, 0.0, 0.0),  # No trade, but position still open
            ),
        ):
            result = await process_signal(
                db=db,
                exchange=exchange,
                trading_client=tc,
                bot=bot,
                strategy=strategy,
                product_id="ETH-USD",
                candles=_make_candles(),
                current_price=3000.0,
            )

        assert result["action"] == "limit_close_pending"
        assert result.get("limit_order_placed") is True


class TestVerifyMarkProfitAllowsSellShort:
    """D (sweep #4): the limit-TP mark-profit gate must use the short formula for
    shorts. The long formula (base*price - quote_spent) is 0 for shorts, so the gate
    would permanently block closing a short via a limit take-profit order."""

    @staticmethod
    def _ctx(exchange, current_price):
        return TradeContext(
            db=_make_db(), exchange=exchange, trading_client=_make_trading_client(),
            bot=_make_bot(), product_id="BTC-USD", current_price=current_price,
            strategy=_make_strategy(),
        )

    @pytest.mark.asyncio
    async def test_short_in_profit_allowed(self):
        """Happy path: a profitable short (mark below avg sell) is allowed to close."""
        from app.trading_engine.signal_processor.sell_decision import _verify_mark_profit_allows_sell
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={"best_bid": "2799", "best_ask": "2801"}))
        pos = _make_position(direction="short", short_total_sold_base=0.5,
                             short_total_sold_quote=1500.0, total_base_acquired=0.0, total_quote_spent=0.0)
        ctx = self._ctx(exchange, current_price=2800.0)
        with patch("app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor", return_value=3.0):
            allowed, _ = await _verify_mark_profit_allows_sell(
                ctx, pos, {"take_profit_order_type": "limit", "take_profit_percentage": 3.0})
        # mark 2800: 1500 - 0.5*2800 = 100 profit on 1500 basis = 6.67% >= 3% floor
        assert allowed is True

    @pytest.mark.asyncio
    async def test_short_not_in_profit_blocked(self):
        """Failure: a short underwater at mark is correctly blocked."""
        from app.trading_engine.signal_processor.sell_decision import _verify_mark_profit_allows_sell
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={"best_bid": "3099", "best_ask": "3101"}))
        pos = _make_position(direction="short", short_total_sold_base=0.5,
                             short_total_sold_quote=1500.0, total_base_acquired=0.0, total_quote_spent=0.0)
        ctx = self._ctx(exchange, current_price=3100.0)
        with patch("app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor", return_value=3.0):
            allowed, _ = await _verify_mark_profit_allows_sell(
                ctx, pos, {"take_profit_order_type": "limit", "take_profit_percentage": 3.0})
        # mark 3100: 1500 - 0.5*3100 = -50 → -3.3% < 3% floor → blocked
        assert allowed is False

    @pytest.mark.asyncio
    async def test_long_unaffected(self):
        """Edge: the long path is unchanged by the direction-aware split."""
        from app.trading_engine.signal_processor.sell_decision import _verify_mark_profit_allows_sell
        exchange = _make_exchange(get_ticker=AsyncMock(return_value={"best_bid": "2199", "best_ask": "2201"}))
        pos = _make_position(direction="long", total_base_acquired=0.5, total_quote_spent=1000.0)
        ctx = self._ctx(exchange, current_price=2200.0)
        with patch("app.trading_engine.signal_processor.sell_decision.fee_adjusted_tp_floor", return_value=3.0):
            allowed, _ = await _verify_mark_profit_allows_sell(
                ctx, pos, {"take_profit_order_type": "limit", "take_profit_percentage": 3.0})
        # long mark 2200: 0.5*2200 - 1000 = 100 on 1000 basis = 10% >= 3%
        assert allowed is True


@pytest.mark.asyncio
async def test_preflight_records_volume_gate_audit_on_ctx():
    """Slice 1: a passing gate evaluation leaves its audit on ctx for the snapshot."""
    from app.trading_engine.signal_processor.buy_decision import _run_new_position_preflight

    db = _make_db()
    exchange = _make_exchange()
    exchange.get_product_stats = AsyncMock(return_value={"quote_volume_24h": 25_643_000})
    bot = _make_bot(strategy_config={"min_daily_volume": 100.0, "max_concurrent_deals": 5})
    strategy = _make_strategy(config={"min_daily_volume": 100.0, "max_concurrent_deals": 5})
    ctx = TradeContext(
        db=db,
        exchange=exchange,
        trading_client=_make_trading_client(),
        bot=bot,
        product_id="BTC-USDC",
        current_price=50000.0,
        strategy=strategy,
    )
    with patch(
        "app.trading_engine.signal_processor.buy_decision.get_open_positions_count",
        new_callable=AsyncMock,
        return_value=0,
    ):
        blocked, _, _ = await _run_new_position_preflight(ctx, 10000.0, 0, max_deals=5)
    assert blocked is False
    assert ctx.entry_volume_gate_audit is not None
    assert ctx.entry_volume_gate_audit["observed_quote_volume_24h"] == 25_643_000
    assert ctx.entry_volume_gate_audit["enabled"] is True


@pytest.mark.asyncio
async def test_preflight_safeguard_blocks_real_bot_without_threshold():
    """Slice 3: real account + no min_daily_volume => blocked, audit recorded."""
    from app.trading_engine.signal_processor.buy_decision import _run_new_position_preflight

    db = _make_db()
    exchange = _make_exchange()  # is_paper_trading False => real account
    exchange.get_product_stats = AsyncMock(return_value={"quote_volume_24h": 25_643_000})
    bot = _make_bot()
    strategy = _make_strategy(config={"max_concurrent_deals": 5})
    ctx = TradeContext(
        db=db, exchange=exchange, trading_client=_make_trading_client(), bot=bot,
        product_id="BTC-USDC", current_price=50000.0, strategy=strategy,
    )
    with patch(
        "app.trading_engine.signal_processor.buy_decision.get_open_positions_count",
        new_callable=AsyncMock, return_value=0,
    ):
        blocked, reason, _ = await _run_new_position_preflight(ctx, 10000.0, 0, max_deals=5)
    assert blocked is True
    assert "real-account bot has no min_daily_volume" in reason
    assert ctx.entry_volume_gate_audit is not None
    assert ctx.entry_volume_gate_audit["enabled"] is True


@pytest.mark.asyncio
async def test_preflight_safeguard_passes_paper_bot_without_threshold():
    """Slice 3: paper account + no threshold => safeguard off, gate passes."""
    from app.trading_engine.signal_processor.buy_decision import _run_new_position_preflight

    db = _make_db()
    exchange = _make_exchange()
    exchange.is_paper_trading = MagicMock(return_value=True)
    exchange.get_product_stats = AsyncMock(return_value={"quote_volume_24h": 25_643_000})
    bot = _make_bot()
    strategy = _make_strategy(config={"max_concurrent_deals": 5})
    ctx = TradeContext(
        db=db, exchange=exchange, trading_client=_make_trading_client(), bot=bot,
        product_id="BTC-USDC", current_price=50000.0, strategy=strategy,
    )
    with patch(
        "app.trading_engine.signal_processor.buy_decision.get_open_positions_count",
        new_callable=AsyncMock, return_value=0,
    ):
        blocked, _, _ = await _run_new_position_preflight(ctx, 10000.0, 0, max_deals=5)
    assert blocked is False
